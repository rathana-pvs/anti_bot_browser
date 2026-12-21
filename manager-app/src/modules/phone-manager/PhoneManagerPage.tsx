import { DragEvent, ReactNode, memo, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { setVisibleInterval } from '../../services/visibleInterval';
import { phoneOptions } from '../../utils/phoneOptions';
import { watchDatabase } from '../../services/databaseEvents';
import { setIds, useRangeSelect } from '../../hooks/useRangeSelect';
import { AlertTriangle, Archive, ArchiveRestore, Flag, Monitor, StickyNote, ArrowDown, ArrowUp, ArrowUpDown, ChevronRight, Clock, Copy, Download, Eraser, Loader2, Eye, FolderOpen, Lock, MoreHorizontal, RefreshCw, ScanSearch, Smartphone, Square, Trash2, Upload, Usb, UserRound, Wifi, X } from 'lucide-react';
import { AndroidDevice, DeviceListResponse } from '../../types/device';
import { RunningUsers, fetchDevices, fetchRunningUsers, scanDevice, stopAllUsers } from '../../services/devices';
import {
  AccountChange, BackupSource, CaptureResult, LibraryListing, ReadResult, LibraryStatus, MaintenanceJob, OwnBackup, PhoneIdentities, PhoneIdentityRow,
  PhoneReservation, RecordedIdentity, RestorePreview, RestoreResult, clearInterruptedReservation, deleteOwnBackups, fetchJobs, fetchLibrary,
  fetchLibraryStatus, fetchOwnBackups, fetchPhoneIdentities, fetchReservations, fetchRestorePreview, setLibraryLocation,
  BackupFolder, createBackupFolder, renameBackupFolder, deleteBackupFolder,
  fetchLeftovers, fetchIdentityLibrary, LibraryIdentity, LibraryListingResult, setIdentityAttention, moveIdentities,
  useOriginalBackup, deleteIdentities, deleteHiddenCopies, ExportColumn, fetchExportColumns, exportIdentitiesText,
  exportIdentitiesZip, fetchLibraryExport, LibraryExportRun, LeftoverLogin, fetchLatestIdentityImport, IdentityImportResult, importIdentityZip, startCapture, startRead, startReadAll, fetchReadAll, ReadAllStatus, AllOperation, AllPlan, fetchAllPlan, startBackupAll, startCleanAll, startRestore, startRestoreMany, fetchRestoreMany, RestoreManyStatus,
} from '../../services/phoneManager';
import { Alert } from '../../components/ui/Alert';
import type { ActionMenuItem } from '../../components/ui/ActionMenu';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Checkbox } from '../../components/ui/Checkbox';
import { useContextMenu } from '../../components/ui/ContextMenu';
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
import { LIBRARY_DRAG_TYPE, LIBRARY_PLACES, LibrarySidebar, type LibraryFolder, type LibraryFolderCounts,
  type LibraryPlace, type LibraryStatuses } from './LibrarySidebar';
import { ScrollParentContext, useWindowedRows } from './useWindowedRows';
import { pickFolder } from '../../services/pageInfo';
import { isDesktopApp } from '../../services/desktopEnvironment';
import { writeHostClipboardText } from '../../services/clipboard';

type Section = 'devices' | 'users' | 'library' | 'pixel_images';

const SECTIONS = [
  { value: 'devices' as const, label: 'Devices' },
  { value: 'users' as const, label: 'Android users' },
  { value: 'library' as const, label: 'Library' },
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

const NO_ROOT = 'Manager can’t get root on this phone right now, which Read, Backup and Restore need. On LineageOS, turn on '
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
  // The Library holds a long list: once opened it stays loaded while another tab is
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
      setLoadError(errorText(error, 'Could not load Manager'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { if (active) void load(); }, [active, load]);

  return <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
    <header className="flex flex-wrap items-center gap-3 border-b border-border px-5 py-3">
      <h1 className="text-sm font-semibold text-zinc-100">Manager</h1>
      <Tabs value={section} options={SECTIONS} onValueChange={setSection} ariaLabel="Manager sections" />
      <div className="flex-1" />
      <Button size="sm" variant="outline" onClick={() => void load()} loading={loading}>
        <RefreshCw className="mr-1.5 h-3.5 w-3.5" />Refresh
      </Button>
    </header>
    {loadError && <div className="px-5 pt-4"><Alert variant="warning">{loadError}</Alert></div>}
    <div className="relative min-h-0 flex-1">
      <SectionPane shown={section !== 'library'}>
        {!phones && !loadError && <Spinner label="Loading phones" />}
        {phones && section === 'devices' && <DevicesSection phones={phones} reservations={reservations} onChanged={load}
          onOpenUsers={serial => { setUsersPhone(serial); setSection('users'); }} />}
        {phones && section === 'users' && <UsersSection phones={phones.devices} library={library} serial={usersPhone}
          onSerial={setUsersPhone} onOpenBackups={() => setSection('library')} onPhoneChanged={load} />}
        {section === 'pixel_images' && phones && <PixelImagesSection phones={phones.devices} refreshKey={imageRefresh} />}
      </SectionPane>
      {opened.has('library') && <SectionPane shown={section === 'library'}>
        <div className="space-y-6">
          <LibrarySection phones={phones?.devices ?? []} onRestore={setRestoring} visible={active && section === 'library'} />
          {library && <HybridLibrarySection status={library} onStatus={setLibrary} onRestore={setRestoring}
            visible={active && section === 'library'} />}
        </div>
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
    const stopPolling = setVisibleInterval(() => void loadJobs(), 2000);
    return () => { stopPolling(); void onPhoneChanged(); setSettled(count => count + 1); };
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
    const stopPolling = setVisibleInterval(() => {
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
    return () => stopPolling();
  }, [phone?.serial, readAll?.running, onPhoneChanged, showAlert, showToast]);

  // Restoring several backups runs on the backend too: its queue shows which users wait.
  const [restoreMany, setRestoreMany] = useState<RestoreManyStatus | null>(null);
  useEffect(() => {
    if (!phone) return;
    let current = true;
    const check = () => fetchRestoreMany(phone.serial).then(found => { if (current) setRestoreMany(found); }).catch(() => undefined);
    void check();
    const stopPolling = setVisibleInterval(() => void check(), restoreMany?.running ? 2000 : 15000);
    return () => { current = false; stopPolling(); };
  }, [phone?.serial, restoreMany?.running]);
  useEffect(() => { if (restoreMany && !restoreMany.running) setSettled(count => count + 1); }, [restoreMany?.running]);

  // A run over many users starts its jobs one after another on the backend, sometimes with no job
  // running between two of them: follow the job list for the whole run, and reload it once the run
  // (or anything else) settles, so each row shows its newest job and not an older failure.
  const queueRunning = !!readAll?.running || !!restoreMany?.running;
  useEffect(() => {
    if (!queueRunning) return;
    const stopPolling = setVisibleInterval(() => void loadJobs(), 2000);
    return () => stopPolling();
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
    const stopPolling = setVisibleInterval(() => void check(), 5000);
    return () => { current = false; stopPolling(); };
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
        : running ? 'Manager is already working on this phone.' : null;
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
          : running ? 'Manager is working on this phone.'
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
          : running ? 'Manager is working on this phone.'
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
                      title={blocked ?? 'Copy this user’s Facebook data to Manager’s backups'}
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
      {plan && !plan.library_available && <Alert variant="info">Hybrid’s backup library wasn’t found, so only Manager’s own backups count.</Alert>}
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
  + 'are saved in Manager’s private library. Saved logins are never shown in lists.';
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
      {!!result.folders_made && <p>Folders: {result.folders_made} made from the ZIP</p>}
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

/** Hybrid's backup library, read-only, below the Library. */
function HybridLibrarySection({ status, onStatus, onRestore, visible }: {
  status: LibraryStatus; onStatus: (status: LibraryStatus) => void; onRestore: (choice: RestoreChoice) => void; visible: boolean;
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

/** Opens the restore dialog for one backup. */
function RestoreButton({ onClick, compact = false }: { onClick: () => void; compact?: boolean }) {
  return <Button size="sm" variant="outline" onClick={onClick} title="Write this backup into an Android user"
    className={compact ? 'min-h-6 shrink-0 gap-1 px-1.5 py-0' : undefined}>
    <ArchiveRestore className={compact ? 'h-3 w-3' : 'mr-1.5 h-3.5 w-3.5'} aria-hidden="true" />Restore</Button>;
}

function sameActivity(a: Activity | null, b: Activity | null) {
  if (a === b) return true;
  if (!a || !b || a.kind !== b.kind) return false;
  if (a.kind === 'waiting' || b.kind === 'waiting') return true;
  return a.job.id === b.job.id && a.job.state === b.job.state && a.job.stage === b.job.stage
    && a.job.messages.length === b.job.messages.length && a.job.ended_at === b.job.ended_at;
}

/** Long lists draw only their first rows until asked for more, so the tab opens quickly. */
const limitRows = <T,>(rows: T[], limit: string): T[] => limit === 'all' ? rows : rows.slice(0, Number(limit));

/** Nothing uses the backup's identity: no account, no phone user, and it is an admin of no Page in Page Manager. */
function isUnused(backup: OwnBackup): boolean {
  return !backup.in_use && !backup.pages?.length;
}

/** "Admin of A, B" for an identity that admins Pages; null when none. */
function adminOf(backup: Pick<OwnBackup, 'pages'>): string | null {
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
/** Filters of the restore pickers, read from who uses each identity's newest backup. */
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
      {backups && groups.length === 0 && <p className="text-zinc-500">No backups in Manager yet. Back up a user or import an accounts ZIP first.</p>}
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
      {backups && groups.length === 0 && <p className="text-zinc-500">No backups in Manager yet. Back up a user or import an accounts ZIP first.</p>}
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
          <p>{target} holds the account <strong>{preview.account.name}</strong>. This backup isn’t a backup of that account in Manager, so it counts as a different Facebook identity.</p>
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

// --- the Library: one row per Facebook identity ------------------------------------------------------
// The scope filters known accounts. Folders apply to accounts and unidentified backups.
const LIBRARY_PLACE_KEY = 'phone-manager.library.place';
const LIBRARY_LIST_KEY = 'phone-manager.library.list';
const LIBRARY_STATUS_KEY = 'phone-manager.library.statuses';
const DAY = 86400;
/** How old an On device account's backup may get before its row marks it old. */
const STALE_DAYS = 30;

/** On a device, and its data has moved on: no backup, or one older than `days`. A broken backup is
 * left to Use original. Unused accounts don't change, so their backup never gets old. */
function hasOldBackup(row: LibraryIdentity, days: number, now: number): boolean {
  return row.location === 'on_device' && (!row.backup || now - row.backup.created > days * DAY);
}

/** The Android user an On device account lives on, when it is a phone user: what Back up needs. */
function phoneUserOf(row: LibraryIdentity): { phone: string; userId: number } | null {
  const use = row.in_use;
  return use?.surface === 'phone' && use.phone && use.user_id != null ? { phone: use.phone, userId: use.user_id } : null;
}
const LIBRARY_CHECK_MS = 20000;
const folderKey = (id: string | null): LibraryFolder => id ? `f:${id}` : 'other';

const readStored = (key: string, fallback: string) => { try { return localStorage.getItem(key) || fallback; } catch { return fallback; } };
const store = (key: string, value: string) => { try { localStorage.setItem(key, value); } catch { /* kept for this session */ } };

/** What needs attention on an identity, most pressing first, in words. */
function attentionLines(row: LibraryIdentity): { tone: 'warning' | 'info'; label: string; text: string }[] {
  const lines: { tone: 'warning' | 'info'; label: string; text: string }[] = [];
  const { system, last, manual } = row.attention;
  if (system) lines.push({ tone: 'warning', label: 'Account', text: system.reason });
  if (last) lines.push({ tone: 'warning', label: 'Last account', text: last.reason });
  if (manual) lines.push({ tone: 'info', label: 'Marked', text: manual.note || 'Marked by you' });
  return lines;
}

function LibrarySection({ phones, onRestore, visible }: {
  phones: AndroidDevice[]; onRestore: (choice: RestoreChoice) => void; visible: boolean;
}) {
  const { showConfirm, showAlert, showPrompt, showToast } = useAppDialog();
  const [data, setData] = useState<LibraryListingResult | null>(null);
  const [error, setError] = useState('');
  const [syncing, setSyncing] = useState(false);
  const [place, setPlaceState] = useState<LibraryPlace>(() => {
    const found = readStored(LIBRARY_PLACE_KEY, 'on_device');
    return LIBRARY_PLACES.find(item => item.value === found)?.value ?? 'on_device';
  });
  const [list, setList] = useState<LibraryFolder>(() => {
    const saved = readStored(LIBRARY_LIST_KEY, 'all');
    if (saved.startsWith('f:')) return folderKey(saved.slice(2));
    return saved === 'other' ? 'other' : 'all';
  });
  const [statuses, setStatuses] = useState<LibraryStatuses>(() => {
    // Older versions stored a status in the folder slot.
    const saved = readStored(LIBRARY_STATUS_KEY, readStored(LIBRARY_LIST_KEY, 'all')).split(',');
    return { attention: saved.includes('attention'), pages: saved.includes('pages'), unidentified: saved.includes('unidentified') };
  });
  const { attention: needsAttention, pages: hasPages, unidentified: showUnidentified } = statuses;
  const accountStatus = needsAttention || hasPages;
  const showAccounts = accountStatus || !showUnidentified;
  // "Now" for backup ages, moved on every minute so a backup turns old without a reload.
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!visible) return;
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 60000);
    return () => window.clearInterval(timer);
  }, [visible]);
  const isOld = useCallback((row: LibraryIdentity) => hasOldBackup(row, STALE_DAYS, now), [now]);
  /** The account matches the ticked account statuses (any of them); every account when none is ticked. */
  const matchesStatus = useCallback((row: LibraryIdentity) => !accountStatus
    || (needsAttention && row.flagged) || (hasPages && row.pages.length > 0), [accountStatus, needsAttention, hasPages]);
  useEffect(() => {
    const active = Object.entries(statuses).filter(([, checked]) => checked).map(([key]) => key);
    store(LIBRARY_STATUS_KEY, active.join(',') || 'none');
  }, [statuses]);
  useEffect(() => store(LIBRARY_PLACE_KEY, place), [place]);
  useEffect(() => store(LIBRARY_LIST_KEY, list), [list]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  useEffect(() => setSelected(new Set()), [place, list, showAccounts, needsAttention, hasPages]);
  const [busy, setBusy] = useState('');
  const [revealing, setRevealing] = useState<{ uid: string; name: string | null } | null>(null);
  const [noting, setNoting] = useState<{ uid: string; name: string | null; notes: string } | null>(null);

  const load = useCallback(async () => {
    try {
      const result = await fetchIdentityLibrary();
      setData(result);
      setError('');
      // A folder deleted elsewhere falls back to every account.
      setList(current => current.startsWith('f:') && !result.folders.some(folder => `f:${folder.id}` === current) ? 'all' : current);
      return result;
    } catch (reason) {
      setError(errorText(reason, 'Could not load the Library'));
      return null;
    }
  }, []);
  const sync = async () => {
    setSyncing(true);
    try { await load(); } finally { setSyncing(false); }
  };
  useEffect(() => {
    if (!visible) return;
    void load();
    const stream = watchDatabase(['phone_library'], ['phone_library', 'accounts'], () => load());
    const stopPolling = setVisibleInterval(() => { if (!stream.live()) void load(); }, LIBRARY_CHECK_MS);
    return () => { stream.close(); stopPolling(); };
  }, [visible, load]);
  const noteSaved = useCallback((uid: string, notes: string) => setData(previous => previous && {
    ...previous, identities: previous.identities.map(row => row.uid === uid ? { ...row, notes } : row) }), []);

  // Restores: each row shows its Latest backup's running or last restore.
  const [run, setRun] = useState<{ serial: string; status: RestoreManyStatus } | null>(null);
  const [restoreJobs, setRestoreJobs] = useState<MaintenanceJob[]>([]);
  const loadRestoreJobs = useCallback(() => fetchJobs(200)
    .then(found => setRestoreJobs(found.filter(job => job.operation === 'restore').sort((a, b) => b.created_at.localeCompare(a.created_at))))
    .catch(() => undefined), []);
  const restoreRunning = restoreJobs.some(job => job.state === 'running') || !!run?.status.running;
  useEffect(() => {
    if (!visible) return;
    void loadRestoreJobs();
    const stopPolling = setVisibleInterval(() => void loadRestoreJobs(), restoreRunning ? 2000 : 15000);
    return () => stopPolling();
  }, [loadRestoreJobs, restoreRunning, visible]);
  const activities = useMemo(() => {
    const found = new Map<string, Activity>();
    for (const job of restoreJobs) {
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
  useEffect(() => {
    if (!run?.status.running) return;
    const stopPolling = setVisibleInterval(() => {
      fetchRestoreMany(run.serial).then(status => {
        setRun(current => current && current.serial === run.serial ? { ...current, status } : current);
        if (!status.running) void load();
      }).catch(() => undefined);
    }, 3000);
    return () => stopPolling();
  }, [run?.serial, run?.status.running, load]);
  const [restoringMany, setRestoringMany] = useState<OwnBackup[] | null>(null);
  const [ownBackups, setOwnBackups] = useState<OwnBackup[]>([]);

  // The accounts ZIP import.
  const [importJob, setImportJob] = useState<MaintenanceJob | null>(null);
  const [uploading, setUploading] = useState(false);
  const [importError, setImportError] = useState('');
  const completedImport = importJob?.state === 'succeeded' ? importJob.id : null;
  useEffect(() => { if (completedImport && visible) void load(); }, [completedImport, visible, load]);
  // Export: the selected accounts, or every account in the view when none is selected.
  const [exporting, setExporting] = useState(false);
  const [zipRun, setZipRun] = useState<LibraryExportRun | null>(null);
  useEffect(() => {
    if (!zipRun || zipRun.state !== 'running') return;
    const stopPolling = setVisibleInterval(() => {
      fetchLibraryExport(zipRun.id).then(found => {
        setZipRun(found);
        if (found.state === 'done') showToast(`Saved ${found.path}`, 'success');
      }).catch(() => undefined);
    }, 500);
    return () => stopPolling();
  }, [zipRun?.id, zipRun?.state, showToast]);
  useEffect(() => {
    if (!visible) return;
    let current = true;
    let timer: number;
    const poll = async () => {
      try {
        const latest = await fetchLatestIdentityImport();
        if (current && latest) setImportJob(previous => !previous || latest.created_at >= previous.created_at ? latest : previous);
      } catch {
        // A transient connection error keeps the last known job state.
      } finally {
        if (current) timer = window.setTimeout(poll, importJob?.state === 'running' ? 2500 : 15000);
      }
    };
    void poll();
    return () => { current = false; window.clearTimeout(timer); };
  }, [visible, importJob?.state]);
  const [importing, setImporting] = useState(false);
  const upload = async (file: File, folderId: string | null) => {
    setImporting(false);
    setImportError('');
    if (!file.name.toLowerCase().endsWith('.zip') || file.size === 0 || file.size > 8 * 1024 ** 3) {
      setImportError('Choose a ZIP no larger than 8 GiB.');
      return;
    }
    setUploading(true);
    try {
      setImportJob(await importIdentityZip(file, folderId));
    } catch (reason) {
      setImportError(errorText(reason, 'Could not start the ZIP import'));
    } finally {
      setUploading(false);
    }
  };

  const rows = data?.identities ?? [];
  const folders = data?.folders ?? [];
  const scopedAccounts = useMemo(() => data?.identities.filter(row => place === 'all' || row.location === place) ?? [], [data, place]);
  const folderCounts = useMemo(() => {
    const all = { accounts: 0, attention: 0, pages: 0, matched: 0, unidentified: 0 };
    const counts = new Map<LibraryFolder, LibraryFolderCounts>([['all', all]]);
    const forFolder = (id: string | null) => {
      const key = folderKey(id);
      const existing = counts.get(key);
      if (existing) return existing;
      const created = { accounts: 0, attention: 0, pages: 0, matched: 0, unidentified: 0 };
      counts.set(key, created);
      return created;
    };
    for (const row of scopedAccounts) {
      const count = forFolder(row.folder_id);
      count.accounts += 1;
      all.accounts += 1;
      if (row.flagged) { count.attention += 1; all.attention += 1; }
      if (row.pages.length > 0) { count.pages += 1; all.pages += 1; }
      if (matchesStatus(row)) { count.matched += 1; all.matched += 1; }
    }
    for (const backup of data?.unidentified ?? []) {
      forFolder(backup.folder_id).unidentified += 1;
      all.unidentified += 1;
    }
    return counts;
  }, [data, scopedAccounts, matchesStatus]);
  const [search, setSearch] = useState('');
  const query = useDeferredValue(search);
  const searchTerm = query.trim().toLowerCase();
  const [showAll, setShowAll] = useState(false);
  useEffect(() => setShowAll(false), [place, list, showAccounts, needsAttention, hasPages]);
  const matching = useMemo(() => {
    if (!showAccounts) return [];
    return scopedAccounts.filter(row => (list === 'all' || folderKey(row.folder_id) === list)
      && matchesStatus(row) && (!searchTerm || [row.uid, row.name, row.notes, row.email, row.in_use?.account?.name,
      row.in_use?.where, row.backup?.filename, ...attentionLines(row).map(line => line.text)]
      .some(value => value?.toLowerCase().includes(searchTerm))));
  }, [scopedAccounts, list, showAccounts, matchesStatus, searchTerm]);
  const matchingBackups = useMemo(() => {
    if (!showUnidentified) return [];
    return (data?.unidentified ?? []).filter(backup => (list === 'all' || folderKey(backup.folder_id) === list)
      && (!searchTerm || [backup.filename, backup.phone_label, backup.phone, backup.user_name, backup.collection]
        .some(value => value?.toLowerCase().includes(searchTerm))));
  }, [data, list, showUnidentified, searchTerm]);
  const shown = useMemo(() => limitRows(matching, showAll ? 'all' : '100'), [matching, showAll]);
  const shownIds = useMemo(() => shown.map(row => row.uid), [shown]);
  const toggle = useRangeSelect(shownIds, (ids, on) => setSelected(previous => setIds(previous, ids, on)));
  const windowRows = useWindowedRows(shownIds, 33);
  const chosen = useMemo(() => matching.filter(row => selected.has(row.uid)), [matching, selected]);
  const allShownChecked = shown.length > 0 && shown.every(row => selected.has(row.uid));
  const allChecked: boolean | 'indeterminate' = chosen.length === 0 ? false : allShownChecked ? true : 'indeterminate';
  const folderName = (id: string | null) => id ? folders.find(folder => folder.id === id)?.name ?? 'the folder' : 'Other';

  async function act(label: string, work: () => Promise<void>, failTitle: string) {
    setBusy(label);
    try {
      await work();
    } catch (reason) {
      await showAlert(errorText(reason, failTitle), { title: failTitle, variant: 'warning' });
    } finally {
      setBusy('');
      await load();
    }
  }
  const moveTo = (uids: string[], folderId: string | null) => {
    if (!uids.length) return;
    void act('move', async () => {
      const result = await moveIdentities(uids, folderId);
      showToast(`Moved ${result.moved} account${result.moved === 1 ? '' : 's'} to ${folderName(folderId)}`, 'success');
      setSelected(new Set());
    }, 'Accounts not moved');
  };
  const mark = async (targets: LibraryIdentity[], on: boolean) => {
    if (!targets.length) return;
    let note: string | undefined;
    if (on) {
      const answer = await showPrompt(`Why do ${targets.length === 1 ? 'this account' : `these ${targets.length} accounts`} need attention? (optional)`,
        { title: 'Mark as needing attention', confirmLabel: 'Mark', placeholder: 'e.g. check the email', defaultValue: '' });
      if (answer === null) return;
      note = answer;
    }
    await act('mark', async () => {
      for (const row of targets) await setIdentityAttention(row.uid, on, note);
      setSelected(new Set());
    }, on ? 'Not marked' : 'Mark not cleared');
  };
  const restoreChosen = async () => {
    const ids = new Set(chosen.map(row => row.backup?.id).filter((id): id is string => !!id));
    if (!ids.size) return;
    try {
      const all = await fetchOwnBackups();
      setOwnBackups(all);
      setRestoringMany(all.filter(backup => ids.has(backup.id)));
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not load the backups'), { title: 'Restore not started', variant: 'warning' });
    }
  };
  const backUpChosen = async () => {
    const byPhone = new Map<string, number[]>();
    for (const row of chosen) {
      const user = phoneUserOf(row);
      if (user) byPhone.set(user.phone, [...(byPhone.get(user.phone) ?? []), user.userId]);
    }
    const users = [...byPhone.values()].reduce((sum, ids) => sum + ids.length, 0);
    const skipped = chosen.length - users;
    if (!users) return;
    const label = (serial: string) => phones.find(phone => phone.serial === serial)?.label ?? serial;
    const ok = await showConfirm(
      `Back up ${users} phone user${users === 1 ? '' : 's'} on ${[...byPhone.keys()].map(label).join(', ')}? Each phone backs up its users ` +
      'one after another; its accounts are offline meanwhile. Each new backup becomes the account’s latest; the one it replaces is kept out of sight.' +
      (skipped ? ` ${skipped} selected account${skipped === 1 ? ' is' : 's are'} not on a phone user and ${skipped === 1 ? 'is' : 'are'} left out.` : ''),
      { title: 'Back up accounts?', confirmLabel: 'Back up' });
    if (!ok) return;
    await act('backup', async () => {
      const started: string[] = [];
      const refused: string[] = [];
      for (const [serial, ids] of byPhone) {
        try {
          await startBackupAll(serial, ids);
          started.push(`${label(serial)} (${ids.length})`);
        } catch (reason) {
          refused.push(`${label(serial)}: ${errorText(reason, 'could not start')}`);
        }
      }
      if (started.length) showToast(`Backing up on ${started.join(', ')}. Follow it on the Android users tab.`, 'info');
      if (refused.length) await showAlert(refused.join('\n'), { title: 'Some backups did not start', variant: 'warning' });
      setSelected(new Set());
    }, 'Backups not started');
  };
  const removeChosen = async () => {
    const targets = chosen;
    if (!targets.length) return;
    if (targets.some(row => row.location !== 'unused')) {
      await showAlert('Only Unused accounts can be deleted. An account on a device keeps its saved login and backup.',
        { title: 'Not deleted', variant: 'warning' });
      return;
    }
    const ok = await showConfirm(
      `Delete ${targets.length} account${targets.length === 1 ? '' : 's'} for good? Each saved login (password, 2FA) and every ` +
      'backup of each, including older copies kept out of sight, are removed from this computer and cannot be recovered.',
      { title: 'Delete accounts?', confirmLabel: 'Delete', variant: 'danger' });
    if (!ok) return;
    await act('delete', async () => {
      const result = await deleteIdentities(targets.map(row => row.uid));
      showToast(`Deleted ${result.deleted.length} account${result.deleted.length === 1 ? '' : 's'} and ${result.backups} backup${result.backups === 1 ? '' : 's'}`, 'success');
      setSelected(new Set());
    }, 'Accounts not deleted');
  };
  const useOriginal = useCallback(async (row: LibraryIdentity) => {
    const ok = await showConfirm(
      `The latest backup of ${row.name ?? row.uid} is broken. Use its original backup instead? The broken one is kept out of ` +
      'sight, not deleted. Nothing on a phone changes.', { title: 'Use original backup?', confirmLabel: 'Use original' });
    if (!ok) return;
    try {
      const switched = await useOriginalBackup(row.uid);
      const fresh = await load();
      const backup = fresh?.identities.find(item => item.uid === row.uid)?.backup;
      const now = await showConfirm('The original backup is now the one in use. Restore it into a phone user now?',
        { title: 'Restore now?', confirmLabel: 'Restore now', cancelLabel: 'Later' });
      if (now) onRestore({ source: 'phone_manager', id: switched.latest_backup_id, filename: backup?.filename ?? 'Original backup',
        account: row.name });
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not switch to the original backup'), { title: 'Not switched', variant: 'warning' });
      await load();
    }
  }, [load, onRestore, showAlert, showConfirm]);
  // Rows keep the same handler between draws; it calls the current `mark`.
  const markRef = useRef(mark);
  markRef.current = mark;
  const onMark = useCallback((row: LibraryIdentity) => void markRef.current([row], !row.attention.manual), []);

  // Folders: made, renamed and deleted here; accounts go in by "Move to" or by dragging rows onto one.
  const newFolder = async () => {
    const name = await showPrompt('Name the new folder. Accounts keep their folder whether they are on a device or not.',
      { title: 'New folder', confirmLabel: 'Create', placeholder: 'Folder name' });
    if (!name) return;
    try {
      const made = await createBackupFolder(name);
      setList(`f:${made.id}`);
      if (chosen.length) moveTo(chosen.map(row => row.uid), made.id); else await load();
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not create the folder'), { title: 'Folder not created', variant: 'warning' });
    }
  };
  const renameFolder = async (folder: BackupFolder) => {
    const name = await showPrompt('Rename the folder.', { title: 'Rename folder', confirmLabel: 'Rename', defaultValue: folder.name });
    if (!name || name === folder.name) return;
    await act('folder', () => renameBackupFolder(folder.id, name).then(() => undefined), 'Folder not renamed');
  };
  const removeFolder = async (folder: BackupFolder) => {
    const accounts = rows.filter(row => row.folder_id === folder.id).length;
    const backups = data?.unidentified.filter(backup => backup.folder_id === folder.id).length ?? 0;
    const contents = [
      accounts > 0 ? `${accounts} account${accounts === 1 ? '' : 's'}` : '',
      backups > 0 ? `${backups} unidentified backup${backups === 1 ? '' : 's'}` : '',
    ].filter(Boolean).join(' and ');
    const ok = await showConfirm(`Delete the folder “${folder.name}”?${contents ? ` This will move ${contents} to No folder.` : ''}`,
      { title: 'Delete folder?', confirmLabel: 'Delete folder', variant: 'warning' });
    if (!ok) return;
    await act('folder', async () => {
      await deleteBackupFolder(folder.id);
      setList(current => current === `f:${folder.id}` ? 'all' : current);
    }, 'Folder not deleted');
  };
  const chosenRef = useRef(chosen);
  chosenRef.current = chosen;
  const onDragRow = useCallback((uid: string, event: DragEvent) => {
    const picked = chosenRef.current;
    const uids = picked.some(row => row.uid === uid) ? picked.map(row => row.uid) : [uid];
    event.dataTransfer.setData(LIBRARY_DRAG_TYPE, JSON.stringify(uids));
    event.dataTransfer.effectAllowed = 'move';
  }, []);
  const dropOn = (folderId: string | null, event: DragEvent) => {
    const raw = event.dataTransfer.getData(LIBRARY_DRAG_TYPE);
    if (!raw) return;
    event.preventDefault();
    try { moveTo(JSON.parse(raw) as string[], folderId); } catch { /* not ours */ }
  };

  // Step 6: older copies kept out of sight can be deleted to free disk space.
  const hidden = data?.hidden_copies;
  const freeSpace = async () => {
    if (!hidden?.count) return;
    const ok = await showConfirm(
      `Delete ${hidden.count} older backup${hidden.count === 1 ? '' : 's'} (${formatSize(hidden.bytes)}) for good? These are copies a newer ` +
      'backup of the same account replaced; the Library never shows them. Every account keeps its original and latest backup. ' +
      'Unidentified backups and Hybrid’s library are not touched. This cannot be undone.',
      { title: 'Free disk space?', confirmLabel: 'Delete older copies', variant: 'danger' });
    if (!ok) return;
    await act('free', async () => {
      const result = await deleteHiddenCopies();
      showToast(`Freed ${formatSize(result.bytes)} (${result.deleted} older backup${result.deleted === 1 ? '' : 's'})`
        + (result.skipped ? `. ${result.skipped} in use by a running restore ${result.skipped === 1 ? 'was' : 'were'} kept` : ''), 'success');
    }, 'Space not freed');
  };
  const placeName = LIBRARY_PLACES.find(item => item.value === place)?.label;
  const listName = list === 'other' ? 'No folder' : list.startsWith('f:') ? folderName(list.slice(2)) : '';
  const exportScope = [placeName, listName].filter(Boolean).join(' › ');
  const searchPlaceholder = showUnidentified
    ? showAccounts ? 'Search accounts and backups' : 'Search unidentified backups'
    : 'Search by name, UID, note, email, phone or reason';

  return <section className="space-y-3">
    <div className="flex flex-wrap items-center justify-end gap-2">
      {!!hidden?.count && <Button size="sm" variant="ghost" loading={busy === 'free'} disabled={!!busy} onClick={() => void freeSpace()}
        title={`${hidden.count === 1 ? '1 older backup, replaced by a newer one, is' : `${hidden.count} older backups, replaced by newer ones, are`} kept out of sight. Delete ${hidden.count === 1 ? 'it' : 'them'} to free space.`}>
        {busy !== 'free' && <Eraser className="mr-1.5 h-3.5 w-3.5" />}Free {formatSize(hidden.bytes)}</Button>}
      <Button size="sm" variant="outline" loading={syncing} onClick={() => void sync()}
        title="Load the Library again now. It also refreshes itself in the background.">
        {!syncing && <RefreshCw className="mr-1.5 h-3.5 w-3.5" />}Sync</Button>
      <Button size="sm" variant="outline" onClick={() => setImporting(true)} loading={uploading}
        disabled={importJob?.state === 'running'} title={IDENTITY_IMPORT_SCOPE}>
        {!uploading && <Upload className="mr-1.5 h-3.5 w-3.5" />}{uploading ? 'Uploading ZIP…' : 'Import ZIP'}</Button>
      {showAccounts && <Button size="sm" variant="outline" disabled={!matching.length || zipRun?.state === 'running'}
        onClick={() => setExporting(true)}
        title={chosen.length ? 'Export the selected accounts' : 'Export every account in this view (select rows to export only those)'}>
        <Download className="mr-1.5 h-3.5 w-3.5" />Export{chosen.length ? ` (${chosen.length})` : matching.length ? ` all ${matching.length}` : ''}</Button>}
    </div>
    {importError && <Alert variant="warning">{importError}</Alert>}
    {importJob && !uploading && <JobList jobs={[importJob]} />}
    {zipRun && <LibraryExportProgress run={zipRun} onDismiss={() => setZipRun(null)} />}
    <LeftoverLogins active={visible} />
    {error && <Alert variant="warning">{error}</Alert>}
    {run && <RestoreManyProgress run={run} phones={phones} backups={ownBackups} onDismiss={() => setRun(null)} />}
    {!data && !error && <Spinner label="Loading the Library" />}
    {data && <div className="flex items-start gap-3">
      <LibrarySidebar place={place} onPlaceChange={setPlaceState}
        statuses={statuses} onStatusChange={(status, checked) => setStatuses(current => ({ ...current, [status]: checked }))}
        folder={list} onFolderChange={setList} folders={folders} counts={folderCounts}
        onCreateFolder={() => void newFolder()} onRenameFolder={folder => void renameFolder(folder)}
        onDeleteFolder={folder => void removeFolder(folder)} onDropAccounts={dropOn} />
      <div className="min-w-0 flex-1 space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-48 max-w-sm flex-1"><Input value={search} onChange={event => setSearch(event.target.value)}
            className={search ? 'pr-8' : undefined} placeholder={searchPlaceholder} aria-label="Search the Library" />
            {search && <button type="button" onClick={() => setSearch('')} title="Clear the search" aria-label="Clear the search"
              className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-1 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-100">
              <X className="h-3.5 w-3.5" /></button>}</div>
          {showAccounts && <span className="text-[11px] text-zinc-500">
            {shown.length < matching.length ? `${shown.length} of ${matching.length}` : matching.length} account{matching.length === 1 ? '' : 's'}
            {matching.length > 100 && <>{' · '}<button type="button" className="text-blue-300 underline-offset-2 hover:underline"
              onClick={() => setShowAll(!showAll)}>{showAll ? 'Show first 100' : 'Show all'}</button></>}</span>}
        </div>
        {showAccounts && <>
        {chosen.length > 0 && <div className="flex flex-wrap items-center gap-2 rounded-panel border border-border bg-zinc-900/60 px-2 py-1.5">
          <span className="px-1 text-[11px] text-zinc-400">{chosen.length} selected</span>
          <Button size="sm" variant="outline" disabled={!!run?.status.running || !chosen.some(row => row.backup)}
            onClick={() => void restoreChosen()} title="Restore the selected accounts' backups into users of one phone, one after another">
            <ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />Restore</Button>
          <Button size="sm" variant="outline" disabled={!!busy || !chosen.some(phoneUserOf)} loading={busy === 'backup'}
            onClick={() => void backUpChosen()}
            title={chosen.some(phoneUserOf) ? 'Back up the selected accounts’ phone users now' : 'Only accounts on a phone user can be backed up from here'}>
            {busy !== 'backup' && <Archive className="mr-1.5 h-3.5 w-3.5" />}Back up</Button>
          <Select className="w-44" value="" placeholder={busy === 'move' ? 'Moving…' : 'Move to folder'} disabled={!!busy}
            ariaLabel="Move the selected accounts to a folder" onValueChange={value => moveTo(chosen.map(row => row.uid), value === 'other' ? null : value)}
            options={[...folders.map(folder => ({ value: folder.id, label: folder.name })), { value: 'other', label: 'Other (no folder)' }]} />
          <Button size="sm" variant="outline" disabled={!!busy} loading={busy === 'mark'} onClick={() => void mark(chosen, true)}>
            <AlertTriangle className="mr-1.5 h-3.5 w-3.5" />Mark attention</Button>
          {chosen.some(row => row.attention.manual) && <Button size="sm" variant="ghost" disabled={!!busy}
            onClick={() => void mark(chosen.filter(row => row.attention.manual), false)}>Clear mark</Button>}
          <div className="flex-1" />
          <Button size="sm" variant="danger" disabled={!!busy || chosen.some(row => row.location !== 'unused')} loading={busy === 'delete'}
            title={chosen.some(row => row.location !== 'unused') ? 'Only Unused accounts can be deleted' : 'Delete the selected accounts, their logins and backups'}
            onClick={() => void removeChosen()}><Trash2 className="mr-1.5 h-3.5 w-3.5" />Delete</Button>
          <button type="button" className="rounded p-1 text-zinc-500 hover:text-zinc-200" aria-label="Clear the selection"
            onClick={() => setSelected(new Set())}><X className="h-3.5 w-3.5" /></button>
        </div>}
        {rows.length === 0 && <EmptyState icon={<UserRound className="h-6 w-6" />} title="No accounts yet"
          description="Import an accounts ZIP, or back up or read a user from the Android users tab." />}
        {rows.length > 0 && shown.length === 0 && <p className="text-xs text-zinc-500">
          {searchTerm ? 'No accounts here match the search.' : accountStatus ? 'No accounts here match the ticked statuses.' : list !== 'all'
            ? 'This folder is empty here. Select accounts and use “Move to folder”, or drag rows onto it.' : 'No accounts here.'}</p>}
        {/* overflow-x-clip, not auto: a scrolling wrapper would stop the header sticking to the pane. */}
        {shown.length > 0 && <div className="overflow-x-clip rounded-panel border border-border bg-zinc-950/40">
          <table className="w-full table-fixed text-left text-xs">
            <thead className="sticky -top-5 z-10 bg-zinc-900 text-[10px] uppercase tracking-wide text-zinc-500 shadow-[inset_0_-1px_0_rgb(var(--color-border))]">
              <tr><th className="w-9 px-3 py-2"><Checkbox checked={allChecked} ariaLabel="Select every account shown"
                  onCheckedChange={on => setSelected(on ? new Set(shown.map(row => row.uid)) : new Set())} /></th>
                <th className="w-10 px-1 py-2 text-right font-medium">#</th>
                <th className="w-[24%] px-2 py-2 font-medium">Account</th>
                <th className="w-[20%] px-2 py-2 font-medium">Where</th>
                <th className="px-2 py-2 font-medium">Attention</th>
                <th className="w-28 px-2 py-2 font-medium">Backup</th>
                <th className="w-44 px-3 py-2 text-right font-medium"><span className="sr-only">Actions</span></th></tr>
            </thead>
            <tbody ref={windowRows.bodyRef}>
              {windowRows.padTop > 0 && <tr aria-hidden="true"><td colSpan={7} style={{ height: windowRows.padTop, padding: 0 }} /></tr>}
              {shown.slice(windowRows.start, windowRows.end).map((row, index) => <LibraryRow key={row.uid} row={row}
                number={windowRows.start + index + 1}
                checked={selected.has(row.uid)} folder={list === 'all' && row.folder_id ? folderName(row.folder_id) : null}
                activity={row.backup ? activities.get(row.backup.id) ?? null : null} onToggle={toggle} onRestore={onRestore}
                onDragStart={onDragRow} onEditNote={setNoting} onReveal={setRevealing} onMark={onMark} onUseOriginal={useOriginal}
                old={isOld(row)} rowRef={windowRows.measure(row.uid)} />)}
              {windowRows.padBottom > 0 && <tr aria-hidden="true"><td colSpan={7} style={{ height: windowRows.padBottom, padding: 0 }} /></tr>}
            </tbody>
          </table>
        </div>}
        </>}
        {showUnidentified && <section className="space-y-2 pt-1" aria-label="Unidentified backups">
          <h3 className="text-xs font-semibold text-zinc-200">Unidentified backups</h3>
          <UnidentifiedBackups key={list} backups={matchingBackups} activities={activities} onRestore={onRestore} onChanged={load} />
        </section>}
      </div>
    </div>}
    {revealing && <CredentialsDialog identity={revealing} onClose={() => setRevealing(null)} />}
    {noting && <IdentityNoteDialog identity={noting} onClose={() => setNoting(null)} onSaved={noteSaved} />}
    {importing && <LibraryImportDialog folders={folders} onClose={() => setImporting(false)} onFile={(file, folderId) => void upload(file, folderId)} />}
    {exporting && <LibraryExportDialog uids={(chosen.length ? chosen : matching).map(row => row.uid)}
      scope={chosen.length ? `${chosen.length} selected in ${exportScope}`
        : `Every account in ${exportScope}${needsAttention ? ' that needs attention' : ''}${searchTerm ? ' matching the search' : ''}`}
      onClose={() => setExporting(false)} onZipStarted={setZipRun} />}
    {restoringMany && <RestoreManyDialog backups={restoringMany} phones={phones} onClose={() => setRestoringMany(null)}
      onStarted={(serial, status) => { setRestoringMany(null); setSelected(new Set()); setRun({ serial, status }); }} />}
  </section>;
}

/** A short tag for an attention line; the full message opens on click. */
function attentionCode(line: { label: string; text: string }) {
  if (line.label === 'Marked') return 'Marked';
  const text = line.text.toLowerCase();
  if (text.includes('identity verification')) return 'ID verify';
  if (text.includes('password')) return 'Password';
  if (text.includes('log in') || text.includes('login')) return 'Login';
  if (text.includes('checkpoint')) return 'Checkpoint';
  if (text.includes('rests') || text.includes('refused')) return 'Resting';
  if (text.includes('lock screen')) return 'Lock screen';
  if (text.includes('disabled') || text.includes('suspend')) return 'Disabled';
  if (text.includes('not installed')) return 'No app';
  if (text.includes('ready')) return 'Not ready';
  return 'Attention';
}

const AVATAR_TONES = ['bg-sky-500/15 text-sky-200', 'bg-violet-500/15 text-violet-200', 'bg-emerald-500/15 text-emerald-200',
  'bg-rose-500/15 text-rose-200', 'bg-amber-500/15 text-amber-200', 'bg-teal-500/15 text-teal-200'];
function avatarTone(key: string) {
  let hash = 0;
  for (const char of key) hash = (hash * 31 + char.charCodeAt(0)) | 0;
  return AVATAR_TONES[Math.abs(hash) % AVATAR_TONES.length];
}
function initials(name: string) {
  const parts = name.trim().split(/\s+/).filter(part => /\p{L}/u.test(part[0] ?? ''));
  return ((parts[0]?.[0] ?? '#') + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
}
function timeAgo(seconds: number) {
  const days = Math.floor((Date.now() / 1000 - seconds) / 86400);
  if (days < 1) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days < 30) return `${days} days ago`;
  const months = Math.floor(days / 30);
  return months < 12 ? `${months} month${months === 1 ? '' : 's'} ago` : `${Math.floor(months / 12)}y ago`;
}

/** One account of the Library; drawn again only when its own row, check or restore changes. */
const LibraryRow = memo(function LibraryRow({ row, number, checked, folder, activity, onToggle, onRestore, onDragStart,
  onEditNote, onReveal, onMark, onUseOriginal, old, rowRef }: {
  row: LibraryIdentity;
  /** Position in the list as shown (1, 2, 3, ...), after its filters and search. */
  number: number;
  checked: boolean; folder: string | null; activity: Activity | null;
  /** On a device with no backup, or one past the chosen age. */
  old: boolean;
  onToggle: (uid: string, on: boolean, shiftKey: boolean) => void; onRestore: (choice: RestoreChoice) => void;
  onDragStart: (uid: string, event: DragEvent) => void;
  onEditNote: (identity: { uid: string; name: string | null; notes: string }) => void;
  onReveal: (identity: { uid: string; name: string | null }) => void; onMark: (row: LibraryIdentity) => void;
  onUseOriginal: (row: LibraryIdentity) => void; rowRef: (element: HTMLElement | null) => void;
}) {
  const { showToast } = useAppDialog();
  const menu = useContextMenu();
  const [reading, setReading] = useState(false);
  const name = row.name || row.uid;
  const backup = row.backup;
  const backupDate = backup && new Date(backup.created * 1000);
  const backupSource = backup && (backup.kind === 'imported' ? 'Imported' : backup.kind === 'before_restore' ? 'Before restore'
    : `${backup.phone_label || backup.phone || 'Phone'}, user ${backup.user_id}`);
  const lines = attentionLines(row);
  const pages = adminOf(row);
  const device = row.in_use?.where;
  const account = row.in_use?.account?.name;
  const phoneUserOnly = !!device && !account;
  const whereDetails = [phoneUserOnly ? 'Phone user, no account' : account, device, pages].filter(Boolean).join('\n');
  const attentionDetails = lines.map(line => `${line.label}: ${line.text}`).join('\n');

  const actions: ActionMenuItem[] = [
    { label: 'Copy UID', icon: <Copy className="h-3.5 w-3.5" aria-hidden="true" />, hint: row.uid, onSelect: () => {
      void writeHostClipboardText(row.uid).then(() => showToast('UID copied', 'success'))
        .catch(() => showToast('Couldn’t copy the UID', 'error'));
    } },
    { label: row.notes ? 'Edit note' : 'Add note', icon: <StickyNote className="h-3.5 w-3.5" aria-hidden="true" />,
      onSelect: () => onEditNote({ uid: row.uid, name: row.name, notes: row.notes }) },
    { label: row.attention.manual ? 'Clear attention mark' : 'Mark as needing attention',
      icon: <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />, onSelect: () => onMark(row),
      hint: row.attention.manual ? 'Clears your own mark' : undefined },
  ];
  if (row.has_password || row.has_2fa) {
    actions.push({ label: 'Show saved login', icon: <Eye className="h-3.5 w-3.5" aria-hidden="true" />,
      onSelect: () => onReveal({ uid: row.uid, name: row.name }) });
  }
  if (backup && row.can_use_original) {
    actions.push({ label: 'Use original backup', icon: <Archive className="h-3.5 w-3.5" aria-hidden="true" />,
      onSelect: () => onUseOriginal(row) });
  }

  const WhereIcon = row.in_use?.surface === 'pc' || device === 'PC' ? Monitor : device ? Smartphone : pages ? Flag : null;
  const whereMain = device || account || (pages ? pages.replace(/^Admin of /, '') : '') || (row.location === 'unused' ? 'Unused' : '');
  const whereSub = device ? (phoneUserOnly ? 'Phone user, no account' : pages ?? (account !== device ? account : null))
    : pages ? 'Page admin' : null;

  return <tr ref={rowRef} draggable onDragStart={event => onDragStart(row.uid, event)} title="Drag onto a folder to move it there"
    className={`group border-t border-zinc-800/60 align-middle transition-colors first:border-t-0 ${checked ? 'bg-blue-500/[0.07]' : 'hover:bg-zinc-900/60'}`}>
    <td className={`relative px-3 py-2 ${checked ? 'before:absolute before:inset-y-0 before:left-0 before:w-0.5 before:bg-blue-400' : ''}`}>
      <Checkbox checked={checked} ariaLabel={`Select ${name}`}
        onCheckedChange={(on, { shiftKey }) => onToggle(row.uid, on, shiftKey)} /></td>
    <td className="px-1 py-2 text-right text-[11px] tabular-nums text-zinc-500">{number}</td>
    <td className="px-2 py-2">
      <div className="flex min-w-0 items-center gap-2.5">
        <span aria-hidden="true" className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold ${avatarTone(row.uid)}`}>
          {initials(name)}</span>
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <span className="truncate font-medium text-zinc-100"
              title={[row.name, `UID ${row.uid}`, folder].filter(Boolean).join('\n')}>{name}</span>
            {row.notes && <span role="img" className="shrink-0 text-amber-200/90" title={row.notes} aria-label="Has a note">
              <StickyNote className="h-3 w-3" aria-hidden="true" />
            </span>}
          </div>
          <div className="flex min-w-0 items-center gap-1 text-[10px] text-zinc-500">
            {row.name && <CopyUid uid={row.uid} bare className="shrink-0 text-[10px] text-zinc-500" />}
            {folder && <span className="truncate">· {folder}</span>}
          </div>
        </div>
      </div>
    </td>
    <td className="px-2 py-2" title={whereDetails || undefined}>
      {whereMain && <div className="flex min-w-0 items-center gap-2">
        {WhereIcon && <WhereIcon className={`h-3.5 w-3.5 shrink-0 ${phoneUserOnly ? 'text-amber-300/80' : 'text-zinc-500'}`} aria-hidden="true" />}
        <div className="min-w-0">
          <div className={`truncate ${phoneUserOnly ? 'text-amber-200/90' : whereMain === 'Unused' ? 'text-zinc-500' : 'text-zinc-200'}`}>{whereMain}</div>
          {whereSub && <div className="truncate text-[10px] text-zinc-500">{whereSub}</div>}
        </div>
      </div>}
    </td>
    <td className="px-2 py-2">
      {lines.length > 0 && <button type="button" title={`${attentionDetails}\n\nClick to read the full message`}
        aria-label={`Attention for ${name}: ${lines.map(line => attentionCode(line)).join(', ')}. Show the message`}
        onClick={() => setReading(true)}
        className="flex max-w-full flex-wrap items-center gap-1 rounded focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-zinc-500">
        {lines.map(line => <span key={line.label} className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[10px] font-medium
          ${line.tone === 'warning' ? 'border-amber-500/30 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20'
            : 'border-blue-500/30 bg-blue-500/10 text-blue-200 hover:bg-blue-500/20'}`}>
          <span className={`h-1.5 w-1.5 rounded-full ${line.tone === 'warning' ? 'bg-amber-400' : 'bg-blue-400'}`} aria-hidden="true" />
          {line.label === 'Last account' ? 'Last: ' : ''}{attentionCode(line)}</span>)}
      </button>}
      {reading && <Dialog open onOpenChange={open => { if (!open) setReading(false); }} title="Needs attention"
        description={`${name} · UID ${row.uid}`}
        footer={<>
          {row.attention.manual && <Button size="sm" variant="ghost" onClick={() => { setReading(false); onMark(row); }}>Clear mark</Button>}
          <Button size="sm" onClick={() => setReading(false)}>Close</Button>
        </>}>
        <ul className="space-y-3">
          {lines.map(line => <li key={line.label} className={`rounded-panel border px-3 py-2.5 ${line.tone === 'warning'
            ? 'border-amber-500/25 bg-amber-500/[0.06]' : 'border-blue-500/25 bg-blue-500/[0.06]'}`}>
            <div className="mb-1 flex items-center gap-2 text-[11px]">
              <span className={`font-semibold ${line.tone === 'warning' ? 'text-amber-200' : 'text-blue-200'}`}>{attentionCode(line)}</span>
              <span className="text-zinc-500">{line.label === 'Account' ? 'Current account' : line.label === 'Last account' ? 'Previous account' : 'Your mark'}</span>
            </div>
            <p className="select-text whitespace-pre-wrap text-xs leading-relaxed text-zinc-200">{line.text}</p>
          </li>)}
        </ul>
      </Dialog>}
    </td>
    <td className="px-2 py-2">
      {backup && backupDate && <div title={`${fromUnix(backup.created)}\n${formatSize(backup.size)} · ${backupSource}`}>
        {backup.broken != null ? <Badge variant="danger" className="py-0">Broken</Badge>
          : <><time dateTime={backupDate.toISOString()} className="block truncate text-zinc-300">
            {backupDate.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })}</time>
            <span className={`block truncate text-[10px] ${old ? 'font-medium text-amber-300' : 'text-zinc-500'}`}
              title={old ? 'Old backup: the account has changed since. Back it up to refresh it.' : undefined}>{timeAgo(backup.created)}</span></>}
      </div>}
      {!backup && old && <span className="text-[11px] font-medium text-amber-300" title="On a device with no backup yet">No backup</span>}
    </td>
    <td className="px-3 py-2">
      <div className="flex items-center justify-end gap-1.5">
        {activity && <LibraryRestoreStatus activity={activity} />}
        {backup && <RestoreButton compact onClick={() => onRestore({ source: 'phone_manager', id: backup.id, filename: backup.filename, account: row.name })} />}
        <Button type="button" size="icon" variant="ghost" className="h-6 w-6 shrink-0 text-zinc-500 group-hover:text-zinc-200"
          aria-label={`Actions for ${name}`} aria-haspopup="menu" aria-expanded={!!menu.element}
          onMouseDown={event => event.preventDefault()}
          onClick={event => menu.open(event, actions)}>
          <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
        </Button>
      </div>
      {menu.element}
    </td>
  </tr>;
}, (previous, next) => previous.row === next.row && previous.checked === next.checked && previous.old === next.old
  && previous.folder === next.folder && sameActivity(previous.activity, next.activity) && previous.onToggle === next.onToggle
  && previous.onRestore === next.onRestore && previous.onMark === next.onMark && previous.onUseOriginal === next.onUseOriginal);

function LibraryRestoreStatus({ activity }: { activity: Activity }) {
  if (activity.kind === 'waiting') {
    return <Badge className="shrink-0 whitespace-nowrap px-1.5 py-0" title={WAITING[activity.operation]}>Waiting</Badge>;
  }
  const { job } = activity;
  const state = JOB_STATE[job.state];
  const target = job.target;
  const label = activity.kind === 'running' ? 'Restoring' : job.state === 'succeeded' ? 'Restored' : state.label;
  const details = [
    label,
    job.error ?? job.messages[job.messages.length - 1]?.text ?? job.stage,
    target.user_id != null && `${target.phone_label ?? target.phone} · ${target.user_name ?? `user ${target.user_id}`}`,
  ].filter(Boolean).join('\n');
  return <Badge className="shrink-0 whitespace-nowrap px-1.5 py-0" variant={state.variant} title={details}>{label}</Badge>;
}

/** Backups whose Facebook identity is not known: restore one (its identity is then read), or delete it. */
function UnidentifiedBackups({ backups, activities, onRestore, onChanged }: {
  backups: LibraryListingResult['unidentified']; activities: Map<string, Activity>; onRestore: (choice: RestoreChoice) => void;
  onChanged: () => Promise<unknown>;
}) {
  const { showConfirm, showAlert, showToast } = useAppDialog();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [deleting, setDeleting] = useState(false);
  const chosen = backups.filter(backup => selected.has(backup.id));
  const remove = async () => {
    const ok = await showConfirm(`Delete ${chosen.length} unidentified backup${chosen.length === 1 ? '' : 's'} ` +
      `(${formatSize(chosen.reduce((sum, backup) => sum + backup.size, 0))})? The files are removed from this computer and cannot be recovered.`,
      { title: 'Delete backups?', confirmLabel: 'Delete', variant: 'danger' });
    if (!ok) return;
    setDeleting(true);
    try {
      const result = await deleteOwnBackups(chosen.map(backup => backup.id));
      showToast(`Deleted ${result.deleted.length} backup${result.deleted.length === 1 ? '' : 's'}`, 'success');
      setSelected(new Set());
    } catch (reason) {
      await showAlert(errorText(reason, 'Could not delete the backups'), { title: 'Backups not deleted', variant: 'warning' });
    } finally {
      setDeleting(false);
      await onChanged();
    }
  };
  if (backups.length === 0) return <p className="text-xs text-zinc-500">No unidentified backups match this view.</p>;
  return <div className="space-y-2">
    <div className="flex items-center gap-2">
      <p className="flex-1 text-[11px] text-zinc-500">The account in these backups is not known. Restoring one reads who it is and files it under that account.</p>
      <Button size="sm" variant="danger" disabled={!chosen.length} loading={deleting} onClick={() => void remove()}>
        <Trash2 className="mr-1.5 h-3.5 w-3.5" />Delete{chosen.length ? ` (${chosen.length})` : ''}</Button>
    </div>
    <div className="overflow-x-auto rounded-panel border border-border">
      <table className="w-full min-w-[40rem] text-left text-xs">
        <thead className="bg-zinc-900 text-[11px] text-zinc-500">
          <tr><th className="w-8 px-3 py-2"><Checkbox checked={chosen.length === 0 ? false : chosen.length === backups.length ? true : 'indeterminate'}
              ariaLabel="Select every unidentified backup" onCheckedChange={on => setSelected(on ? new Set(backups.map(backup => backup.id)) : new Set())} /></th>
            <th className="px-3 py-2 font-medium">Backup</th><th className="px-3 py-2 font-medium">From</th>
            <th className="px-3 py-2 font-medium">Restore</th><th className="px-3 py-2" /></tr>
        </thead>
        <tbody>
          {backups.map(backup => <tr key={backup.id} className="border-t border-zinc-800/70 align-top">
            <td className="px-3 py-2"><Checkbox checked={selected.has(backup.id)} ariaLabel={`Select ${backup.filename}`}
              onCheckedChange={on => setSelected(previous => setIds(previous, [backup.id], on))} /></td>
            <td className="px-3 py-2"><p className="break-all font-medium text-zinc-100">{backup.filename}</p>
              <p className="flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-500">{formatSize(backup.size)} · {fromUnix(backup.created)}
                {backup.broken != null && <Badge variant="danger">Broken</Badge>}</p></td>
            <td className="px-3 py-2 text-zinc-400">{backup.kind === 'imported'
              ? <><p>Imported{backup.collection ? ` · ${backup.collection}` : ''}</p>{backup.source_filename && <p className="break-all text-[11px] text-zinc-500">{backup.source_filename}</p>}</>
              : <p>{backup.phone_label || backup.phone} · user {backup.user_id}</p>}</td>
            <td className="w-48 px-3 py-2"><RestoreActivity activity={activities.get(backup.id) ?? null} /></td>
            <td className="px-3 py-2 text-right"><RestoreButton onClick={() => onRestore({ source: 'phone_manager', id: backup.id,
              filename: backup.filename, account: null })} /></td>
          </tr>)}
        </tbody>
      </table>
    </div>
  </div>;
}

/** Exports accounts as `|`-separated text (columns picked and ordered here) or as a ZIP in the import
 * format. Both hold passwords and 2FA secrets in plain text. */
function LibraryExportDialog({ uids, scope, onClose, onZipStarted }: {
  uids: string[]; scope: string; onClose: () => void; onZipStarted: (run: LibraryExportRun) => void;
}) {
  const { showToast } = useAppDialog();
  const [format, setFormat] = useState<'text' | 'zip'>('text');
  const [available, setAvailable] = useState<ExportColumn[] | null>(null);
  const [columns, setColumns] = useState<string[]>([]);
  const [header, setHeader] = useState(false);
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  const desktop = isDesktopApp();
  useEffect(() => {
    let current = true;
    fetchExportColumns().then(result => {
      if (!current) return;
      setAvailable(result.columns);
      setColumns(result.default);
    }).catch(reason => { if (current) setError(errorText(reason, 'Could not load the export columns')); });
    return () => { current = false; };
  }, []);
  const label = (id: string) => available?.find(column => column.id === id)?.label ?? id;
  const toggleColumn = (id: string, on: boolean) => setColumns(current => on ? [...current, id] : current.filter(item => item !== id));
  const shift = (index: number, by: number) => setColumns(current => {
    const next = [...current];
    const [moved] = next.splice(index, 1);
    next.splice(index + by, 0, moved);
    return next;
  });
  const reimportable = columns.join('|') === 'name|uid|password|2fa' && !header;
  const start = async () => {
    setError('');
    setWorking(true);
    try {
      if (format === 'zip') {
        const folder = await pickFolder(`Save the ZIP of ${uids.length} account${uids.length === 1 ? '' : 's'} in…`);
        if (!folder) return;
        onZipStarted(await exportIdentitiesZip(uids, folder));
        onClose();
        return;
      }
      const folder = desktop ? await pickFolder(`Save the text file of ${uids.length} account${uids.length === 1 ? '' : 's'} in…`) : null;
      if (desktop && !folder) return;
      const result = await exportIdentitiesText(uids, columns, header, folder ?? undefined);
      if (result.content !== undefined) {
        const link = document.createElement('a');
        link.href = URL.createObjectURL(new Blob([result.content], { type: 'text/plain;charset=utf-8' }));
        link.download = result.filename ?? 'accounts.txt';
        link.click();
        URL.revokeObjectURL(link.href);
      }
      showToast(`Exported ${result.accounts} account${result.accounts === 1 ? '' : 's'}${result.path ? ` to ${result.path}` : ''}`
        + (result.replaced ? `. ${result.replaced} value${result.replaced === 1 ? ' had' : 's had'} a | or line break replaced by a space` : ''),
        result.replaced ? 'warning' : 'success');
      onClose();
    } catch (reason) {
      setError(errorText(reason, 'Could not export the accounts'));
    } finally {
      setWorking(false);
    }
  };
  return <Dialog open onOpenChange={open => { if (!open && !working) onClose(); }} className="max-w-lg"
    title={`Export ${uids.length} account${uids.length === 1 ? '' : 's'}`} description={scope}
    footer={<>
      <Button size="sm" variant="ghost" onClick={onClose} disabled={working}>Cancel</Button>
      <Button size="sm" loading={working} onClick={() => void start()}
        disabled={(format === 'text' && columns.length === 0) || (format === 'zip' && !desktop)}>
        {!working && <Download className="mr-1.5 h-3.5 w-3.5" />}{format === 'zip' || desktop ? 'Choose folder and export' : 'Download'}</Button>
    </>}>
    <div className="space-y-3 text-xs">
      <Tabs value={format} onValueChange={setFormat} ariaLabel="Export format"
        options={[{ value: 'text', label: 'Text file (|)' }, { value: 'zip', label: 'ZIP (import format)' }]} />
      {format === 'text' ? <>
        <p className="text-zinc-400">One account per line, the ticked columns in this order, separated by |.</p>
        {!available && !error && <Spinner label="Loading columns" />}
        {available && <ol className="space-y-0.5 rounded-panel border border-border p-1.5">
          {columns.map((id, index) => <li key={id} className="flex items-center gap-2 rounded px-1.5 py-1 hover:bg-zinc-900">
            <Checkbox checked ariaLabel={`Leave out ${label(id)}`} onCheckedChange={() => toggleColumn(id, false)} />
            <span className="w-5 text-right font-mono text-[11px] text-zinc-500">{index + 1}</span>
            <span className="flex-1 text-zinc-200">{label(id)}</span>
            <button type="button" className="rounded p-1 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-100 disabled:opacity-30"
              disabled={index === 0} aria-label={`Move ${label(id)} up`} onClick={() => shift(index, -1)}><ArrowUp className="h-3 w-3" /></button>
            <button type="button" className="rounded p-1 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-100 disabled:opacity-30"
              disabled={index === columns.length - 1} aria-label={`Move ${label(id)} down`} onClick={() => shift(index, 1)}><ArrowDown className="h-3 w-3" /></button>
          </li>)}
          {available.filter(column => !columns.includes(column.id)).map(column =>
            <li key={column.id} className="flex items-center gap-2 rounded px-1.5 py-1 text-zinc-500 hover:bg-zinc-900">
              <Checkbox checked={false} ariaLabel={`Add ${column.label}`} onCheckedChange={() => toggleColumn(column.id, true)} />
              <span className="w-5" /><span className="flex-1">{column.label}</span>
            </li>)}
        </ol>}
        <label className="flex items-center gap-2 text-zinc-300">
          <Checkbox checked={header} ariaLabel="Start with a line of column names" onCheckedChange={on => setHeader(on === true)} />
          Start with a line of column names</label>
        <p className="text-[11px] text-zinc-500">{reimportable ? 'Name | UID | Password | 2FA with no heading line imports back unchanged.'
          : 'Only Name | UID | Password | 2FA with no heading line imports back unchanged.'} A | or line break inside a value becomes a space.</p>
      </> : <>
        <p className="text-zinc-400">accounts.json with each login, folder, note and mark, and each account’s latest backup as
          &lt;UID&gt;.tgz. Import it here to get the same accounts back. Accounts with no backup go in without one.</p>
        {!desktop && <Alert variant="info">Saving a ZIP needs the desktop app.</Alert>}
      </>}
      <Alert variant="warning">The file holds passwords and 2FA secrets{format === 'zip' ? ' and logged-in Facebook sessions' : ''} in plain text. Keep it private.</Alert>
      {error && <Alert variant="warning">{error}</Alert>}
    </div>
  </Dialog>;
}

/** Imports an accounts ZIP, optionally filing every account in one folder. */
function LibraryImportDialog({ folders, onClose, onFile }: {
  folders: BackupFolder[]; onClose: () => void; onFile: (file: File, folderId: string | null) => void;
}) {
  const [folderId, setFolderId] = useState('zip');
  const picker = useRef<HTMLInputElement>(null);
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title="Import accounts ZIP" description={IDENTITY_IMPORT_SCOPE}
    footer={<>
      <Button size="sm" variant="ghost" onClick={onClose}>Cancel</Button>
      <Button size="sm" onClick={() => picker.current?.click()}><Upload className="mr-1.5 h-3.5 w-3.5" />Choose ZIP</Button>
    </>}>
    <div className="space-y-2 text-xs">
      <Field label="Put the accounts in" htmlFor="library-import-folder"
        description="“As in the ZIP” uses the folder each account has in a ZIP exported from here; other accounts keep theirs or stay in Other.">
        <Select value={folderId} onValueChange={setFolderId} ariaLabel="Folder for the imported accounts"
          options={[{ value: 'zip', label: 'As in the ZIP' }, ...folders.map(folder => ({ value: folder.id, label: folder.name }))]} />
      </Field>
      <input ref={picker} type="file" accept=".zip,application/zip" aria-label="Accounts ZIP" hidden
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) onFile(file, folderId === 'zip' ? null : folderId);
        }} />
    </div>
  </Dialog>;
}

/** How far a ZIP export has got, and where it was saved. */
function LibraryExportProgress({ run, onDismiss }: { run: LibraryExportRun; onDismiss: () => void }) {
  const running = run.state === 'running';
  const percent = run.bytes_total ? Math.min(100, Math.round(run.bytes_done / run.bytes_total * 100)) : running ? 0 : 100;
  return <div className={`rounded-panel border p-3 text-xs ${run.state === 'failed' ? 'border-red-900/60 bg-red-950/20'
    : run.state === 'done' ? 'border-emerald-900/50 bg-emerald-950/10' : 'border-border bg-surface'}`}>
    <div className="flex items-center gap-2">
      {running ? <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-blue-300" aria-hidden="true" />
        : <Download className="h-3.5 w-3.5 shrink-0 text-zinc-400" aria-hidden="true" />}
      <p className="font-medium text-zinc-100">{running ? `Writing the ZIP of ${run.accounts} accounts: backup ${Math.min(run.done + 1, run.total)} of ${run.total}`
        : run.state === 'failed' ? 'The ZIP export stopped' : `Exported ${run.accounts} accounts and ${run.backups ?? 0} backups`}</p>
      <div className="flex-1" />
      {!running && <button type="button" className="rounded p-0.5 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-100"
        aria-label="Dismiss" onClick={onDismiss}><X className="h-3.5 w-3.5" /></button>}
    </div>
    {running && <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-zinc-800" role="progressbar" aria-valuemin={0}
      aria-valuemax={100} aria-valuenow={percent} aria-label="Export progress">
      <div className="h-full rounded-full bg-blue-500 transition-[width]" style={{ width: `${percent}%` }} /></div>}
    <p className="mt-1.5 break-all text-[11px] text-zinc-500">{run.path ?? `To ${run.folder}`}</p>
    {run.missing.length > 0 && <p className="mt-1 text-[11px] text-amber-300">
      {run.missing.length} account{run.missing.length === 1 ? '' : 's'} went in without a backup: its file is no longer on this computer.</p>}
    {run.error && <p className="mt-1 text-[11px] text-red-300">{run.error}</p>}
  </div>;
}
