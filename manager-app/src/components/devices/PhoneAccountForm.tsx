import { useEffect, useMemo, useState } from 'react';
import { Globe, Loader2, ScanLine } from 'lucide-react';
import { AndroidDevice } from '../../types/device';
import { freeProxies, isPoorProxy, proxyOptionLabel, ProxyItem, usableOn } from '../../types/proxy';
import { useProxySourceFilter } from '../ProxySourceFilter';
import { centralAutoCity, isCentralAuto, useCentralAuto } from '../centralAuto';
import { SavedProxyCheck } from '../SavedProxyCheck';
import { formatUtcOffset, phoneZone, sameTime } from './phoneTime';
import { IdentityTakenError, scanDevice } from '../../services/devices';
import { useAppDialog } from '../ui/AppDialogProvider';
import { ProfileGroupField } from '../ProfileGroupField';
import { Select } from '../ui/Select';
import { useProxyLocationFilter } from '../ProxyLocationFilter';

export interface PhoneAccountRequest {
  name: string; group: string; proxyId: string | null;
  /** Confirmed: the identity is already an account on another device, and this one shares its proxy. */
  shareIdentity?: boolean;
}
const OWN_NETWORK = 'phone-network';
const NEW_USER = 'new';

/** New account on a new or free Android user of a phone. Users that already hold an account, here or on
 *  another PC, are not offered; another PC's accounts are added from the Devices page. */
export function PhoneAccountForm({ devices, preset, proxies, groups, existingNames = [], onCreate, onCancel, onProxiesChanged }: {
  devices: AndroidDevice[]; preset?: { serial: string; userId: number } | null;
  proxies: ProxyItem[]; groups: string[];
  /** Names of every existing account, used to warn about a name already in use. */
  existingNames?: string[];
  /** userId null creates a new Android user. */
  onCreate: (serial: string, userId: number | null, request: PhoneAccountRequest) => Promise<void>;
  onCancel: () => void;
  onProxiesChanged: () => Promise<void> | void;
}) {
  const { showConfirm } = useAppDialog();
  const [phones, setPhones] = useState(devices);
  useEffect(() => setPhones(devices), [devices]);
  const [serial, setSerial] = useState(preset?.serial ?? devices.find(d => d.state === 'device')?.serial ?? devices[0]?.serial ?? '');
  const phone = phones.find(d => d.serial === serial);
  const freeUsers = useMemo(() => (phone?.last_scan?.users ?? []).filter(user =>
    !user.control_user && !user.profile_id && !user.agent?.account?.profile_id), [phone]);
  const [userId, setUserId] = useState<number | null>(preset?.userId ?? null);
  const [newUser, setNewUser] = useState(false);
  const user = freeUsers.find(row => row.user_id === userId);
  // Optional on an existing user: left empty, the account takes its Facebook name once the phone shows who
  // is logged in. A new Android user is named after it, so there it is needed.
  const [name, setName] = useState('');
  const [group, setGroup] = useState('');
  // The phone has one time zone for all its accounts, so proxies on the phone's time come first.
  const zone = phoneZone(phone);
  const matchesPhone = (proxy: ProxyItem) => Boolean(zone && proxy.timezone && sameTime(proxy.timezone, zone));
  const available = freeProxies(proxies.filter(proxy => usableOn(proxy, 'phone'))).sort((a, b) => Number(matchesPhone(b)) - Number(matchesPhone(a)));
  const [proxyChoice, setProxyChoice] = useState(available.find(proxy => !isPoorProxy(proxy))?.id ?? OWN_NETWORK);
  // The central server's cities, offered even when this PC holds no free proxy from it.
  const central = useCentralAuto('phone');
  const sourceFilter = useProxySourceFilter(available, proxyChoice, (inSource, sourceId) => {
    const best = inSource.find(proxy => !isPoorProxy(proxy)) ?? inSource[0];
    if (!best && sourceId && sourceId === central.source?.id && central.options[0]) { setProxyChoice(central.options[0].value); return; }
    if (best && !inSource.some(proxy => proxy.id === proxyChoice)) setProxyChoice(best.id);
  }, central.source);
  // "New NY proxy from the server" choices: under all sources, or the central one.
  const autoOptions = !sourceFilter.source || sourceFilter.source === central.source?.id ? central.options : [];
  const location = useProxyLocationFilter(sourceFilter.filtered, proxyChoice);
  const [scanning, setScanning] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Keep the chosen user valid for the chosen phone.
  useEffect(() => {
    if (!freeUsers.some(row => row.user_id === userId)) setUserId(freeUsers[0]?.user_id ?? null);
  }, [freeUsers, userId]);
  useEffect(() => { if (freeUsers.length === 0) setNewUser(true); }, [freeUsers]);

  const scan = async () => {
    if (!phone) return;
    setScanning(true);
    setError(null);
    try {
      const scanned = await scanDevice(phone.serial);
      setPhones(current => current.map(d => d.serial === phone.serial ? { ...d, ...scanned } : d));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Scan failed');
    } finally {
      setScanning(false);
    }
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    if (!phone || (!newUser && userId === null)) { setError('Choose a phone and an Android user'); return; }
    if (newUser && !name.trim()) { setError('Enter a name for the new Android user’s account'); return; }
    setSaving(true);
    setError(null);
    try {
      let proxyId = proxyChoice === OWN_NETWORK ? null : proxyChoice;
      if (isCentralAuto(proxyId)) {
        // Lease it now; keep it chosen, so trying again after an error uses this proxy instead of leasing another.
        proxyId = await central.resolve(proxyId);
        setProxyChoice(proxyId);
        await onProxiesChanged();
      }
      const request = { name: name.trim(), group: group.trim(), proxyId };
      try {
        await onCreate(phone.serial, newUser ? null : userId, request);
      } catch (reason) {
        // The identity is already an account on another device: a second account for it is allowed,
        // but only on that account's proxy, so Facebook sees it on one connection.
        if (!(reason instanceof IdentityTakenError) || !reason.canShare || !reason.proxy) throw reason;
        const ok = await showConfirm(
          `This user's Facebook identity is already the account "${reason.owner.name}". You can still make a second ` +
          `account for it, but only on the same proxy (${reason.proxy.label}), so both use one connection.\n\n` +
          'Both accounts then post and log in as the same Facebook account. Don’t run them at the same time, or ' +
          'Facebook may log one out or flag the account.',
          { title: 'Same Facebook account twice?', confirmLabel: 'Create on the same proxy', variant: 'warning' });
        if (!ok) { setError(reason.message); setSaving(false); return; }
        await onCreate(phone.serial, userId, { ...request, proxyId: reason.proxy.id, shareIdentity: true });
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not create the account');
      setSaving(false);
    }
  };

  const selectedProxy = available.find(proxy => proxy.id === proxyChoice);
  // Names are only labels (the Facebook UID tells accounts apart), so a repeat is allowed but pointed out.
  const nameExists = name.trim() !== '' && new Set(existingNames.map((value) => value.trim().toLowerCase())).has(name.trim().toLowerCase());
  return <form onSubmit={submit} aria-busy={saving} className="flex min-h-0 flex-1 flex-col">
    <div className="flex-1 space-y-4 overflow-y-auto p-5 text-xs">
      <fieldset disabled={saving} className="contents space-y-4">
        {phones.length === 0
          ? <p className="rounded border border-zinc-800 bg-zinc-950 p-3 text-zinc-400">No phones are connected. Connect one on the Devices page first.</p>
          : <div className="grid grid-cols-2 gap-2">
            <label className="block text-zinc-400"><span className="mb-1.5 block font-medium">Phone</span>
              <Select value={serial} onValueChange={(value) => setSerial(value)} ariaLabel="Phone"
                options={phones.map(d => ({ value: d.serial, label: d.state === 'device' ? d.label : `${d.label} (offline)` }))} />
            </label>
            <label className="block text-zinc-400"><span className="mb-1.5 block font-medium">Android user</span>
              {phone?.last_scan
                ? <Select value={newUser ? NEW_USER : userId === null ? '' : String(userId)} ariaLabel="Android user"
                  onValueChange={(value) => { setNewUser(value === NEW_USER); if (value !== NEW_USER) setUserId(Number(value)); }}
                  options={[...freeUsers.map(row => ({ value: String(row.user_id), label: `${row.name} · User ${row.user_id}` })),
                    { value: NEW_USER, label: 'New Android user' }]} />
                : <button type="button" onClick={() => void scan()} disabled={!phone || phone.state !== 'device' || scanning}
                  className="flex w-full items-center justify-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-950 px-3 py-2 text-zinc-300 disabled:opacity-50">
                  {scanning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ScanLine className="h-3.5 w-3.5" />}Scan phone</button>}
            </label>
          </div>}
        {!newUser && user?.facebook_installed === false && <p className="rounded border border-amber-900/50 bg-amber-950/20 p-2 text-amber-300">Facebook is not installed for this Android user yet. Setup installs it once the network is checked.</p>}

        <label className="block text-zinc-400">
          <span className="mb-1.5 block font-medium">Account name{!newUser && <span className="font-normal text-zinc-500"> · optional</span>}</span>
          <input required={newUser} value={name} onChange={(e) => setName(e.target.value)} maxLength={120}
            placeholder={newUser ? 'Also names the new Android user' : 'Facebook name, once logged in'}
            className={`w-full rounded-md border bg-zinc-950 px-3 py-2 text-zinc-100 placeholder:text-zinc-600 focus:outline-none ${nameExists ? 'border-amber-800 focus:border-amber-600' : 'border-zinc-800 focus:border-zinc-600'}`} />
          {nameExists
            ? <span className="mt-1.5 block text-[11px] text-amber-300">Another account already has this name. That’s allowed (names are only labels), but a different one is easier to tell apart.</span>
            : !newUser && !name.trim() && <span className="mt-1.5 block text-[11px] text-zinc-500">
              Left empty, it’s called {user ? `“${user.name}”` : 'after its Android user'} until the phone shows who is logged in, then takes that Facebook name. You can rename it any time.</span>}
        </label>
        <ProfileGroupField value={group} onChange={setGroup} groups={groups} />

        <div className="space-y-2 rounded-lg border border-zinc-800 bg-zinc-950 p-3">
          <div className="flex items-center gap-1.5 font-medium text-zinc-300"><Globe className="h-3.5 w-3.5" />Proxy</div>
          {sourceFilter.controls({ icon: true })}
          {location.controls({ icon: true })}
          <Select value={proxyChoice} onValueChange={setProxyChoice} ariaLabel="Proxy"
            options={[
              ...location.filtered.map(proxy => ({ value: proxy.id,
                label: zone && proxy.timezone ? `${proxyOptionLabel(proxy)} · ${matchesPhone(proxy) ? 'phone time ✓' : 'other time'}` : proxyOptionLabel(proxy) })),
              ...autoOptions,
              { value: OWN_NETWORK, label: 'No proxy · the phone’s own internet' },
            ]} />
          {isCentralAuto(proxyChoice) && <p className="text-[11px] text-zinc-400">
            When you create the account, the app gets a free {centralAutoCity(proxyChoice)} proxy from the central server and uses it.
            It is shown by its server name; the server keeps the IP.</p>}
          {selectedProxy && <SavedProxyCheck proxy={selectedProxy} disabled={saving} onRetested={onProxiesChanged} />}
          {selectedProxy && zone && selectedProxy.timezone && !matchesPhone(selectedProxy) && (phone?.one_account_at_a_time !== false
            ? <p className="text-[11px] text-zinc-400">
              This proxy is in {selectedProxy.timezone} ({formatUtcOffset(selectedProxy.timezone)}). The phone runs one account at a time,
              so it switches to this time whenever this account opens.</p>
            : <p className="text-[11px] text-amber-300">
              This proxy is in {selectedProxy.timezone} ({formatUtcOffset(selectedProxy.timezone)}), but the phone is on {zone} ({formatUtcOffset(zone)}).
              Every account on a phone shares its time, so pick a proxy marked “phone time ✓”, or turn on One account at a time for this phone.</p>)}
          {selectedProxy && isPoorProxy(selectedProxy) && <p className="text-[11px] text-amber-300">This proxy failed its last speed check (below 1 Mbps or the test failed). Pick a Good one if you can.</p>}
          <p className="text-[11px] text-zinc-500">{selectedProxy
            ? 'Only free proxies are listed, best first. This one is reserved for this account and used once the companion app is set up on the phone.'
            : 'The account uses the phone’s own internet and IP, with no kill switch. Other accounts on this phone without a proxy '
              + 'share that IP. You can choose a proxy later; the kill switch then turns on and stays on.'}</p>
        </div>
        {error && <p className="rounded border border-red-900/50 bg-red-950/30 p-2 text-red-300">{error}</p>}
        <p className="text-[11px] text-zinc-500">After you create it, the app sets the account up on the phone. You log in to Facebook at the end, on the phone screen.</p>
      </fieldset>
    </div>
    <div className="flex justify-end gap-2 border-t border-border px-5 py-3">
      <button type="button" disabled={saving} onClick={onCancel} className="rounded border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-zinc-300 disabled:opacity-40">Cancel</button>
      <button disabled={saving || !phone || (!newUser && userId === null)} type="submit" className="flex items-center gap-2 rounded bg-white px-4 py-1.5 font-semibold text-zinc-950 disabled:opacity-50">
        {saving && <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />}{saving ? 'Creating…' : 'Create account'}
      </button>
    </div>
  </form>;
}
