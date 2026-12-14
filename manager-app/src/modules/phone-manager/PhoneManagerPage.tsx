import { useCallback, useEffect, useMemo, useState } from 'react';
import { Archive, ArchiveRestore, FolderOpen, Lock, RefreshCw, Smartphone, Usb, UserRound, Wifi } from 'lucide-react';
import { AndroidDevice, DeviceListResponse } from '../../types/device';
import { fetchDevices } from '../../services/devices';
import {
  BackupSource, CaptureResult, LibraryListing, LibraryStatus, MaintenanceJob, OwnBackup, PhoneIdentities, PhoneIdentityRow,
  PhoneReservation, RecordedIdentity, RestorePreview, RestoreResult, clearInterruptedReservation, fetchJobs, fetchLibrary,
  fetchLibraryStatus, fetchOwnBackups, fetchPhoneIdentities, fetchReservations, fetchRestorePreview, setLibraryLocation,
  startCapture, startRestore,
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

type Section = 'devices' | 'users' | 'backups';

const SECTIONS = [
  { value: 'devices' as const, label: 'Devices' },
  { value: 'users' as const, label: 'Android users' },
  { value: 'backups' as const, label: 'Backups' },
];

const ACTIVITY: Record<string, string> = {
  post: 'Posting', warming: 'Warming up', comment: 'Commenting', setup: 'Getting ready',
  page_info: 'Filling Page info', maintenance: 'Maintenance',
};

const SOURCE: Record<RecordedIdentity['source'], string> = {
  phone: 'Read from phone', restore: 'Restored', backup: 'Backed up from here', 'restore-failed': 'Restore failed',
  restore_here: 'Restored by Phone Manager',
};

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

/** Phone Manager: phones, their Android users and Hybrid's backup library. Read-only for now. */
export function PhoneManagerPage({ active }: { active: boolean }) {
  const [section, setSection] = useState<Section>('devices');
  const [phones, setPhones] = useState<DeviceListResponse | null>(null);
  const [reservations, setReservations] = useState<PhoneReservation[]>([]);
  const [library, setLibrary] = useState<LibraryStatus | null>(null);
  const [loadError, setLoadError] = useState('');
  const [loading, setLoading] = useState(false);
  const [usersPhone, setUsersPhone] = useState('');
  const [restoring, setRestoring] = useState<RestoreChoice | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [devices, held, status] = await Promise.all([fetchDevices(), fetchReservations(), fetchLibraryStatus()]);
      setPhones(devices);
      setReservations(held);
      setLibrary(status);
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
      {section === 'backups' && library && <BackupsSection status={library} onStatus={setLibrary} onRestore={setRestoring} />}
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
  const phoneJobs = jobs.filter(job => phone && (job.target.phone === phone.serial || phone.aliases?.includes(job.target.phone)));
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
    <div className="max-w-xs">
      <Field label="Phone">
        <Select value={serial} onValueChange={setSerial} options={phones.map(item => ({ value: item.serial, label: item.label }))} />
      </Field>
    </div>
    {library && !library.available && <Alert variant="info">
      Recorded identities come from Hybrid’s backup library, which wasn’t found.{' '}
      <button type="button" className="text-blue-300 underline-offset-2 hover:underline" onClick={onOpenBackups}>Choose its folder</button>.
    </Alert>}
    {phoneJobs.length > 0 && <JobList jobs={phoneJobs.slice(0, 5)} />}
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
                  {user.account && <p className="text-[11px] text-zinc-400">Account: {user.account.name}</p>}
                </td>
                <td className="px-3 py-2.5">
                  {user.identity?.uid
                    ? <><p className="text-zinc-100">{user.identity.name || 'Name unknown'}</p>
                      <p className="select-text text-[11px] text-zinc-400">UID {user.identity.uid}</p></>
                    : <span className="text-zinc-500">{user.identity ? 'Unknown after a failed restore' : 'Nothing recorded'}</span>}
                </td>
                <td className="px-3 py-2.5 text-zinc-400">
                  {user.identity ? <><p>{SOURCE[user.identity.source]}</p>
                    <p className="text-[11px] text-zinc-500">{fromUnix(user.identity.recorded_at)}</p></> : '—'}
                </td>
                <td className="px-3 py-2.5 text-right">
                  {user.user_id > 0 && user.seen_in_last_scan && <Button size="sm" variant="outline"
                    loading={starting === user.user_id} disabled={!!blocked || starting !== null}
                    title={blocked ?? 'Copy this user’s Facebook data to Phone Manager’s backups'}
                    onClick={() => void backUp(user.user_id, label)}>
                    <Archive className="mr-1.5 h-3.5 w-3.5" />Back up</Button>}
                </td>
              </tr>;
            })}
          </tbody>
        </table>
      </div>
      <p className="text-[11px] text-zinc-500">
        {identities.library_available ? 'Identities are what Hybrid last recorded on each user. They aren’t checked against the phone: a user removed and created again keeps the same number, and a login may have changed since. ' : ''}
        {identities.scanned_at ? `Users from the scan of ${new Date(identities.scanned_at).toLocaleString()}.` : 'Scan the phone on the Devices page to list its users.'}
      </p>
    </>}
  </div>;
}

const JOB_STATE: Record<MaintenanceJob['state'], { label: string; variant: 'info' | 'success' | 'danger' | 'warning' }> = {
  running: { label: 'Running', variant: 'info' }, succeeded: { label: 'Done', variant: 'success' },
  failed: { label: 'Failed', variant: 'danger' }, interrupted: { label: 'Interrupted', variant: 'warning' },
};

function JobList({ jobs }: { jobs: MaintenanceJob[] }) {
  return <div className="space-y-2" aria-live="polite">
    {jobs.map(job => {
      const state = JOB_STATE[job.state];
      const last = job.messages[job.messages.length - 1];
      const warnings = job.result?.warnings ?? [];

      return <div key={job.id} className="rounded-panel border border-border bg-surface px-4 py-3 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          {job.state === 'running' && <Spinner label="Running" className="h-3.5 w-3.5" />}
          <p className="font-medium text-zinc-100">{job.title}</p>
          <Badge variant={state.variant}>{state.label}</Badge>
          <span className="flex-1" />
          <span className="text-[11px] text-zinc-500">{new Date(job.ended_at ?? job.created_at).toLocaleString()}</span>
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

function JobOutcome({ job }: { job: MaintenanceJob }) {
  if (job.operation === 'capture') {
    const result = job.result as CaptureResult;
    return <p className="mt-1 text-zinc-400">{result.filename} · {formatSize(result.size)}</p>;
  }
  const result = job.result as RestoreResult;
  return <div className="mt-1 space-y-0.5 text-zinc-400">
    <p>Restored and verified {result.files ?? 0} files. Facebook was not opened.</p>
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
  const [backups, setBackups] = useState<OwnBackup[] | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    fetchOwnBackups()
      .then(result => { if (current) setBackups(result); })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load Phone Manager backups')); });
    return () => { current = false; };
  }, []);
  return <section className="space-y-2">
    <h2 className="text-xs font-semibold uppercase tracking-wide text-zinc-500">Phone Manager backups</h2>
    {error && <Alert variant="warning">{error}</Alert>}
    {!backups && !error && <Spinner label="Loading backups" />}
    {backups && backups.length === 0 && <p className="text-xs text-zinc-500">
      None yet. Back up a user from the Android users tab; its backup appears here.</p>}
    {backups && backups.length > 0 && <div className="overflow-x-auto rounded-panel border border-border">
      <table className="w-full min-w-[40rem] text-left text-xs">
        <thead className="bg-zinc-900 text-[11px] text-zinc-500">
          <tr><th className="px-3 py-2 font-medium">Backup</th><th className="px-3 py-2 font-medium">Phone and user</th>
            <th className="px-3 py-2 font-medium">Account at the time</th><th className="px-3 py-2" /></tr>
        </thead>
        <tbody>
          {backups.map(backup => <tr key={backup.id} className="border-t border-zinc-800/70 align-top">
            <td className="px-3 py-2.5">
              <p className="break-all font-medium text-zinc-100">{backup.filename}</p>
              <p className="text-[11px] text-zinc-500">{formatSize(backup.size)} · {fromUnix(backup.created)}</p>
              {backup.kind === 'before_restore' && <p className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-400">
                <Badge variant="neutral">Before restore</Badge>{backup.note}</p>}
            </td>
            <td className="px-3 py-2.5 text-zinc-400">
              <p>{backup.phone_label || backup.phone}</p>
              <p className="text-[11px] text-zinc-500">{backup.user_name ? `${backup.user_name} · ` : ''}User {backup.user_id} · version {backup.version}</p>
            </td>
            <td className="px-3 py-2.5 text-zinc-400">{backup.profile_name ?? <span className="text-zinc-500">No account set up</span>}</td>
            <td className="px-3 py-2.5 text-right">
              <RestoreButton onClick={() => onRestore({ source: 'phone_manager', id: backup.id, filename: backup.filename, account: backup.profile_name })} />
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
      await startRestore(serial, preview.user_id, choice.source, choice.id, preview.detaches_account && confirmed);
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
