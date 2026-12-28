import { useCallback, useEffect, useState } from 'react';
import { Gauge, Loader2, ShieldCheck } from 'lucide-react';
import { Profile } from '../../types/profile';
import { ProxyItem, freeProxies, nearestFirst, usableOn, nearnessLabel, proxyOptionLabel, savedSpeedSummary, proxyAddressLabel } from '../../types/proxy';
import { AndroidDevice } from '../../types/device';
import { AccountNetworkStatus, fetchAccountNetwork, replaceAccountProxy, verifyAccountNetwork } from '../../services/devices';
import { NetworkSpeedResult, testSavedProxySpeed } from '../../services/api';
import { Button } from '../ui/Button';
import { Select } from '../ui/Select';
import { useProxyLocationFilter } from '../ProxyLocationFilter';
import { useProxySourceFilter } from '../ProxySourceFilter';
import { isCentralAuto, useCentralAuto } from '../centralAuto';
import { useAppDialog } from '../ui/AppDialogProvider';
import { cn } from '../ui/cn';
import { formatUtcOffset, phoneZone, sameTime } from './phoneTime';

const card = 'rounded-xl border border-zinc-800 bg-zinc-950/40 p-4';

/** Network of a phone account, measured inside its Android user through the companion app. */
export function PhoneNetworkCard({ profile, proxies, devices, onChanged, canChangeProxy = false }: {
  profile: Profile; proxies: ProxyItem[]; devices: AndroidDevice[]; onChanged: () => Promise<void> | void;
  /** Only the PC that manages the phone may give the account another proxy. */
  canChangeProxy?: boolean;
}) {
  const proxy = profile.network.mode === 'pool' ? proxies.find(p => p.id === profile.network.proxy_id) : undefined;
  const direct = profile.network.mode === 'direct';
  const { showConfirm } = useAppDialog();
  const [live, setLive] = useState<AccountNetworkStatus | null>(null);
  const [liveError, setLiveError] = useState('');
  const [verifying, setVerifying] = useState(false);
  const [verifyError, setVerifyError] = useState('');
  const [testing, setTesting] = useState(false);
  const [tested, setTested] = useState<NetworkSpeedResult | null>(null);
  const [testError, setTestError] = useState('');
  // Nearest to the current proxy first: a replacement close by keeps the account where Facebook knows it.
  // The account's own source first, then nearest within each.
  const choices = nearestFirst(freeProxies(proxies).filter(item => item.password && usableOn(item, 'phone')), proxy)
    .sort((a, b) => Number((b.source_id || 'default') === (proxy?.source_id || 'default')) - Number((a.source_id || 'default') === (proxy?.source_id || 'default')));
  const [replacement, setReplacement] = useState('');
  // The central server's cities, offered even when this PC holds no free proxy from it.
  const central = useCentralAuto('phone');
  // A pick from another source would stay listed under the new one; clear it instead. A "new proxy from
  // the server" pick stays while its choices are still offered (all sources, or the central one).
  const sourceFilter = useProxySourceFilter(choices, replacement, (inSource, sourceId) => {
    if (!replacement || inSource.some(item => item.id === replacement)) return;
    if (isCentralAuto(replacement) && (!sourceId || sourceId === central.source?.id)) return;
    setReplacement('');
  }, central.source);
  const autoOptions = !sourceFilter.source || sourceFilter.source === central.source?.id ? central.options : [];
  const location = useProxyLocationFilter(sourceFilter.filtered, replacement);
  const [replacing, setReplacing] = useState(false);
  const [replaceError, setReplaceError] = useState('');
  const check = profile.android_network;
  const zone = phoneZone(devices.find(d => (d.serial === profile.runtime?.device_serial || d.aliases?.includes(profile.runtime?.device_serial ?? ''))));

  const readLive = useCallback(() => {
    setLiveError('');
    fetchAccountNetwork(profile.id).then(setLive).catch(error => setLiveError(error instanceof Error ? error.message : 'Could not read the phone'));
  }, [profile.id]);
  useEffect(() => { if (proxy || direct) readLive(); }, [proxy, direct, readLive]);

  const verify = async () => {
    setVerifying(true);
    setVerifyError('');
    try {
      await verifyAccountNetwork(profile.id);
      await onChanged();
      readLive();
    } catch (error) {
      setVerifyError(error instanceof Error ? error.message : 'Verify failed');
    } finally {
      setVerifying(false);
    }
  };

  const testProxy = async () => {
    if (!proxy) return;
    setTesting(true);
    setTested(null);
    setTestError('');
    try {
      setTested(await testSavedProxySpeed(proxy.id));
    } catch (error) {
      setTestError(error instanceof Error ? error.message : 'Could not test the proxy');
    } finally {
      setTesting(false);
    }
  };

  const replace = async () => {
    if (!replacement) return;
    if (direct && !await showConfirm('The phone sends this account’s traffic through the proxy and turns the kill switch on: if the proxy '
      + 'stops working, the account goes offline instead of using the phone’s own internet. Setup runs again to do this; Facebook stays logged in. '
      + 'Posts rest for a while first, as for any move to a new place.', { title: 'Use a proxy for this account?', confirmLabel: 'Use this proxy' })) return;
    setReplacing(true);
    setReplaceError('');
    try {
      // A "new proxy from the server" choice is leased now, then used.
      const proxyId = isCentralAuto(replacement) ? await central.resolve(replacement) : replacement;
      if (proxyId !== replacement) setReplacement(proxyId);
      const switched = await replaceAccountProxy(profile.id, proxyId);
      setReplacement('');
      await onChanged();
      // The phone is on the new proxy now; the full check runs after, without holding the button.
      if (switched.status === 'tunnel_on') void verify();
      else readLive();
    } catch (error) {
      setReplaceError(error instanceof Error ? error.message : 'Could not change the proxy');
    } finally {
      setReplacing(false);
    }
  };

  const agent = live?.agent;
  const companion = !live ? (liveError ? liveError : 'Reading…')
    : live.state === 'tunnel_on' ? `Tunnel on · kill switch on · ${agent?.version}`
      : live.state === 'direct' ? `No VPN · the phone’s own internet · ${agent?.version}`
      : live.reason || 'Not set up';
  const result = check?.status === 'verified' ? { text: 'Verified', tone: 'text-emerald-300' }
    : check?.status === 'blocked' ? { text: 'Blocked', tone: 'text-red-300' }
      : check?.status === 'tunnel_on' ? { text: verifying ? 'Switched · checking…' : 'Switched · not checked yet', tone: 'text-amber-300' }
      : check?.checked_at ? { text: 'Not set up', tone: 'text-zinc-400' } : { text: 'Never checked', tone: 'text-zinc-500' };

  return <section className={card} aria-labelledby="overview-phone-network">
    <h3 id="overview-phone-network" className="mb-3 text-sm font-semibold text-zinc-100">Network on the phone</h3>
    {direct ? <>
      <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-y-2 text-zinc-400">
        <dt>Connection</dt><dd className="text-zinc-200">Direct · the phone’s own internet, no kill switch</dd>
        <dt>Companion app</dt><dd className={cn('break-words', live?.state === 'direct' ? 'text-emerald-300' : live ? 'text-amber-300' : 'text-zinc-500')}>{companion}</dd>
        <dt>Last check</dt>
        <dd><span className={result.tone}>{result.text}</span>
          {check?.checked_at && <span className="ml-2 text-zinc-500">{new Date(check.checked_at).toLocaleString()}</span>}
          {check?.status !== 'verified' && check?.reason && <p className="mt-0.5 break-words text-[11px] text-zinc-400">{check.reason}</p>}</dd>
        {check?.exit_ip && <><dt>Phone’s IP</dt><dd className="text-zinc-200">{check.exit_ip}{check.exit_timezone ? ` · ${check.exit_timezone}` : ''}</dd></>}
      </dl>
      <PhonePrivacy privacy={profile.android_privacy} />
      <div className="mt-3 flex items-center gap-2">
        <button type="button" onClick={() => void verify()} disabled={verifying}
          className="flex items-center gap-1.5 rounded border border-zinc-700 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-zinc-800 disabled:opacity-50">
          {verifying ? <Loader2 className="h-3 w-3 animate-spin" /> : <ShieldCheck className="h-3 w-3" />}{verifying ? 'Checking inside the phone…' : 'Verify now'}</button>
        <span className="text-[11px] text-zinc-500">{verifying ? 'About 15 seconds.' : 'Checks this Android user reaches the internet.'}</span>
      </div>
      {verifyError && <p role="alert" className="mt-2 break-words text-[11px] text-red-300">{verifyError}</p>}
    </> : !proxy ? <p className="text-zinc-400">This account’s proxy isn’t in this PC’s pool. Choose a proxy for it.</p> : <>
      <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-y-2 text-zinc-400">
        <dt>Proxy</dt><dd className="break-all text-zinc-200">{proxyAddressLabel(proxy)}{!proxy.central_name && proxy.exit_ip && proxy.exit_ip !== proxy.host ? ` · exit ${proxy.exit_ip}` : ''}</dd>
        <dt>Companion app</dt><dd className={cn('break-words', live?.state === 'tunnel_on' ? 'text-emerald-300' : live ? 'text-amber-300' : 'text-zinc-500')}>{companion}</dd>
        <dt>Last check</dt>
        <dd><span className={result.tone}>{result.text}</span>
          {check?.checked_at && <span className="ml-2 text-zinc-500">{new Date(check.checked_at).toLocaleString()}</span>}
          {check?.status !== 'verified' && check?.reason && <p className="mt-0.5 break-words text-[11px] text-zinc-400">{check.reason}</p>}</dd>
        {check?.exit_ip && <><dt>Measured exit</dt><dd className="text-zinc-200">{check.exit_ip}{check.exit_timezone ? ` · ${check.exit_timezone}` : ''}</dd></>}
        {zone && proxy.timezone && <><dt>Phone time</dt>
          <dd className={sameTime(zone, proxy.timezone) ? 'text-emerald-300' : 'text-amber-300'}>
            {zone} ({formatUtcOffset(zone)}){sameTime(zone, proxy.timezone) ? ' · matches the proxy' : ` · the proxy is on ${proxy.timezone} (${formatUtcOffset(proxy.timezone)})`}</dd></>}
      </dl>
      <PhonePrivacy privacy={profile.android_privacy} />
      <div className="mt-3 flex items-center gap-2">
        <button type="button" onClick={() => void verify()} disabled={verifying}
          className="flex items-center gap-1.5 rounded border border-zinc-700 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-zinc-800 disabled:opacity-50">
          {verifying ? <Loader2 className="h-3 w-3 animate-spin" /> : <ShieldCheck className="h-3 w-3" />}{verifying ? 'Checking inside the phone…' : 'Verify now'}</button>
        <span className="text-[11px] text-zinc-500">{verifying ? 'About 15 seconds.' : 'Measures the exit IP from inside this Android user.'}</span>
      </div>
      {verifyError && <p role="alert" className="mt-2 break-words text-[11px] text-red-300">{verifyError}</p>}
      <div className="mt-2 flex items-center gap-2">
        <button type="button" onClick={() => void testProxy()} disabled={testing || !proxy.password}
          className="flex items-center gap-1.5 rounded border border-zinc-700 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-zinc-800 disabled:opacity-50">
          {testing ? <Loader2 className="h-3 w-3 animate-spin" /> : <Gauge className="h-3 w-3" />}{testing ? 'Testing from this PC…' : 'Test proxy'}</button>
        <span className="text-[11px] text-zinc-500">{proxy.password ? 'Tests the proxy from this PC. The phone isn’t touched.' : 'This PC doesn’t have the proxy’s password.'}</span>
      </div>
      {tested && (tested.download?.success || tested.upload?.success
        ? <p className="mt-2 text-[11px] text-emerald-300">Working · {savedSpeedSummary({ ...proxy, speed_test: tested })}</p>
        : <p role="alert" className="mt-2 break-words text-[11px] text-red-300">No traffic got through this proxy from this PC.</p>)}
      {testError && <p role="alert" className="mt-2 break-words text-[11px] text-red-300">{testError}</p>}
    </>}
    {canChangeProxy && (choices.length > 0 || central.options.length > 0) && <div className="mt-4 space-y-2 border-t border-zinc-800 pt-3">
      <p className="font-medium text-zinc-300">{proxy && !proxy.held_by_phone ? 'Change proxy' : direct ? 'Use a proxy' : 'Choose a proxy'}</p>
      {sourceFilter.controls({ icon: true })}
      {location.controls({ icon: true })}
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-[14rem] flex-1"><Select value={replacement} onValueChange={setReplacement} ariaLabel="New proxy"
          placeholder="Pick a free proxy" options={[...location.filtered.map(item => ({ value: item.id, label: [proxyOptionLabel(item), nearnessLabel(proxy, item)].filter(Boolean).join(' · ') })),
            ...autoOptions]} /></div>
        <Button size="sm" loading={replacing} disabled={!replacement} onClick={() => void replace()}>Use this proxy</Button>
      </div>
      <p className="text-[11px] text-zinc-500">{direct
        ? 'Turns the kill switch on: from then on this account never uses the phone’s own internet.'
        : 'The phone tries it first and keeps its current proxy if traffic doesn’t get through.'}</p>
      {replaceError && <p role="alert" className="break-words text-[11px] text-red-300">{replaceError}</p>}
    </div>}
  </section>;
}

/** What could tell Facebook the phone's real place, as the app found it when it last opened this account. */
function PhonePrivacy({ privacy }: { privacy: Profile['android_privacy'] }) {
  if (!privacy) return <p className="mt-3 text-[11px] text-zinc-500">Location, mobile data and language are set the next time the app opens this account.</p>;
  const item = (ok: boolean | null, good: string, bad: string, unknown = 'Not confirmed') =>
    ({ ok, text: ok === true ? good : ok === false ? bad : unknown });
  const items = [
    item(privacy.location_off, 'Location off', 'Location on'),
    item(privacy.facebook_location_blocked, 'Facebook location blocked', 'Facebook can read location'),
    item(privacy.scanning_off, 'Wi-Fi/Bluetooth scanning off', 'Wi-Fi/Bluetooth scanning on'),
    item(privacy.mobile_data_off, 'Mobile data off', 'Mobile data on'),
    item(privacy.language ? true : null, `Facebook in ${privacy.language ?? ''}`, '', 'Facebook language not confirmed'),
    item(privacy.sim_present === false ? true : privacy.sim_present ? false : null, 'No SIM card',
      `SIM card in${privacy.sim_country ? ` (${privacy.sim_country})` : ''}: apps can still read its country. Remove it.`),
  ];
  return <div className="mt-3 rounded border border-zinc-800 bg-zinc-950/60 p-2.5">
    <p className="mb-1.5 flex items-center justify-between text-[11px] font-medium text-zinc-300">Privacy on the phone
      <span className="font-normal text-zinc-500">{new Date(privacy.checked_at).toLocaleString()}</span></p>
    <ul className="grid gap-x-4 gap-y-1 text-[11px] sm:grid-cols-2">
      {items.map(({ ok, text }) => <li key={text} className={cn('flex items-start gap-1.5', ok === true ? 'text-emerald-300' : ok === false ? 'text-amber-300' : 'text-zinc-500')}>
        <span aria-hidden="true">{ok === true ? '✓' : ok === false ? '⚠' : '·'}</span><span>{text}</span></li>)}
    </ul>
    {privacy.blocking && <p role="alert" className="mt-1.5 text-[11px] text-red-300">{privacy.blocking} Automation won't open this account until it is.</p>}
  </div>;
}
