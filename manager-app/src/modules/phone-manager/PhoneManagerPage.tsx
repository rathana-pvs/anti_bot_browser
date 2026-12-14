import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Archive, ArchiveRestore, Copy, Eye, FolderOpen, Lock, RefreshCw, ScanSearch, Smartphone, Trash2, Upload, Usb, UserRound, Wifi, X } from 'lucide-react';
import { AndroidDevice, DeviceListResponse } from '../../types/device';
import { fetchDevices } from '../../services/devices';
import {
  AccountChange, BackupSource, CaptureResult, Identity, IdentityCredentials, LibraryListing, ReadResult, LibraryStatus, MaintenanceJob, OwnBackup, PhoneIdentities, PhoneIdentityRow,
  PhoneReservation, RecordedIdentity, RestorePreview, RestoreResult, clearInterruptedReservation, deleteOwnBackups, fetchJobs, fetchLibrary,
  fetchLibraryStatus, fetchOwnBackups, fetchPhoneIdentities, fetchReservations, fetchRestorePreview, setLibraryLocation,
  fetchIdentities, fetchIdentityCredentials, fetchLatestIdentityImport, IdentityImportResult, importIdentityZip, startCapture, startRead, startReadAll, fetchReadAll, ReadAllStatus, startRestore,
} from '../../services/phoneManager';
import { Alert } from '../../components/ui/Alert';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Checkbox } from '../../components/ui/Checkbox';
import { Dialog } from '../../components/ui/Dialog';
import { EmptyState } from '../../components/ui/EmptyState';
import { Field } from '../../components/ui/Field';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import { Spinner } from '../../components/ui/Spinner';
import { Tabs } from '../../components/ui/Tabs';
import { useAppDialog } from '../../components/ui/AppDialogProvider';
import { PixelImagesSection } from './PixelImagesSection';

type Section = 'devices' | 'users' | 'identities' | 'backups' | 'pixel_images';

const SECTIONS = [
  { value: 'devices' as const, label: 'Devices' },
  { value: 'users' as const, label: 'Android users' },
  { value: 'identities' as const, label: 'Identities' },
  { value: 'backups' as const, label: 'Backups' },
  { value: 'pixel_images' as const, label: 'Pixel images' },
];

const ACTIVITY: Record<string, string> = {
  post: 'Posting', warming: 'Warming up', comment: 'Commenting', setup: 'Getting ready',
  page_info: 'Filling Page info', maintenance: 'Maintenance',
};

const SOURCE: Record<RecordedIdentity['source'], string> = {
  phone: 'Read from phone', restore: 'Restored', backup: 'Backed up from here', 'restore-failed': 'Restore failed',
  pm_read: 'Read from the phone', pm_captured: 'Seen in a backup', pm_restored: 'Restored here',
};

/** What happened to the account linked to the user, after the phone showed who is on it. */
function accountChangeText(change: AccountChange | null | undefined) {
  if (!change) return null;
  if (change.change === 'recorded') return { warn: false, text: `${change.name} is now recorded as this Facebook identity.` };
  if (change.change === 'held_duplicate') return { warn: true, text: `${change.name} was put on hold: this identity is already the account ${change.other?.name ?? 'another account'}.` };
  return { warn: true, text: `${change.name} was put on hold: the phone shows another Facebook identity (UID ${change.found}) on its user.` };
}

const userLabel = (user: Pick<PhoneIdentityRow, 'name' | 'user_id'>) =>
  user.name && user.name !== 'null' ? user.name : user.user_id === 0 ? 'Main user' : `User ${user.user_id}`;

/** A backup chosen to restore, from either library. */
interface RestoreChoice { source: BackupSource; id: string; filename: string; account: string | null }

const errorText = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;
const fromUnix = (seconds: number) => new Date(seconds * 1000).toLocaleString();

function formatSize(bytes: number) {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/** The reservation holding this phone, matched by its serial or any alias. */
function reservationFor(device: AndroidDevice, reservations: PhoneReservation[]) {
  const names = new Set([device.serial, ...(device.aliases ?? [])]);
  return reservations.find(item => names.has(item.phone)) ?? null;
}

/** Phone Manager: phones, Android users, identities, backups and Pixel images. */
export function PhoneManagerPage({ active }: { active: boolean }) {
  const [section, setSection] = useState<Section>('devices');
  const [phones, setPhones] = useState<DeviceListResponse | null>(null);
  const [reservations, setReservations] = useState<PhoneReservation[]>([]);
  const [library, setLibrary] = useState<LibraryStatus | null>(null);
  const [loadError, setLoadError] = useState('');
  const [loading, setLoading] = useState(false);
  const [usersPhone, setUsersPhone] = useState('');
  const [restoring, setRestoring] = useState<RestoreChoice | null>(null);
  const [imageRefresh, setImageRefresh] = useState(0);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [devices, held, status] = await Promise.all([fetchDevices(), fetchReservations(), fetchLibraryStatus()]);
      setPhones(devices);
      setReservations(held);
      setLibrary(status);
      setImageRefresh(value => value + 1);
      setLoadError('');
    } catch (error) {
      setLoadError(errorText(error, 'Could not load Phone Manager'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { if (active) void load(); }, [active, load]);

  return <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
    <header className="flex flex-wrap items-center gap-3 border-b border-border px-5 py-3">
      <h1 className="text-sm font-semibold text-zinc-100">Phone Manager</h1>
      <Tabs value={section} options={SECTIONS} onValueChange={setSection} ariaLabel="Phone Manager sections" />
      <div className="flex-1" />
      <Button size="sm" variant="outline" onClick={() => void load()} loading={loading}>
        <RefreshCw className="mr-1.5 h-3.5 w-3.5" />Refresh
      </Button>
    </header>
    <div className="min-h-0 flex-1 overflow-y-auto p-5">
      {loadError && <Alert variant="warning" className="mb-4">{loadError}</Alert>}
      {!phones && !loadError && <Spinner label="Loading phones" />}
      {phones && section === 'devices' && <DevicesSection phones={phones} reservations={reservations} onChanged={load} />}
      {phones && section === 'users' && <UsersSection phones={phones.devices} library={library} serial={usersPhone}
        onSerial={setUsersPhone} onOpenBackups={() => setSection('backups')} onPhoneChanged={load} />}
      {section === 'identities' && <IdentitiesSection active={active} />}
      {section === 'backups' && library && <BackupsSection status={library} onStatus={setLibrary} onRestore={setRestoring} />}
      {section === 'pixel_images' && phones && <PixelImagesSection phones={phones.devices} refreshKey={imageRefresh} />}
    </div>
    {restoring && phones && <RestoreDialog choice={restoring} phones={phones.devices} onClose={() => setRestoring(null)}
      onStarted={serial => { setRestoring(null); setUsersPhone(serial); setSection('users'); void load(); }} />}
  </div>;
}

function DevicesSection({ phones, reservations, onChanged }: {
  phones: DeviceListResponse; reservations: PhoneReservation[]; onChanged: () => Promise<void>;
}) {
  const { showConfirm, showAlert, showToast } = useAppDialog();
  const [clearing, setClearing] = useState<string | null>(null);

  const clear = async (device: AndroidDevice, reservation: PhoneReservation) => {
    const ok = await showConfirm(
      `Maintenance on ${device.label} stopped before it finished. Check the phone first: it may be part-way through a restore or repair. Freeing it lets queued jobs and manual controls use it again.`,
      { title: 'Free this phone?', confirmLabel: 'Free phone', variant: 'warning' });
    if (!ok) return;
    setClearing(device.serial);
    try {
      await clearInterruptedReservation(reservation.phone);
      showToast(`${device.label} is free again`, 'success');
      await onChanged();
    } catch (error) {
      await showAlert(errorText(error, 'Could not free the phone'), { title: 'Not freed', variant: 'danger' });
    } finally {
      setClearing(null);
    }
  };

  return <div className="space-y-3">
    {!phones.adb_available && <Alert variant="warning">
      ADB isn’t available, so connected phones can’t be read. {phones.adb_error}
    </Alert>}
    {phones.devices.length === 0 && <EmptyState icon={<Smartphone className="h-6 w-6" />} title="No phones yet"
      description="Connect a phone with USB debugging on. Phones added on the Devices page appear here too." />}
    {phones.devices.map(device => {
      const reservation = reservationFor(device, reservations);
      const online = device.state === 'device';
      return <div key={device.serial} className="flex flex-wrap items-center gap-3 rounded-panel border border-border bg-surface px-4 py-3">
        <Smartphone className="h-5 w-5 shrink-0 text-zinc-500" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium text-zinc-100">{device.label}</p>
          <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-zinc-500">
            <span className="select-text">{device.serial}</span>
            {device.connection === 'usb' && <span className="flex items-center gap-1"><Usb className="h-3 w-3" />USB</span>}
            {device.connection === 'wifi' && <span className="flex items-center gap-1"><Wifi className="h-3 w-3" />Wi-Fi</span>}
            {device.android_version && <span>Android {device.android_version}</span>}
            <span>{device.last_scan ? `${device.last_scan.users.length} users` : 'Not scanned'}</span>
          </p>
        </div>
        <Badge variant={online ? 'success' : 'neutral'}>{online ? 'Connected' : 'Not connected'}</Badge>
        {online && device.health?.adb_root && <Badge variant="warning"
          title="ADB runs as root, so this phone's accounts can't be used until it is back to normal.">ADB root · accounts paused</Badge>}
        {reservation ? <ReservationBadge reservation={reservation} /> : <Badge>Free</Badge>}
        {reservation?.state === 'interrupted' && <Button size="sm" variant="outline" loading={clearing === device.serial}
          onClick={() => void clear(device, reservation)}>Free phone</Button>}
      </div>;
    })}
  </div>;
}

function ReservationBadge({ reservation }: { reservation: PhoneReservation }) {
  const activity = ACTIVITY[reservation.holder.split(':', 1)[0]] ?? 'In use';
  const since = new Date(reservation.acquired_at).toLocaleString();
  if (reservation.state === 'interrupted') {
    return <Badge variant="warning" title={`Held since ${since}; interrupted when the app stopped`}>
      <Lock className="mr-1 h-3 w-3" />{activity} interrupted
    </Badge>;
  }
  return <Badge variant="info" title={`Held since ${since}`}><Lock className="mr-1 h-3 w-3" />{activity}</Badge>;
}

function UsersSection({ phones, library, serial, onSerial, onOpenBackups, onPhoneChanged }: {
  phones: AndroidDevice[]; library: LibraryStatus | null; serial: string; onSerial: (serial: string) => void;
  onOpenBackups: () => void; onPhoneChanged: () => Promise<void>;
}) {
  const { showConfirm, showAlert, showToast } = useAppDialog();
  const setSerial = onSerial;
  const [identities, setIdentities] = useState<PhoneIdentities | null>(null);
  const [error, setError] = useState('');
  const [jobs, setJobs] = useState<MaintenanceJob[]>([]);
  const [starting, setStarting] = useState<number | null>(null);
  const [settled, setSettled] = useState(0);
  const phone = phones.find(item => item.serial === serial) ?? null;
  const phoneJobs = jobs.filter(job => phone && job.target.phone
    && (job.target.phone === phone.serial || phone.aliases?.includes(job.target.phone)));
  const running = phoneJobs.find(job => job.state === 'running') ?? null;

  useEffect(() => {
    if (!phones.some(item => item.serial === serial)) setSerial(phones[0]?.serial ?? '');
  }, [phones, serial]);

  useEffect(() => {
    setIdentities(null);
    setError('');
    if (!serial) return;
    let current = true;
    fetchPhoneIdentities(serial)
      .then(result => { if (current) setIdentities(result); })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load the phone’s users')); });
    return () => { current = false; };
  }, [serial, library?.available, settled]);

  const loadJobs = useCallback(async () => {
    try { setJobs(await fetchJobs()); } catch { /* the list is refreshed again shortly */ }
  }, []);
  useEffect(() => { void loadJobs(); }, [loadJobs, serial]);
  // Follow a running job closely; when it ends, refresh the phone's hold and its users (a restore
  // changes who is recorded on a user, and may unlink an account).
  const anyRunning = jobs.some(job => job.state === 'running');
  useEffect(() => {
    if (!anyRunning) return;
    const timer = window.setInterval(() => void loadJobs(), 2000);
    return () => { window.clearInterval(timer); void onPhoneChanged(); setSettled(count => count + 1); };
  }, [anyRunning, loadJobs, onPhoneChanged]);

  const read = async (userId: number, label: string) => {
    if (!phone) return;
    const ok = await showConfirm(
      `Read which Facebook account is on ${label}? ADB restarts as root for a few seconds, and the user is started with ` +
      'Facebook closed if it was stopped. Other users keep running; queued jobs for this phone wait. Nothing is changed.',
      { title: 'Read this user?', confirmLabel: 'Read', variant: 'default' });
    if (!ok) return;
    setStarting(userId);
    try {
      await startRead(phone.serial, userId);
      await Promise.all([loadJobs(), onPhoneChanged()]);
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not start reading the user'), { title: 'Read not started', variant: 'warning' });
    } finally {
      setStarting(null);
    }
  };

  // Reading every user runs on the backend; follow it while it runs and report what did not work.
  const [readAll, setReadAll] = useState<ReadAllStatus | null>(null);
  useEffect(() => {
    if (!phone) return;
    let current = true;
    fetchReadAll(phone.serial).then(found => { if (current) setReadAll(found); }).catch(() => { /* shown again later */ });
    return () => { current = false; };
  }, [phone?.serial]);
  useEffect(() => {
    if (!phone || !readAll?.running) return;
    const timer = window.setInterval(() => {
      fetchReadAll(phone.serial).then(found => {
        setReadAll(found);
        if (found.running) return;
        void onPhoneChanged();
        setSettled(count => count + 1);
        const failed = found.failed ?? [];
        if (failed.length) {
          void showAlert(failed.map(row => `• ${row.name ?? (row.user_id === null ? 'Read all' : `User ${row.user_id}`)}: ${row.error}`).join('\n'),
            { title: `${(found.total ?? 0) - failed.length} of ${found.total} users read`, variant: 'warning' });
        } else {
          showToast(`All ${found.total} users read`, 'success');
        }
      }).catch(() => { /* tried again on the next tick */ });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [phone?.serial, readAll?.running, onPhoneChanged, showAlert, showToast]);

  const readEveryUser = async () => {
    if (!phone) return;
    const count = identities?.users.filter(user => user.user_id > 0 && user.seen_in_last_scan).length ?? 0;
    const ok = await showConfirm(
      `Read which Facebook account is on each of the ${count} users of ${phone.label}, one after another? For each read, ` +
      'ADB restarts as root for a few seconds and the user is started with Facebook closed if it was stopped. Other users ' +
      'keep running; queued jobs for this phone wait between reads. Nothing is changed. It carries on if you leave this page.',
      { title: 'Read every user?', confirmLabel: 'Read all', variant: 'default' });
    if (!ok) return;
    try {
      setReadAll(await startReadAll(phone.serial));
      await loadJobs();
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not start reading the users'), { title: 'Read all not started', variant: 'warning' });
    }
  };

  const backUp = async (userId: number, label: string) => {
    if (!phone) return;
    const ok = await showConfirm(
      `Back up Facebook for ${label} on ${phone.label}? While it runs, every account on this phone goes offline: ` +
      'its other users are stopped, Facebook is stopped in this user, and ADB restarts as root. Queued jobs for this ' +
      'phone wait. Afterwards the phone is put back as it was. It usually takes a minute or two.',
      { title: 'Back up this user?', confirmLabel: 'Back up', variant: 'warning' });
    if (!ok) return;
    setStarting(userId);
    try {
      await startCapture(phone.serial, userId);
      showToast(`Backing up ${label}`, 'info');
      await Promise.all([loadJobs(), onPhoneChanged()]);
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not start the backup'), { title: 'Backup not started', variant: 'warning' });
    } finally {
      setStarting(null);
    }
  };

  if (phones.length === 0) {
    return <EmptyState icon={<UserRound className="h-6 w-6" />} title="No phones yet" description="Android users appear once a phone is added and scanned." />;
  }
  const blocked = !phone ? 'Choose a phone.'
    : phone.state !== 'device' ? 'Connect the phone to back it up.'
      : phone.connection !== 'usb' ? 'Connect the phone by USB to back it up: a backup restarts ADB, which drops Wi-Fi.'
        : running ? 'Phone Manager is already working on this phone.' : null;
  return <div className="space-y-4">
    <div className="flex flex-wrap items-end gap-3">
      <div className="w-full max-w-xs">
        <Field label="Phone">
          <Select value={serial} onValueChange={setSerial} options={phones.map(item => ({ value: item.serial, label: item.label }))} />
        </Field>
      </div>
      <Button variant="outline" loading={!!readAll?.running}
        disabled={!!readAll?.running || (!!blocked && !running) || starting !== null || !identities?.users.some(user => user.user_id > 0 && user.seen_in_last_scan)}
        title={blocked && !running ? blocked : 'Read which Facebook account is logged in on every user of this phone, one after another'}
        onClick={() => void readEveryUser()}>
        {!readAll?.running && <ScanSearch className="mr-1.5 h-3.5 w-3.5" />}Read all</Button>
      {readAll?.running && <span className="pb-2 text-xs text-zinc-400">
        Reading {readAll.current_user != null ? `user ${readAll.current_user}` : 'users'} · {readAll.done ?? 0} of {readAll.total} done</span>}
    </div>
    {library && !library.available && <Alert variant="info">
      Recorded identities come from Hybrid’s backup library, which wasn’t found.{' '}
      <button type="button" className="text-blue-300 underline-offset-2 hover:underline" onClick={onOpenBackups}>Choose its folder</button>.
    </Alert>}
    {phoneJobs.length > 0 && <JobList jobs={phoneJobs} limit={5} />}
    {error && <Alert variant="warning">{error}</Alert>}
    {!identities && !error && <Spinner label="Loading users" />}
    {identities && identities.users.length === 0 && <EmptyState icon={<UserRound className="h-6 w-6" />}
      title="No users listed" description="Scan this phone on the Devices page to list its Android users." />}
    {identities && identities.users.length > 0 && <>
      <div className="overflow-x-auto rounded-panel border border-border">
        <table className="w-full min-w-[42rem] text-left text-xs">
          <thead className="bg-zinc-900 text-[11px] text-zinc-500">
            <tr><th className="px-3 py-2 font-medium">Android user</th><th className="px-3 py-2 font-medium">Recorded Facebook identity</th>
              <th className="px-3 py-2 font-medium">From</th><th className="px-3 py-2" /></tr>
          </thead>
          <tbody>
            {identities.users.map(user => {
              const label = userLabel(user);
              return <tr key={user.user_id} className="border-t border-zinc-800/70">
                <td className="px-3 py-2.5">
                  <p className="font-medium text-zinc-100">{label}</p>
                  <p className="text-[11px] text-zinc-500">User {user.user_id}{user.seen_in_last_scan ? '' : ' · not in the last scan'}</p>
                  {user.account && <p className="text-[11px] text-zinc-400">Account: {user.account.name}
                    {user.account.facebook_uid ? '' : ' · identity not known yet'}</p>}
                  {user.account?.mismatch && <Badge variant="warning" className="mt-1">Different identity on the phone</Badge>}
                </td>
                <td className="px-3 py-2.5">
                  {user.identity?.uid
                    ? <><p className="text-zinc-100">{user.identity.name || 'Name unknown'}</p>
                      <p className="select-text text-[11px] text-zinc-400">UID {user.identity.uid}</p></>
                    : <span className="text-zinc-500">{!user.identity ? 'Nothing recorded'
                      : user.identity.source === 'restore-failed' ? 'Unknown after a failed restore'
                        : user.identity.source === 'pm_read' ? 'No Facebook account logged in' : 'Not known'}</span>}
                </td>
                <td className="px-3 py-2.5 text-zinc-400">
                  {user.identity ? <><p>{SOURCE[user.identity.source]}</p>
                    <p className="text-[11px] text-zinc-500">{fromUnix(user.identity.recorded_at)}</p></> : '—'}
                </td>
                <td className="px-3 py-2.5 text-right">
                  {user.user_id > 0 && user.seen_in_last_scan && <div className="flex justify-end gap-2">
                    <Button size="sm" variant="ghost" disabled={!!blocked || starting !== null}
                      title={blocked ?? 'Read which Facebook account is logged in on this user'}
                      onClick={() => void read(user.user_id, label)}>
                      <ScanSearch className="mr-1.5 h-3.5 w-3.5" />Read</Button>
                    <Button size="sm" variant="outline"
                      loading={starting === user.user_id} disabled={!!blocked || starting !== null}
                      title={blocked ?? 'Copy this user’s Facebook data to Phone Manager’s backups'}
                      onClick={() => void backUp(user.user_id, label)}>
                      <Archive className="mr-1.5 h-3.5 w-3.5" />Back up</Button>
                  </div>}
                </td>
              </tr>;
            })}
          </tbody>
        </table>
      </div>
      <p className="text-[11px] text-zinc-500">
        {'“Read from the phone”, “Seen in a backup” and “Restored here” come from the phone itself. '}
        {identities.library_available ? 'Older entries are what Hybrid recorded; they aren’t checked against the phone. ' : ''}
        {identities.scanned_at ? `Users from the scan of ${new Date(identities.scanned_at).toLocaleString()}.` : 'Scan the phone on the Devices page to list its users.'}
      </p>
    </>}
  </div>;
}

const JOB_STATE: Record<MaintenanceJob['state'], { label: string; variant: 'info' | 'success' | 'danger' | 'warning' }> = {
  running: { label: 'Running', variant: 'info' }, succeeded: { label: 'Done', variant: 'success' },
  failed: { label: 'Failed', variant: 'danger' }, interrupted: { label: 'Interrupted', variant: 'warning' },
};

const DISMISSED_KEY = 'phoneManager.dismissedJobs';
const KEEP_DISMISSED = 300;

function readDismissed(): string[] {
  try {
    const value = JSON.parse(localStorage.getItem(DISMISSED_KEY) ?? '[]');
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : [];
  } catch {
    return [];
  }
}

/** Finished jobs the person closed, remembered on this computer. A running job can't be closed. */
function useDismissedJobs() {
  const [dismissed, setDismissed] = useState<string[]>(readDismissed);
  const dismiss = useCallback((ids: string[]) => {
    setDismissed(current => {
      const next = [...current.filter(id => !ids.includes(id)), ...ids].slice(-KEEP_DISMISSED);
      try { localStorage.setItem(DISMISSED_KEY, JSON.stringify(next)); } catch { /* still hidden until reload */ }
      return next;
    });
  }, []);
  return { dismissed, dismiss };
}

function JobList({ jobs: all, limit }: { jobs: MaintenanceJob[]; limit?: number }) {
  const { dismissed, dismiss } = useDismissedJobs();
  const shown = all.filter(job => job.state === 'running' || !dismissed.includes(job.id));
  const jobs = limit ? shown.slice(0, limit) : shown;
  const finished = jobs.filter(job => job.state !== 'running');
  if (jobs.length === 0) return null;
  return <div className="space-y-2" aria-live="polite">
    {finished.length > 1 && <div className="flex justify-end">
      <button type="button" className="text-[11px] text-zinc-400 underline-offset-2 hover:text-zinc-200 hover:underline"
        onClick={() => dismiss(finished.map(job => job.id))}>Clear finished</button>
    </div>}
    {jobs.map(job => {
      const state = JOB_STATE[job.state];
      const last = job.messages[job.messages.length - 1];
      const warnings = job.result && 'warnings' in job.result ? job.result.warnings ?? [] : [];

      return <div key={job.id} className="rounded-panel border border-border bg-surface px-4 py-3 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          {job.state === 'running' && <Spinner label="Running" className="h-3.5 w-3.5" />}
          <p className="font-medium text-zinc-100">{job.title}</p>
          <Badge variant={state.variant}>{state.label}</Badge>
          <span className="flex-1" />
          <span className="text-[11px] text-zinc-500">{new Date(job.ended_at ?? job.created_at).toLocaleString()}</span>
          {job.state !== 'running' && <button type="button" aria-label={`Close: ${job.title}`} title="Close"
            className="-mr-1 rounded p-1 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-200" onClick={() => dismiss([job.id])}>
            <X className="h-3.5 w-3.5" /></button>}
        </div>
        {job.state === 'running' && last && <p className="mt-1 text-zinc-400">{last.text}…</p>}
        {job.state === 'succeeded' && job.result && <JobOutcome job={job} />}
        {job.operation === 'restore' && job.state !== 'succeeded' && (job.result as RestoreResult | null)?.snapshot_backup_id &&
          <p className="mt-1 text-zinc-400">The user’s previous data is saved as a “Before restore” backup.</p>}
        {job.error && <p className={job.state === 'interrupted' ? 'mt-1 text-amber-300' : 'mt-1 text-red-300'}>{job.error}</p>}
        {warnings.map(warning => <p key={warning} className="mt-1 text-amber-300">{warning}</p>)}
      </div>;
    })}
  </div>;
}

function identityText(identity: { uid: string | null; name: string | null } | undefined) {
  if (!identity?.uid) return 'No logged-in Facebook account found.';
  return `${identity.name ?? 'Name unknown'} · UID ${identity.uid}`;
}

function ChangeLine({ change }: { change: AccountChange | null | undefined }) {
  const text = accountChangeText(change);
  return text ? <p className={text.warn ? 'text-amber-300' : 'text-zinc-400'}>{text.text}</p> : null;
}

function JobOutcome({ job }: { job: MaintenanceJob }) {
  if (job.operation === 'import_identities') {
    const result = job.result as IdentityImportResult;
    return <div className="mt-1 space-y-0.5 text-zinc-400">
      <p>Accounts: {result.added} new · {result.existing} already present (saved login updated)</p>
      {result.backups_added !== undefined && <p>
        Backups: {result.backups_added} added · {result.duplicates ?? 0} already in the library
        {!!result.unmatched && <span className="text-amber-300"> · {result.unmatched} without an account</span>}
      </p>}
      {!!result.ignored_files && <p className="text-[11px] text-zinc-500">
        {result.ignored_files} export file{result.ignored_files === 1 ? '' : 's'} skipped (accounts.json, device_info/)</p>}
    </div>;
  }
  if (job.operation === 'read') {
    const result = job.result as ReadResult;
    return <div className="mt-1 space-y-0.5 text-zinc-400">
      <p>{result.facebook_installed ? identityText(result.identity) : 'Facebook is not installed for this user.'}</p>
      <ChangeLine change={result.account_change} />
    </div>;
  }
  if (job.operation === 'capture') {
    const result = job.result as CaptureResult;
    return <div className="mt-1 space-y-0.5 text-zinc-400">
      <p>{result.filename} · {formatSize(result.size)}{result.identity ? ` · ${identityText(result.identity)}` : ''}</p>
      <ChangeLine change={result.account_change} />
    </div>;
  }
  const result = job.result as RestoreResult;
  return <div className="mt-1 space-y-0.5 text-zinc-400">
    <p>Restored and verified {result.files ?? 0} files{result.identity ? ` · ${identityText(result.identity)}` : ''}. Facebook was not opened.</p>
    <ChangeLine change={result.account_change} />
    {result.snapshot_backup_id && <p>The previous data is saved as a “Before restore” backup.</p>}
    {result.detached_profile_id && <p className="text-amber-300">
      {result.detached_profile_name ?? 'The account'} was unlinked from this user and put on hold. Import the restored
      identity as a new account on the Devices page.</p>}
  </div>;
}

function BackupsSection({ status, onStatus, onRestore }: {
  status: LibraryStatus; onStatus: (status: LibraryStatus) => void; onRestore: (choice: RestoreChoice) => void;
}) {
  const { showAlert } = useAppDialog();
  const [listing, setListing] = useState<LibraryListing | null>(null);
  const [error, setError] = useState('');
  const [folder, setFolder] = useState(status.data_dir);
  const [saving, setSaving] = useState(false);
  const [search, setSearch] = useState('');

  useEffect(() => setFolder(status.data_dir), [status.data_dir]);

  useEffect(() => {
    setListing(null);
    setError('');
    if (!status.available) return;
    let current = true;
    fetchLibrary()
      .then(result => { if (current) setListing(result); })
      .catch(reason => { if (current) setError(errorText(reason, "Could not load Hybrid's backup library")); });
    return () => { current = false; };
  }, [status.available, status.data_dir]);

  const chooseFolder = async (dataDir: string | null) => {
    setSaving(true);
    try {
      onStatus(await setLibraryLocation(dataDir));
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not use that folder'), { title: 'Folder not used', variant: 'warning' });
    } finally {
      setSaving(false);
    }
  };

  const accounts = useMemo(() => new Map((listing?.accounts ?? []).map(account => [account.uid, account])), [listing]);
  const backups = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (listing?.backups ?? []).filter(backup => !needle || [backup.filename, backup.collection, backup.account_uid,
      accounts.get(backup.account_uid ?? '')?.name].some(value => value?.toLowerCase().includes(needle)));
  }, [listing, accounts, search]);

  return <div className="space-y-4">
    <OwnBackups onRestore={onRestore} />
    <h2 className="pt-2 text-xs font-semibold uppercase tracking-wide text-zinc-500">Hybrid’s library</h2>
    <div className="rounded-panel border border-border bg-surface p-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[18rem] flex-1">
          <Field label="Hybrid data folder" htmlFor="hybrid-data-dir"
            description={status.custom ? 'Chosen here.' : 'Where an installed Hybrid keeps its data.'}>
            <Input id="hybrid-data-dir" value={folder} onChange={event => setFolder(event.target.value)} spellCheck={false} />
          </Field>
        </div>
        <Button size="sm" onClick={() => void chooseFolder(folder.trim() || null)} loading={saving}
          disabled={!folder.trim() || folder.trim() === status.data_dir}><FolderOpen className="mr-1.5 h-3.5 w-3.5" />Use folder</Button>
        {status.custom && <Button size="sm" variant="ghost" onClick={() => void chooseFolder(null)} disabled={saving}>Use default</Button>}
      </div>
      {status.available && status.counts && <p className="mt-3 text-[11px] text-zinc-500">
        {status.counts.backups} backups · {status.counts.accounts} accounts · {status.counts.history} restores.
        Read-only: nothing here changes Hybrid’s library, and passwords and 2FA secrets stay in Hybrid.
      </p>}
      {!status.available && <Alert variant="info" className="mt-3">{status.reason}</Alert>}
    </div>
    {error && <Alert variant="warning">{error}</Alert>}
    {status.available && !listing && !error && <Spinner label="Loading backups" />}
    {listing && listing.backups.length === 0 && <EmptyState icon={<Archive className="h-6 w-6" />} title="No backups yet"
      description="Backups captured or imported in Hybrid appear here." />}
    {listing && listing.backups.length > 0 && <>
      <div className="max-w-xs"><Input value={search} onChange={event => setSearch(event.target.value)}
        placeholder="Search by file, collection, name or UID" aria-label="Search backups" /></div>
      <div className="overflow-x-auto rounded-panel border border-border">
        <table className="w-full min-w-[48rem] text-left text-xs">
          <thead className="bg-zinc-900 text-[11px] text-zinc-500">
            <tr><th className="px-3 py-2 font-medium">Backup</th><th className="px-3 py-2 font-medium">Account</th>
              <th className="px-3 py-2 font-medium">Captured from</th><th className="px-3 py-2 font-medium">Restores</th><th className="px-3 py-2" /></tr>
          </thead>
          <tbody>
            {backups.map(backup => {
              const account = backup.account_uid ? accounts.get(backup.account_uid) : undefined;
              const last = backup.history[0];
              return <tr key={backup.id} className="border-t border-zinc-800/70 align-top">
                <td className="px-3 py-2.5">
                  <p className="break-all font-medium text-zinc-100">{backup.filename}</p>
                  <p className="text-[11px] text-zinc-500">{formatSize(backup.size)} · {backup.collection} · {fromUnix(backup.uploaded)}</p>
                </td>
                <td className="px-3 py-2.5">
                  {account ? <><p className="text-zinc-100">{account.name}</p>
                    <p className="select-text text-[11px] text-zinc-400">UID {account.uid}</p>
                    <p className="text-[11px] text-zinc-500">{[account.has_password && 'Password saved', account.has_2fa && '2FA saved'].filter(Boolean).join(' · ') || 'No login saved'}</p></>
                    : <span className="text-zinc-500">Not assigned</span>}
                </td>
                <td className="px-3 py-2.5 text-zinc-400">
                  {backup.capture ? <><p>{backup.capture.device_name}</p><p className="text-[11px] text-zinc-500">User {backup.capture.user_id}</p></>
                    : <span className="text-zinc-500">Imported</span>}
                </td>
                <td className="px-3 py-2.5 text-zinc-400">
                  {backup.history.length === 0 ? <span className="text-zinc-500">Never</span> : <>
                    <p>{backup.restores} succeeded{backup.history.length > backup.restores ? `, ${backup.history.length - backup.restores} failed` : ''}</p>
                    {last && <p className="text-[11px] text-zinc-500">Last: {last.device_name}, user {last.user_id} · {fromUnix(last.restored)}</p>}
                  </>}
                </td>
                <td className="px-3 py-2.5 text-right">
                  <RestoreButton onClick={() => onRestore({ source: 'hybrid', id: backup.id, filename: backup.filename, account: account?.name ?? null })} />
                </td>
              </tr>;
            })}
          </tbody>
        </table>
      </div>
      {backups.length === 0 && <p className="text-xs text-zinc-500">No backups match “{search}”.</p>}
    </>}
  </div>;
}

/** Backups captured here, newest first. */
function RestoreButton({ onClick }: { onClick: () => void }) {
  return <Button size="sm" variant="outline" onClick={onClick} title="Write this backup into an Android user">
    <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />Restore</Button>;
}

function OwnBackups({ onRestore }: { onRestore: (choice: RestoreChoice) => void }) {
  const { showConfirm, showAlert, showToast } = useAppDialog();
  const [backups, setBackups] = useState<OwnBackup[] | null>(null);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [deleting, setDeleting] = useState(false);
  const load = useCallback(async () => {
    try {
      const result = await fetchOwnBackups();
      setBackups(result);
      setError('');
      // Drop selections for backups that are gone.
      setSelected(previous => new Set(result.filter(backup => previous.has(backup.id)).map(backup => backup.id)));
    } catch (reason) {
      setError(errorText(reason, 'Could not load Phone Manager backups'));
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const toggle = (id: string, on: boolean) => setSelected(previous => {
    const next = new Set(previous);
    if (on) next.add(id); else next.delete(id);
    return next;
  });
  const all = backups ?? [];
  const allChecked: boolean | 'indeterminate' = selected.size === 0 ? false
    : selected.size === all.length ? true : 'indeterminate';

  const remove = async () => {
    const chosen = all.filter(backup => selected.has(backup.id));
    if (chosen.length === 0) return;
    const imported = chosen.filter(backup => backup.kind === 'imported').length;
    const ok = await showConfirm(
      `Delete ${chosen.length} backup${chosen.length === 1 ? '' : 's'} (${formatSize(chosen.reduce((sum, backup) => sum + backup.size, 0))})` +
      `${imported ? `, ${imported} of them imported` : ''}? The archive files are removed from this computer and cannot be ` +
      'recovered. Saved identities and their logins are kept. Hybrid’s library is not touched.',
      { title: 'Delete backups?', confirmLabel: 'Delete', variant: 'danger' });
    if (!ok) return;
    setDeleting(true);
    try {
      const result = await deleteOwnBackups(chosen.map(backup => backup.id));
      showToast(`Deleted ${result.deleted.length} backup${result.deleted.length === 1 ? '' : 's'}`, 'success');
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not delete the backups'), { title: 'Backups not deleted', variant: 'warning' });
    } finally {
      setDeleting(false);
      await load();
    }
  };

  return <section className="space-y-2">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-xs font-semibold uppercase tracking-wide text-zinc-500">Phone Manager backups</h2>
      {all.length > 0 && <Button size="sm" variant="danger" disabled={selected.size === 0} loading={deleting} onClick={remove}
        title="Delete the checked backups from this computer">
        <Trash2 className="mr-1.5 h-3.5 w-3.5" />Delete selected{selected.size ? ` (${selected.size})` : ''}</Button>}
    </div>
    {error && <Alert variant="warning">{error}</Alert>}
    {!backups && !error && <Spinner label="Loading backups" />}
    {backups && backups.length === 0 && <p className="text-xs text-zinc-500">
      None yet. Back up a user from the Android users tab, or import an accounts ZIP on the Identities tab.</p>}
    {backups && backups.length > 0 && <div className="overflow-x-auto rounded-panel border border-border">
      <table className="w-full min-w-[40rem] text-left text-xs">
        <thead className="bg-zinc-900 text-[11px] text-zinc-500">
          <tr><th className="w-8 px-3 py-2"><Checkbox checked={allChecked} ariaLabel="Select all backups"
              onCheckedChange={on => setSelected(on ? new Set(all.map(backup => backup.id)) : new Set())} /></th>
            <th className="px-3 py-2 font-medium">Backup</th><th className="px-3 py-2 font-medium">Phone and user</th>
            <th className="px-3 py-2 font-medium">Account at the time</th><th className="px-3 py-2" /></tr>
        </thead>
        <tbody>
          {backups.map(backup => <tr key={backup.id} className="border-t border-zinc-800/70 align-top">
            <td className="px-3 py-2.5"><Checkbox checked={selected.has(backup.id)} ariaLabel={`Select ${backup.filename}`}
              onCheckedChange={on => toggle(backup.id, on)} /></td>
            <td className="px-3 py-2.5">
              <p className="break-all font-medium text-zinc-100">{backup.filename}</p>
              <p className="text-[11px] text-zinc-500">{formatSize(backup.size)} · {fromUnix(backup.created)}</p>
              {backup.kind === 'before_restore' && <p className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-400">
                <Badge variant="neutral">Before restore</Badge>{backup.note}</p>}
            </td>
            <td className="px-3 py-2.5 text-zinc-400">
              {backup.kind === 'imported' ? <>
                <p className="flex flex-wrap items-center gap-1.5"><Badge variant="neutral">Imported</Badge>{backup.collection}</p>
                {backup.source_filename && <p className="break-all text-[11px] text-zinc-500">{backup.source_filename}</p>}
              </> : <>
                <p>{backup.phone_label || backup.phone}</p>
                <p className="text-[11px] text-zinc-500">{backup.user_name ? `${backup.user_name} · ` : ''}User {backup.user_id} · version {backup.version}</p>
              </>}
            </td>
            <td className="px-3 py-2.5 text-zinc-400">
              {backup.profile_name ?? backup.identity_name
                ?? (backup.identity_uid ? `UID ${backup.identity_uid}` : <span className="text-zinc-500">No account set up</span>)}
            </td>
            <td className="px-3 py-2.5 text-right">
              <RestoreButton onClick={() => onRestore({ source: 'phone_manager', id: backup.id, filename: backup.filename,
                account: backup.profile_name ?? backup.identity_name })} />
            </td>
          </tr>)}
        </tbody>
      </table>
    </div>}
  </section>;
}

/** Choose a phone and user for a backup, see what the restore will do, and start it. */
function RestoreDialog({ choice, phones, onClose, onStarted }: {
  choice: RestoreChoice; phones: AndroidDevice[]; onClose: () => void; onStarted: (serial: string) => void;
}) {
  const { showToast } = useAppDialog();
  const usable = phones.filter(phone => phone.state === 'device' && phone.connection === 'usb');
  const [serial, setSerial] = useState(usable[0]?.serial ?? phones[0]?.serial ?? '');
  const [users, setUsers] = useState<PhoneIdentityRow[] | null>(null);
  const [userId, setUserId] = useState('');
  const [preview, setPreview] = useState<RestorePreview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState('');
  const [starting, setStarting] = useState(false);
  const phone = phones.find(item => item.serial === serial) ?? null;

  useEffect(() => {
    setUsers(null); setUserId(''); setPreview(null); setError('');
    if (!serial) return;
    let current = true;
    fetchPhoneIdentities(serial)
      .then(result => { if (current) setUsers(result.users.filter(user => user.user_id > 0 && user.seen_in_last_scan)); })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load the phone’s users')); });
    return () => { current = false; };
  }, [serial]);

  useEffect(() => {
    setPreview(null); setConfirmed(false);
    if (!serial || !userId) return;
    let current = true;
    fetchRestorePreview(serial, Number(userId), choice.source, choice.id)
      .then(result => { if (current) { setPreview(result); setError(''); } })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not check the restore')); });
    return () => { current = false; };
  }, [serial, userId, choice]);

  const blocked = !phone ? 'Choose a phone.'
    : phone.state !== 'device' ? 'Connect this phone first.'
      : phone.connection !== 'usb' ? 'Connect this phone by USB: a restore restarts ADB, which drops Wi-Fi.'
        : null;
  const ready = !!preview && !blocked && (!preview.detaches_account || confirmed);

  const start = async () => {
    if (!preview) return;
    setStarting(true);
    try {
      await startRestore(serial, preview.user_id, preview.user_serial, choice.source, choice.id,
        preview.detaches_account && confirmed);
      showToast(`Restoring into ${userLabel({ name: preview.user_name, user_id: preview.user_id })}`, 'info');
      onStarted(serial);
    } catch (reason) {
      setError(errorText(reason, 'Could not start the restore'));
    } finally {
      setStarting(false);
    }
  };

  const target = preview ? userLabel({ name: preview.user_name, user_id: preview.user_id }) : '';
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title="Restore a backup" className="max-w-lg"
    description={`${choice.filename}${choice.account ? ` · ${choice.account}` : ''}`}
    footer={<>
      <Button variant="ghost" onClick={onClose} disabled={starting}>Cancel</Button>
      <Button variant="danger" onClick={() => void start()} loading={starting} disabled={!ready} title={blocked ?? undefined}>
        <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />Restore</Button>
    </>}>
    <div className="space-y-4 text-xs">
      <div className="grid grid-cols-2 gap-3">
        <Field label="Phone">
          <Select value={serial} onValueChange={setSerial} ariaLabel="Phone" contentClassName="z-[400]"
            options={phones.map(item => ({ value: item.serial, label: item.label }))} />
        </Field>
        <Field label="Android user">
          <Select value={userId} onValueChange={setUserId} ariaLabel="Android user" contentClassName="z-[400]" placeholder={users ? 'Choose a user' : 'Loading…'}
            disabled={!users || users.length === 0}
            options={(users ?? []).map(user => ({
              value: String(user.user_id),
              label: `${userLabel(user)}${user.account ? ` · ${user.account.name}` : ' · no account'}`,
            }))} />
        </Field>
      </div>
      {users && users.length === 0 && <p className="text-zinc-500">No secondary users in this phone’s last scan. Scan it on the Devices page.</p>}
      {blocked && phone && <Alert variant="warning">{blocked}</Alert>}
      {preview && <>
        <p className="text-zinc-300">
          Writes this backup{preview.backup.account_name ? ` of ${preview.backup.account_name}` : ''} into {target} on{' '}
          {preview.phone_label}, replacing its Facebook data. Facebook must already be installed for that user.
        </p>
        <ul className="list-disc space-y-1 pl-4 text-zinc-400">
          <li>First, the user’s current Facebook data is saved as a “Before restore” backup. If the restore fails, it is put back automatically.</li>
          <li>While it runs, every account on this phone goes offline: its other users are stopped and ADB restarts as root. Queued jobs wait. Afterwards the phone is put back as it was.</li>
          <li>Facebook is not opened and nothing logs in.</li>
        </ul>
        {preview.same_identity && preview.account && <Alert variant="info">
          This backup was taken from {preview.account.name}, the account on this user, so it stays linked: this recovers its data.
        </Alert>}
        {!preview.account && <Alert variant="info">
          No account is linked to this user. To automate it afterwards, import it as an account on the Devices page.
        </Alert>}
        {preview.detaches_account && preview.account && <Alert variant="warning">
          <p>{target} holds the account <strong>{preview.account.name}</strong>. This backup isn’t a Phone Manager backup of that account, so it counts as a different Facebook identity.</p>
          <p className="mt-1">After a successful restore, {preview.account.name} is unlinked from this user and put on hold. It is kept, not deleted. Import the restored identity as a new account afterwards.</p>
          <label className="mt-2 flex items-center gap-2 text-zinc-200">
            <Checkbox checked={confirmed} onCheckedChange={setConfirmed} ariaLabel="Confirm unlinking the account" />
            Unlink {preview.account.name} and put it on hold
          </label>
        </Alert>}
      </>}
      {error && <Alert variant="warning">{error}</Alert>}
    </div>
  </Dialog>;
}

/** Facebook identities Phone Manager knows of: who they are, which account is them, where they were seen. */
function IdentitiesSection({ active }: { active: boolean }) {
  const [rows, setRows] = useState<Identity[] | null>(null);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [revealing, setRevealing] = useState<Identity | null>(null);
  const [importJob, setImportJob] = useState<MaintenanceJob | null>(null);
  const [uploading, setUploading] = useState(false);
  const [importError, setImportError] = useState('');
  const picker = useRef<HTMLInputElement>(null);
  const completedImport = importJob?.state === 'succeeded' ? importJob.id : null;
  useEffect(() => {
    if (!active) return;
    let current = true;
    fetchIdentities()
      .then(result => { if (current) { setRows(result); setError(''); } })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load identities')); });
    return () => { current = false; };
  }, [active, completedImport]);
  useEffect(() => {
    if (!active) return;
    let current = true;
    let timer: number;
    const poll = async () => {
      try {
        const latest = await fetchLatestIdentityImport();
        if (current && latest) setImportJob(previous =>
          !previous || latest.created_at >= previous.created_at ? latest : previous);
      } catch {
        // A transient connection error should not erase the last known job state.
      } finally {
        if (current) timer = window.setTimeout(poll, 2500);
      }
    };
    void poll();
    return () => { current = false; window.clearTimeout(timer); };
  }, [active]);
  const upload = async (file: File) => {
    setImportError('');
    if (!file.name.toLowerCase().endsWith('.zip') || file.size === 0 || file.size > 8 * 1024 ** 3) {
      setImportError('Choose a ZIP no larger than 8 GiB.');
      return;
    }
    setUploading(true);
    try {
      setImportJob(await importIdentityZip(file));
    } catch (reason) {
      setImportError(errorText(reason, 'Could not start the ZIP import'));
    } finally {
      setUploading(false);
    }
  };
  const shown = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (rows ?? []).filter(row => !needle || [row.uid, row.name, ...row.accounts.map(account => account.name)]
      .some(value => value?.toLowerCase().includes(needle)));
  }, [rows, search]);

  return <div className="space-y-3">
    <div className="flex flex-wrap items-center gap-3">
      <div className="min-w-44 max-w-xs flex-1"><Input value={search} onChange={event => setSearch(event.target.value)}
        placeholder="Search by name, UID or account" aria-label="Search identities" /></div>
      <input ref={picker} type="file" accept=".zip,application/zip" aria-label="Identity export ZIP" hidden
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) void upload(file);
        }} />
      <Button size="sm" variant="outline" onClick={() => picker.current?.click()} loading={uploading}
        disabled={importJob?.state === 'running'} aria-describedby="identity-import-scope">
        <Upload className="mr-1.5 h-3.5 w-3.5" />{uploading ? 'Uploading ZIP…' : 'Import accounts ZIP'}
      </Button>
    </div>
    <p id="identity-import-scope" className="text-xs text-zinc-400">
      The ZIP’s account list (name|UID|password|2FA) and its Facebook backups are saved in Phone Manager’s private library.
      Saved logins are never shown in lists.</p>
    {importError && <Alert variant="warning">{importError}</Alert>}
    {importJob && !uploading && <JobList jobs={[importJob]} />}
    {error && <Alert variant="warning">{error}</Alert>}
    {!rows && !error && <Spinner label="Loading identities" />}
    {rows?.length === 0 && <EmptyState icon={<UserRound className="h-6 w-6" />} title="No identities yet"
      description="Import an identity list or read a user from the Android users tab." />}
    {!!rows?.length && <div className="overflow-x-auto rounded-panel border border-border">
      <table className="w-full min-w-[48rem] text-left text-xs">
        <thead className="bg-zinc-900 text-[11px] text-zinc-500">
          <tr><th className="px-3 py-2 font-medium">Name</th><th className="px-3 py-2 font-medium">UID</th>
            <th className="px-3 py-2 font-medium">Account</th>
            <th className="px-3 py-2 font-medium">Last seen on</th><th className="px-3 py-2 font-medium">Backups</th>
            <th className="px-3 py-2 font-medium">Saved login</th></tr>
        </thead>
        <tbody>
          {shown.map(row => <tr key={row.uid} className="whitespace-nowrap border-t border-zinc-800/70 align-middle">
            <td className="px-3 py-1 font-medium text-zinc-100">{row.name ?? 'Name unknown'}</td>
            <td className="select-text px-3 py-1 font-mono text-[11px] text-zinc-400">{row.uid}</td>
            <td className="px-3 py-1 text-zinc-400">
              {row.accounts.length === 0 ? <span className="text-zinc-500">No account</span>
                : row.accounts.map(account => <p key={account.profile_id}>{account.name}{account.detached ? ' · unlinked' : ''}</p>)}
            </td>
            <td className="px-3 py-1 text-zinc-400">
              {row.on_users.length === 0 ? <span className="text-zinc-500">Not on a phone</span>
                : row.on_users.map(user => <p key={`${user.phone}-${user.user_id}`}>{user.phone} · user {user.user_id}
                  <span className="text-[11px] text-zinc-500"> · {fromUnix(user.at)}</span></p>)}
            </td>
            <td className="px-3 py-1 text-zinc-400">{row.backups}</td>
            <td className="px-3 py-1">
              {row.has_password || row.has_2fa
                ? <Button size="sm" variant="ghost" className="min-h-6 px-2 py-0" onClick={() => setRevealing(row)}><Eye className="mr-1.5 h-3.5 w-3.5" />Show</Button>
                : <span className="text-zinc-500">None saved</span>}
            </td>
          </tr>)}
        </tbody>
      </table>
    </div>}
    {!!rows?.length && shown.length === 0 && <p className="text-xs text-zinc-500">No identities match “{search}”.</p>}
    {revealing && <CredentialsDialog identity={revealing} onClose={() => setRevealing(null)} />}
  </div>;
}

/** Fetches one identity's saved login only when opened; nothing is kept after it closes. */
function CredentialsDialog({ identity, onClose }: { identity: Identity; onClose: () => void }) {
  const { showToast } = useAppDialog();
  const [values, setValues] = useState<IdentityCredentials | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    fetchIdentityCredentials(identity.uid)
      .then(result => { if (current) setValues(result); })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load the saved login')); });
    return () => { current = false; };
  }, [identity.uid]);
  const copy = async (label: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      showToast(`${label} copied`, 'info');
    } catch {
      showToast('Could not copy', 'warning');
    }
  };
  const row = (label: string, value: string) => <div className="flex items-center gap-2">
    <span className="w-20 shrink-0 text-zinc-500">{label}</span>
    <code className="min-w-0 flex-1 select-text break-all rounded bg-zinc-900 px-2 py-1 text-zinc-100">{value || '—'}</code>
    {value && <Button size="sm" variant="ghost" onClick={() => void copy(label, value)} aria-label={`Copy ${label}`}><Copy className="h-3.5 w-3.5" /></Button>}
  </div>;
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title="Saved login"
    description={`${identity.name ?? 'Name unknown'} · UID ${identity.uid}`}>
    <div className="space-y-2 text-xs">
      {error && <Alert variant="warning">{error}</Alert>}
      {!values && !error && <Spinner label="Loading" />}
      {values && <>{row('Password', values.password)}{row('2FA secret', values.secret)}</>}
    </div>
  </Dialog>;
}
