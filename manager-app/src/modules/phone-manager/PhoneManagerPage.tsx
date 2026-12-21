import { DragEvent, ReactNode, memo, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { phoneOptions } from '../../utils/phoneOptions';
import { watchDatabase } from '../../services/databaseEvents';
import { setIds, useRangeSelect } from '../../hooks/useRangeSelect';
import { AlertTriangle, Archive, ArchiveRestore, StickyNote, ArrowDown, ArrowUp, ArrowUpDown, ChevronRight, CircleCheck, Clock, Copy, FileDown, History, Monitor, Download, Eraser, Loader2, Eye, Folder, FolderOpen, FolderPlus, Inbox, Layers, Lock, Pencil, RefreshCw, ScanSearch, Smartphone, Square, Trash2, Upload, Usb, UserRound, Wifi, X } from 'lucide-react';
import { AndroidDevice, DeviceListResponse } from '../../types/device';
import { RunningUsers, fetchDevices, fetchRunningUsers, scanDevice, stopAllUsers } from '../../services/devices';
import {
  AccountChange, BackupSource, CaptureResult, Identity, LibraryListing, ReadResult, LibraryStatus, MaintenanceJob, OwnBackup, PhoneIdentities, PhoneIdentityRow,
  PhoneReservation, RecordedIdentity, RestorePreview, RestoreResult, clearInterruptedReservation, deleteOwnBackups, exportOwnBackups, fetchBackupExport, BackupExport, fetchJobs, fetchLibrary,
  fetchLibraryStatus, fetchOwnBackups, fetchOwnBackupsRevision, fetchPhoneIdentities, fetchReservations, fetchRestorePreview, setLibraryLocation,
  BackupFolder, fetchBackupFolders, createBackupFolder, renameBackupFolder, deleteBackupFolder, moveOwnBackups,
  fetchIdentities, fetchLeftovers, LeftoverLogin, fetchLatestIdentityImport, IdentityImportResult, importIdentityZip, startCapture, startRead, startReadAll, fetchReadAll, ReadAllStatus, AllOperation, AllPlan, fetchAllPlan, startBackupAll, startCleanAll, startRestore, startRestoreMany, fetchRestoreMany, RestoreManyStatus,
} from '../../services/phoneManager';
import { Alert } from '../../components/ui/Alert';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Checkbox } from '../../components/ui/Checkbox';
import { Dialog } from '../../components/ui/Dialog';
import { EmptyState } from '../../components/ui/EmptyState';
import { Field } from '../../components/ui/Field';
import { Input } from '../../components/ui/Input';
import { Select, SelectOption } from '../../components/ui/Select';
import { Spinner } from '../../components/ui/Spinner';
import { Tabs } from '../../components/ui/Tabs';
import { useAppDialog } from '../../components/ui/AppDialogProvider';
import { PixelImagesSection } from './PixelImagesSection';
import { PhoneLiveView } from '../../components/devices/PhoneLiveView';
import { CopyUid } from '../../components/CopyUid';
import { CredentialsDialog } from './CredentialsDialog';
import { IdentityNoteDialog } from './IdentityNoteDialog';
import { pickFolder } from '../../services/pageInfo';
import { ScrollParentContext, useWindowedRows } from './useWindowedRows';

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
  page_info: 'Filling Page info', email: 'Updating email', page_create: 'Creating a Page', maintenance: 'Maintenance',
};

const SOURCE: Record<RecordedIdentity['source'], string> = {
  phone: 'Read from phone', restore: 'Restored', backup: 'Backed up from here', 'restore-failed': 'Restore failed',
  pm_read: 'Read from the phone', pm_captured: 'Seen in a backup', pm_restored: 'Restored here', pm_cleaned: 'Cleaned',
};

/** What happened to the account linked to the user, after the phone showed who is on it. */
function accountChangeText(change: AccountChange | null | undefined) {
  if (!change) return null;
  const renamed = change.was ? ` It was called ${change.was} until now.` : '';
  if (change.change === 'recorded') return { warn: false, text: `${change.name} is now recorded as this Facebook identity.${renamed}` };
  if (change.change === 'named') return { warn: false, text: `${change.was ?? 'The account'} now has its Facebook name, ${change.name}.` };
  if (change.change === 'held_duplicate') return { warn: true, text: `${change.name} was put on hold: this identity is already the account ${change.other?.name ?? 'another account'}.` };
  return { warn: true, text: `${change.name} was put on hold: the phone shows another Facebook identity (UID ${change.found}) on its user.` };
}

const userLabel = (user: Pick<PhoneIdentityRow, 'name' | 'user_id'>) =>
  user.name && user.name !== 'null' ? user.name : user.user_id === 0 ? 'Main user' : `User ${user.user_id}`;

/** A backup chosen to restore, from either library. */
interface RestoreChoice { source: BackupSource; id: string; filename: string; account: string | null }

const errorText = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;
const fromUnix = (seconds: number) => new Date(seconds * 1000).toLocaleString();

const NO_ROOT = 'Phone Manager can’t get root on this phone right now, which Read, Backup and Restore need. On LineageOS, turn on '
  + 'Developer options → Rooted debugging (and off again when the work is done); a stock Pixel needs rooting with Magisk first '
  + '(Pixel images → Root). Then rescan the phone. Nothing will be changed.';

/** Whether Facebook was installed for this user in the phone's last scan; null when not known. */
function facebookInScan(phone: AndroidDevice | null, userId: number): boolean | null {
  const row = phone?.last_scan?.users.find(user => user.user_id === userId);
  return row?.facebook_installed ?? null;
}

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
  // Identities and Backups hold long lists: once opened they stay loaded while another tab is
  // shown, and come back instantly with their filters and scroll position.
  const [opened, setOpened] = useState<Set<Section>>(() => new Set());
  useEffect(() => setOpened(previous => previous.has(section) ? previous : new Set(previous).add(section)), [section]);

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
    {loadError && <div className="px-5 pt-4"><Alert variant="warning">{loadError}</Alert></div>}
    <div className="relative min-h-0 flex-1">
      <SectionPane shown={section !== 'identities' && section !== 'backups'}>
        {!phones && !loadError && <Spinner label="Loading phones" />}
        {phones && section === 'devices' && <DevicesSection phones={phones} reservations={reservations} onChanged={load}
          onOpenUsers={serial => { setUsersPhone(serial); setSection('users'); }} />}
        {phones && section === 'users' && <UsersSection phones={phones.devices} library={library} serial={usersPhone}
          onSerial={setUsersPhone} onOpenBackups={() => setSection('backups')} onPhoneChanged={load} />}
        {section === 'pixel_images' && phones && <PixelImagesSection phones={phones.devices} refreshKey={imageRefresh} />}
      </SectionPane>
      {opened.has('identities') && <SectionPane shown={section === 'identities'}>
        <IdentitiesSection active={active && section === 'identities'} />
      </SectionPane>}
      {opened.has('backups') && <SectionPane shown={section === 'backups'}>
        {library ? <BackupsSection status={library} onStatus={setLibrary} onRestore={setRestoring} phones={phones?.devices ?? []}
          visible={active && section === 'backups'} /> : !loadError && <Spinner label="Loading backups" />}
      </SectionPane>}
    </div>
    {restoring && phones && <RestoreDialog choice={restoring} phones={phones.devices} onClose={() => setRestoring(null)}
      onStarted={serial => { setRestoring(null); setUsersPhone(serial); setSection('users'); void load(); }} />}
  </div>;
}

/** One tab's scrolling area. A hidden pane keeps its content and its scroll position. */
function SectionPane({ shown, children }: { shown: boolean; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const scrollTop = useRef(0);
  useLayoutEffect(() => {
    if (shown && ref.current) ref.current.scrollTop = scrollTop.current;
  }, [shown]);
  return <div ref={ref} className={`absolute inset-0 overflow-y-auto p-5 ${shown ? '' : 'hidden'}`}
    onScroll={event => { if (shown) scrollTop.current = event.currentTarget.scrollTop; }}>
    <ScrollParentContext.Provider value={ref}>{children}</ScrollParentContext.Provider>
  </div>;
}

function DevicesSection({ phones, reservations, onChanged, onOpenUsers }: {
  phones: DeviceListResponse; reservations: PhoneReservation[]; onChanged: () => Promise<void>; onOpenUsers: (serial: string) => void;
}) {
  const { showConfirm, showAlert, showToast } = useAppDialog();
  const [clearing, setClearing] = useState<string | null>(null);
  const [scanning, setScanning] = useState<string | null>(null);

  // A quick scan: the phone's users, its status and the root check read again. Stopped users are not started.
  const rescan = async (device: AndroidDevice) => {
    setScanning(device.serial);
    try {
      await scanDevice(device.serial);
      await onChanged();
      showToast(`${device.label} scanned`, 'success');
    } catch (error) {
      await showAlert(errorText(error, 'Could not scan the phone'), { title: 'Not scanned', variant: 'danger' });
    } finally {
      setScanning(null);
    }
  };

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
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
    {phones.devices.map(device => {
      const reservation = reservationFor(device, reservations);
      const online = device.state === 'device';
      const root = device.health?.root;
      const open = () => onOpenUsers(device.serial);
      return <div key={device.serial} role="button" tabIndex={0} onClick={open} aria-label={`Open the Android users of ${device.label}`}
        onKeyDown={event => { if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); open(); } }}
        className="group flex cursor-pointer flex-col gap-3 rounded-panel border border-border bg-surface p-4 transition-colors hover:border-zinc-600 hover:bg-zinc-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-500">
        <div className="flex items-start gap-3">
          <Smartphone className="mt-0.5 h-5 w-5 shrink-0 text-zinc-500" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-medium text-zinc-100">{device.label}</p>
            <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-zinc-500">
              <span className="select-text">{device.serial}</span>
              {device.connection === 'usb' && <span className="flex items-center gap-1"><Usb className="h-3 w-3" />USB</span>}
              {device.connection === 'wifi' && <span className="flex items-center gap-1"><Wifi className="h-3 w-3" />Wi-Fi</span>}
              {device.android_version && <span>Android {device.android_version}</span>}
            </p>
          </div>
          <Badge variant={online ? 'success' : 'neutral'}>{online ? 'Connected' : 'Not connected'}</Badge>
        </div>
        <div className="flex items-center gap-2 text-xs text-zinc-300">
          <UserRound className="h-3.5 w-3.5 text-zinc-500" aria-hidden="true" />
          {device.last_scan ? `${device.last_scan.users.length} Android users` : 'Not scanned'}
          <div className="flex-1" />
          {reservation ? <ReservationBadge reservation={reservation} /> : <Badge>Free</Badge>}
        </div>
        {online && device.health?.root_available === false && <p className="text-[11px] text-zinc-500"
          title={NO_ROOT}>No root: Read, Backup and Restore can’t run. Turn on Rooted debugging, or root the phone with Magisk.</p>}
        {(root?.rooted || (online && device.health?.adb_root)) && <div className="space-y-1.5">
          {root?.rooted && <p className="flex items-start gap-1.5 rounded-md bg-amber-950/40 px-2 py-1.5 text-[11px] text-amber-300"
            title="This phone has root: an su binary, or root through ADB (rooted debugging). Facebook can see root signs and may treat the phone's accounts as suspicious.">
            <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            Rooted phone ({root!.reasons.join(', ')}): Facebook can detect it.</p>}
          {online && device.health?.adb_root && <p className="flex items-start gap-1.5 rounded-md bg-amber-950/40 px-2 py-1.5 text-[11px] text-amber-300"
            title="ADB runs as root, so this phone's accounts can't be used until it is back to normal.">
            <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            ADB runs as root: accounts are paused.</p>}
        </div>}
        <div className="mt-auto flex items-center gap-2">
          {reservation?.state === 'interrupted' && <Button size="sm" variant="outline" loading={clearing === device.serial}
            onClick={event => { event.stopPropagation(); void clear(device, reservation); }}>Free phone</Button>}
          {online && <Button size="sm" variant="outline" loading={scanning === device.serial} disabled={scanning !== null && scanning !== device.serial}
            title="Read this phone's Android users and status again. Stopped users are not started."
            onClick={event => { event.stopPropagation(); void rescan(device); }}>
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" />Rescan</Button>}
          <div className="flex-1" />
          <span className="flex items-center text-[11px] text-zinc-500 group-hover:text-zinc-300">Android users<ChevronRight className="h-3.5 w-3.5" aria-hidden="true" /></span>
        </div>
      </div>;
    })}
    </div>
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

interface Sort<C extends string> { column: C; descending: boolean }

type UserSortColumn = 'user' | 'identity' | 'from' | 'activity';
const USER_SORT_COLUMNS: UserSortColumn[] = ['user', 'identity', 'from', 'activity'];
const USER_SORT_KEY = 'phoneManager.usersSort';

function readSort<C extends string>(key: string, columns: C[], fallback: Sort<C>): Sort<C> {
  try {
    const saved = JSON.parse(window.localStorage.getItem(key) ?? 'null');
    if (saved && columns.includes(saved.column) && typeof saved.descending === 'boolean') return saved;
  } catch {
    // An unreadable setting falls back to the default order.
  }
  return fallback;
}

/** A column heading that sorts the table: click to sort by it, click again to reverse. */
function SortHeader<C extends string>({ column, sort, onSort, children }: {
  column: C; sort: Sort<C>; onSort: (column: C) => void; children: ReactNode;
}) {
  const active = sort.column === column;
  const Icon = !active ? ArrowUpDown : sort.descending ? ArrowDown : ArrowUp;
  return <th className="px-3 py-2 font-medium" aria-sort={active ? (sort.descending ? 'descending' : 'ascending') : 'none'}>
    <button type="button" onClick={() => onSort(column)}
      className={`inline-flex items-center gap-1 hover:text-zinc-200 ${active ? 'text-zinc-200' : ''}`}>
      {children}<Icon className={`h-3 w-3 ${active ? '' : 'opacity-40'}`} aria-hidden="true" />
    </button>
  </th>;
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
  const [restoreInto, setRestoreInto] = useState<PhoneIdentityRow | null>(null);
  const [restoringTicked, setRestoringTicked] = useState(false);
  const phone = phones.find(item => item.serial === serial) ?? null;
  const phoneJobs = jobs.filter(job => phone && job.target.phone
    && (job.target.phone === phone.serial || phone.aliases?.includes(job.target.phone)));
  const running = phoneJobs.find(job => job.state === 'running') ?? null;

  useEffect(() => {
    if (!phones.some(item => item.serial === serial)) setSerial(phones[0]?.serial ?? '');
  }, [phones, serial]);

  // Another phone empties the table; a refresh of the same phone keeps its rows on screen and
  // only shows a small spinner until the new list arrives.
  const [refreshingUsers, setRefreshingUsers] = useState(false);
  const identitiesFor = useRef('');
  useEffect(() => {
    if (identitiesFor.current !== serial) {
      identitiesFor.current = serial;
      setIdentities(null);
      setError('');
    }
    if (!serial) return;
    let current = true;
    setRefreshingUsers(true);
    fetchPhoneIdentities(serial)
      .then(result => { if (current) { setIdentities(result); setError(''); } })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load the phone’s users')); })
      .finally(() => { if (current) setRefreshingUsers(false); });
    return () => { current = false; };
  }, [serial, library?.available, settled]);

  const loadJobs = useCallback(async () => {
    try { setJobs(await fetchJobs(200)); } catch { /* the list is refreshed again shortly */ }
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
        const skipped = found.skipped ?? [];
        const verb = ALL_RUN[found.operation ?? 'read'];
        const who = (row: { name: string | null; user_id: number | null }) => row.name ?? (row.user_id === null ? verb.title : `User ${row.user_id}`);
        const done = (found.total ?? 0) - failed.length - skipped.filter(row => found.queue?.includes(row.user_id)).length;
        if (failed.length || skipped.length) {
          void showAlert([
            ...failed.map(row => `• ${who(row)}: ${row.error}`),
            ...(skipped.length ? ['', 'Left alone:', ...skipped.map(row => `• ${who(row)}: ${row.reason}`)] : []),
          ].join('\n').trim(), { title: `${done} of ${found.total} users ${verb.done}`, variant: failed.length ? 'warning' : 'default' });
        } else {
          showToast(`All ${found.total} users ${verb.done}`, 'success');
        }
      }).catch(() => { /* tried again on the next tick */ });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [phone?.serial, readAll?.running, onPhoneChanged, showAlert, showToast]);

  // Restoring several backups runs on the backend too: its queue shows which users wait.
  const [restoreMany, setRestoreMany] = useState<RestoreManyStatus | null>(null);
  useEffect(() => {
    if (!phone) return;
    let current = true;
    const check = () => fetchRestoreMany(phone.serial).then(found => { if (current) setRestoreMany(found); }).catch(() => undefined);
    void check();
    const timer = window.setInterval(() => void check(), restoreMany?.running ? 2000 : 15000);
    return () => { current = false; window.clearInterval(timer); };
  }, [phone?.serial, restoreMany?.running]);
  useEffect(() => { if (restoreMany && !restoreMany.running) setSettled(count => count + 1); }, [restoreMany?.running]);

  // A run over many users starts its jobs one after another on the backend, sometimes with no job
  // running between two of them: follow the job list for the whole run, and reload it once the run
  // (or anything else) settles, so each row shows its newest job and not an older failure.
  const queueRunning = !!readAll?.running || !!restoreMany?.running;
  useEffect(() => {
    if (!queueRunning) return;
    const timer = window.setInterval(() => void loadJobs(), 2000);
    return () => window.clearInterval(timer);
  }, [queueRunning, loadJobs]);
  useEffect(() => { if (settled) void loadJobs(); }, [settled, loadJobs]);

  // What each user is doing: its job running now, waiting in a queue, or the last job it had.
  const activityOf = (userId: number): Activity | null => {
    const mine = phoneJobs.filter(job => job.target.user_id === userId && job.operation !== 'import_identities')
      .sort((a, b) => b.created_at.localeCompare(a.created_at));
    if (mine[0]?.state === 'running') return { kind: 'running', job: mine[0] };
    const waiting = (queue: number[] | undefined, done = 0, current: number | null | undefined) =>
      !!queue && queue.indexOf(userId) >= done && userId !== current;
    if (restoreMany?.running && waiting(restoreMany.queue?.map(item => item.user_id), restoreMany.done, restoreMany.current_user)) {
      return { kind: 'waiting', operation: 'restore' };
    }
    if (readAll?.running && waiting(readAll.queue, readAll.done, readAll.current_user)) return { kind: 'waiting', operation: readAll.operation ?? 'read' };
    return mine[0] ? { kind: 'last', job: mine[0] } : null;
  };

  // The table's order: a column and a direction, remembered between visits.
  const [userSort, setUserSort] = useState<Sort<UserSortColumn>>(() => readSort(USER_SORT_KEY, USER_SORT_COLUMNS, { column: 'user', descending: false }));
  const sortUsersBy = (column: UserSortColumn) => setUserSort(previous => {
    const next = { column, descending: previous.column === column ? !previous.descending : column === 'from' || column === 'activity' };
    window.localStorage.setItem(USER_SORT_KEY, JSON.stringify(next));
    return next;
  });

  // Which users run right now, read live from the phone every few seconds (the scan's list can be old).
  const [live, setLive] = useState<RunningUsers | null>(null);
  const [liveTick, setLiveTick] = useState(0);
  const [stopping, setStopping] = useState(false);
  useEffect(() => {
    setLive(null);
    if (!phone || phone.state !== 'device') return;
    let current = true;
    const check = () => fetchRunningUsers(phone.serial).then(found => { if (current) setLive(found); })
      .catch(() => { if (current) setLive(null); });
    void check();
    const timer = window.setInterval(() => void check(), 5000);
    return () => { current = false; window.clearInterval(timer); };
  }, [phone?.serial, phone?.state, liveTick]);
  const runningOthers = live?.running.filter(id => id !== 0) ?? [];

  // Identities already on a user of this phone, with that user: never restored onto a second one.
  const onPhone = useMemo(() => {
    const found = new Map<string, string>();
    for (const row of identities?.users ?? []) {
      for (const held of [row.identity?.uid, row.account?.facebook_uid]) if (held) found.set(held, userLabel(row));
    }
    return found;
  }, [identities]);

  const sortedUsers = useMemo(() => {
    const rows = identities?.users ?? [];
    const { column, descending } = userSort;
    // Rows without a value (no identity, no activity) stay at the bottom either way.
    const key = (user: PhoneIdentityRow): string | number | null => {
      if (column === 'user') return user.user_id;
      if (column === 'identity') return user.identity?.uid ? (user.identity.name || user.identity.uid).toLocaleLowerCase() : null;
      if (column === 'from') return user.identity?.recorded_at ?? null;
      const activity = activityOf(user.user_id);
      if (!activity) return null;
      // Running first, then waiting, then by when the last job happened.
      if (activity.kind === 'running') return descending ? Number.MAX_SAFE_INTEGER : 0;
      if (activity.kind === 'waiting') return descending ? Number.MAX_SAFE_INTEGER - 1 : 1;
      return Date.parse(activity.job.ended_at ?? activity.job.created_at) || 2;
    };
    return [...rows].sort((a, b) => {
      const x = key(a);
      const y = key(b);
      if (x === null || y === null) return x === y ? a.user_id - b.user_id : x === null ? 1 : -1;
      const order = typeof x === 'string' || typeof y === 'string' ? String(x).localeCompare(String(y)) : x - y;
      return (descending ? -order : order) || a.user_id - b.user_id;
    });
  }, [identities, userSort, jobs, restoreMany, readAll]); // eslint-disable-line react-hooks/exhaustive-deps

  const stopEveryUser = async () => {
    if (!phone) return;
    const onScreen = live?.current_user != null && live.current_user !== 0;
    const ok = await showConfirm(
      `Stop all ${runningOthers.length} running user${runningOthers.length === 1 ? '' : 's'} on ${phone.label}? ` +
      (onScreen ? `User ${live?.current_user} is on screen, so the phone first switches to its main user; anyone watching it live loses the screen. ` : '') +
      'Facebook closes in every account on this phone until one is opened again. Nothing is deleted.',
      { title: 'Stop all users?', confirmLabel: 'Stop all', variant: 'warning' });
    if (!ok) return;
    setStopping(true);
    try {
      const result = await stopAllUsers(phone.serial);
      if (result.failed.length) {
        await showAlert(result.failed.map(row => `• User ${row.user_id}: ${row.error}`).join('\n'),
          { title: `${result.stopped.length} of ${result.stopped.length + result.failed.length} users stopped`, variant: 'warning' });
      } else {
        showToast(result.stopped.length ? `Stopped ${result.stopped.length} user${result.stopped.length === 1 ? '' : 's'}` : 'No other user was running', 'success');
      }
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not stop the users'), { title: 'Users not stopped', variant: 'warning' });
    } finally {
      setStopping(false);
      setLiveTick(count => count + 1);
    }
  };

  // The user that was on the phone's screen when View screen was pressed: the viewer shows it
  // without switching the phone to another user.
  const [viewingUser, setViewingUser] = useState<number | null>(null);
  useEffect(() => { setViewingUser(null); }, [phone?.serial]);

  const allRunning = readAll?.running ? readAll.operation ?? 'read' : null;
  const hasUsers = !!identities?.users.some(user => user.user_id > 0 && user.seen_in_last_scan);
  const [allDialog, setAllDialog] = useState<AllOperation | null>(null);
  // Users ticked in the table, for Back up and Clean: every user but the owner that the last scan verified.
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const selectable = (identities?.users ?? []).filter(user => user.user_id > 0 && user.seen_in_last_scan && user.user_serial != null);
  useEffect(() => setSelected(new Set()), [serial]);
  useEffect(() => {
    // A user gone from the list (a new scan) can't stay ticked.
    setSelected(current => {
      const kept = new Set([...current].filter(id => selectable.some(user => user.user_id === id)));
      return kept.size === current.size ? current : kept;
    });
  }, [identities]); // eslint-disable-line react-hooks/exhaustive-deps
  // Shift+click ticks every selectable user between this one and the last one clicked, in table order.
  const toggle = useRangeSelect(sortedUsers.filter(user => selectable.includes(user)).map(user => user.user_id),
    (ids, on) => setSelected(current => setIds(current, ids, on)));
  const allTicked = selectable.length > 0 && selectable.every(user => selected.has(user.user_id));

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
      'phone wait. Afterwards the phone stays on the owner with all other users stopped. It usually takes a minute or two.',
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
          <Select value={serial} onValueChange={setSerial} options={phoneOptions(phones)} />
        </Field>
      </div>
      <Button variant="outline" loading={allRunning === 'read'}
        disabled={!!allRunning || (!!blocked && !running) || starting !== null || !hasUsers}
        title={blocked && !running ? blocked : 'Read which Facebook account is logged in on every user of this phone, one after another'}
        onClick={() => void readEveryUser()}>
        {allRunning !== 'read' && <ScanSearch className="mr-1.5 h-3.5 w-3.5" />}Read all</Button>
      <Button variant="outline" loading={allRunning === 'backup'}
        disabled={!!allRunning || (!!blocked && !running) || starting !== null || selected.size === 0}
        title={blocked && !running ? blocked : selected.size === 0 ? 'Tick users in the table first'
          : 'Back up the ticked users, one after another'}
        onClick={() => setAllDialog('backup')}>
        {allRunning !== 'backup' && <Archive className="mr-1.5 h-3.5 w-3.5" />}Back up selected{selected.size ? ` (${selected.size})` : ''}</Button>
      <Button variant="outline" loading={allRunning === 'clean'}
        className="text-red-300 hover:text-red-200"
        disabled={!!allRunning || !!running || starting !== null || selected.size === 0 || phone?.state !== 'device'}
        title={phone?.state !== 'device' ? 'Connect the phone to clean its users.'
          : running ? 'Phone Manager is working on this phone.'
            : selected.size === 0 ? 'Tick users in the table first'
              : 'Wipe the ticked users that have nothing left to lose: no Facebook login, or every login backed up'}
        onClick={() => setAllDialog('clean')}>
        {allRunning !== 'clean' && <Eraser className="mr-1.5 h-3.5 w-3.5" />}Clean selected{selected.size ? ` (${selected.size})` : ''}</Button>
      <Button variant="outline" loading={!!restoreMany?.running}
        disabled={!!allRunning || !!restoreMany?.running || (!!blocked && !running) || starting !== null || selected.size === 0}
        title={blocked && !running ? blocked : restoreMany?.running ? 'Backups are already being restored on this phone.'
          : selected.size === 0 ? 'Tick users in the table first' : 'Choose an identity for each ticked user and restore them one after another'}
        onClick={() => setRestoringTicked(true)}>
        {!restoreMany?.running && <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />}Restore selected{selected.size ? ` (${selected.size})` : ''}</Button>
      <Button variant="outline" loading={stopping}
        disabled={stopping || !live || runningOthers.length === 0 || (!!running) || phone?.state !== 'device'}
        title={phone?.state !== 'device' ? 'Connect the phone to stop its users.'
          : running ? 'Phone Manager is working on this phone.'
            : runningOthers.length === 0 ? 'Only the main user is running.' : 'Stop every running user except the main one'}
        onClick={() => void stopEveryUser()}>
        {!stopping && <Square className="mr-1.5 h-3.5 w-3.5" />}Stop all users</Button>
      <Button variant="outline"
        disabled={!live || live.current_user == null || phone?.state !== 'device'}
        title={phone?.state !== 'device' ? 'Connect the phone to see its screen.'
          : !live || live.current_user == null ? 'Waiting to learn which user is on screen.'
            : `Watch and control the phone’s screen (user ${live.current_user}) without switching users`}
        onClick={() => setViewingUser(live?.current_user ?? null)}>
        <Eye className="mr-1.5 h-3.5 w-3.5" />View screen</Button>
      {live && <span className="pb-2 text-xs text-zinc-400">
        {runningOthers.length === 0 ? 'No account user running' : `${runningOthers.length} running`}
        {live.current_user != null ? ` · user ${live.current_user} on screen` : ''}</span>}
      {readAll?.running && <span className="pb-2 text-xs text-zinc-400">
        {ALL_RUN[readAll.operation ?? 'read'].running} {readAll.current_user != null ? `user ${readAll.current_user}` : 'users'} · {readAll.done ?? 0} of {readAll.total} done</span>}
      {restoreMany?.running && <span className="pb-2 text-xs text-zinc-400">
        Restoring {restoreMany.current_user != null ? `user ${restoreMany.current_user}` : 'users'} · {restoreMany.done ?? 0} of {restoreMany.total} done</span>}
      {identities && refreshingUsers && <span className="pb-2" title="Refreshing users">
        <Loader2 className="h-3.5 w-3.5 animate-spin text-zinc-400" aria-label="Refreshing users" /></span>}
    </div>
    {library && !library.available && <Alert variant="info">
      Recorded identities come from Hybrid’s backup library, which wasn’t found.{' '}
      <button type="button" className="text-blue-300 underline-offset-2 hover:underline" onClick={onOpenBackups}>Choose its folder</button>.
    </Alert>}
    {error && <Alert variant="warning">{error}</Alert>}
    {!identities && !error && <Spinner label="Loading users" />}
    {identities && identities.users.length === 0 && <EmptyState icon={<UserRound className="h-6 w-6" />}
      title="No users listed" description="Scan this phone on the Devices page to list its Android users." />}
    {identities && identities.users.length > 0 && <>
      <div className="overflow-x-auto rounded-panel border border-border">
        <table className="w-full min-w-[42rem] text-left text-xs">
          <thead className="bg-zinc-900 text-[11px] text-zinc-500">
            <tr><th className="w-8 py-2 pl-3 pr-0">
                <Checkbox checked={allTicked ? true : selected.size ? 'indeterminate' : false} disabled={!selectable.length}
                  ariaLabel="Tick every user" onCheckedChange={on => setSelected(on && !allTicked ? new Set(selectable.map(user => user.user_id)) : new Set())} />
              </th>
              <SortHeader column="user" sort={userSort} onSort={sortUsersBy}>Android user</SortHeader>
              <SortHeader column="identity" sort={userSort} onSort={sortUsersBy}>Recorded Facebook identity</SortHeader>
              <SortHeader column="from" sort={userSort} onSort={sortUsersBy}>From</SortHeader>
              <SortHeader column="activity" sort={userSort} onSort={sortUsersBy}>Activity</SortHeader><th className="px-3 py-2" /></tr>
          </thead>
          <tbody>
            {sortedUsers.map(user => {
              const label = userLabel(user);
              return <tr key={user.user_id} className={`border-t border-zinc-800/70 ${selected.has(user.user_id) ? 'bg-blue-500/5' : ''}`}>
                <td className="w-8 py-2.5 pl-3 pr-0">
                  {selectable.includes(user) && <Checkbox checked={selected.has(user.user_id)} ariaLabel={`Tick ${label}`}
                    onCheckedChange={(on, { shiftKey }) => toggle(user.user_id, on, shiftKey)} />}
                </td>
                <td className="px-3 py-2.5">
                  {/* One line: name · user · state; it wraps only when the column is narrow. */}
                  <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[11px] text-zinc-500">
                    <span className="text-xs font-medium text-zinc-100">{label}</span>
                    <span>· User {user.user_id}{user.seen_in_last_scan ? '' : ' · not in the last scan'}</span>
                    {live && (live.current_user === user.user_id
                      ? <Badge variant="success">On screen</Badge>
                      : live.running.includes(user.user_id)
                        ? <Badge variant="info">Running</Badge>
                        : <span className="text-zinc-600">· Stopped</span>)}
                    {user.account?.mismatch && <Badge variant="warning">Different identity on the phone</Badge>}
                  </div>
                </td>
                <td className="px-3 py-2.5">
                  {user.identity?.uid
                    ? <><p className="text-zinc-100">{user.identity.name || 'Name unknown'}</p>
                      <CopyUid uid={user.identity.uid} className="flex" /></>
                    : <span className="text-zinc-500">{!user.identity ? 'Nothing recorded'
                      : user.identity.source === 'restore-failed' ? 'Unknown after a failed restore'
                        : user.identity.source === 'pm_read' ? 'No Facebook account logged in'
                          : user.identity.source === 'pm_cleaned' ? 'Cleaned: no Facebook account' : 'Not known'}</span>}
                  {!!user.pages?.length && <p className="mt-0.5 text-[11px] text-amber-200/90" title="Pages this identity is an admin of, from Page Manager">
                    {user.pages.map(page => page.name).join(', ')}</p>}
                </td>
                <td className="px-3 py-2.5 text-zinc-400">
                  {user.identity ? <><p>{SOURCE[user.identity.source]}</p>
                    <p className="text-[11px] text-zinc-500">{fromUnix(user.identity.recorded_at)}</p></> : '—'}
                </td>
                <td className="w-56 px-3 py-2.5"><ActivityCell activity={activityOf(user.user_id)} /></td>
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
                    <Button size="sm" variant="outline" disabled={!!blocked || starting !== null}
                      title={blocked ?? 'Choose an identity and write its backup into this user, replacing what is there'}
                      onClick={() => setRestoreInto(user)}>
                      <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />Restore</Button>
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
    {restoreInto && phone && <RestoreIntoUserDialog phone={phone} user={restoreInto} onPhone={onPhone} onClose={() => setRestoreInto(null)}
      onStarted={() => { setRestoreInto(null); void Promise.all([loadJobs(), onPhoneChanged()]); }} />}
    {restoringTicked && phone && identities && <RestoreUsersDialog phone={phone} phoneUsers={identities.users}
      users={sortedUsers.filter(user => selected.has(user.user_id))} onClose={() => setRestoringTicked(false)}
      onStarted={status => { setRestoringTicked(false); setSelected(new Set()); setRestoreMany(status); void loadJobs(); }} />}
    {viewingUser !== null && phone && phone.state === 'device' && <Dialog open
      onOpenChange={open => { if (!open) { setViewingUser(null); setLiveTick(count => count + 1); } }}
      title={`${phone.label} · user ${viewingUser}`} className="max-w-sm">
      <div className="flex h-[min(75vh,48rem)] min-h-0">
        <PhoneLiveView key={`${phone.serial}:${viewingUser}`} autoStart screenOnly onScreen
          runtime={{ kind: 'android_user', device_serial: phone.serial, android_user_id: viewingUser,
            android_user_serial: null, android_user_name: viewingUser === 0 ? 'Main user' : `User ${viewingUser}` }} />
      </div>
    </Dialog>}
    {allDialog && phone && <AllUsersDialog phone={phone} operation={allDialog} userIds={[...selected]} onClose={() => setAllDialog(null)}
      onStarted={status => { setAllDialog(null); setSelected(new Set()); setReadAll(status); void loadJobs(); }} />}
  </div>;
}

/** The confirmation for backing up or cleaning the ticked users: what happens to each, and why some are left alone.
 * A clean also asks for the phone's name to be typed, as nothing it wipes can be brought back except from a backup. */
function AllUsersDialog({ phone, operation, userIds, onClose, onStarted }: {
  phone: AndroidDevice; operation: AllOperation; userIds: number[]; onClose: () => void; onStarted: (status: ReadAllStatus) => void;
}) {
  const [plan, setPlan] = useState<AllPlan | null>(null);
  const [error, setError] = useState('');
  const [typed, setTyped] = useState('');
  const [starting, setStarting] = useState(false);
  const clean = operation === 'clean';

  useEffect(() => {
    let current = true;
    setPlan(null);
    setError('');
    // Ticked users are backed up even when they already have a backup.
    fetchAllPlan(phone.serial, operation, false)
      .then(found => { if (current) setPlan({ ...found, users: found.users.filter(row => userIds.includes(row.user_id)) }); })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not check the users')); });
    return () => { current = false; };
  }, [phone.serial, operation, userIds.join(',')]); // eslint-disable-line react-hooks/exhaustive-deps

  const chosen = plan?.users.filter(row => row.action === operation) ?? [];
  const confirmed = !clean || typed.trim() === phone.label.trim();
  const start = async () => {
    setStarting(true);
    setError('');
    try {
      const ids = chosen.map(row => row.user_id);
      onStarted(clean ? await startCleanAll(phone.serial, ids) : await startBackupAll(phone.serial, ids));
    } catch (reason) {
      setError(errorText(reason, clean ? 'Could not start cleaning the users' : 'Could not start backing up the users'));
    } finally {
      setStarting(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} className="max-w-2xl"
    title={clean ? `Clean users on ${phone.label}?` : `Back up users on ${phone.label}?`}
    description={clean
      ? 'Each user below is wiped, one after another: Facebook is logged out and every app’s data, photos and videos are deleted. An account on this PC that lives on a wiped user is deleted and its proxy freed; Page Manager keeps it as an admin, shown as backup only. Restore a backup into the user later, then Set up account brings it back without signing in.'
      : 'Each user below is backed up, one after another. During each backup every account on this phone goes offline and ADB restarts as root. It carries on if you leave this page.'}
    footer={<>
      <Button variant="ghost" onClick={onClose} disabled={starting}>Cancel</Button>
      <Button variant={clean ? 'danger' : 'primary'} onClick={() => void start()} loading={starting}
        disabled={!plan || chosen.length === 0 || !confirmed}>
        {clean ? <Eraser className="mr-1.5 h-3.5 w-3.5" /> : <Archive className="mr-1.5 h-3.5 w-3.5" />}
        {clean ? 'Clean' : 'Back up'} {chosen.length} user{chosen.length === 1 ? '' : 's'}</Button>
    </>}>
    <div className="space-y-4 text-xs">
      {clean && <Alert variant="info">
        A user is cleaned only when nothing is lost: it holds no Facebook login, or every login on it already has a backup.
        Users nobody has read yet are left alone; read or back them up first. Each user is checked again just before it is wiped.
      </Alert>}
      {plan && !plan.library_available && <Alert variant="info">Hybrid’s backup library wasn’t found, so only Phone Manager’s own backups count.</Alert>}
      {error && <Alert variant="warning">{error}</Alert>}
      {!plan && !error && <Spinner label="Checking the users" />}
      {plan && plan.users.length === 0 && <p className="text-zinc-400">None of the ticked users is on the phone any more: scan it again.</p>}
      {plan && plan.users.length > 0 && <div className="max-h-80 overflow-y-auto rounded-panel border border-border">
        <table className="w-full text-left">
          <thead className="bg-zinc-900 text-[11px] text-zinc-500">
            <tr><th className="px-3 py-2 font-medium">Android user</th><th className="px-3 py-2 font-medium">Facebook identity</th>
              <th className="px-3 py-2 font-medium">What happens</th></tr>
          </thead>
          <tbody>
            {plan.users.map(row => <tr key={row.user_id} className="border-t border-zinc-800/70 align-top">
              <td className="px-3 py-2 text-zinc-100">{userLabel(row)}<span className="text-zinc-500"> · User {row.user_id}</span></td>
              <td className="px-3 py-2 text-zinc-300">{row.identity ?? <span className="text-zinc-600">—</span>}
                {row.account && <p className="text-[11px] text-zinc-500">Account: {row.account.name}</p>}</td>
              <td className="px-3 py-2">
                {row.action === 'skip'
                  ? <span className="text-amber-300">Left alone: {row.reason}</span>
                  : clean
                    ? <span className="text-red-300">Wiped{row.account ? ` · account ${row.account.name} deleted` : ''}{row.reason ? ` · ${row.reason}` : ''}</span>
                    : <span className="text-blue-300">Backed up</span>}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>}
      {clean && chosen.length > 0 && <Field label={`Type ${phone.label} to confirm`}>
        <Input value={typed} onChange={event => setTyped(event.target.value)} placeholder={phone.label} aria-label="Phone name" />
      </Field>}
    </div>
  </Dialog>;
}

type Activity = { kind: 'running' | 'last'; job: MaintenanceJob } | { kind: 'waiting'; operation: 'read' | 'restore' | AllOperation };

const WAITING: Record<'read' | 'restore' | AllOperation, string> = {
  read: 'Waiting to read', restore: 'Waiting to restore', backup: 'Waiting to back up', clean: 'Waiting to clean',
};

/** How each run over every user is named while it runs and once it ends. */
const ALL_RUN: Record<'read' | AllOperation, { title: string; running: string; done: string }> = {
  read: { title: 'Read all', running: 'Reading', done: 'read' },
  backup: { title: 'Back up all', running: 'Backing up', done: 'backed up' },
  clean: { title: 'Clean all users', running: 'Cleaning', done: 'cleaned' },
};

const OPERATION: Record<MaintenanceJob['operation'], { running: string; done: string; waiting: string }> = {
  read: { running: 'Reading', done: 'Read', waiting: 'Waiting to read' },
  capture: { running: 'Backing up', done: 'Backup', waiting: 'Waiting to back up' },
  restore: { running: 'Restoring', done: 'Restore', waiting: 'Waiting to restore' },
  import_identities: { running: 'Importing', done: 'Import', waiting: 'Waiting to import' },
};

const ago = (iso: string | null) => {
  if (!iso) return '';
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
  return minutes < 1 ? 'just now' : minutes < 60 ? `${minutes} min ago` : minutes < 1440 ? `${Math.round(minutes / 60)} h ago` : new Date(iso).toLocaleDateString();
};

/** A backup's restore, with the phone and user it goes into. */
function RestoreActivity({ activity }: { activity: Activity | null }) {
  const into = activity && activity.kind !== 'waiting' ? activity.job.target : null;
  return <>
    <ActivityCell activity={activity} />
    {into?.user_id != null && <p className="text-[11px] text-zinc-500">Into {into.phone_label ?? into.phone} · {into.user_name ?? `user ${into.user_id}`}</p>}
  </>;
}

/** One user's (or backup's) read, backup or restore: running with its current step, waiting its turn, or how the last one ended. */
function ActivityCell({ activity }: { activity: Activity | null }) {
  if (!activity) return <span className="text-zinc-600">—</span>;
  if (activity.kind === 'waiting') return <p className="flex items-center gap-1.5 text-zinc-400">
    <Clock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />{WAITING[activity.operation]}</p>;
  const { job } = activity;
  const step = job.messages[job.messages.length - 1]?.text ?? job.stage;
  if (activity.kind === 'running') return <div>
    <p className="flex items-center gap-1.5 font-medium text-blue-300">
      <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" aria-hidden="true" />{OPERATION[job.operation].running}</p>
    <p className="mt-0.5 text-[11px] text-zinc-400" title={job.messages.map(message => message.text).join('\n')}>{step}</p>
  </div>;
  return <div>
    <p className="flex flex-wrap items-center gap-1.5">
      <span className="text-zinc-300">{OPERATION[job.operation].done}</span>
      <Badge variant={JOB_STATE[job.state].variant}>{JOB_STATE[job.state].label}</Badge>
      <span className="text-[11px] text-zinc-500">{ago(job.ended_at ?? job.created_at)}</span>
    </p>
    {job.error && <p className="mt-0.5 line-clamp-2 text-[11px] text-red-300" title={job.error}>{job.error}</p>}
  </div>;
}

const JOB_STATE: Record<MaintenanceJob['state'], { label: string; variant: 'info' | 'success' | 'danger' | 'warning' }> = {
  running: { label: 'Running', variant: 'info' }, succeeded: { label: 'Done', variant: 'success' },
  failed: { label: 'Failed', variant: 'danger' }, interrupted: { label: 'Interrupted', variant: 'warning' },
};

const IDENTITY_IMPORT_SCOPE = 'The ZIP’s account list (accounts.json, or a name|UID|password|2FA TXT) and its Facebook backups '
  + 'are saved in Phone Manager’s private library. Saved logins are never shown in lists.';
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
        {result.ignored_files} export file{result.ignored_files === 1 ? '' : 's'} skipped (device_info/, or the TXT when accounts.json is used)</p>}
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
      {result.detached_profile_name ?? 'The account'} {result.removed_profile ? 'was removed from Accounts. Its Facebook login is kept in the “Before restore” backup.' : 'was unlinked from this user and put on hold.'}
      {!result.created_profile_id && !result.create_error && ' Import the restored identity as a new account on the Devices page.'}</p>}
    {result.created_profile_id && <p className="text-emerald-300">
      {result.created_profile_name ?? 'A new account'} was added to Accounts for this user. Open it to set it up on the phone.</p>}
    {result.create_error && <p className="text-amber-300">{result.create_error}</p>}
  </div>;
}

/** Hybrid's library is read again when the tab is shown and the listing is older than this. */
const HYBRID_STALE_MS = 5 * 60 * 1000;

function BackupsSection({ status, onStatus, onRestore, phones, visible }: {
  status: LibraryStatus; onStatus: (status: LibraryStatus) => void; onRestore: (choice: RestoreChoice) => void; phones: AndroidDevice[];
  visible: boolean;
}) {
  const { showAlert } = useAppDialog();
  const [listing, setListing] = useState<LibraryListing | null>(null);
  const [error, setError] = useState('');
  const [folder, setFolder] = useState(status.data_dir);
  const [saving, setSaving] = useState(false);
  const [search, setSearch] = useState('');
  // Without a library the section is one line; "Set folder" opens it to choose where Hybrid's data is.
  const [settingUp, setSettingUp] = useState(false);

  useEffect(() => setFolder(status.data_dir), [status.data_dir]);

  const listedAt = useRef(0);
  useEffect(() => {
    setListing(null);
    setError('');
    listedAt.current = 0;
  }, [status.available, status.data_dir]);
  // Read when first shown, and again when shown after a while; the old listing stays meanwhile.
  useEffect(() => {
    if (!visible || !status.available || Date.now() - listedAt.current < HYBRID_STALE_MS) return;
    let current = true;
    fetchLibrary()
      .then(result => { if (current) { setListing(result); setError(''); listedAt.current = Date.now(); } })
      .catch(reason => { if (current) setError(errorText(reason, "Could not load Hybrid's backup library")); });
    return () => { current = false; };
  }, [visible, status.available, status.data_dir]);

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
    <OwnBackups onRestore={onRestore} phones={phones} visible={visible} />
    {!status.available && !settingUp ? <p className="pt-2 text-[11px] text-zinc-500">
      <span className="font-semibold uppercase tracking-wide">Hybrid’s library</span>: not found{' · '}
      <button type="button" className="text-blue-300 underline-offset-2 hover:underline" onClick={() => setSettingUp(true)}
        title={status.reason ?? undefined}>Set folder</button></p> : <>
    <div className="flex items-center justify-between pt-2">
      <h2 className="text-xs font-semibold uppercase tracking-wide text-zinc-500">Hybrid’s library</h2>
      {!status.available && <button type="button" className="text-[11px] text-zinc-500 hover:text-zinc-300"
        onClick={() => setSettingUp(false)}>Hide</button>}
    </div>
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
    </>}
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
                    <CopyUid uid={account.uid} className="flex" />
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

const FOLDER_KEY = 'phone-manager.backups.folder';
/** Views worked out from each backup's state rather than filed by hand: nothing can be moved into them. */
const SYSTEM_FOLDERS: { view: string; name: string; hint: string; icon: ReactNode; match: (backup: OwnBackup) => boolean }[] = [
  { view: 'sys:ready', name: 'Ready to restore', hint: 'Its identity is on no device and admins no Page: no account, no phone user and no Page in Page Manager uses it',
    icon: <CircleCheck className="h-3.5 w-3.5" />, match: backup => matchesUse(backup, 'unused') },
  { view: 'sys:pc', name: 'On the PC', hint: 'Its identity is an account on the PC',
    icon: <Monitor className="h-3.5 w-3.5" />, match: backup => matchesUse(backup, 'pc') },
  { view: 'sys:phone', name: 'On a phone', hint: 'Its identity is an account on a phone',
    icon: <Smartphone className="h-3.5 w-3.5" />, match: backup => matchesUse(backup, 'phone') },
  { view: 'sys:no-account', name: 'Phone user, no account', hint: 'A phone user is logged in as its identity, but no account is made for it',
    icon: <AlertTriangle className="h-3.5 w-3.5" />, match: backup => matchesUse(backup, 'on_phone') },
  { view: 'sys:before-restore', name: 'Before restore', hint: 'Taken of a phone user just before something else was restored into it',
    icon: <History className="h-3.5 w-3.5" />, match: backup => backup.kind === 'before_restore' },
  { view: 'sys:imported', name: 'Imported', hint: 'Made from an imported accounts ZIP',
    icon: <FileDown className="h-3.5 w-3.5" />, match: backup => backup.kind === 'imported' },
];
const OLDER_VIEW = 'sys:older';
/**
 * What a view holds. An identity backed up more than once shows only its newest backup, except in
 * "Older copies" (only the replaced ones) and in folders made by hand (everything put there).
 */
function viewMatcher(view: FolderView, older: Set<string>): (backup: OwnBackup) => boolean {
  if (view === OLDER_VIEW) return backup => older.has(backup.id);
  const newest = (backup: OwnBackup) => !older.has(backup.id);
  if (view === 'all') return newest;
  if (view === 'unfiled') return backup => !backup.folder_id && newest(backup);
  const system = SYSTEM_FOLDERS.find(folder => folder.view === view);
  if (system) return backup => system.match(backup) && newest(backup);
  return backup => backup.folder_id === view;
}
/** The backups shown: every one, the unfiled ones, a system folder ('sys:…'), or one folder's (its id). */
type FolderView = 'all' | 'unfiled' | string;
/** What a backup row carries when dragged onto a folder. */
const BACKUP_DRAG_TYPE = 'application/x-phone-manager-backups';

/** How often the shown backups list checks the backend for changes. */
const BACKUPS_CHECK_MS = 20000;

function OwnBackups({ onRestore, phones, visible }: {
  onRestore: (choice: RestoreChoice) => void; phones: AndroidDevice[]; visible: boolean;
}) {
  const { showConfirm, showAlert, showPrompt, showToast } = useAppDialog();
  const [backups, setBackups] = useState<OwnBackup[] | null>(null);
  const [error, setError] = useState('');
  // The list is kept while the tab is hidden and checked again in the background: the revision
  // says whether anything changed, so an unchanged list is neither downloaded nor drawn again.
  const revision = useRef<string | null>(null);
  const [loadedAt, setLoadedAt] = useState<number | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [deleting, setDeleting] = useState(false);
  const [restoringMany, setRestoringMany] = useState(false);
  const [folders, setFolders] = useState<BackupFolder[]>([]);
  const [folderView, setFolderViewState] = useState<FolderView>(() => {
    try { return localStorage.getItem(FOLDER_KEY) || 'all'; } catch { return 'all'; }
  });
  const setFolderView = (view: FolderView) => {
    setFolderViewState(view);
    try { localStorage.setItem(FOLDER_KEY, view); } catch { /* kept for this session */ }
  };
  const [moving, setMoving] = useState(false);
  // The identity whose note is being edited from a backup row.
  const [noting, setNoting] = useState<{ uid: string; name: string | null; notes: string } | null>(null);
  const onEditNote = useCallback((backup: OwnBackup) => {
    if (backup.identity_uid) setNoting({ uid: backup.identity_uid, name: backup.identity_name ?? backup.profile_name,
      notes: backup.identity_notes ?? '' });
  }, []);
  const noteSaved = useCallback((uid: string, notes: string) => setBackups(previous => previous && previous.map(backup =>
    backup.identity_uid === uid ? { ...backup, identity_notes: notes } : backup)), []);
  // The phone a "Restore selected" run is on, and how far it has got.
  const [run, setRun] = useState<{ serial: string; status: RestoreManyStatus } | null>(null);
  // Restore jobs, newest first: each backup shows its running or last restore.
  const [restoreJobs, setRestoreJobs] = useState<MaintenanceJob[]>([]);
  const loadRestoreJobs = useCallback(() => fetchJobs(200)
    .then(found => setRestoreJobs(found.filter(job => job.operation === 'restore').sort((a, b) => b.created_at.localeCompare(a.created_at))))
    .catch(() => undefined), []);
  const restoreRunning = restoreJobs.some(job => job.state === 'running') || !!run?.status.running;
  // Restore status is followed only while the tab is shown (closely while a restore runs).
  useEffect(() => {
    if (!visible) return;
    void loadRestoreJobs();
    const timer = window.setInterval(() => void loadRestoreJobs(), restoreRunning ? 2000 : 15000);
    return () => window.clearInterval(timer);
  }, [loadRestoreJobs, restoreRunning, visible]);
  // Each backup's restore: running, waiting in a "Restore selected" run, or the last one. Worked
  // out once per change, not once per row.
  const activities = useMemo(() => {
    const found = new Map<string, Activity>();
    for (const job of restoreJobs) {  // newest first: the first job of a backup is its latest
      const id = job.target.backup_id;
      if (id && !found.has(id)) found.set(id, { kind: job.state === 'running' ? 'running' : 'last', job });
    }
    if (run?.status.running) {
      (run.status.queue ?? []).slice(run.status.done ?? 0).forEach(item => {
        if (found.get(item.backup_id)?.kind !== 'running') found.set(item.backup_id, { kind: 'waiting', operation: 'restore' });
      });
    }
    return found;
  }, [restoreJobs, run]);
  const load = useCallback(async () => {
    try {
      // Without a revision (an older backend) the list still shows; it is then loaded again on each check.
      const [result, latest, foundFolders] = await Promise.all([fetchOwnBackups(), fetchOwnBackupsRevision().catch(() => null),
        fetchBackupFolders().catch(() => null)]);
      revision.current = latest;
      setBackups(result);
      if (foundFolders) {
        setFolders(foundFolders);
        // A folder deleted elsewhere (another window, web access) falls back to every backup.
        setFolderViewState(view => view === 'all' || view === 'unfiled' || view === OLDER_VIEW
          || SYSTEM_FOLDERS.some(folder => folder.view === view) || foundFolders.some(folder => folder.id === view) ? view : 'all');
      }
      setLoadedAt(Date.now());
      setError('');
      // Drop selections for backups that are gone.
      setSelected(previous => new Set(result.filter(backup => previous.has(backup.id)).map(backup => backup.id)));
    } catch (reason) {
      setError(errorText(reason, 'Could not load Phone Manager backups'));
    }
  }, []);
  /** Loads the list again only if it changed since it was loaded. */
  const check = useCallback(async () => {
    try {
      const latest = await fetchOwnBackupsRevision();
      if (latest !== revision.current) await load();
      else setLoadedAt(Date.now());
    } catch {
      // Checked again shortly; the list shown stays.
    }
  }, [load]);
  const sync = async () => {
    setSyncing(true);
    try { await load(); } finally { setSyncing(false); }
  };
  // Shown: load the first time, then check for changes now and every little while.
  useEffect(() => {
    if (!visible) return;
    if (revision.current === null) void load(); else void check();
    const stream = watchDatabase(['phone_library'], ['phone_library', 'accounts'], check);
    const timer = window.setInterval(() => { if (!stream.live()) void check(); }, BACKUPS_CHECK_MS);
    return () => { stream.close(); window.clearInterval(timer); };
  }, [visible, load, check]);
  // A restore that ends may add a "Before restore" backup or change who uses an identity.
  const runningRestores = restoreJobs.filter(job => job.state === 'running').length;
  const previousRunning = useRef(runningRestores);
  useEffect(() => {
    if (runningRestores < previousRunning.current) void check();
    previousRunning.current = runningRestores;
  }, [runningRestores, check]);
  // "Updated … ago" moves on while the tab is shown.
  const [, setClock] = useState(0);
  useEffect(() => {
    if (!visible) return;
    const timer = window.setInterval(() => setClock(value => value + 1), 30000);
    return () => window.clearInterval(timer);
  }, [visible]);
  // While restores run, check every few seconds; when the run ends, read the backups again.
  useEffect(() => {
    if (!run?.status.running) return;
    const timer = window.setInterval(() => {
      fetchRestoreMany(run.serial).then(status => {
        setRun(current => current && current.serial === run.serial ? { ...current, status } : current);
        if (!status.running) void load();
      }).catch(() => undefined);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [run?.serial, run?.status.running, load]);

  const all = backups ?? [];
  // The sidebar picks what is shown; the phone it came from and the search narrow it. Filtering
  // waits for a pause in typing, so the search box never lags behind the keys.
  const [search, setSearch] = useState('');
  const query = useDeferredValue(search);
  const [fromPhone, setFromPhone] = useState('all');
  const phoneOptions = useMemo(() => {
    const seen = new Map<string, string>();
    for (const backup of all) if (backup.phone) seen.set(backup.phone, backup.phone_label || backup.phone);
    return [{ value: 'all', label: 'Every phone' }, ...[...seen].map(([value, label]) => ({ value, label }))
      .sort((a, b) => a.label.localeCompare(b.label, undefined, { numeric: true }))];
  }, [all]);
  // A phone no backup came from any more is not kept as the filter.
  useEffect(() => {
    if (fromPhone !== 'all' && backups && !phoneOptions.some(option => option.value === fromPhone)) setFromPhone('all');
  }, [fromPhone, phoneOptions, backups]);
  // An identity backed up more than once (an import, then a "Before restore" copy of the same login)
  // shows only its newest backup outside "Older copies". Older copies stay on disk until deleted.
  // The ids of backups that a newer backup of the same identity replaces.
  const older = useMemo(() => {
    const newest = new Map<string, OwnBackup>();
    for (const backup of all) {
      if (!backup.identity_uid) continue;
      const current = newest.get(backup.identity_uid);
      if (!current || backup.created > current.created) newest.set(backup.identity_uid, backup);
    }
    return new Set(all.filter(backup => backup.identity_uid && newest.get(backup.identity_uid) !== backup).map(backup => backup.id));
  }, [all]);
  // The first 100 rows, until "Show all"; each view starts again at 100.
  const [showAll, setShowAll] = useState(false);
  useEffect(() => setShowAll(false), [folderView, fromPhone]);
  // How many backups each view holds, before the search.
  const viewCounts = useMemo(() => {
    const views = ['all', 'unfiled', OLDER_VIEW, ...SYSTEM_FOLDERS.map(folder => folder.view),
      ...folders.map(folder => folder.id)];
    return new Map(views.map(view => [view, all.filter(viewMatcher(view, older)).length]));
  }, [all, older, folders]);
  const countOf = (view: string) => viewCounts.get(view) ?? 0;
  // Backups filed in each folder by hand, older copies included (shown when deleting a folder).
  const folderCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const backup of all) counts.set(backup.folder_id ?? '', (counts.get(backup.folder_id ?? '') ?? 0) + 1);
    return counts;
  }, [all]);
  const inView = useMemo(() => viewMatcher(folderView, older), [folderView, older]);
  const inViewCount = countOf(folderView);
  const matching = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return all.filter(backup => inView(backup) && (fromPhone === 'all' || backup.phone === fromPhone)
      && (!needle || [backup.filename, backup.identity_uid, backup.identity_name, backup.profile_name, backup.phone_label,
        backup.user_name, backup.collection, backup.in_use?.account?.name, backup.in_use?.where, backup.identity_notes]
        .some(value => value?.toLowerCase().includes(needle))));
  }, [all, query, fromPhone, inView]);
  // The row limit only shortens the table: "Select all … matching" can still reach the backups past it.
  const shown = useMemo(() => limitRows(matching, showAll ? 'all' : '100'), [matching, showAll]);
  const shownIds = useMemo(() => shown.map(backup => backup.id), [shown]);
  // Shift+click checks every backup shown between this one and the last one clicked.
  const toggle = useRangeSelect(shownIds, (ids, on) => setSelected(previous => setIds(previous, ids, on)));
  const rows = useWindowedRows(shownIds, 58);
  const filtered = shown.length !== all.length;
  // Only what the filters match counts as selected, so a filtered-out backup is never restored, exported or deleted.
  const chosenBackups = useMemo(() => matching.filter(backup => selected.has(backup.id)), [matching, selected]);
  const allShownChecked = shown.length > 0 && shown.every(backup => selected.has(backup.id));
  const allChecked: boolean | 'indeterminate' = chosenBackups.length === 0 ? false : allShownChecked ? true : 'indeterminate';
  const beyondLimit = matching.length - shown.length;

  // The export running now (or the last one, until dismissed), followed every half second.
  const [exportRun, setExportRun] = useState<BackupExport | null>(null);
  const exporting = exportRun?.state === 'running';
  useEffect(() => {
    if (!exportRun || exportRun.state !== 'running') return;
    const timer = window.setInterval(() => {
      fetchBackupExport(exportRun.id).then(found => {
        setExportRun(found);
        if (found.state === 'done' && !found.missing.length) {
          showToast(`Exported ${found.exported.length} backup${found.exported.length === 1 ? '' : 's'} to ${found.folder}`, 'success');
        }
      }).catch(() => undefined);
    }, 500);
    return () => window.clearInterval(timer);
  }, [exportRun?.id, exportRun?.state, showToast]);
  const exportChosen = async () => {
    const chosen = chosenBackups;
    if (chosen.length === 0) return;
    const folder = await pickFolder(`Export ${chosen.length} backup${chosen.length === 1 ? '' : 's'} to…`);
    if (!folder) return;  // cancelled, or not in the desktop app
    const ok = await showConfirm(
      `Copy ${chosen.length} backup${chosen.length === 1 ? '' : 's'} (${formatSize(chosen.reduce((sum, backup) => sum + backup.size, 0))}) ` +
      `to ${folder}? Each file holds a logged-in Facebook account: anyone with it can restore that account, so keep them private. ` +
      'The backups stay here too.',
      { title: 'Export backups?', confirmLabel: 'Export', variant: 'warning' });
    if (!ok) return;
    try {
      setExportRun(await exportOwnBackups(chosen.map(backup => backup.id), folder));
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not export the backups'), { title: 'Backups not exported', variant: 'warning' });
    }
  };

  // Folders: made, renamed and deleted here; backups go in by "Move to" or by dragging rows onto one.
  const folderName = (id: string | null) => id ? folders.find(folder => folder.id === id)?.name ?? 'the folder' : 'No folder';
  const newFolder = async () => {
    const name = await showPrompt('Name the new folder.', { title: 'New folder', confirmLabel: 'Create', placeholder: 'Folder name' });
    if (!name) return;
    try {
      const made = await createBackupFolder(name);
      await load();
      setFolderView(made.id);
      // Checked backups go straight into the folder made for them.
      if (chosenBackups.length) await moveTo(chosenBackups.map(backup => backup.id), made.id, made.name);
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not create the folder'), { title: 'Folder not created', variant: 'warning' });
    }
  };
  const renameFolder = async (folder: BackupFolder) => {
    const name = await showPrompt('Rename the folder.', { title: 'Rename folder', confirmLabel: 'Rename', defaultValue: folder.name });
    if (!name || name === folder.name) return;
    try {
      await renameBackupFolder(folder.id, name);
      await load();
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not rename the folder'), { title: 'Folder not renamed', variant: 'warning' });
    }
  };
  const removeFolder = async (folder: BackupFolder) => {
    const count = folderCounts.get(folder.id) ?? 0;
    const ok = await showConfirm(
      `Delete the folder “${folder.name}”?${count ? ` Its ${count} backup${count === 1 ? '' : 's'} are kept and move to No folder.` : ''}`,
      { title: 'Delete folder?', confirmLabel: 'Delete folder', variant: 'warning' });
    if (!ok) return;
    try {
      await deleteBackupFolder(folder.id);
      if (folderView === folder.id) setFolderView('all');
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not delete the folder'), { title: 'Folder not deleted', variant: 'warning' });
    } finally {
      await load();
    }
  };
  async function moveTo(ids: string[], folderId: string | null, name = folderName(folderId)) {
    if (ids.length === 0) return;
    setMoving(true);
    try {
      const result = await moveOwnBackups(ids, folderId);
      showToast(`Moved ${result.moved} backup${result.moved === 1 ? '' : 's'} to ${name}`, 'success');
      setSelected(new Set());
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not move the backups'), { title: 'Backups not moved', variant: 'warning' });
    } finally {
      setMoving(false);
      await load();
    }
  }
  // Dragging a checked row carries every checked backup; dragging any other row carries only it.
  const chosenRef = useRef(chosenBackups);
  chosenRef.current = chosenBackups;
  const onDragRow = useCallback((id: string, event: DragEvent) => {
    const chosen = chosenRef.current;
    const ids = chosen.some(backup => backup.id === id) ? chosen.map(backup => backup.id) : [id];
    event.dataTransfer.setData(BACKUP_DRAG_TYPE, JSON.stringify(ids));
    event.dataTransfer.effectAllowed = 'move';
  }, []);
  const dropOn = (folderId: string | null) => (event: DragEvent) => {
    const raw = event.dataTransfer.getData(BACKUP_DRAG_TYPE);
    if (!raw) return;
    event.preventDefault();
    try { void moveTo(JSON.parse(raw) as string[], folderId); } catch { /* not ours */ }
  };

  const remove = async () => {
    const chosen = chosenBackups;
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
      {loadedAt && <span className="text-[11px] text-zinc-500" title={new Date(loadedAt).toLocaleString()}>
        Updated {ago(new Date(loadedAt).toISOString())}</span>}
      <div className="flex-1" />
      <Button size="sm" variant="outline" loading={syncing} onClick={() => void sync()}
        title="Load the backups again now. The list also refreshes itself in the background.">
        {!syncing && <RefreshCw className="mr-1.5 h-3.5 w-3.5" />}Sync</Button>
      {all.length > 0 && <Button size="sm" variant="outline" disabled={chosenBackups.length === 0 || !!run?.status.running}
        onClick={() => setRestoringMany(true)} title="Restore the checked backups into Android users of one phone, one after another">
        <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />Restore selected{chosenBackups.length ? ` (${chosenBackups.length})` : ''}</Button>}
      {all.length > 0 && <Button size="sm" variant="outline" disabled={chosenBackups.length === 0} loading={exporting}
        onClick={() => void exportChosen()} title="Copy the checked backups' files to a folder on this computer">
        {!exporting && <Download className="mr-1.5 h-3.5 w-3.5" />}Export selected{chosenBackups.length ? ` (${chosenBackups.length})` : ''}</Button>}
      {all.length > 0 && <Select className="w-44" value="" placeholder={moving ? 'Moving…' : `Move to folder${chosenBackups.length ? ` (${chosenBackups.length})` : ''}`}
        disabled={chosenBackups.length === 0 || moving} ariaLabel="Move the checked backups to a folder"
        onValueChange={value => void moveTo(chosenBackups.map(backup => backup.id), value === 'unfiled' ? null : value)}
        options={[...folders.map(folder => ({ value: folder.id, label: folder.name, disabled: folder.id === folderView })),
          { value: 'unfiled', label: 'No folder', disabled: folderView === 'unfiled' }]} />}
      {all.length > 0 && <Button size="sm" variant="danger" disabled={chosenBackups.length === 0} loading={deleting} onClick={remove}
        title="Delete the checked backups from this computer">
        <Trash2 className="mr-1.5 h-3.5 w-3.5" />Delete selected{chosenBackups.length ? ` (${chosenBackups.length})` : ''}</Button>}
    </div>
    <div className="flex items-start gap-3">
    {backups && backups.length > 0 && <aside className="sticky top-0 w-52 shrink-0 space-y-0.5 rounded-panel border border-border bg-zinc-950/40 p-1.5 text-xs"
      aria-label="Backup folders">
      <FolderItem icon={<Layers className="h-3.5 w-3.5" />} name="All backups" count={countOf('all')}
        hint="Every backup, newest per identity" active={folderView === 'all'} onSelect={() => setFolderView('all')} />
      <FolderItem icon={<Inbox className="h-3.5 w-3.5" />} name="No folder" count={countOf('unfiled')}
        hint="Backups not filed in a folder, newest per identity"
        active={folderView === 'unfiled'} onSelect={() => setFolderView('unfiled')} onDrop={dropOn(null)} />
      <p className="px-2 pb-0.5 pt-2 text-[10px] font-semibold uppercase tracking-wide text-zinc-500">System</p>
      {SYSTEM_FOLDERS.map(folder => <FolderItem key={folder.view} icon={folder.icon} name={folder.name} hint={folder.hint}
        count={countOf(folder.view)} active={folderView === folder.view} onSelect={() => setFolderView(folder.view)} />)}
      <FolderItem icon={<Copy className="h-3.5 w-3.5" />} name="Older copies" count={countOf(OLDER_VIEW)}
        hint="Backups a newer backup of the same identity replaces. Every other view hides them, except your own folders."
        active={folderView === OLDER_VIEW} onSelect={() => setFolderView(OLDER_VIEW)} />
      <div className="flex items-center justify-between px-2 pb-0.5 pt-2">
        <span className="text-[10px] font-semibold uppercase tracking-wide text-zinc-500">Folders</span>
        <button type="button" className="rounded p-0.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100" title="New folder"
          aria-label="New folder" onClick={() => void newFolder()}><FolderPlus className="h-3.5 w-3.5" /></button>
      </div>
      {folders.map(folder => <FolderItem key={folder.id} icon={<Folder className="h-3.5 w-3.5" />} name={folder.name}
        count={countOf(folder.id)} active={folderView === folder.id} onSelect={() => setFolderView(folder.id)}
        onDrop={dropOn(folder.id)} onRename={() => void renameFolder(folder)} onDelete={() => void removeFolder(folder)} />)}
      {folders.length === 0 && <button type="button" onClick={() => void newFolder()}
        className="w-full rounded px-2 py-1.5 text-left text-[11px] text-zinc-500 hover:bg-zinc-900 hover:text-zinc-300">
        + New folder</button>}
    </aside>}
    <div className="min-w-0 flex-1 space-y-2">
    {all.length > 0 && <div className="flex flex-wrap items-center gap-2">
      <div className="relative min-w-48 max-w-sm flex-1"><Input value={search} onChange={event => setSearch(event.target.value)}
        className={search ? 'pr-8' : undefined} placeholder="Search by file, name, UID, phone, account or note" aria-label="Search Phone Manager backups" />
        {search && <button type="button" onClick={() => setSearch('')} title="Clear the search" aria-label="Clear the search"
          className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-1 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-100">
          <X className="h-3.5 w-3.5" /></button>}</div>
      {phoneOptions.length > 2 && <Select className="w-44" value={fromPhone} onValueChange={setFromPhone} ariaLabel="Filter by phone"
        options={phoneOptions} />}
      <span className="text-[11px] text-zinc-500">
        {shown.length < matching.length ? `${shown.length} of ${matching.length}` : matching.length}
        {(query.trim() || fromPhone !== 'all') && matching.length !== inViewCount ? ` (of ${inViewCount})` : ''} backup{matching.length === 1 ? '' : 's'}
        {(shown.length < matching.length || showAll) && matching.length > 100 && <>{' · '}
          <button type="button" className="text-blue-300 underline-offset-2 hover:underline" onClick={() => setShowAll(!showAll)}>
            {showAll ? 'Show first 100' : 'Show all'}</button></>}</span>
    </div>}
    {beyondLimit > 0 && allShownChecked && <p className="text-[11px] text-zinc-400">
      {chosenBackups.length === matching.length
        ? <>All {matching.length} matching backups are selected, {beyondLimit} of them below the rows shown.{' '}
          <button type="button" className="text-blue-300 underline-offset-2 hover:underline" onClick={() => setSelected(new Set())}>Clear selection</button></>
        : <>The {shown.length} backups shown are selected.{' '}
          <button type="button" className="text-blue-300 underline-offset-2 hover:underline"
            onClick={() => setSelected(new Set(matching.map(backup => backup.id)))}>Select all {matching.length} matching</button></>}</p>}
    {error && <Alert variant="warning">{error}</Alert>}
    {exportRun && <ExportProgress run={exportRun} onDismiss={() => setExportRun(null)} />}
    {run && <RestoreManyProgress run={run} phones={phones} backups={all} onDismiss={() => setRun(null)} />}
    {!backups && !error && <Spinner label="Loading backups" />}
    {backups && backups.length === 0 && <p className="text-xs text-zinc-500">
      None yet. Back up a user from the Android users tab, or import an accounts ZIP on the Identities tab.</p>}
    {backups && backups.length > 0 && <div className="overflow-x-auto rounded-panel border border-border">
      <table className="w-full min-w-[40rem] text-left text-xs">
        <thead className="bg-zinc-900 text-[11px] text-zinc-500">
          <tr><th className="w-8 px-3 py-2"><Checkbox checked={allChecked} ariaLabel={filtered ? 'Select every backup shown' : 'Select all backups'}
              onCheckedChange={on => setSelected(on ? new Set(shown.map(backup => backup.id)) : new Set())} /></th>
            <th className="w-10 px-2 py-2 text-right font-medium">#</th><th className="px-3 py-2 font-medium">Backup</th><th className="px-3 py-2 font-medium">Phone and user</th>
            <th className="px-3 py-2 font-medium">Backup of</th><th className="px-3 py-2 font-medium">Account</th>
            <th className="px-3 py-2 font-medium">Restore</th><th className="px-3 py-2" /></tr>
        </thead>
        <tbody ref={rows.bodyRef}>
          {rows.padTop > 0 && <tr aria-hidden="true"><td colSpan={8} style={{ height: rows.padTop, padding: 0 }} /></tr>}
          {shown.slice(rows.start, rows.end).map((backup, offset) => <BackupRow key={backup.id} backup={backup}
            index={rows.start + offset} checked={selected.has(backup.id)} activity={activities.get(backup.id) ?? null}
            onToggle={toggle} onRestore={onRestore} onDragStart={onDragRow} onEditNote={onEditNote} rowRef={rows.measure(backup.id)} />)}
          {rows.padBottom > 0 && <tr aria-hidden="true"><td colSpan={8} style={{ height: rows.padBottom, padding: 0 }} /></tr>}
        </tbody>
      </table>
    </div>}
    {backups && backups.length > 0 && shown.length === 0 && <p className="text-xs text-zinc-500">
      {inViewCount > 0 ? 'No backups here match the search or phone.'
        : folders.some(folder => folder.id === folderView) || folderView === 'unfiled'
          ? 'This folder is empty. Check backups and use “Move to folder”, or drag rows onto it.' : 'No backups here.'}</p>}
    </div>
    </div>
    {noting && <IdentityNoteDialog identity={noting} onClose={() => setNoting(null)} onSaved={noteSaved} />}
    {restoringMany && <RestoreManyDialog backups={chosenBackups} phones={phones}
      onClose={() => setRestoringMany(false)}
      onStarted={(serial, status) => { setRestoringMany(false); setSelected(new Set()); setRun({ serial, status }); }} />}
  </section>;
}

/** How far an export has got: files and bytes copied, the file being copied, and how it ended. */
/** One row of the backups table; drawn again only when its own backup, check or restore changes. */
const BackupRow = memo(function BackupRow({ backup, index, checked, activity, onToggle, onRestore, onDragStart, onEditNote, rowRef }: {
  backup: OwnBackup; index: number; checked: boolean; activity: Activity | null;
  onToggle: (id: string, on: boolean, shiftKey: boolean) => void; onRestore: (choice: RestoreChoice) => void;
  onDragStart: (id: string, event: DragEvent) => void; onEditNote: (backup: OwnBackup) => void;
  rowRef: (element: HTMLElement | null) => void;
}) {
  return <tr ref={rowRef} className="border-t border-zinc-800/70 align-top" draggable
    onDragStart={event => onDragStart(backup.id, event)} title="Drag onto a folder to move it there">
            <td className="px-3 py-2.5"><Checkbox checked={checked} ariaLabel={`Select ${backup.filename}`}
              onCheckedChange={(on, { shiftKey }) => onToggle(backup.id, on, shiftKey)} /></td>
            <td className="px-2 py-2.5 text-right font-mono text-[11px] text-zinc-500">{index + 1}</td>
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
              {backup.identity_uid && (backup.identity_notes
                ? <button type="button" onClick={() => onEditNote(backup)} title={`${backup.identity_notes}\n\nClick to edit the note`}
                  className="mt-1 flex max-w-64 items-start gap-1 rounded text-left text-[11px] text-amber-200/90 hover:text-amber-100">
                  <StickyNote className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
                  <span className="line-clamp-2 whitespace-pre-wrap break-words">{backup.identity_notes}</span></button>
                : <button type="button" onClick={() => onEditNote(backup)} title="Write a note about this account"
                  className="mt-1 flex items-center gap-1 rounded text-[11px] text-zinc-600 hover:text-zinc-300">
                  <StickyNote className="h-3 w-3" aria-hidden="true" />Add note</button>)}
            </td>
            <td className="px-3 py-2.5" title="Who uses this backup's Facebook identity now">
              {backup.in_use?.account ? <>
                <p className="text-zinc-100">{backup.in_use.account.name}</p>
                {backup.in_use.where && <p className="text-[11px] text-zinc-500">{backup.in_use.where}</p>}
              </> : <>
                <p className="text-zinc-500">No account</p>
                {backup.in_use?.where && <p className="text-[11px] text-zinc-500">On {backup.in_use.where}</p>}
              </>}
              {adminOf(backup) && <p className="text-[11px] text-amber-200/90">{adminOf(backup)}</p>}
            </td>
            <td className="w-52 px-3 py-2.5"><RestoreActivity activity={activity} /></td>
            <td className="px-3 py-2.5 text-right">
              <RestoreButton onClick={() => onRestore({ source: 'phone_manager', id: backup.id, filename: backup.filename,
                account: backup.profile_name ?? backup.identity_name })} />
            </td>
          </tr>;
}, (previous, next) => previous.backup === next.backup && previous.index === next.index && previous.checked === next.checked
  && sameActivity(previous.activity, next.activity) && previous.onToggle === next.onToggle && previous.onRestore === next.onRestore
  && previous.onDragStart === next.onDragStart && previous.onEditNote === next.onEditNote);

/** One entry of the backup folder list; takes dragged backup rows when it has `onDrop`. */
function FolderItem({ icon, name, hint, count, active, onSelect, onDrop, onRename, onDelete }: {
  icon: ReactNode; name: string; hint?: string; count: number; active: boolean; onSelect: () => void;
  onDrop?: (event: DragEvent) => void; onRename?: () => void; onDelete?: () => void;
}) {
  const [over, setOver] = useState(false);
  return <div className={`group flex items-center gap-1 rounded ${active ? 'bg-blue-500/15 text-blue-100'
    : over ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-300 hover:bg-zinc-900'} ${over ? 'ring-1 ring-blue-500/60' : ''}`}
    onDragOver={onDrop ? event => { if (event.dataTransfer.types.includes(BACKUP_DRAG_TYPE)) { event.preventDefault(); setOver(true); } } : undefined}
    onDragLeave={onDrop ? () => setOver(false) : undefined}
    onDrop={onDrop ? event => { setOver(false); onDrop(event); } : undefined}>
    <button type="button" onClick={onSelect} aria-current={active ? 'true' : undefined}
      className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left">
      <span className={active ? 'text-blue-300' : 'text-zinc-500'}>{icon}</span>
      <span className="min-w-0 flex-1 truncate" title={hint ? `${name}: ${hint}` : name}>{name}</span>
      <span className={`text-[11px] tabular-nums text-zinc-500 ${onRename || onDelete ? 'group-hover:hidden group-focus-within:hidden' : ''}`}>{count}</span>
    </button>
    {(onRename || onDelete) && <span className="hidden shrink-0 items-center pr-1 group-hover:flex group-focus-within:flex">
      {onRename && <button type="button" className="rounded p-1 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-100"
        title={`Rename ${name}`} aria-label={`Rename ${name}`} onClick={onRename}><Pencil className="h-3 w-3" /></button>}
      {onDelete && <button type="button" className="rounded p-1 text-zinc-500 hover:bg-zinc-800 hover:text-red-300"
        title={`Delete ${name}`} aria-label={`Delete folder ${name}`} onClick={onDelete}><Trash2 className="h-3 w-3" /></button>}
    </span>}
  </div>;
}

function sameActivity(a: Activity | null, b: Activity | null) {
  if (a === b) return true;
  if (!a || !b || a.kind !== b.kind) return false;
  if (a.kind === 'waiting' || b.kind === 'waiting') return true;
  return a.job.id === b.job.id && a.job.state === b.job.state && a.job.stage === b.job.stage
    && a.job.messages.length === b.job.messages.length && a.job.ended_at === b.job.ended_at;
}

function ExportProgress({ run, onDismiss }: { run: BackupExport; onDismiss: () => void }) {
  const percent = run.bytes_total ? Math.min(100, Math.round(run.bytes_done / run.bytes_total * 100)) : run.state === 'running' ? 0 : 100;
  const running = run.state === 'running';
  return <div className={`rounded-panel border p-3 text-xs ${run.state === 'failed' ? 'border-red-900/60 bg-red-950/20'
    : run.state === 'done' && !run.missing.length ? 'border-emerald-900/50 bg-emerald-950/10' : 'border-border bg-surface'}`}>
    <div className="flex items-center gap-2">
      {running ? <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-blue-300" aria-hidden="true" />
        : <Download className="h-3.5 w-3.5 shrink-0 text-zinc-400" aria-hidden="true" />}
      <p className="font-medium text-zinc-100">
        {running ? `Exporting ${Math.min(run.done + 1, run.total)} of ${run.total}`
          : run.state === 'failed' ? `Export stopped after ${run.done} of ${run.total}`
            : `Exported ${run.exported.length} of ${run.total + run.missing.length}`}</p>
      <span className="text-zinc-500">{formatSize(run.bytes_done)} of {formatSize(run.bytes_total)}</span>
      <div className="flex-1" />
      {!running && <button type="button" className="rounded p-0.5 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-100"
        aria-label="Dismiss" onClick={onDismiss}><X className="h-3.5 w-3.5" /></button>}
    </div>
    <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-zinc-800" role="progressbar" aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={percent} aria-label="Export progress">
      <div className={`h-full rounded-full transition-[width] ${run.state === 'failed' ? 'bg-red-500' : 'bg-blue-500'}`} style={{ width: `${percent}%` }} />
    </div>
    <p className="mt-1.5 break-all text-[11px] text-zinc-500">
      {running && run.current ? `${run.current} → ${run.folder}` : `To ${run.folder}`}</p>
    {run.missing.length > 0 && !running && <p className="mt-1 text-[11px] text-amber-300">
      {run.missing.length} backup{run.missing.length === 1 ? ' had' : 's had'} no archive file left on this computer.</p>}
    {run.error && <p className="mt-1 text-[11px] text-red-300">{run.error}</p>}
  </div>;
}

/** Long lists draw only their first rows until asked for more, so the tab opens quickly. */
const ROW_LIMITS = [{ value: '100', label: 'First 100' }, { value: '250', label: 'First 250' },
  { value: '500', label: 'First 500' }, { value: 'all', label: 'Show all' }];
const limitRows = <T,>(rows: T[], limit: string): T[] => limit === 'all' ? rows : rows.slice(0, Number(limit));

type BackupUseFilter = 'all' | 'account' | 'pc' | 'phone' | 'no_account' | 'on_phone' | 'unused';
/** Who uses the backup's identity now: an account (PC or phone), only a phone user, or nobody. */
function matchesUse(backup: OwnBackup, filter: BackupUseFilter): boolean {
  const use = backup.in_use;
  const account = use?.account ?? null;
  switch (filter) {
    case 'all': return true;
    case 'account': return !!account;
    case 'pc': return !!account && use?.surface === 'pc';
    case 'phone': return !!account && use?.surface === 'phone';
    case 'no_account': return !account;
    case 'on_phone': return !account && !!use?.where;
    case 'unused': return isUnused(backup);
  }
}

/** Nothing uses the backup's identity: no account, no phone user, and it is an admin of no Page in Page Manager. */
function isUnused(backup: OwnBackup): boolean {
  return !backup.in_use && !backup.pages?.length;
}

/** "Admin of A, B" for an identity that admins Pages; null when none. */
function adminOf(backup: OwnBackup): string | null {
  return backup.pages?.length ? `Admin of ${backup.pages.map(page => page.name).join(', ')}` : null;
}

/** How far a "Restore selected" run has got, and what did not restore. */
function RestoreManyProgress({ run, phones, backups, onDismiss }: {
  run: { serial: string; status: RestoreManyStatus }; phones: AndroidDevice[]; backups: OwnBackup[]; onDismiss: () => void;
}) {
  const { status } = run;
  const label = phones.find(phone => phone.serial === run.serial)?.label ?? run.serial;
  const failed = status.failed ?? [];
  const name = (id: string | null) => backups.find(backup => backup.id === id)?.filename ?? id ?? '';
  return <Alert variant={status.running ? 'info' : failed.length ? 'warning' : 'success'}>
    <div className="flex items-start gap-2">
      <div className="min-w-0 flex-1">
        {status.running
          ? <p>Restoring on {label}: {status.done ?? 0} of {status.total} done{status.current_user != null ? ` · now user ${status.current_user}` : ''}. Every account on this phone is offline meanwhile.</p>
          : <p>Restores on {label} finished: {(status.total ?? 0) - failed.length} of {status.total} restored.</p>}
        {failed.length > 0 && <ul className="mt-1 list-disc pl-4 text-[11px]">
          {failed.map((item, index) => <li key={index}>{item.user_id != null ? `User ${item.user_id}` : 'Run'}{item.backup_id ? ` (${name(item.backup_id)})` : ''}: {item.error}</li>)}
        </ul>}
      </div>
      {!status.running && <button type="button" aria-label="Dismiss" onClick={onDismiss} className="rounded p-1 text-zinc-400 hover:text-zinc-100"><X className="h-3.5 w-3.5" /></button>}
    </div>
  </Alert>;
}

/** Restore several backups into users of one phone: each backup gets its own user, free users first. */
function RestoreManyDialog({ backups: initial, phones, onClose, onStarted }: {
  backups: OwnBackup[]; phones: AndroidDevice[]; onClose: () => void; onStarted: (serial: string, status: RestoreManyStatus) => void;
}) {
  // The backups chosen when the dialog opened. The page behind keeps refreshing its lists; that
  // must not reload the phone's users or clear the users picked here.
  const [picked] = useState(initial);
  // Backups taken out of this run (more backups than free users, or picked by mistake).
  const [removed, setRemoved] = useState<Set<string>>(new Set());
  const backups = useMemo(() => picked.filter(backup => !removed.has(backup.id)), [picked, removed]);
  const remove = (ids: string[]) => setRemoved(current => new Set([...current, ...ids]));
  const usable = phones.filter(phone => phone.state === 'device' && phone.connection === 'usb');
  const [serial, setSerial] = useState(usable[0]?.serial ?? phones[0]?.serial ?? '');
  const [users, setUsers] = useState<PhoneIdentityRow[] | null>(null);
  const [targets, setTargets] = useState<Record<string, string>>({});
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState('');
  const [starting, setStarting] = useState(false);
  const phone = phones.find(item => item.serial === serial) ?? null;

  useEffect(() => {
    setUsers(null); setTargets({}); setError('');
    if (!serial) return;
    let current = true;
    fetchPhoneIdentities(serial).then(result => {
      if (!current) return;
      const rows = result.users.filter(user => user.user_id > 0 && user.seen_in_last_scan && user.user_serial != null);
      setUsers(rows);
      // Free users first (no account and nobody seen logged in), each used once.
      const free = rows.filter(user => !user.account && !user.identity?.uid);
      setTargets(Object.fromEntries(picked.map((backup, index) => [backup.id, free[index] ? String(free[index].user_id) : ''])));
    }).catch(reason => { if (current) setError(errorText(reason, 'Could not load the phone’s users')); });
    return () => { current = false; };
  }, [serial, picked]);

  const chosen = backups.map(backup => targets[backup.id]).filter(Boolean);
  const unassigned = backups.filter(backup => !targets[backup.id]).map(backup => backup.id);
  const duplicate = chosen.length !== new Set(chosen).size;
  // Users whose account is a different identity from the backup going in: that account is removed.
  const withAccount = backups.map(backup => {
    const user = users?.find(row => String(row.user_id) === targets[backup.id]);
    return user?.account && !(backup.identity_uid && backup.identity_uid === user.account.facebook_uid) ? user : null;
  }).filter((user): user is PhoneIdentityRow => !!user);
  const blocked = !phone ? 'Choose a phone.'
    : phone.state !== 'device' ? 'Connect this phone first.'
      : phone.connection !== 'usb' ? 'Connect this phone by USB: a restore restarts ADB, which drops Wi-Fi.'
        : phone.health?.root_available === false ? NO_ROOT
          : null;
  // Each row's choices, worked out once per change of the users or picks, not on every redraw:
  // the page behind refreshes every few seconds, and each dropdown mounts all of its options.
  const noFacebookKey = (phone?.last_scan?.users ?? []).filter(user => user.facebook_installed === false).map(user => user.user_id).join(',');
  const userOptions = useMemo(() => {
    const noFacebook = new Set(noFacebookKey ? noFacebookKey.split(',') : []);
    return (users ?? []).map(user => ({
      value: String(user.user_id),
      label: `${userLabel(user)}${user.account ? ` · ${user.account.name}` : user.identity?.uid ? ' · someone logged in' : ' · free'}`
        + (noFacebook.has(String(user.user_id)) ? ' · no Facebook yet' : ''),
    }));
  }, [users, noFacebookKey]);
  const rowOptions = useMemo(() => {
    const count = new Map<string, number>();
    for (const backup of backups) {
      const target = targets[backup.id];
      if (target) count.set(target, (count.get(target) ?? 0) + 1);
    }
    return Object.fromEntries(backups.map(backup => {
      const own = targets[backup.id];
      return [backup.id, userOptions.filter(option => !count.get(option.value) || (option.value === own && count.get(own) === 1))];
    }));
  }, [backups, targets, userOptions]);
  const pick = useCallback((backupId: string, value: string) => setTargets(current => ({ ...current, [backupId]: value })), []);
  const leaveOut = useCallback((backupId: string) => setRemoved(current => new Set([...current, backupId])), []);

  const ready = !blocked && !!users && chosen.length === backups.length && !duplicate && (withAccount.length === 0 || confirmed);

  const start = async () => {
    setStarting(true);
    setError('');
    try {
      const items = backups.map(backup => {
        const user = users!.find(row => String(row.user_id) === targets[backup.id])!;
        // A restore makes no account; add one from the Devices page if the user should be automated.
        return { backup_id: backup.id, user_id: user.user_id, user_serial: user.user_serial!, replace_account: !!user.account && confirmed,
          new_account: null };
      });
      onStarted(serial, await startRestoreMany(serial, items));
    } catch (reason) {
      setError(errorText(reason, 'Could not start the restores'));
    } finally {
      setStarting(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title={`Restore ${backups.length} backup${backups.length === 1 ? '' : 's'}`} className="max-w-2xl"
    description="Each backup goes into its own Android user, one after another."
    footer={<>
      <Button variant="ghost" onClick={onClose} disabled={starting}>Cancel</Button>
      <Button variant="danger" onClick={() => void start()} loading={starting} disabled={!ready} title={blocked ?? undefined}>
        <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />Restore {backups.length}</Button>
    </>}>
    <div className="space-y-4 text-xs">
      <Field label="Phone">
        <Select value={serial} onValueChange={setSerial} ariaLabel="Phone" contentClassName="z-[400]"
          options={phoneOptions(phones)} />
      </Field>
      {blocked && phone && <Alert variant="warning">{blocked}</Alert>}
      {!users && !error && serial && <Spinner label="Loading users" />}
      {users && <div className="max-h-80 overflow-y-auto rounded-panel border border-border">
        <table className="w-full text-left">
          <thead className="bg-zinc-900 text-[11px] text-zinc-500">
            <tr><th className="px-3 py-2 font-medium">Backup</th><th className="px-3 py-2 font-medium">Into Android user</th><th className="w-8 px-1 py-2" /></tr>
          </thead>
          <tbody>
            {backups.map(backup => <RestoreTargetRow key={backup.id} backup={backup} value={targets[backup.id] ?? ''}
              options={rowOptions[backup.id]} onPick={pick} onLeaveOut={leaveOut} only={backups.length === 1} />)}
          </tbody>
        </table>
      </div>}
      {users && chosen.length < backups.length && <div className="flex flex-wrap items-center gap-2 text-zinc-500">
        <p className="flex-1">{users.filter(user => !user.account && !user.identity?.uid).length < backups.length
          ? 'Not enough free users on this phone: choose a user for each backup, leave some out, or create users on the Devices page.'
          : 'Choose a user for each backup, or leave some out.'}</p>
        {unassigned.length < backups.length && <Button size="sm" variant="outline" onClick={() => remove(unassigned)}>
          <X className="mr-1.5 h-3.5 w-3.5" />Leave out the {unassigned.length} without a user</Button>}
      </div>}
      {removed.size > 0 && <p className="text-[11px] text-zinc-500">
        {picked.length - backups.length} left out of this restore.{' '}
        <button type="button" className="text-blue-300 underline-offset-2 hover:underline" onClick={() => {
          // Their users may have gone to other backups meanwhile: they come back without one.
          setTargets(current => ({ ...current, ...Object.fromEntries([...removed].map(id => [id, ''])) }));
          setRemoved(new Set());
        }}>Put them back</button></p>}
      <ul className="list-disc space-y-1 pl-4 text-zinc-400">
        <li>Each user’s current Facebook data is saved first as a “Before restore” backup, and put back if its restore fails.</li>
        <li>A user without Facebook gets it installed from the copy on the phone, and a user that never finished Android’s setup is marked set up, before its backup is written.</li>
        <li>While the restores run, every account on this phone is offline. They carry on if you close this screen.</li>
        <li>Facebook is not opened and nothing logs in.</li>
      </ul>
      {withAccount.length > 0 && <Alert variant="warning">
        <p className="font-medium">{withAccount.length === 1 ? 'One account will be replaced' : `${withAccount.length} accounts will be replaced`}</p>
        <p className="mt-1">{withAccount.map(user => user.account!.name).join(', ')}</p>
        <p className="mt-2">{withAccount.length === 1 ? 'This account is' : 'These accounts are'} removed from Accounts after the restore, and
          {withAccount.length === 1 ? ' its proxy is' : ' their proxies are'} freed. {withAccount.length === 1 ? 'Its' : 'Each one’s'} Facebook login
          is kept in the “Before restore” backup, so you can restore it later as a new account.</p>
        <label className="mt-2 flex items-center gap-2 text-zinc-200">
          <Checkbox checked={confirmed} onCheckedChange={setConfirmed} ariaLabel="Confirm removing the accounts" />
          I understand. Remove {withAccount.length === 1 ? 'it' : 'them'} and keep {withAccount.length === 1 ? 'it' : 'them'} only as {withAccount.length === 1 ? 'a backup' : 'backups'}
        </label>
      </Alert>}
      {error && <Alert variant="warning">{error}</Alert>}
    </div>
  </Dialog>;
}

/** One backup of a restore into many users; drawn again only when its own pick or choices change. */
const RestoreTargetRow = memo(function RestoreTargetRow({ backup, value, options, onPick, onLeaveOut, only }: {
  backup: OwnBackup; value: string; options: SelectOption[]; onPick: (backupId: string, value: string) => void;
  onLeaveOut: (backupId: string) => void; only: boolean;
}) {
  return <tr className="border-t border-zinc-800/70 align-middle">
    <td className="px-3 py-2">
      <p className="break-all text-zinc-100">{backup.profile_name ?? backup.identity_name ?? backup.filename}</p>
      <p className="text-[11px] text-zinc-500">{backup.filename}{backup.in_use?.account ? ` · now ${backup.in_use.account.name}` : ''}</p>
    </td>
    <td className="w-72 px-3 py-2">
      <Select value={value} ariaLabel={`Android user for ${backup.filename}`} contentClassName="z-[400]" placeholder="Choose a user"
        onValueChange={next => onPick(backup.id, next)} options={options} />
    </td>
    <td className="px-1 py-2 text-right">
      <Button size="sm" variant="ghost" disabled={only} onClick={() => onLeaveOut(backup.id)}
        title="Leave this backup out of the restore" aria-label={`Leave out ${backup.filename}`}>
        <X className="h-3.5 w-3.5" /></Button>
    </td>
  </tr>;
});

/** Choose a phone and user for a backup, see what the restore will do, and start it. */
const KIND: Record<OwnBackup['kind'], string> = { backup: 'Backup', before_restore: 'Before restore', imported: 'Imported' };

type BackupGroup = { key: string; uid: string | null; name: string | null; backups: OwnBackup[] };
/** The Identities tab's filters, read from who uses each identity's newest backup. */
type RestoreFilter = IdentityFilter | 'pc_account' | 'phone_account';
const RESTORE_FILTERS: { value: RestoreFilter; label: string; test: (group: BackupGroup) => boolean }[] = [
  { value: 'all', label: 'All', test: () => true },
  { value: 'in_use', label: 'In use', test: group => !!group.backups[0]?.in_use },
  { value: 'with_account', label: 'Has an account', test: group => !!group.backups[0]?.in_use?.account },
  { value: 'pc_account', label: 'Account on the PC', test: group => !!group.backups[0]?.in_use?.account && group.backups[0].in_use.surface === 'pc' },
  { value: 'phone_account', label: 'Account on a phone', test: group => !!group.backups[0]?.in_use?.account && group.backups[0].in_use.surface === 'phone' },
  { value: 'on_phone_no_account', label: 'On a phone, no account', test: group => !!group.backups[0]?.in_use && !group.backups[0].in_use.account },
  { value: 'unused', label: 'Unused', test: group => isUnused(bestBackup(group)) },
];

/** One row per identity with its backups, newest first. Backups with no known identity are listed by file. */
function groupBackups(backups: OwnBackup[]): BackupGroup[] {
  const byKey = new Map<string, BackupGroup>();
  for (const backup of backups) {
    const key = backup.identity_uid ?? `file:${backup.id}`;
    const group = byKey.get(key) ?? { key, uid: backup.identity_uid, name: backup.identity_name ?? backup.profile_name, backups: [] };
    group.name = group.name ?? backup.identity_name ?? backup.profile_name;
    group.backups.push(backup);
    byKey.set(key, group);
  }
  for (const group of byKey.values()) group.backups.sort((a, b) => b.created - a.created);
  return [...byKey.values()].sort((a, b) => (a.name ?? '~').localeCompare(b.name ?? '~') || a.key.localeCompare(b.key));
}

/** The backup an identity is restored from: its newest real backup, before any "Before restore" copy. */
function bestBackup(group: BackupGroup): OwnBackup {
  return group.backups.find(backup => backup.kind !== 'before_restore') ?? group.backups[0];
}

/** From the Android users tab: restore into every ticked user, one after another. Each user gets an
 * identity of its own; unused identities are filled in to start with, and any can be changed. */
function RestoreUsersDialog({ phone, users, phoneUsers, onClose, onStarted }: {
  phone: AndroidDevice; users: PhoneIdentityRow[]; phoneUsers: PhoneIdentityRow[];
  onClose: () => void; onStarted: (status: RestoreManyStatus) => void;
}) {
  const [backups, setBackups] = useState<OwnBackup[] | null>(null);
  // Users taken out of this run.
  const [removed, setRemoved] = useState<Set<number>>(new Set());
  const rows = users.filter(user => !removed.has(user.user_id));
  // Identity (group key) chosen for each user.
  const [targets, setTargets] = useState<Record<number, string>>({});
  const [unlink, setUnlink] = useState(false);
  const [elsewhereOk, setElsewhereOk] = useState(false);
  const [error, setError] = useState('');
  const [starting, setStarting] = useState(false);

  useEffect(() => {
    let current = true;
    fetchOwnBackups().then(found => { if (current) setBackups(found); })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load backups')); });
    return () => { current = false; };
  }, []);

  const groups = useMemo(() => groupBackups(backups ?? []), [backups]);
  const groupByKey = useMemo(() => new Map(groups.map(group => [group.key, group])), [groups]);
  // One identity per phone: an identity on a user this run doesn't overwrite is not offered.
  // The page behind redraws every few seconds with new arrays: work from the users' IDs.
  const tickedKey = users.map(user => user.user_id).join(',');
  const offered = useMemo(() => {
    const ticked = new Set(tickedKey.split(',').map(Number));
    const heldElsewhere = new Set(phoneUsers.filter(user => !ticked.has(user.user_id))
      .flatMap(user => [user.identity?.uid, user.account?.facebook_uid]).filter((uid): uid is string => !!uid));
    return groups.filter(group => !group.uid || !heldElsewhere.has(group.uid));
  }, [groups, phoneUsers, tickedKey]);
  const hiddenCount = groups.length - offered.length;

  // To start with, each user gets an identity nobody uses, in name order.
  const fill = (only: PhoneIdentityRow[], current: Record<number, string>) => {
    const taken = new Set(Object.values(current).filter(Boolean));
    const free = offered.filter(group => !!group.uid && isUnused(bestBackup(group)) && !taken.has(group.key));
    const next = { ...current };
    for (const user of only) if (!next[user.user_id]) { const group = free.shift(); if (group) next[user.user_id] = group.key; }
    return next;
  };
  useEffect(() => { if (backups) setTargets(current => fill(users, current)); }, [backups]); // eslint-disable-line react-hooks/exhaustive-deps

  const groupOf = (userId: number) => groupByKey.get(targets[userId]) ?? null;
  const missing = rows.filter(user => !groupOf(user.user_id));
  const withAccount = rows.filter(user => !!user.account && groupOf(user.user_id)?.uid !== user.account.facebook_uid);
  // Identities in use on the PC or another phone: restoring them here as well needs a yes.
  const elsewhere = rows.filter(user => {
    const group = groupOf(user.user_id);
    const use = group ? bestBackup(group).in_use : null;
    return !!use && group?.uid !== user.identity?.uid && use.account?.profile_id !== user.account?.profile_id;
  });
  const blocked = phone.state !== 'device' ? 'Connect this phone first.'
    : phone.connection !== 'usb' ? 'Connect this phone by USB: a restore restarts ADB, which drops Wi-Fi.'
      : phone.health?.root_available === false ? NO_ROOT : null;
  const ready = !blocked && !!backups && rows.length > 0 && missing.length === 0
    && (withAccount.length === 0 || unlink) && (elsewhere.length === 0 || elsewhereOk);

  const start = async () => {
    setStarting(true);
    setError('');
    try {
      const items = rows.map(user => ({
        backup_id: bestBackup(groupOf(user.user_id)!).id, user_id: user.user_id, user_serial: user.user_serial!,
        replace_account: !!user.account && unlink, new_account: null,
      }));
      onStarted(await startRestoreMany(phone.serial, items));
    } catch (reason) {
      setError(errorText(reason, 'Could not start the restores'));
    } finally {
      setStarting(false);
    }
  };

  // Each row's choices, worked out only when the identities or picks change, not on every redraw.
  const groupOptions = useMemo(() => offered.map(group => {
    const backup = bestBackup(group);
    const use = backup.in_use;
    const pages = adminOf(backup);
    return {
      value: group.key,
      label: `${group.name ?? (group.uid ? 'Name unknown' : group.backups[0].filename)}${group.uid ? ` · ${group.uid}` : ''}`
        + (use ? ` · ${use.account ? `${use.account.name}, ` : ''}${use.where ?? 'in use'}` : pages ? '' : ' · unused')
        + (pages ? ` · ${pages}` : ''),
    };
  }), [offered]);
  const rowsKey = rows.map(user => user.user_id).join(',');
  const rowOptions = useMemo(() => {
    const ids = rowsKey ? rowsKey.split(',').map(Number) : [];
    const count = new Map<string, number>();
    for (const id of ids) if (targets[id]) count.set(targets[id], (count.get(targets[id]) ?? 0) + 1);
    return Object.fromEntries(ids.map(id => [id, groupOptions.filter(option =>
      !count.get(option.value) || (option.value === targets[id] && count.get(option.value) === 1))]));
  }, [rowsKey, targets, groupOptions]);
  const pick = useCallback((userId: number, value: string) => setTargets(current => ({ ...current, [userId]: value })), []);
  const leaveOut = useCallback((userId: number) => {
    setRemoved(current => new Set(current).add(userId));
    setTargets(current => ({ ...current, [userId]: '' }));
  }, []);

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} className="max-w-3xl"
    title={`Restore into ${rows.length} user${rows.length === 1 ? '' : 's'} on ${phone.label}`}
    description="Choose an identity for each user. Its newest backup is written into that user, one user after another."
    footer={<>
      <Button variant="ghost" onClick={onClose} disabled={starting}>Cancel</Button>
      <Button variant="danger" onClick={() => void start()} loading={starting} disabled={!ready} title={blocked ?? undefined}>
        <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />Restore {rows.length}</Button>
    </>}>
    <div className="space-y-4 text-xs">
      {blocked && <Alert variant="warning">{blocked}</Alert>}
      {!backups && !error && <Spinner label="Loading backups" />}
      {backups && groups.length === 0 && <p className="text-zinc-500">No Phone Manager backups yet. Back up a user or import an accounts ZIP first.</p>}
      {backups && groups.length > 0 && <div className="max-h-80 overflow-y-auto rounded-panel border border-border">
        <table className="w-full text-left">
          <thead className="bg-zinc-900 text-[11px] text-zinc-500">
            <tr><th className="px-3 py-2 font-medium">Android user</th><th className="px-3 py-2 font-medium">Identity to restore</th><th className="w-8 px-1 py-2" /></tr>
          </thead>
          <tbody>
            {rows.map(user => <RestoreUserRow key={user.user_id} user={user} value={targets[user.user_id] ?? ''}
              options={rowOptions[user.user_id] ?? []} onPick={pick} onLeaveOut={leaveOut} only={rows.length === 1} />)}
          </tbody>
        </table>
      </div>}
      {backups && missing.length > 0 && <div className="flex flex-wrap items-center gap-2 text-zinc-500">
        <p className="flex-1">{missing.length} user{missing.length === 1 ? ' has' : 's have'} no identity chosen.</p>
        <Button size="sm" variant="outline" onClick={() => setTargets(current => fill(missing, current))}>Fill with unused identities</Button>
        {missing.length < rows.length && <Button size="sm" variant="outline"
          onClick={() => setRemoved(current => new Set([...current, ...missing.map(user => user.user_id)]))}>
          <X className="mr-1.5 h-3.5 w-3.5" />Leave them out</Button>}
      </div>}
      {removed.size > 0 && <p className="text-[11px] text-zinc-500">
        {removed.size} user{removed.size === 1 ? '' : 's'} left out.{' '}
        <button type="button" className="text-blue-300 underline-offset-2 hover:underline" onClick={() => setRemoved(new Set())}>Put them back</button></p>}
      {hiddenCount > 0 && <p className="text-[11px] text-zinc-500">
        {hiddenCount} identit{hiddenCount === 1 ? 'y is' : 'ies are'} not listed: already on another user of this phone.</p>}
      <ul className="list-disc space-y-1 pl-4 text-zinc-400">
        <li>Each user’s current Facebook data is saved first as a “Before restore” backup, and put back if its restore fails.</li>
        <li>While the restores run, every account on this phone is offline. They carry on if you close this screen.</li>
        <li>Facebook is not opened and nothing logs in.</li>
      </ul>
      {withAccount.length > 0 && <Alert variant="warning">
        <p className="font-medium">{withAccount.length === 1 ? 'One account will be replaced' : `${withAccount.length} accounts will be replaced`}</p>
        <p className="mt-1">{withAccount.map(user => user.account!.name).join(', ')}</p>
        <p className="mt-2">{withAccount.length === 1 ? 'This account is' : 'These accounts are'} removed from Accounts after the restore, and
          {withAccount.length === 1 ? ' its proxy is' : ' their proxies are'} freed. {withAccount.length === 1 ? 'Its' : 'Each one’s'} Facebook login
          is kept in the “Before restore” backup, so you can restore it later as a new account.</p>
        <label className="mt-2 flex items-center gap-2 text-zinc-200">
          <Checkbox checked={unlink} onCheckedChange={setUnlink} ariaLabel="Confirm removing the accounts" />
          I understand. Remove {withAccount.length === 1 ? 'it' : 'them'} and keep {withAccount.length === 1 ? 'it' : 'them'} only as {withAccount.length === 1 ? 'a backup' : 'backups'}
        </label>
      </Alert>}
      {elsewhere.length > 0 && <Alert variant="warning">
        <p>{elsewhere.length === 1 ? 'One chosen identity is' : `${elsewhere.length} chosen identities are`} already used elsewhere:{' '}
          {elsewhere.map(user => { const use = bestBackup(groupOf(user.user_id)!).in_use!; return `${groupOf(user.user_id)!.name ?? 'Name unknown'} (${use.account?.name ?? use.where ?? 'in use'})`; }).join(', ')}.
          Two devices logged in as one Facebook account can get it checkpointed.</p>
        <label className="mt-2 flex items-center gap-2 text-zinc-200">
          <Checkbox checked={elsewhereOk} onCheckedChange={setElsewhereOk} ariaLabel="Restore them here as well" />
          Restore {elsewhere.length === 1 ? 'it' : 'them'} here as well
        </label>
      </Alert>}
      {error && <Alert variant="warning">{error}</Alert>}
    </div>
  </Dialog>;
}

/** One Android user of a restore into many users; drawn again only when its own pick or choices change. */
const RestoreUserRow = memo(function RestoreUserRow({ user, value, options, onPick, onLeaveOut, only }: {
  user: PhoneIdentityRow; value: string; options: SelectOption[]; onPick: (userId: number, value: string) => void;
  onLeaveOut: (userId: number) => void; only: boolean;
}) {
  return <tr className="border-t border-zinc-800/70 align-middle">
    <td className="px-3 py-2">
      <p className="text-zinc-100">{userLabel(user)} · User {user.user_id}</p>
      <p className="text-[11px] text-zinc-500">{user.account ? `Account ${user.account.name}`
        : user.identity?.uid ? `Now ${user.identity.name || user.identity.uid}` : 'Free'}</p>
    </td>
    <td className="w-[26rem] px-3 py-2">
      <Select value={value} ariaLabel={`Identity for user ${user.user_id}`} contentClassName="z-[400]"
        placeholder="Choose an identity" onValueChange={next => onPick(user.user_id, next)} options={options} />
    </td>
    <td className="px-1 py-2 text-right">
      <Button size="sm" variant="ghost" disabled={only} aria-label={`Leave out user ${user.user_id}`}
        title="Leave this user out of the restore" onClick={() => onLeaveOut(user.user_id)}>
        <X className="h-3.5 w-3.5" /></Button>
    </td>
  </tr>;
});

/** From the Android users tab: pick an identity, then one of its backups, and write it into this
 * user. Whatever the user holds is overwritten (saved first as a "Before restore" backup). */
function RestoreIntoUserDialog({ phone, user, onPhone, onClose, onStarted }: {
  phone: AndroidDevice; user: PhoneIdentityRow; onClose: () => void; onStarted: () => void;
  /** Identities already on a user of this phone (UID → user): left out, except this user's own. */
  onPhone: Map<string, string>;
}) {
  const { showToast } = useAppDialog();
  const [backups, setBackups] = useState<OwnBackup[] | null>(null);
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState<RestoreFilter>('all');
  const [uid, setUid] = useState('');
  const [backupId, setBackupId] = useState('');
  const [preview, setPreview] = useState<RestorePreview | null>(null);
  const [unlink, setUnlink] = useState(false);
  const [elsewhereOk, setElsewhereOk] = useState(false);
  const [error, setError] = useState('');
  const [starting, setStarting] = useState(false);
  const label = userLabel(user);

  useEffect(() => {
    let current = true;
    fetchOwnBackups().then(found => { if (current) setBackups(found); })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load backups')); });
    return () => { current = false; };
  }, []);

  const groups = useMemo(() => groupBackups(backups ?? []), [backups]);
  // One identity per phone: identities on another user of this phone are not offered.
  const ownUids = new Set([user.identity?.uid, user.account?.facebook_uid].filter(Boolean));
  const elsewhereOnPhone = useMemo(() => groups.filter(group => !!group.uid && onPhone.has(group.uid) && !ownUids.has(group.uid)),
    [groups, onPhone, user]); // eslint-disable-line react-hooks/exhaustive-deps
  const offered = useMemo(() => {
    const hidden = new Set(elsewhereOnPhone.map(group => group.key));
    return groups.filter(group => !hidden.has(group.key));
  }, [groups, elsewhereOnPhone]);
  const shown = useMemo(() => {
    const needle = search.trim().toLowerCase();
    const test = RESTORE_FILTERS.find(item => item.value === filter)!.test;
    return offered.filter(group => test(group) && (!needle || [group.name, group.uid, group.backups[0]?.in_use?.account?.name, group.backups[0]?.filename]
      .some(value => value?.toLowerCase().includes(needle))));
  }, [offered, search, filter]);
  const counts = useMemo(() => Object.fromEntries(RESTORE_FILTERS.map(item =>
    [item.value, offered.filter(item.test).length])) as Record<RestoreFilter, number>, [offered]);
  const filterLabel = RESTORE_FILTERS.find(item => item.value === filter)!.label;
  const chosen = groups.find(group => group.key === uid) ?? null;

  const choose = (key: string) => {
    const group = groups.find(item => item.key === key);
    setUid(key);
    setElsewhereOk(false);
    setBackupId(group ? bestBackup(group).id : '');
  };

  useEffect(() => {
    setPreview(null); setUnlink(false);
    if (!backupId) return;
    let current = true;
    fetchRestorePreview(phone.serial, user.user_id, 'phone_manager', backupId)
      .then(result => { if (current) { setPreview(result); setError(''); } })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not check the restore')); });
    return () => { current = false; };
  }, [phone.serial, user.user_id, backupId]);

  const inUse = chosen?.backups[0]?.in_use ?? null;
  const onThisUser = !!chosen?.uid && user.identity?.uid === chosen.uid;
  const sameAccount = !!inUse?.account && inUse.account.profile_id === user.account?.profile_id;
  const elsewhere = !!inUse && !onThisUser && !sameAccount;
  const blocked = phone.state !== 'device' ? 'Connect this phone first.'
    : phone.connection !== 'usb' ? 'Connect this phone by USB: a restore restarts ADB, which drops Wi-Fi.'
      : phone.health?.root_available === false ? NO_ROOT : null;
  const duplicate = preview?.duplicate_refusal ?? null;
  const ready = !!preview && !blocked && !duplicate && (!preview.detaches_account || unlink) && (!elsewhere || elsewhereOk);
  const current = user.identity?.uid ? `${user.identity.name || 'Name unknown'} (UID ${user.identity.uid})` : null;

  const start = async () => {
    if (!preview) return;
    setStarting(true);
    try {
      await startRestore(phone.serial, preview.user_id, preview.user_serial, 'phone_manager', backupId, preview.detaches_account && unlink,
        null);
      showToast(`Restoring into ${label}`, 'info');
      onStarted();
    } catch (reason) {
      setError(errorText(reason, 'Could not start the restore'));
    } finally {
      setStarting(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title={`Restore into ${label}`} className="max-w-2xl"
    description={`${phone.label} · user ${user.user_id}${user.account ? ` · account ${user.account.name}` : ''}`}
    footer={<>
      <Button variant="ghost" onClick={onClose} disabled={starting}>Cancel</Button>
      <Button variant="danger" onClick={() => void start()} loading={starting} disabled={!ready} title={blocked ?? undefined}>
        <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />{current || user.account ? 'Overwrite and restore' : 'Restore'}</Button>
    </>}>
    <div className="space-y-3 text-xs">
      {blocked && <Alert variant="warning">{blocked}</Alert>}
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1"><Input value={search} onChange={event => setSearch(event.target.value)}
          placeholder="Search by name, UID or account" aria-label="Search identities" autoFocus /></div>
        <Select className="w-56 shrink-0" value={filter} onValueChange={value => setFilter(value as RestoreFilter)}
          ariaLabel="Filter identities" contentClassName="z-[400]"
          options={RESTORE_FILTERS.map(item => ({ value: item.value, label: `${item.label} (${counts[item.value] ?? 0})` }))} />
      </div>
      {!backups && !error && <Spinner label="Loading backups" />}
      {backups && groups.length === 0 && <p className="text-zinc-500">No Phone Manager backups yet. Back up a user or import an accounts ZIP first.</p>}
      {groups.length > 0 && <div className="max-h-64 overflow-y-auto rounded-panel border border-border" role="listbox" aria-label="Identity">
        {shown.map(group => {
          const use = group.backups[0]?.in_use;
          const pages = adminOf(bestBackup(group));
          const here = !!group.uid && user.identity?.uid === group.uid;
          return <button key={group.key} type="button" role="option" aria-selected={uid === group.key} onClick={() => choose(group.key)}
            className={`flex w-full items-center gap-3 border-b border-zinc-800/70 px-3 py-2 text-left last:border-b-0 hover:bg-zinc-800/60 ${uid === group.key ? 'bg-blue-500/15' : ''}`}>
            <div className="min-w-0 flex-1">
              <p className="truncate font-medium text-zinc-100">{group.name ?? (group.uid ? 'Name unknown' : group.backups[0].filename)}</p>
              <p className="truncate text-[11px] text-zinc-500">{group.uid ? `UID ${group.uid}` : 'Identity not known'} · {group.backups.length} backup{group.backups.length === 1 ? '' : 's'}</p>
            </div>
            <span className="shrink-0 text-right text-[11px]">
              {here ? <Badge variant="info">On this user</Badge>
                : use ? <span className="text-amber-300">{use.account ? `${use.account.name} · ` : ''}{use.where ?? 'In use'}</span>
                  : <span className="text-zinc-500">No account</span>}
              {pages && <span className="block max-w-56 truncate text-amber-200/90" title={pages}>{pages}</span>}
            </span>
          </button>;
        })}
        {shown.length === 0 && <p className="px-3 py-2 text-zinc-500">
          No identities match{search.trim() ? ` “${search.trim()}”` : ''}{filter === 'all' ? '' : ` in “${filterLabel}”`}.</p>}
      </div>}
      {elsewhereOnPhone.length > 0 && <p className="text-[11px] text-zinc-500"
        title={elsewhereOnPhone.map(group => `${group.name ?? `UID ${group.uid}`} · ${onPhone.get(group.uid!)}`).join('\n')}>
        {elsewhereOnPhone.length} identit{elsewhereOnPhone.length === 1 ? 'y is' : 'ies are'} not listed: already on another user of this phone.</p>}
      {chosen && chosen.backups.length > 1 && <Field label="Backup">
        <Select value={backupId} onValueChange={setBackupId} ariaLabel="Backup" contentClassName="z-[400]"
          options={chosen.backups.map(backup => ({
            value: backup.id,
            label: `${fromUnix(backup.created)} · ${KIND[backup.kind]} · ${formatSize(backup.size)}${backup.phone_label ? ` · from ${backup.phone_label}` : ''}`,
          }))} />
      </Field>}
      {preview && <>
        <Alert variant={current || user.account ? 'warning' : 'info'}>
          {current
            ? <>Overwrites {label}: its Facebook data, now {current}, is replaced by {chosen?.name ?? 'this identity'}.</>
            : <>Writes {chosen?.name ?? 'this backup'} into {label}, replacing any Facebook data there.</>}
          {' '}The current data is saved first as a “Before restore” backup and put back automatically if the restore fails.
          Every account on this phone goes offline while it runs. Facebook is not opened.
        </Alert>
        {facebookInScan(phone, user.user_id) === false && <Alert variant="info">
          Facebook isn’t installed for this user yet. It is installed from the copy on the phone, and Android’s setup is marked done, first.
        </Alert>}
        {preview.detaches_account && preview.account && <Alert variant="warning">
          <p>{label} holds the account <strong>{preview.account.name}</strong>, a different Facebook account. After the restore,
            {' '}{preview.account.name} is removed from Accounts and its proxy is freed. Its Facebook login is kept in the “Before restore” backup.</p>
          <label className="mt-2 flex items-center gap-2 text-zinc-200">
            <Checkbox checked={unlink} onCheckedChange={setUnlink} ariaLabel="Confirm removing the account" />
            Remove {preview.account.name} and overwrite
          </label>
        </Alert>}
        {duplicate && <Alert variant="danger">{duplicate}</Alert>}
        {!duplicate && elsewhere && inUse && <Alert variant="warning">
          <p>This identity is already in use{inUse.account ? ` by ${inUse.account.name}` : ''}{inUse.where ? ` on ${inUse.where}` : ''}. Two devices logged in to the same Facebook account can trigger a checkpoint.</p>
          <label className="mt-2 flex items-center gap-2 text-zinc-200">
            <Checkbox checked={elsewhereOk} onCheckedChange={setElsewhereOk} ariaLabel="Restore it here as well" />
            Restore it here as well
          </label>
        </Alert>}
      </>}
      {error && <Alert variant="warning">{error}</Alert>}
    </div>
  </Dialog>;
}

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
        : phone.health?.root_available === false ? NO_ROOT
          : null;
  const ready = !!preview && !blocked && !preview.duplicate_refusal && (!preview.detaches_account || confirmed);

  const start = async () => {
    if (!preview) return;
    setStarting(true);
    try {
      await startRestore(serial, preview.user_id, preview.user_serial, choice.source, choice.id,
        preview.detaches_account && confirmed,
        null);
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
            options={phoneOptions(phones)} />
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
          {preview.phone_label}, replacing its Facebook data.
        </p>
        {facebookInScan(phone, preview.user_id) === false && <Alert variant="info">
          Facebook isn’t installed for this user yet. It is installed from the copy on the phone, and Android’s setup is marked done, before the backup is written.
        </Alert>}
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
          <p className="mt-1">After a successful restore, {preview.account.name} is removed from Accounts and its proxy is freed. Its Facebook login is kept in the “Before restore” backup.</p>
          <label className="mt-2 flex items-center gap-2 text-zinc-200">
            <Checkbox checked={confirmed} onCheckedChange={setConfirmed} ariaLabel="Confirm removing the account" />
            Remove {preview.account.name} and overwrite
          </label>
        </Alert>}
        {preview.duplicate_refusal && <Alert variant="danger">{preview.duplicate_refusal}</Alert>}
      </>}
      {error && <Alert variant="warning">{error}</Alert>}
    </div>
  </Dialog>;
}

type IdentityFilter = 'in_use' | 'with_account' | 'on_phone_no_account' | 'unused' | 'all';
/** Identities pile up with every ZIP import; the list opens on the ones in use. Nothing is hidden for good. */
const IDENTITY_FILTERS: { value: IdentityFilter; label: string; test: (row: Identity) => boolean }[] = [
  { value: 'in_use', label: 'In use', test: row => row.accounts.length > 0 || row.on_users.length > 0 },
  { value: 'with_account', label: 'Has an account', test: row => row.accounts.length > 0 },
  { value: 'on_phone_no_account', label: 'On a phone, no account', test: row => row.accounts.length === 0 && row.on_users.length > 0 },
  { value: 'unused', label: 'Unused', test: row => row.accounts.length === 0 && row.on_users.length === 0 },
  { value: 'all', label: 'All', test: () => true },
];

/** Phone users still logged in after their account was deleted. */
function LeftoverLogins({ active }: { active: boolean }) {
  const [users, setUsers] = useState<LeftoverLogin[]>([]);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!active) return;
    let current = true;
    let timer: number;
    const poll = async () => {
      try {
        const result = await fetchLeftovers();
        if (current) setUsers(result);
      } catch {
        // Keep the last known list on a transient error.
      } finally {
        if (current) timer = window.setTimeout(poll, 15000);
      }
    };
    void poll();
    return () => { current = false; window.clearTimeout(timer); };
  }, [active]);

  if (users.length === 0) return null;
  return <div className="space-y-2 rounded-panel border border-amber-500/30 bg-amber-500/5 p-3 text-xs">
    <div className="flex flex-wrap items-center gap-3">
      <AlertTriangle className="h-4 w-4 shrink-0 text-amber-300" aria-hidden="true" />
      <p className="min-w-0 flex-1 text-zinc-300">
        {users.length} phone user{users.length === 1 ? ' is' : 's are'} still logged in to Facebook with no account
        (the account was deleted). Nothing manages {users.length === 1 ? 'it' : 'them'}.
      </p>
      <Button size="sm" variant="ghost" onClick={() => setOpen(value => !value)}>{open ? 'Hide' : 'Show'}</Button>
    </div>
    {open && <ol className="max-h-64 space-y-0.5 overflow-y-auto">
      {users.map((user, index) =>
        <li key={`${user.phone}-${user.user_id}`} className="flex flex-wrap items-center gap-2 text-zinc-400">
          <span className="w-8 text-right font-mono text-[11px] text-zinc-500">{index + 1}</span>
          <span className="text-zinc-200">{user.name ?? 'Name unknown'}</span>
          <span className="font-mono text-[11px]">{user.uid}</span>
          <span>· {user.phone} · user {user.user_id}</span>
        </li>)}
    </ol>}
  </div>;
}

/** Facebook identities Phone Manager knows of: who they are, which account is them, where they were seen. */
function IdentitiesSection({ active }: { active: boolean }) {
  const [rows, setRows] = useState<Identity[] | null>(null);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState<IdentityFilter>('in_use');
  const [limit, setLimit] = useState('100');
  const [revealing, setRevealing] = useState<Identity | null>(null);
  const [noting, setNoting] = useState<Identity | null>(null);
  const noteSaved = useCallback((uid: string, notes: string) => setRows(previous => previous && previous.map(row =>
    row.uid === uid ? { ...row, notes } : row)), []);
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
  const counts = useMemo(() => Object.fromEntries(IDENTITY_FILTERS.map(filter =>
    [filter.value, (rows ?? []).filter(filter.test).length])) as Record<IdentityFilter, number>, [rows]);
  // Filtering waits for a pause in typing, so the search box never lags behind the keys.
  const query = useDeferredValue(search);
  const matching = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const test = IDENTITY_FILTERS.find(item => item.value === filter)!.test;
    return (rows ?? []).filter(row => test(row) && (!needle || [row.uid, row.name, row.notes, ...row.accounts.map(account => account.name)]
      .some(value => value?.toLowerCase().includes(needle))));
  }, [rows, query, filter]);
  const shown = useMemo(() => limitRows(matching, limit), [matching, limit]);
  const shownIds = useMemo(() => shown.map(row => row.uid), [shown]);
  const windowRows = useWindowedRows(shownIds, 30);

  return <div className="space-y-3">
    <div className="flex flex-wrap items-center gap-3">
      <div className="min-w-44 max-w-xs flex-1"><Input value={search} onChange={event => setSearch(event.target.value)}
        placeholder="Search by name, UID or account" aria-label="Search identities" /></div>
      <Select className="w-56" value={filter} onValueChange={value => setFilter(value as IdentityFilter)} ariaLabel="Filter identities"
        options={IDENTITY_FILTERS.map(item => ({ value: item.value, label: `${item.label} (${counts[item.value] ?? 0})` }))} />
      <Select className="w-32" value={limit} onValueChange={setLimit} ariaLabel="How many identities to show" options={ROW_LIMITS} />
      {rows && <span className="text-[11px] text-zinc-500">
        {shown.length === rows.length ? rows.length : `${shown.length} of ${rows.length}`} identit{rows.length === 1 ? 'y' : 'ies'}
        {shown.length < matching.length ? ` (${matching.length} match)` : ''}</span>}
      <input ref={picker} type="file" accept=".zip,application/zip" aria-label="Identity export ZIP" hidden
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) void upload(file);
        }} />
      <Button size="sm" variant="outline" onClick={() => picker.current?.click()} loading={uploading}
        disabled={importJob?.state === 'running'} title={IDENTITY_IMPORT_SCOPE}>
        <Upload className="mr-1.5 h-3.5 w-3.5" />{uploading ? 'Uploading ZIP…' : 'Import accounts ZIP'}
      </Button>
    </div>
    {importError && <Alert variant="warning">{importError}</Alert>}
    {importJob && !uploading && <JobList jobs={[importJob]} />}
    <LeftoverLogins active={active} />
    {error && <Alert variant="warning">{error}</Alert>}
    {!rows && !error && <Spinner label="Loading identities" />}
    {rows?.length === 0 && <EmptyState icon={<UserRound className="h-6 w-6" />} title="No identities yet"
      description="Import an identity list or read a user from the Android users tab." />}
    {!!rows?.length && shown.length === 0 && <p className="text-xs text-zinc-500">
      No identities match{search.trim() ? ' this search' : ''} in “{IDENTITY_FILTERS.find(item => item.value === filter)!.label}”.</p>}
    {!!rows?.length && shown.length > 0 && <div className="overflow-x-auto rounded-panel border border-border">
      <table className="w-full min-w-[48rem] text-left text-xs">
        <thead className="bg-zinc-900 text-[11px] text-zinc-500">
          <tr><th className="w-10 px-2 py-2 text-right font-medium">#</th>
            <th className="px-3 py-2 font-medium">Name</th><th className="px-3 py-2 font-medium">UID</th><th className="px-3 py-2 font-medium">Email</th>
            <th className="px-3 py-2 font-medium">Account</th><th className="px-3 py-2 font-medium">Note</th>
            <th className="px-3 py-2 font-medium">Last seen on</th><th className="px-3 py-2 font-medium">Backups</th>
            <th className="px-3 py-2 font-medium">Saved login</th></tr>
        </thead>
        <tbody ref={windowRows.bodyRef}>
          {windowRows.padTop > 0 && <tr aria-hidden="true"><td colSpan={9} style={{ height: windowRows.padTop, padding: 0 }} /></tr>}
          {shown.slice(windowRows.start, windowRows.end).map((row, offset) => <IdentityRow key={row.uid} row={row}
            index={windowRows.start + offset} onReveal={setRevealing} onEditNote={setNoting} rowRef={windowRows.measure(row.uid)} />)}
          {windowRows.padBottom > 0 && <tr aria-hidden="true"><td colSpan={9} style={{ height: windowRows.padBottom, padding: 0 }} /></tr>}
        </tbody>
      </table>
    </div>}
    {revealing && <CredentialsDialog identity={revealing} onClose={() => setRevealing(null)} />}
    {noting && <IdentityNoteDialog identity={noting} onClose={() => setNoting(null)} onSaved={noteSaved} />}
  </div>;
}

/** One row of the identities table; drawn again only when its own identity changes. */
const IdentityRow = memo(function IdentityRow({ row, index, onReveal, onEditNote, rowRef }: {
  row: Identity; index: number; onReveal: (row: Identity) => void; onEditNote: (row: Identity) => void;
  rowRef: (element: HTMLElement | null) => void;
}) {
  return <tr ref={rowRef} className="whitespace-nowrap border-t border-zinc-800/70 align-middle">
    <td className="px-2 py-1 text-right font-mono text-[11px] text-zinc-500">{index + 1}</td>
    <td className="px-3 py-1 font-medium text-zinc-100">{row.name ?? 'Name unknown'}</td>
    <td className="px-3 py-1"><CopyUid uid={row.uid} bare /></td>
    <td className="max-w-64 truncate px-3 py-1 text-zinc-400" title={row.email || undefined}>
      {row.email || <span className="text-zinc-600">—</span>}</td>
    <td className="px-3 py-1 text-zinc-400">
      {row.accounts.length === 0 ? <span className="text-zinc-500">No account</span>
        : row.accounts.map(account => <p key={account.profile_id}>{account.name}{account.detached ? ' · unlinked' : ''}</p>)}
    </td>
    <td className="px-3 py-1">
      <button type="button" onClick={() => onEditNote(row)} title={row.notes ? `${row.notes}\n\nClick to edit the note` : 'Write a note about this account'}
        className={`flex max-w-56 items-center gap-1 rounded text-left ${row.notes ? 'text-amber-200/90 hover:text-amber-100' : 'text-zinc-600 hover:text-zinc-300'}`}>
        <StickyNote className="h-3 w-3 shrink-0" aria-hidden="true" /><span className="truncate">{row.notes || 'Add note'}</span></button>
    </td>
    <td className="px-3 py-1 text-zinc-400">
      {row.on_users.length === 0 ? <span className="text-zinc-500">Not on a phone</span>
        : row.on_users.map(user => <p key={`${user.phone}-${user.user_id}`}>{user.phone} · user {user.user_id}
          <span className="text-[11px] text-zinc-500"> · {fromUnix(user.at)}</span></p>)}
    </td>
    <td className="px-3 py-1 text-zinc-400">{row.backups}</td>
    <td className="px-3 py-1">
      {row.has_password || row.has_2fa
        ? <Button size="sm" variant="ghost" className="min-h-6 px-2 py-0" onClick={() => onReveal(row)}><Eye className="mr-1.5 h-3.5 w-3.5" />Show</Button>
        : <span className="text-zinc-500">None saved</span>}
    </td>
  </tr>;
});

/** Fetches one identity's saved login only when opened; nothing is kept after it closes. */
