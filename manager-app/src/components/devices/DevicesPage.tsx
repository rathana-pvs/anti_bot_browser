import { useCallback, useEffect, useRef, useState } from 'react';
import { setIds, useRangeSelect } from '../../hooks/useRangeSelect';
import { ArrowLeftRight, BarChart3, BatteryCharging, BatteryMedium, Check, ChevronRight, CircleAlert, Loader2, Copy, Cpu, Flag, Mail, MemoryStick, ScanSearch, Monitor, PencilLine, Plus, Power, RefreshCw, ScanLine, ShieldAlert, ShieldCheck, Smartphone, Thermometer, Trash2, Usb, UserRound, Users, Wifi } from 'lucide-react';
import { AndroidDevice, AndroidUserRow, DeviceListResponse } from '../../types/device';
import { AutoWarmingDevice, AutoWarmingSummary } from '../../types/automation';
import { Profile, SystemStats } from '../../types/profile';
import { ProxyItem, proxyAddressLabel, proxyOfProfile } from '../../types/proxy';
import { fetchDevices, forgetDevice, readDeviceHealth, makeDevicePrimary, PhoneProxyUnavailableError, renameDevice, restartDevice, scanDevice, setDevicePin, setDeviceTimezone, switchDeviceUser, updateDeviceSettings } from '../../services/devices';
import { PhoneLiveView, SendFilesButton } from './PhoneLiveView';
import { PhoneDrop, PhoneFilesDialog } from '../accounts/PhoneFilesDialog';
import { Dialog } from '../ui/Dialog';
import { Checkbox } from '../ui/Checkbox';
import { Select } from '../ui/Select';
import { formatUtcOffset, phoneTimeReport } from './phoneTime';
import { Readiness, facebookReadiness } from './phoneReadiness';
import { SetupStatusLine } from './SetupStatusLine';
import { API_BASE, fetchAutoWarming, updateAutoWarming } from '../../services/api';
import { cleanPhoneAccount } from '../../services/phoneAccountClean';
import { setUpExistingPhoneAccount } from '../../services/phoneAccountSetup';
import { writeHostClipboardText } from '../../services/clipboard';
import { CopyUid } from '../CopyUid';
import { Alert } from '../ui/Alert';
import { Badge } from '../ui/Badge';
import { Button } from '../ui/Button';
import { openEmailUpdate } from '../../services/emailUpdate';
import { CreatePageOnPhoneDialog } from '../../modules/page-manager/CreatePageOnPhoneDialog';
import { checkFollowersOnPhone, switchOnPhone } from '../../services/pageManager';
import { EmptyState } from '../ui/EmptyState';
import { IconButton } from '../ui/IconButton';
import { useAppDialog } from '../ui/AppDialogProvider';
import { cn } from '../ui/cn';
import { SortButton, SortState, sortRows, useSort } from '../ui/sort';
import { STATUS_LABEL, STATUS_TONE, isAndroid } from '../accounts/accountModel';
import { useAccountHealth } from '../accounts/accountHealth';
import { setVisibleInterval } from '../../services/visibleInterval';
import { isDesktopApp } from '../../services/desktopEnvironment';
import { liveTargetOf, openLiveWindow } from '../live/liveWindows';

const HOT_C = 40;
/** List keys for the two entries that are not phones. ADB serials never take these values. */
const THIS_PC = 'this-pc';
const ADD_PHONE = 'add-phone';
const POLL_INTERVALS = [
  { value: '0', label: 'Off' },
  { value: '5000', label: '5 seconds' },
  { value: '10000', label: '10 seconds' },
  { value: '15000', label: '15 seconds' },
  { value: '30000', label: '30 seconds' },
  { value: '60000', label: '1 minute' },
  { value: '120000', label: '2 minutes' },
];
const POLL_STORAGE_KEY = 'devices.scanInterval';
const RESTART_REFRESH_MS = [5000, 45000, 90000];

const STATE_LABEL: Record<string, { label: string; variant: 'success' | 'warning' | 'danger' | 'neutral' }> = {
  device: { label: 'Online', variant: 'success' },
  unauthorized: { label: 'Allow USB debugging', variant: 'warning' },
  offline: { label: 'Offline', variant: 'neutral' },
};

function stateBadge(device: AndroidDevice) {
  const state = STATE_LABEL[device.state] ?? { label: device.state, variant: 'danger' as const };
  return <Badge variant={state.variant}>{state.label}</Badge>;
}

/** ADB as root: none of the phone's accounts can be used until it is back to normal. */
function rootBadge(device: AndroidDevice) {
  if (device.state !== 'device' || !device.health?.adb_root) return null;
  return <Badge variant="warning" title="ADB on this phone runs as root, so its accounts can't be opened, switched or used by queued jobs. Turn off Rooted debugging in Developer options, or reconnect the phone after a backup.">ADB root · accounts paused</Badge>;
}

/** Whether the phone is rooted, so the list shows it at a glance; nothing when it hasn't been read yet. */
function rootFact(device: AndroidDevice) {
  const root = device.health?.root;
  if (!root) return null;
  return root.rooted
    ? <span className="flex items-center gap-1 text-amber-300" title={root.reasons.length ? `Rooted: ${root.reasons.join(', ')}` : 'Rooted'}><ShieldAlert className="h-3 w-3" />Rooted</span>
    : <span className="flex items-center gap-1" title="No su binary or rooted debugging found"><ShieldCheck className="h-3 w-3" />Not rooted</span>;
}

function roleBadge(device: AndroidDevice) {
  if (device.role === 'primary') return <Badge variant="success">Managed here</Badge>;
  if (device.role === 'secondary') return <Badge variant="warning">Managed by {device.primary_name || 'another PC'}</Badge>;
  return null;
}

const PIN_RE = /^\d{4}$/;

/** The hardware accounts live on: This PC (browser accounts) and physical Android phones. */
export function DevicesPage({ active, profiles, proxies, stats, onImport, onOpenAccount, onOpenPage, onAccountsChanged, onViewAccounts, focus, rescan }: {
  active: boolean; profiles: Profile[]; proxies: ProxyItem[]; stats: SystemStats;
  /** Opens New account for this Android user. */
  onImport: (device: AndroidDevice, user: AndroidUserRow) => void;
  onOpenAccount: (profileId: string) => void;
  /** Opens a Facebook Page in Page Manager. */
  onOpenPage?: (pageId: string) => void;
  /** Reloads accounts after this page added or changed some. */
  onAccountsChanged?: () => Promise<void> | void;
  /** Device to select when another page links here (null is This PC); a new object re-selects it. */
  focus?: { serial: string | null } | null;
  /** Opens the Accounts page showing only this phone's accounts, or This PC's when null. */
  onViewAccounts?: (serial: string | null) => void;
  /** Phone to scan again after one of its users became an account. */
  rescan?: { serial: string } | null;
}) {
  const { showAlert, showConfirm, showPrompt, showToast } = useAppDialog();
  const [data, setData] = useState<DeviceListResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [selected, setSelected] = useState<string>(THIS_PC);
  const [scanning, setScanning] = useState<string | null>(null);
  const [fullScanning, setFullScanning] = useState<string | null>(null);
  // Phones being taken over; each phone has its own lock, so several can be taken over at once.
  const [taking, setTaking] = useState<ReadonlySet<string>>(() => new Set());
  const [viewingUser, setViewingUser] = useState<AndroidUserRow | null>(null);
  // Send files to phone, opened over the screen popup, with any files dropped on the screen.
  const [sendingFiles, setSendingFiles] = useState<{ files?: PhoneDrop[] } | null>(null);
  // Send files shows only while the popup's screen is live and free.
  const [canSendFiles, setCanSendFiles] = useState(false);
  const viewingProfile = viewingUser?.profile_id ? profiles.find(p => p.id === viewingUser.profile_id) ?? null : null;
  useEffect(() => setViewingUser(null), [selected, active]);
  // A switch from the users table: the phone changes user without opening its screen here.
  const [switching, setSwitching] = useState<{ serial: string; userId: number } | null>(null);
  const [switchError, setSwitchError] = useState<{ serial: string; userId: number; message: string } | null>(null);
  const [pollInterval, setPollInterval] = useState(() => {
    try {
      const saved = localStorage.getItem(POLL_STORAGE_KEY);
      return POLL_INTERVALS.some(option => option.value === saved) ? saved! : '10000';
    } catch { return '10000'; }
  });
  const [scanError, setScanError] = useState<{ serial: string; message: string } | null>(null);
  const [warming, setWarming] = useState<AutoWarmingSummary | null>(null);
  const loadWarming = useCallback(() => fetchAutoWarming().then(setWarming).catch(() => undefined), []);
  useEffect(() => {
    if (!active) return;
    void loadWarming();
    return setVisibleInterval(() => void loadWarming(), 15000);
  }, [active, loadWarming]);
  const warmingOf = (key: string) => warming?.devices?.find(item => item.device === key) ?? null;
  const togglePcWarming = async (on: boolean) => {
    try { setWarming(await updateAutoWarming(on)); }
    catch (error) { await showAlert(error instanceof Error ? error.message : 'Could not save', { title: 'Setting not saved', variant: 'danger' }); }
  };
  const scansInFlight = useRef(new Set<string>());

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const next = await fetchDevices();
      setData(next);
      setLoadError('');
      setSelected(current => current === THIS_PC || current === ADD_PHONE || next.devices.some(d => d.serial === current) ? current : next.devices.find(d => d.aliases?.includes(current))?.serial ?? THIS_PC);
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : 'Failed to load phones');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { if (active) void load(); }, [active, load]);

  useEffect(() => { if (focus) setSelected(data?.devices.find(d => d.serial === focus.serial || d.aliases?.includes(focus.serial ?? ''))?.serial ?? focus.serial ?? THIS_PC); }, [focus]);

  const device = data?.devices.find(d => d.serial === selected) ?? null;

  // Only the phone opened here is read for its battery, storage and the rest: reading every phone on
  // every refresh slowed the whole app with many phones connected.
  useEffect(() => {
    if (!active || !device || device.state !== 'device') return;
    const serial = device.serial;
    let current = true;
    readDeviceHealth(serial)
      .then(read => { if (current) setData(list => list && { ...list, devices: list.devices.map(d => d.serial === serial ? { ...d, ...read } : d) }); })
      .catch(() => undefined);
    return () => { current = false; };
  }, [active, device?.serial, device?.state]);
  const takingSelected = !!device && taking.has(device.serial);

  const scan = useCallback(async (serial: string, automatic = false, full = false): Promise<AndroidDevice | null> => {
    if (scansInFlight.current.has(serial)) return null;
    scansInFlight.current.add(serial);
    setScanning(serial);
    if (full) setFullScanning(serial);
    try {
      const scanned = await scanDevice(serial, full);
      setData(current => current && { ...current, devices: current.devices.map(d => d.serial === serial ? { ...d, ...scanned } : d) });
      setScanError(current => current?.serial === serial ? null : current);
      return scanned;
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Scan failed';
      if (automatic) setScanError({ serial, message });
      else await showAlert(message, { title: full ? 'Full scan not done' : 'Could not scan phone', variant: 'danger' });
      return null;
    } finally {
      scansInFlight.current.delete(serial);
      setScanning(current => current === serial ? null : current);
      setFullScanning(current => current === serial ? null : current);
    }
  }, [showAlert]);

  useEffect(() => {
    const delay = Number(pollInterval);
    if (!active || !device || device.state !== 'device' || !delay || viewingUser !== null || takingSelected || switching) return;
    const serial = device.serial;
    let stopped = false;
    let polling = false;
    let timer: ReturnType<typeof setTimeout>;
    const schedule = () => {
      if (!stopped && !polling && !document.hidden) timer = setTimeout(() => void poll(), delay);
    };
    const poll = async () => {
      if (stopped || document.hidden) return;
      polling = true;
      await scan(serial, true);
      polling = false;
      schedule();
    };
    const onVisibility = () => {
      clearTimeout(timer);
      // Returning to the app starts a fresh interval, without a burst of missed scans.
      schedule();
    };
    schedule();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [active, device?.serial, device?.state, pollInterval, viewingUser, takingSelected, switching, scan]);

  // In the desktop app an account's screen opens in its own live window; a user with no account
  // yet (nothing to name the window after) is shown here instead.
  const viewScreen = (user: AndroidUserRow) => {
    const profile = user.profile_id ? profiles.find(p => p.id === user.profile_id) : undefined;
    if (!profile || !isDesktopApp()) { setViewingUser(user); return; }
    openLiveWindow(liveTargetOf(profile)).catch(() => setViewingUser(user));
  };

  const switchTo = async (serial: string, user: AndroidUserRow) => {
    setSwitching({ serial, userId: user.user_id });
    setSwitchError(null);
    try {
      const result = await switchDeviceUser(serial, user.user_id);
      if (!result.ready) setSwitchError({ serial, userId: user.user_id, message: result.reason || 'The phone did not finish switching.' });
    } catch (error) {
      setSwitchError({ serial, userId: user.user_id, message: error instanceof Error ? error.message : 'Failed to switch Android user' });
    } finally {
      setSwitching(null);
      await scan(serial, true);
    }
  };

  useEffect(() => {
    if (rescan) void scan(rescan.serial).then(load);
    // Only a new rescan request triggers this.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rescan]);

  const rename = async (target: AndroidDevice) => {
    const label = await showPrompt('Name shown for this phone.', { title: 'Rename phone', defaultValue: target.label, confirmLabel: 'Rename' });
    if (label === null || !label.trim()) return;
    try {
      await renameDevice(target.serial, label.trim());
      await load();
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Rename failed', { variant: 'danger' });
    }
  };

  const forget = async (target: AndroidDevice) => {
    if (!await showConfirm(`Remove ${target.label} from the list? It reappears when it is connected again.`,
      { title: 'Remove phone', confirmLabel: 'Remove', variant: 'danger' })) return;
    try {
      await forgetDevice(target.serial);
      await load();
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Remove failed', { title: 'Could not remove phone', variant: 'danger' });
    }
  };

  const fullScan = async (target: AndroidDevice) => {
    if (!await showConfirm(`Run a full scan of ${target.label}? Each stopped user whose account is on the phone’s time zone is started for a few seconds to read its companion app, then stopped again. Users on another time zone are not started. Until it finishes, about a minute, the phone can’t switch users or start a queued post.`,
      { title: 'Full scan', confirmLabel: 'Run full scan' })) return;
    const scanned = await scan(target.serial, false, true);
    if (!scanned) return;
    const skipped = scanned.last_scan?.users.filter(user => user.agent_note).length ?? 0;
    showToast(skipped ? `Full scan done. ${skipped} stopped user${skipped === 1 ? ' was' : 's were'} not started; the users table says why.`
      : 'Full scan done', skipped ? 'info' : 'success');
  };

  const restart = async (target: AndroidDevice) => {
    if (!await showConfirm(`Restart ${target.label}? It goes offline for about a minute, and every account on it stops until it is opened again.`,
      { title: 'Restart phone', confirmLabel: 'Restart', variant: 'danger' })) return;
    try {
      await restartDevice(target.serial);
      showToast(`${target.label} is restarting`, 'success');
      // Shows it going offline, then back online.
      RESTART_REFRESH_MS.forEach(delay => window.setTimeout(() => void load(), delay));
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Restart failed', { title: 'Phone not restarted', variant: 'danger' });
    }
  };

  const setTimezone = async (target: AndroidDevice, zone: string) => {
    if (!await showConfirm(`Set ${target.label} to ${zone} (${formatUtcOffset(zone)})? Every Android user on this phone sees the new time at once, and automatic time zone is turned off so Android won’t change it back.`,
      { title: 'Set phone time', confirmLabel: 'Set time' })) return;
    try {
      await setDeviceTimezone(target.serial, zone);
      showToast(`${target.label} now uses ${zone}`, 'success');
      await load();
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Could not set the time zone', { title: 'Phone time not changed', variant: 'danger' });
    }
  };

  const saveSettings = async (target: AndroidDevice, settings: Parameters<typeof updateDeviceSettings>[1]) => {
    try {
      await updateDeviceSettings(target.serial, settings);
      await load();
      if (settings.auto_warming !== undefined) void loadWarming();
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Could not save', { title: 'Setting not saved', variant: 'danger' });
    }
  };

  // Existing companion accounts and restored/read logins all run the normal setup flow.
  const [settingUp, setSettingUp] = useState<string | null>(null);
  const setUp = async (target: AndroidDevice, user: AndroidUserRow) => {
    setSettingUp(`${target.serial}:${user.user_id}`);
    try {
      const { profile } = await setUpExistingPhoneAccount(target.serial, user.user_id);
      showToast(`${profile.name}: setup started`, 'success');
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Could not set up the account', { title: 'Account not set up', variant: 'danger' });
    } finally {
      // The account may have been created even if starting its setup failed.
      try {
        await Promise.all([scan(target.serial), onAccountsChanged?.()]);
        await load();
      } catch (error) {
        await showAlert(error instanceof Error ? error.message : 'Could not refresh the phone', { title: 'Refresh failed', variant: 'warning' });
      }
      setSettingUp(null);
    }
  };

  // Several users set up in one go: each account is added and its setup started in turn. The setups
  // then run one after another on the phone, since each waits for the phone's lock.
  const [setupBatch, setSetupBatch] = useState<{ serial: string; done: number; total: number; current: string } | null>(null);
  const setUpMany = async (target: AndroidDevice, users: AndroidUserRow[]) => {
    if (!users.length) return;
    const failures: string[] = [];
    let started = 0;
    let ranOutOfProxies = false;
    try {
      for (const [index, user] of users.entries()) {
        const label = user.facebook_identity?.name || user.agent?.account?.name || user.name || `User ${user.user_id}`;
        setSetupBatch({ serial: target.serial, done: index, total: users.length, current: label });
        try {
          await setUpExistingPhoneAccount(target.serial, user.user_id);
          started += 1;
        } catch (error) {
          failures.push(`${label}: ${error instanceof Error ? error.message : 'could not set up'}`);
          if (error instanceof PhoneProxyUnavailableError) {
            ranOutOfProxies = true;
            break;
          }
        }
      }
    } finally {
      try {
        await Promise.all([scan(target.serial), onAccountsChanged?.()]);
        await load();
      } catch (error) {
        failures.push(`Could not refresh the phone: ${error instanceof Error ? error.message : 'refresh failed'}`);
      }
      setSetupBatch(null);
    }
    if (failures.length) {
      await showAlert(`Started setup for ${started} of ${users.length} accounts. ${failures.join(' · ')}`,
        { title: ranOutOfProxies ? 'Setup stopped' : 'Some accounts not set up', variant: 'danger' });
    } else {
      showToast(`Setup started for ${started} account${started === 1 ? '' : 's'}. They run one after another on the phone.`, 'success');
    }
  };

  const takeOver = async (target: AndroidDevice) => {
    const locked = target.last_scan?.users.some(user => user.agent?.pin_set);
    let pin: string | undefined;
    let forgotPin = false;
    if (locked) {
      const entered = await showPrompt('This phone has a PIN. Enter its 4 digits. Leave it empty if you forgot it: each account’s proxy is then '
        + 'matched in this PC’s proxy pool instead.', { title: 'Make this PC primary', confirmLabel: 'Continue' });
      if (entered === null) return;
      if (entered.trim() && !PIN_RE.test(entered.trim())) {
        await showAlert('The PIN is 4 digits.', { variant: 'warning' });
        return;
      }
      pin = entered.trim() || undefined;
      forgotPin = !pin;
    } else if (!await showConfirm(`Manage ${target.label} from this PC? Its accounts and their proxies (with passwords) are copied from the `
      + 'phone, and the other PC sees this phone as managed by another PC.', { title: 'Make this PC primary', confirmLabel: 'Make primary' })) return;
    setTaking(current => new Set(current).add(target.serial));
    try {
      const result = await makeDevicePrimary(target.serial, { pin, forgotPin });
      const waiting = result.accounts.filter(account => account.status === 'needs_proxy');
      await Promise.all([onAccountsChanged?.(), scan(target.serial)]);
      await load();
      if (waiting.length) await showAlert(`${waiting.length} ${waiting.length === 1 ? 'account needs' : 'accounts need'} a proxy from this PC: `
        + `${waiting.map(account => account.reason).filter(Boolean)[0] ?? ''} Open each account and choose a proxy.`, { title: `This PC is primary for ${target.label}`, variant: 'warning' });
      else showToast(`${target.label} is managed from this PC`, 'success');
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Could not take the phone over', { title: `${target.label} not made primary`, variant: 'danger' });
    } finally {
      setTaking(current => { const next = new Set(current); next.delete(target.serial); return next; });
    }
  };

  const changePin = async (target: AndroidDevice, remove: boolean) => {
    let pin: string | null = null;
    if (!remove) {
      const entered = await showPrompt('4 digits. Another PC needs this PIN to take this phone over with its proxy passwords.',
        { title: target.pin_set ? 'Change PIN' : 'Set a PIN', confirmLabel: 'Save PIN' });
      if (entered === null) return;
      if (!PIN_RE.test(entered.trim())) {
        await showAlert('The PIN is 4 digits.', { variant: 'warning' });
        return;
      }
      pin = entered.trim();
    } else if (!await showConfirm('Remove the PIN? Any PC could then take this phone over with its proxy passwords.',
      { title: 'Remove PIN', confirmLabel: 'Remove', variant: 'danger' })) return;
    try {
      await setDevicePin(target.serial, pin);
      showToast(pin ? 'PIN saved on the phone' : 'PIN removed', 'success');
      await load();
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Could not save the PIN', { title: 'PIN not saved', variant: 'danger' });
    }
  };

  // An offline phone with no accounts is hidden (unless it is the one open). Online phones come
  // first, then by name (natural order, so "Pixel 7" comes before "Pixel 10").
  const phones = (data?.devices ?? []).filter(d => d.state === 'device' || (d.profile_count ?? 0) > 0 || d.serial === selected).sort((a, b) =>
    Number(b.state === 'device') - Number(a.state === 'device')
    || a.label.localeCompare(b.label, undefined, { numeric: true, sensitivity: 'base' })
    || a.serial.localeCompare(b.serial));
  return <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
    <header className="flex items-center gap-3 border-b border-border px-5 py-3">
      <div className="min-w-0 flex-1">
        <h1 className="flex items-center gap-2 text-sm font-semibold text-zinc-100">Devices
          {phones.length > 0 && <span className="text-xs font-normal text-zinc-400" title="Phones in the list below that are connected over ADB, out of all phones listed">
            {phones.filter(d => d.state === 'device').length} of {phones.length} {phones.length === 1 ? 'phone' : 'phones'} online</span>}
        </h1>
        <p className="text-[11px] text-zinc-500">This PC runs browser accounts. Each Android user on a phone can hold one account. An account never moves between devices.</p>
      </div>
      <Button variant="outline" size="sm" onClick={() => void load()} loading={loading}>
        <RefreshCw className="mr-1.5 h-3.5 w-3.5" />Refresh
      </Button>
    </header>

    {/* Side by side, the device list and the open device scroll on their own; stacked, the page scrolls. */}
    <div className="min-h-0 flex-1 overflow-y-auto p-5 lg:flex lg:flex-col lg:overflow-hidden">
      {loadError && data && <Alert variant="warning" className="mb-4 shrink-0">
        <p className="font-medium">Couldn’t refresh phones</p>
        <p className="mt-1">Your last loaded phones are still shown. Try refreshing again.</p>
      </Alert>}
      {data && !data.adb_available && <Alert variant="warning" className="mb-4 shrink-0">
        <p className="font-medium">ADB is not available</p>
        <p className="mt-0.5 text-amber-200/80">{data.adb_error} Install Android platform-tools on this computer, then press Refresh.</p>
      </Alert>}

      <div className="grid gap-5 lg:min-h-0 lg:flex-1 lg:grid-cols-[18rem_minmax(0,1fr)] lg:grid-rows-[minmax(0,1fr)]">
        <div className="space-y-2 lg:-m-1 lg:min-h-0 lg:overflow-y-auto lg:p-1" role="list" aria-label="Devices">
          <PcCard profiles={profiles} stats={stats} selected={selected === THIS_PC} onSelect={() => setSelected(THIS_PC)} />
          {phones.map(item => <DeviceCard key={item.serial} device={item} timeIssue={(() => { const report = phoneTimeReport(item, profiles, proxies); return report.mixed || report.mismatched.length > 0; })()} selected={item.serial === selected}
            onSelect={() => setSelected(item.serial)} />)}
          {phones.length === 0 && <button type="button" role="listitem" onClick={() => setSelected(ADD_PHONE)} aria-current={selected === ADD_PHONE ? 'true' : undefined}
            className={cn('flex w-full items-center gap-2 rounded-panel border border-dashed p-3 text-left text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500',
              selected === ADD_PHONE ? 'border-blue-700 bg-blue-950/25 text-zinc-100' : 'border-zinc-700 text-zinc-400 hover:bg-zinc-900')}>
            <Plus className="h-4 w-4 shrink-0" aria-hidden="true" />{loadError && !data ? 'Phones unavailable' : 'Add a phone'}
          </button>}
        </div>

        <div className="min-w-0 lg:-m-1 lg:min-h-0 lg:overflow-y-auto lg:p-1">
        {selected === THIS_PC && <PcDetail profiles={profiles} stats={stats} onOpenAccount={onOpenAccount} onViewAccounts={onViewAccounts && (() => onViewAccounts(null))}
          warming={warmingOf('pc')} onToggleWarming={(on) => void togglePcWarming(on)} />}
        {selected === ADD_PHONE && (loadError && !data
          ? <PhoneUnavailable error={loadError} loading={loading} onRetry={() => void load()} />
          : <ConnectPhone loading={loading} onCheck={() => void load()} />)}
        {device && <section aria-label={device.label} className="min-w-0 rounded-panel border border-zinc-800 bg-surface/70 lg:flex lg:h-full lg:flex-col">
          <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-zinc-800 px-4 py-3">
            <div className="min-w-0 flex-1">
              <p className="flex items-center gap-2 truncate text-sm font-semibold text-zinc-100">{device.label} {stateBadge(device)} {rootBadge(device)} {roleBadge(device)}</p>
              <p className="truncate text-[11px] text-zinc-500">
                {[device.manufacturer, device.model, device.android_version && `Android ${device.android_version}`, device.serial].filter(Boolean).join(' · ')}
              </p>
            </div>
            {onViewAccounts && <Button size="sm" variant="outline" onClick={() => onViewAccounts(device.serial)} title="Open the Accounts page showing only this phone’s accounts">
              <Users className="mr-1.5 h-3.5 w-3.5" />View accounts</Button>}
            <Button size="sm" onClick={() => void scan(device.serial)} loading={scanning === device.serial && fullScanning !== device.serial}
              disabled={device.state !== 'device' || scanning === device.serial}
              title="Reads the phone's users. Stopped users keep the companion app details from their last read.">
              <ScanLine className="mr-1.5 h-3.5 w-3.5" />Scan phone
            </Button>
            <IconButton aria-label="Full scan" title={fullScanning === device.serial ? 'Full scan running…' : 'Full scan: also reads stopped users’ companion apps'}
              disabled={device.state !== 'device' || scanning === device.serial} onClick={() => void fullScan(device)}>
              {fullScanning === device.serial ? <Loader2 className="h-4 w-4 animate-spin" /> : <ScanSearch className="h-4 w-4" />}
            </IconButton>
            <IconButton aria-label="Restart phone" title="Restart phone" disabled={device.state !== 'device'} onClick={() => void restart(device)}><Power className="h-4 w-4" /></IconButton>
            <IconButton aria-label="Rename phone" onClick={() => void rename(device)}><PencilLine className="h-4 w-4" /></IconButton>
            <IconButton aria-label="Remove phone" onClick={() => void forget(device)}><Trash2 className="h-4 w-4" /></IconButton>
          </div>
          {/* Side by side, the phone's settings take at most half the panel and the users table scrolls on its own. */}
          <div className="lg:max-h-[50%] lg:shrink-0 lg:overflow-y-auto">
          <div className="flex flex-wrap items-center gap-2 px-4 pt-3 text-xs text-zinc-400">
            <span>Auto-scan</span>
            <Select value={pollInterval} options={POLL_INTERVALS} ariaLabel="Phone scan interval" className="w-36"
              onValueChange={value => {
                setPollInterval(value);
                try { localStorage.setItem(POLL_STORAGE_KEY, value); } catch { /* Keep the preference for this session. */ }
              }} />
            <span className="text-[11px] text-zinc-500">Only the selected phone, while this page is visible.</span>
          </div>
          {scanError?.serial === device.serial && <div className="px-4 pt-3"><Alert variant="warning">
            Couldn’t auto-scan this phone: {scanError.message} Last scanned users are still shown.
          </Alert></div>}
          {device.role === 'secondary' && <div className="px-4 pt-3"><Alert variant="warning">
            <div className="flex flex-wrap items-center gap-2">
              <span className="min-w-0 flex-1">{device.primary_name || 'Another PC'} set this phone up. Its accounts work here, but only that PC can change them.
                Make this PC primary to manage it from here, for example when the other PC is gone.</span>
              <Button size="sm" variant="outline" loading={takingSelected} disabled={device.state !== 'device'} onClick={() => void takeOver(device)}>Make this PC primary</Button>
            </div>
          </Alert></div>}
          {device.role === 'primary' && <div className="flex flex-wrap items-center gap-2 px-4 pt-3 text-xs text-zinc-300">
            <span className="min-w-0 flex-1"><span className="font-medium">PIN {device.pin_set ? 'on' : 'off'}</span>
              <span className="block text-[11px] text-zinc-500">{device.pin_set
                ? 'Another PC needs this PIN to take this phone over with its proxy passwords.'
                : 'Optional. Without it, another PC can take this phone over with its proxy passwords.'}</span></span>
            <Button size="sm" variant="outline" disabled={device.state !== 'device'} onClick={() => void changePin(device, false)}>{device.pin_set ? 'Change PIN' : 'Set a PIN'}</Button>
            {device.pin_set && <Button size="sm" variant="ghost" disabled={device.state !== 'device'} onClick={() => void changePin(device, true)}>Remove PIN</Button>}
          </div>}
          <div className="space-y-2 px-4 pt-3">
            <SettingCheckbox label="Switch accounts from this app only" checked={device.switch_from_app_only !== false}
              disabled={device.state !== 'device'} onChange={(on) => void saveSettings(device, { switch_from_app_only: on })}
              hint="Hides the user switcher on the phone, so accounts change only with Open on phone, where the proxy and time are checked first. Signing in still works on the phone after it opens." />
            {device.switch_from_app_only !== false && device.health?.user_switcher === true && <p className="flex flex-wrap items-center gap-2 pl-6 text-[11px] text-amber-300">
              The phone shows its user switcher again (turned on in Settings).
              <Button size="sm" variant="outline" onClick={() => void saveSettings(device, { switch_from_app_only: true })}>Hide it</Button></p>}
            <SettingCheckbox label="One account at a time" checked={device.one_account_at_a_time !== false}
              onChange={(on) => void saveSettings(device, { one_account_at_a_time: on })}
              hint="Opening an account stops this phone’s other accounts and sets the phone’s time to that account’s proxy, so nothing runs in the background on the wrong time or uses resources. Opening takes up to about two minutes while the proxy is checked." />
            <SettingCheckbox label="Follow active hours" checked={device.active_hours !== false}
              onChange={(on) => void saveSettings(device, { active_hours: on })}
              hint="Scheduled posts on this phone wait for each account’s active hours, by this PC’s time. Turn off to start them at their scheduled time. Warming always keeps to active hours." />
            <SettingCheckbox label="Auto warming" checked={device.auto_warming === true}
              onChange={(on) => void saveSettings(device, { auto_warming: on })} hint={WARMING_HINT}
              status={warmingStatus(warmingOf(device.serial), profiles)} />
          </div>
          <DeviceWarnings device={device} profiles={profiles} proxies={proxies} onSetTimezone={(zone) => void setTimezone(device, zone)} />
          {active && viewingUser && device.state === 'device' && <Dialog open
            onOpenChange={(open) => { if (!open) { setViewingUser(null); setSendingFiles(null); setCanSendFiles(false); void scan(device.serial, true); } }}
            title={`${device.label} · ${viewingUser.profile_name || viewingUser.name}`} className="max-w-sm"
            actions={viewingProfile && canSendFiles && <SendFilesButton onClick={() => setSendingFiles({})} />}>
            <div className="flex h-[min(75vh,48rem)] min-h-0">
              <PhoneLiveView key={`${device.serial}:${viewingUser.user_id}`} autoStart screenOnly
                runtime={{ kind: 'android_user', device_serial: device.serial,
                  android_user_id: viewingUser.user_id, android_user_serial: viewingUser.user_serial,
                  android_user_name: viewingUser.profile_name || viewingUser.name }}
                onSendFiles={viewingProfile ? (files) => setSendingFiles({ files }) : undefined} onCanSendFiles={setCanSendFiles} />
            </div>
            {viewingProfile && sendingFiles && <PhoneFilesDialog profile={viewingProfile} initialFiles={sendingFiles.files}
              onClose={() => setSendingFiles(null)} />}
          </Dialog>}
          </div>
          <UsersTable device={device} profiles={profiles} proxies={proxies} onView={viewScreen} onSwitch={(user) => void switchTo(device.serial, user)}
            switchingUserId={switching?.serial === device.serial ? switching.userId : null}
            switchError={switchError?.serial === device.serial ? switchError : null} onImport={(user) => onImport(device, user)}
            onSetUp={(user) => void setUp(device, user)}
            onSetUpMany={(users) => void setUpMany(device, users)}
            setupBatch={setupBatch?.serial === device.serial ? setupBatch : null}
            settingUpUserId={settingUp?.startsWith(`${device.serial}:`) ? Number(settingUp.slice(device.serial.length + 1)) : null}
            onOpenAccount={onOpenAccount} onOpenPage={onOpenPage} onAccountsChanged={onAccountsChanged}
            onAccountsRemoved={async () => { await Promise.all([onAccountsChanged?.(), load()]); }} />
        </section>}
        </div>
      </div>
    </div>
  </div>;
}

function ConnectPhone({ loading, onCheck }: { loading: boolean; onCheck: () => void }) {
  return <section className="min-w-0 overflow-hidden rounded-panel border border-border bg-surface/70">
    <div className="flex flex-col items-center px-6 py-10 text-center sm:px-10">
      <div className="mb-5 flex h-16 w-16 items-center justify-center rounded-2xl border border-teal-500/20 bg-teal-500/10 text-teal-300">
        <Smartphone className="h-8 w-8" aria-hidden="true" />
      </div>
      <h2 className="text-base font-semibold text-zinc-100">Connect your first phone</h2>
      <p className="mt-2 max-w-sm text-xs leading-5 text-zinc-400">Your Android phones and their accounts will appear here once connected.</p>
      <ol className="my-7 w-full max-w-md space-y-4 text-left">
        {[
          { icon: Usb, title: 'Connect with USB', description: 'Use a USB cable that supports data transfer.' },
          { icon: ShieldCheck, title: 'Allow USB debugging', description: 'Enable USB debugging in Developer options, then unlock the phone and allow this computer.' },
          { icon: RefreshCw, title: 'Refresh your phones', description: 'Check for connected phones when you’re ready.' },
        ].map(({ icon: Icon, title, description }, index) => <li key={title} className="flex gap-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-control bg-elevated text-zinc-400"><Icon className="h-4 w-4" aria-hidden="true" /></span>
          <div><p className="text-xs font-medium text-zinc-200">{index + 1}. {title}</p><p className="mt-1 text-xs leading-5 text-zinc-500">{description}</p></div>
        </li>)}
      </ol>
      <Button onClick={onCheck} loading={loading}><RefreshCw className={cn('h-3.5 w-3.5', loading && 'animate-spin')} aria-hidden="true" />{loading ? 'Checking for phones…' : 'Check for phones'}</Button>
    </div>
  </section>;
}

function pcFacts(profiles: Profile[], stats: SystemStats) {
  const accounts = profiles.filter(p => !isAndroid(p));
  const runtime = stats.runtime;
  return {
    accounts,
    running: accounts.filter(p => p.status === 'running').length,
    cpu: runtime?.cpu_percent ?? stats.cpu_percent,
    usedMb: runtime?.used_memory_mb ?? stats.used_memory_mb,
    totalMb: runtime?.total_memory_mb ?? stats.total_memory_mb,
  };
}

const gb = (mb: number) => (mb / 1024).toFixed(1);

function PcCard({ profiles, stats, selected, onSelect }: { profiles: Profile[]; stats: SystemStats; selected: boolean; onSelect: () => void }) {
  const facts = pcFacts(profiles, stats);
  return <button type="button" role="listitem" onClick={onSelect} aria-current={selected ? 'true' : undefined}
    className={cn('w-full rounded-panel border p-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500',
      selected ? 'border-blue-700 bg-blue-950/25' : 'border-zinc-800 bg-surface/70 hover:bg-zinc-900')}>
    <div className="flex items-center gap-2">
      <Monitor className="h-4 w-4 shrink-0 text-violet-300" />
      <span className="min-w-0 flex-1 truncate text-xs font-medium text-zinc-100">This PC</span>
      {stats.docker_running ? <Badge variant="success">Online</Badge> : <Badge variant="danger">Docker offline</Badge>}
    </div>
    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-zinc-400">
      <span>{facts.running} of {facts.accounts.length} running</span>
      {facts.cpu != null && <span className="flex items-center gap-1"><Cpu className="h-3 w-3" />{Math.round(facts.cpu)}%</span>}
      {facts.totalMb > 0 && <span className="flex items-center gap-1"><MemoryStick className="h-3 w-3" />{gb(facts.usedMb)} / {gb(facts.totalMb)} GB</span>}
    </div>
  </button>;
}

const WARMING_HINT = 'Short read-only visits keep this device’s accounts active. Auto warming picks which account and when, uses spare time only and always gives way to posts. Turning it off lets a running visit finish.';

/** Only while a visit runs: who is on one, or that it finishes by itself after the switch went off. */
function warmingStatus(device: AutoWarmingDevice | null, profiles: Profile[]): string | null {
  if (!device || device.running.length === 0) return null;
  const names = device.running.map(id => profiles.find(p => p.id === id)?.name || id).join(', ');
  return device.enabled ? `Now: ${names}` : `${names}’s visit finishes by itself`;
}

/** A setting with its label only; what it does shows on hover. */
function SettingCheckbox({ label, hint, checked, disabled, onChange, status }: {
  label: string; hint: string; checked: boolean; disabled?: boolean; onChange: (on: boolean) => void; status?: string | null;
}) {
  return <label title={hint} className="flex w-fit cursor-pointer items-center gap-2 text-xs text-zinc-300">
    <Checkbox checked={checked} onCheckedChange={onChange} ariaLabel={label} disabled={disabled} />
    <span className="font-medium">{label}</span>
    {status && <span className="text-[11px] text-zinc-500">· {status}</span>}
  </label>;
}

function PcDetail({ profiles, stats, onOpenAccount, onViewAccounts, warming, onToggleWarming }: {
  profiles: Profile[]; stats: SystemStats; onOpenAccount: (profileId: string) => void; onViewAccounts?: () => void;
  warming: AutoWarmingDevice | null; onToggleWarming: (on: boolean) => void;
}) {
  const facts = pcFacts(profiles, stats);
  return <section aria-label="This PC" className="min-w-0 rounded-panel border border-zinc-800 bg-surface/70">
    <div className="flex flex-wrap items-center gap-2 border-b border-zinc-800 px-4 py-3">
      <div className="min-w-0 flex-1">
        <p className="flex items-center gap-2 truncate text-sm font-semibold text-zinc-100">This PC {stats.docker_running ? <Badge variant="success">Online</Badge> : <Badge variant="danger">Docker offline</Badge>}</p>
        <p className="truncate text-[11px] text-zinc-500">Each browser account runs in its own container on this computer.</p>
      </div>
      {onViewAccounts && <Button size="sm" variant="outline" onClick={onViewAccounts} title="Open the Accounts page showing only This PC’s accounts">
        <Users className="mr-1.5 h-3.5 w-3.5" />View accounts</Button>}
    </div>
    <div className="space-y-2 px-4 pt-3">
      <p className="text-[11px] text-zinc-500">{[
        `${facts.running} of ${facts.accounts.length} browsers running`,
        facts.cpu != null && `CPU ${Math.round(facts.cpu)}%`,
        facts.totalMb > 0 && `RAM ${gb(facts.usedMb)} / ${gb(facts.totalMb)} GB`,
      ].filter(Boolean).join(' · ')}</p>
      {!stats.docker_running && <Alert variant="warning">Docker isn’t running, so browser accounts can’t start. Open Setup and repair from Settings.</Alert>}
      <SettingCheckbox label="Auto warming" checked={warming?.enabled === true} disabled={!warming}
        onChange={onToggleWarming} hint={WARMING_HINT} status={warmingStatus(warming, profiles)} />
    </div>
    <div className="p-4">
      {facts.accounts.length === 0
        ? <EmptyState icon={<Monitor className="h-6 w-6" />} title="No browser accounts yet" description="Create an account on This PC from the Accounts page." />
        : <div className="overflow-x-auto rounded-control border border-zinc-800">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-900/60 text-[11px] text-zinc-500">
              <tr><th className="px-3 py-2 font-medium">Account</th><th className="px-3 py-2 font-medium">Folder</th><th className="px-3 py-2 font-medium">Status</th></tr>
            </thead>
            <tbody>
              {facts.accounts.map(account => <tr key={account.id} className="border-t border-zinc-800/70">
                <td className="px-3 py-2.5">
                  <button type="button" title="Open this account" className="inline-flex max-w-full items-center gap-1.5 text-blue-300 underline-offset-2 hover:underline" onClick={() => onOpenAccount(account.id)}>
                    <UserRound className="h-3.5 w-3.5 shrink-0" aria-hidden="true" /><span className="truncate">{account.name}</span></button>
                </td>
                <td className="px-3 py-2.5 text-zinc-400">{account.group || 'No folder'}</td>
                <td className={cn('px-3 py-2.5', STATUS_TONE[account.status])}>{STATUS_LABEL[account.status]}</td>
              </tr>)}
            </tbody>
          </table>
        </div>}
    </div>
  </section>;
}

function PhoneUnavailable({ error, loading, onRetry }: { error: string; loading: boolean; onRetry: () => void }) {
  const notFound = error.trim().toLowerCase() === 'not found';
  const [checkedAt, setCheckedAt] = useState<Date | null>(null);
  const [wasLoading, setWasLoading] = useState(loading);
  const [copied, setCopied] = useState(false);
  if (wasLoading !== loading) {
    setWasLoading(loading);
    if (!loading) setCheckedAt(new Date());
  }
  const details = `GET ${API_BASE}/devices\n${error}`;
  const copy = async () => {
    try {
      await writeHostClipboardText(details);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch { /* clipboard unavailable; details stay visible */ }
  };
  return <section role="alert" className="mx-auto mt-6 max-w-lg overflow-hidden rounded-panel border border-border bg-surface/70 sm:mt-12">
    <div className="flex flex-col items-center px-6 pb-7 pt-8 text-center sm:px-10">
      <div className="relative mb-5 flex h-14 w-14 items-center justify-center rounded-2xl border border-amber-500/20 bg-amber-500/10">
        <Smartphone className="h-7 w-7 text-amber-300/90" aria-hidden="true" />
        <CircleAlert className="absolute -bottom-1.5 -right-1.5 h-5 w-5 rounded-full bg-surface text-amber-400 ring-4 ring-surface" aria-hidden="true" />
      </div>
      <h2 className="text-base font-semibold text-zinc-100">{notFound ? 'Phone support isn’t running' : 'Couldn’t load your phones'}</h2>
      <p className="mt-2 max-w-sm text-xs leading-5 text-zinc-400">{notFound
        ? 'The local service running now is an older version without phone management. Quit and reopen Automat FB to load the updated service.'
        : 'The local service didn’t respond. Make sure Automat FB’s service is running, then try again.'}</p>
      <Button className="mt-6" onClick={onRetry} loading={loading}>
        <RefreshCw className={cn('h-3.5 w-3.5', loading && 'animate-spin')} aria-hidden="true" />{loading ? 'Checking…' : 'Try again'}
      </Button>
      <p className="mt-3 h-4 text-[11px] text-zinc-500" aria-live="polite">
        {checkedAt && !loading && `Still unavailable · checked ${checkedAt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`}
      </p>
    </div>
    <details className="group border-t border-border text-xs text-zinc-500">
      <summary className="flex cursor-pointer list-none items-center gap-1.5 px-5 py-3 hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-blue-400 [&::-webkit-details-marker]:hidden">
        <ChevronRight className="h-3.5 w-3.5 transition-transform group-open:rotate-90" aria-hidden="true" />Technical details
      </summary>
      <div className="flex items-start gap-3 px-5 pb-4">
        <pre className="min-w-0 flex-1 whitespace-pre-wrap break-words rounded-control bg-elevated px-3 py-2 font-mono text-[11px] leading-5 text-zinc-400">{details}</pre>
        <IconButton aria-label={copied ? 'Copied' : 'Copy technical details'} onClick={() => void copy()}>
          {copied ? <Check className="h-4 w-4 text-emerald-400" /> : <Copy className="h-4 w-4" />}
        </IconButton>
      </div>
    </details>
  </section>;
}

function DeviceCard({ device, timeIssue, selected, onSelect }: { device: AndroidDevice; timeIssue: boolean; selected: boolean; onSelect: () => void }) {
  const battery = device.health?.battery;
  const hot = (battery?.temperature_c ?? 0) >= HOT_C;
  return <button type="button" role="listitem" onClick={onSelect} aria-current={selected ? 'true' : undefined}
    className={cn('w-full rounded-panel border p-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500',
      selected ? 'border-blue-700 bg-blue-950/25' : 'border-zinc-800 bg-surface/70 hover:bg-zinc-900')}>
    <div className="flex items-center gap-2">
      <Smartphone className="h-4 w-4 shrink-0 text-zinc-400" />
      <span className="min-w-0 flex-1 truncate text-xs font-medium text-zinc-100">{device.label}</span>
      {stateBadge(device)}
      {rootBadge(device)}
    </div>
    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-zinc-400">
      {device.connection === 'usb' && <span className="flex items-center gap-1"><Usb className="h-3 w-3" />USB</span>}
      {device.connection === 'wifi' && <span className="flex items-center gap-1"><Wifi className="h-3 w-3" />Wi-Fi</span>}
      {battery?.level != null && <span className="flex items-center gap-1">
        {battery.charging ? <BatteryCharging className="h-3 w-3" /> : <BatteryMedium className="h-3 w-3" />}{battery.level}%</span>}
      {battery?.temperature_c != null && <span className={cn('flex items-center gap-1', hot && 'text-amber-300')}>
        <Thermometer className="h-3 w-3" />{battery.temperature_c.toFixed(0)}°C</span>}
      {device.health?.cpu_percent != null && <span className="flex items-center gap-1"><Cpu className="h-3 w-3" />{device.health.cpu_percent}%</span>}
      {device.health?.memory && <span className="flex items-center gap-1"><MemoryStick className="h-3 w-3" />{gb(device.health.memory.used_mb)} / {gb(device.health.memory.total_mb)} GB</span>}
      <span>{device.profile_count ?? 0} {device.profile_count === 1 ? 'account' : 'accounts'}</span>
      {rootFact(device)}
      {timeIssue && <span className="text-amber-300">Time mismatch</span>}
    </div>
  </button>;
}

function DeviceWarnings({ device, profiles, proxies, onSetTimezone }: {
  device: AndroidDevice; profiles: Profile[]; proxies: ProxyItem[]; onSetTimezone: (zone: string) => void;
}) {
  const health = device.health;
  const time = phoneTimeReport(device, profiles, proxies);
  const describe = (entries: typeof time.accounts) => entries.map(entry => `${entry.profile.name} (${entry.zone}, ${formatUtcOffset(entry.zone)})`).join(', ');
  const warnings: string[] = [];
  if (device.state === 'unauthorized') warnings.push('Unlock the phone and accept the "Allow USB debugging" prompt for this computer.');
  if (device.state === 'offline') warnings.push('This phone is not connected. Check the cable or Wi-Fi debugging.');
  if ((health?.battery?.temperature_c ?? 0) >= HOT_C) warnings.push(`The phone is hot (${health!.battery!.temperature_c!.toFixed(0)}°C). Let it cool before running jobs.`);
  if (health?.free_storage_mb != null && health.free_storage_mb < 1024) warnings.push(`Only ${health.free_storage_mb} MB of storage is free.`);
  const facts = [
    time.zone && `Time ${time.zone} (${formatUtcOffset(time.zone)}${time.auto ? ', automatic' : ''})`,
    health?.cpu_percent != null && `CPU ${health.cpu_percent}%`,
    health?.memory && `RAM ${gb(health.memory.used_mb)} / ${gb(health.memory.total_mb)} GB`,
    health?.free_storage_mb != null && (health.storage_total_mb
      ? `Storage ${gb(health.free_storage_mb)} GB free of ${gb(health.storage_total_mb)} GB`
      : `${gb(health.free_storage_mb)} GB free`),
    health?.facebook_version && `Facebook ${health.facebook_version}`,
  ].filter(Boolean);
  return <div className="space-y-2 px-4 pt-3">
    {facts.length > 0 && <p className="text-[11px] text-zinc-500">{facts.join(' · ')}</p>}
    {warnings.map(text => <Alert key={text} variant="warning">{text}</Alert>)}
    {time.mixed
      ? <Alert variant="warning">Accounts on this phone need different times: {describe(time.accounts)}. A phone has one time zone for all its accounts, so use proxies on the same time for accounts that share a phone.</Alert>
      : time.suggested && <Alert variant="warning">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 flex-1">{time.mismatched.length > 0
            ? `The phone is on ${time.zone} (${formatUtcOffset(time.zone!)}), but its accounts’ proxies are on ${describe(time.mismatched)}.`
            : 'Automatic time zone is on, so Android can change the phone’s time away from its accounts’ proxies.'}</span>
          <Button size="sm" variant="outline" onClick={() => onSetTimezone(time.suggested!)}>
            {time.mismatched.length > 0 ? `Set phone time to ${time.suggested}` : `Lock time to ${time.suggested}`}</Button>
        </div>
      </Alert>}
  </div>;
}

/** A phone user with a login or companion account but no account on this PC yet: Set up account applies. */
const canSetUp = (user: AndroidUserRow) => !user.control_user && !user.profile_id
  && !!(user.agent?.account?.profile_id || user.facebook_identity?.uid);

function UsersTable({ device, profiles, proxies, onView, onSwitch, switchingUserId, switchError, onImport, onSetUp, onSetUpMany, setupBatch, settingUpUserId, onOpenAccount, onOpenPage, onAccountsChanged, onAccountsRemoved }: {
  device: AndroidDevice;
  /** To show a central proxy by its name (NY-2) instead of the relay address every one shares. */
  proxies: ProxyItem[];
  /** The linked accounts' setup progress shows whether Facebook is ready for jobs. */
  profiles: Profile[];
  /** Only the user on screen can be viewed; viewing never switches. */
  onView: (user: AndroidUserRow) => void;
  /** Puts this user on the phone's screen without opening the screen here. */
  onSwitch: (user: AndroidUserRow) => void;
  switchingUserId: number | null;
  switchError: { userId: number; message: string } | null;
  onImport: (user: AndroidUserRow) => void; onOpenAccount: (profileId: string) => void;
  /** Makes the account from the login the phone showed on the user (after a restore): no sign-in. */
  onSetUp: (user: AndroidUserRow) => void; settingUpUserId: number | null;
  /** Sets up the ticked users one after another; `setupBatch` says how far it has got. */
  onSetUpMany: (users: AndroidUserRow[]) => void;
  setupBatch: { done: number; total: number; current: string } | null;
  onOpenPage?: (pageId: string) => void;
  onAccountsChanged?: () => Promise<void> | void;
  /** After selected phone users were cleaned: reload the accounts and the phone. */
  onAccountsRemoved: () => Promise<void>;
}) {
  const { showAlert, showConfirm, showToast } = useAppDialog();
  // Account stages, so an account that needs attention shows a red dot by its Facebook identity.
  const { health } = useAccountHealth();
  const scan = device.last_scan;
  // Linked accounts selected for cleaning and removal, by account id.
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [removing, setRemoving] = useState(false);
  const [cleanStatus, setCleanStatus] = useState('');
  // The ticked accounts Create Page is open for.
  const [creatingPages, setCreatingPages] = useState<{ profile_id: string; name: string }[] | null>(null);
  // A clicked header sorts the users; the control user (Owner) stays on top. Ticking ranges follow this order.
  const { sort: userSort, toggle: sortUsersBy } = useSort<UserSortKey>();
  const users = sortUsers(scan?.users ?? [], userSort, profiles, proxies);
  const linked = users.filter(user => !user.control_user && user.profile_id);
  const linkedKey = linked.map(user => user.profile_id).join(',');
  useEffect(() => setTicked(new Set()), [device.serial]);
  useEffect(() => {
    // An account no longer on this phone (removed, or a new scan) can't stay ticked.
    setTicked(current => {
      const kept = new Set([...current].filter(id => linked.some(user => user.profile_id === id)));
      return kept.size === current.size ? current : kept;
    });
  }, [linkedKey]); // eslint-disable-line react-hooks/exhaustive-deps
  // Shift+click ticks every linked account between this one and the last one clicked.
  const tick = useRangeSelect(linked.map(user => user.profile_id!), (ids, on) => setTicked(current => setIds(current, ids, on)));
  const allLinkedTicked = linked.every(user => ticked.has(user.profile_id!));
  // Users ready for Set up account, ticked by Android user id.
  const setupable = users.filter(canSetUp);
  const setupableKey = setupable.map(user => user.user_id).join(',');
  const [setupTicked, setSetupTicked] = useState<Set<number>>(new Set());
  useEffect(() => setSetupTicked(new Set()), [device.serial]);
  useEffect(() => {
    // A user that got its account (or left the phone) can't stay ticked for setup.
    setSetupTicked(current => {
      const kept = new Set([...current].filter(id => setupable.some(user => user.user_id === id)));
      return kept.size === current.size ? current : kept;
    });
  }, [setupableKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const tickSetup = useRangeSelect(setupable.map(user => user.user_id), (ids, on) => setSetupTicked(current => setIds(current, ids, on)));
  const tickable = linked.length + setupable.length;
  const tickedCount = ticked.size + setupTicked.size;
  const allTicked = tickable > 0 && allLinkedTicked && setupable.every(user => setupTicked.has(user.user_id));
  const batchRunning = setupBatch !== null;
  const setupBlocked = device.state !== 'device' ? 'Connect the phone to set up its users first.'
    : device.health?.adb_root ? 'Turn off rooted ADB before setting up accounts.' : null;
  const setUpTicked = () => {
    const users = setupable.filter(user => setupTicked.has(user.user_id));
    if (!users.length) return;
    setSetupTicked(new Set());
    onSetUpMany(users);
  };

  const [switchingPages, setSwitchingPages] = useState(false);
  const switchTickedToPage = async () => {
    const targets = linked.filter(user => ticked.has(user.profile_id!));
    if (!targets.length) return;
    setSwitchingPages(true);
    try {
      const { queued, refused } = await switchOnPhone(targets.map(user => user.profile_id!));
      const nameOf = (id: string) => targets.find(user => user.profile_id === id)?.profile_name || id;
      const skipped = Object.entries(refused).map(([id, reason]) => `${nameOf(id)}: ${reason}`);
      if (queued.length) showToast(`Queued Switch to Page for ${queued.length === 1 ? nameOf(queued[0].profile_id) : `${queued.length} accounts`}. An account already on a Page is marked done.`, 'success');
      if (skipped.length) await showAlert(skipped.join(' · '), { title: queued.length ? 'Some accounts were not queued' : 'Nothing was queued', variant: 'warning' });
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Could not queue Switch to Page', { title: 'Switch to Page', variant: 'danger' });
    } finally {
      setSwitchingPages(false);
    }
  };

  const [checkingFollowers, setCheckingFollowers] = useState(false);
  const checkTickedFollowers = async () => {
    const targets = linked.filter(user => ticked.has(user.profile_id!));
    if (!targets.length) return;
    setCheckingFollowers(true);
    try {
      const { queued, refused } = await checkFollowersOnPhone(targets.map(user => user.profile_id!));
      const nameOf = (id: string) => targets.find(user => user.profile_id === id)?.profile_name || id;
      const skipped = Object.entries(refused).map(([id, reason]) => `${nameOf(id)}: ${reason}`);
      if (queued.length) showToast(`Queued Check followers for ${queued.length === 1 ? nameOf(queued[0].profile_id) : `${queued.length} accounts`}. The count shows on Accounts and in Page Manager.`, 'success');
      if (skipped.length) await showAlert(skipped.join(' · '), { title: queued.length ? 'Some accounts were not queued' : 'Nothing was queued', variant: 'warning' });
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Could not queue Check followers', { title: 'Check followers', variant: 'danger' });
    } finally {
      setCheckingFollowers(false);
    }
  };

  const removeTicked = async () => {
    const targets = linked.filter(user => ticked.has(user.profile_id!));
    if (!targets.length) return;
    const names = targets.map(user => user.profile_name || user.profile_id).join(', ');
    const one = targets.length === 1;
    const ok = await showConfirm(
      `Clean ${one ? `“${names}”` : `${targets.length} accounts (${names})`} and remove ${one ? 'it' : 'them'} from this PC? `
      + `Every app’s data in ${one ? 'the selected Android user is' : 'the selected Android users is'} cleared, including Facebook, the companion app and Chrome. Photos and videos are deleted. `
      + `After cleaning succeeds, ${one ? 'the PC account is' : 'the PC accounts are'} deleted and ${one ? 'its proxy is' : 'their proxies are'} freed. `
      + 'The Android users remain. Use Create account afterwards for fresh setup. This can’t be undone.',
      { title: one ? 'Clean and remove account' : 'Clean and remove accounts', confirmLabel: 'Clean and remove', variant: 'danger' });
    if (!ok) return;
    setRemoving(true);
    const failures: string[] = [];
    const warnings: string[] = [];
    const completed = new Set<string>();
    let removed = 0;
    try {
      for (const [index, user] of targets.entries()) {
        const name = user.profile_name || user.profile_id!;
        setCleanStatus(`Cleaning ${name} (${index + 1} of ${targets.length})…`);
        try {
          const progress = await cleanPhoneAccount(user.profile_id!, progress => {
            const step = progress.steps.find(step => step.status === 'running');
            setCleanStatus(`Cleaning ${name} (${index + 1} of ${targets.length})${step ? ` · ${step.label}${step.detail ? `: ${step.detail}` : ''}` : '…'}`);
          });
          if (progress.state !== 'done') {
            failures.push(`${name}: ${progress.reason || 'Cleaning failed; the account was not removed.'}`);
            continue;
          }
          completed.add(user.profile_id!);
          removed += 1;
          if (progress.result?.media_left) warnings.push(`${name}: ${progress.result.media_left} gallery files remain on the phone.`);
        } catch (error) {
          failures.push(`${name}: ${error instanceof Error ? error.message : 'Could not check cleaning progress.'}`);
          // A lost response can mean the clean is still running. Do not start another one.
          break;
        }
      }
      setTicked(current => new Set([...current].filter(id => !completed.has(id))));
      try { await onAccountsRemoved(); }
      catch (error) { failures.push(`Could not refresh the phone: ${error instanceof Error ? error.message : 'refresh failed'}`); }
    } finally {
      setRemoving(false);
      setCleanStatus('');
    }
    if (failures.length) await showAlert(`Cleaned and removed ${removed} of ${targets.length}. ${failures.join(' · ')}${warnings.length ? ` ${warnings.join(' ')}` : ''}`, { title: 'Cleaning did not complete for every account', variant: 'danger' });
    else if (warnings.length) await showAlert(warnings.join(' '), { title: 'Cleaned with files remaining', variant: 'warning' });
    else showToast(one ? `Cleaned ${names} and removed it from this PC. Ready for fresh setup.` : `Cleaned and removed ${removed} accounts. Ready for fresh setup.`, 'success');
  };

  if (!scan) {
    return <div className="p-4"><EmptyState icon={<ScanLine className="h-6 w-6" />} title="Not scanned yet"
      description={device.state === 'device' ? 'Scan the phone to list its Android users.' : 'Connect the phone, then scan it to list its Android users.'} /></div>;
  }
  const online = device.state === 'device';
  return <div className="p-4 lg:flex lg:min-h-0 lg:flex-1 lg:flex-col">
    {creatingPages && <CreatePageOnPhoneDialog accounts={creatingPages} onClose={() => setCreatingPages(null)}
      onQueued={message => { setCreatingPages(null); showToast(message, 'success'); }} />}
    <Dialog open={removing} onOpenChange={() => {}} title="Cleaning selected phone users"
      description="The PC account is removed after its phone user has been cleaned. Keep the app open until this finishes.">
      <p role="status" className="flex items-center gap-2 text-sm text-blue-300">
        <Loader2 className="h-4 w-4 shrink-0 animate-spin" aria-hidden="true" />{cleanStatus || 'Starting clean…'}
      </p>
      <p className="mt-3 text-xs text-zinc-400">This window closes automatically when cleaning ends.</p>
    </Dialog>
    {tickable > 0 && <div className="mb-2 flex shrink-0 items-center justify-end gap-2">
      {cleanStatus && <span role="status" className="mr-auto text-xs text-blue-300">{cleanStatus}</span>}
      {setupBatch && <span role="status" className="mr-auto flex items-center gap-1.5 text-xs text-blue-300">
        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
        Adding {setupBatch.current} ({setupBatch.done + 1} of {setupBatch.total})…</span>}
      {tickedCount > 0 && <span className="text-[11px] text-zinc-400">{tickedCount} of {tickable} ticked</span>}
      {setupable.length > 0 && <Button size="sm" variant="outline" loading={batchRunning}
        disabled={batchRunning || removing || settingUpUserId !== null || setupTicked.size === 0 || !!setupBlocked}
        title={setupBlocked ?? (setupTicked.size === 0 ? 'Tick users that show Set up account first'
          : 'Add an account for each ticked user on a free proxy and start its setup. The setups run one after another on the phone.')}
        onClick={setUpTicked}>Set up selected{setupTicked.size ? ` (${setupTicked.size})` : ''}</Button>}
      {linked.length > 0 && <Button size="sm" variant="outline" disabled={removing || batchRunning || ticked.size === 0}
        title={ticked.size === 0 ? 'Tick linked accounts in the table first' : 'Add and confirm a new email for each ticked account.'}
        onClick={() => openEmailUpdate([...ticked])}>
        <Mail className="h-3.5 w-3.5" aria-hidden="true" />Update email{ticked.size ? ` (${ticked.size})` : ''}</Button>}
      {linked.length > 0 && <Button size="sm" variant="outline" disabled={removing || batchRunning || ticked.size === 0}
        title={ticked.size === 0 ? 'Tick linked accounts in the table first' : 'Each ticked account creates a new Facebook Page and switches into it; Page Manager lists each Page once it is made.'}
        onClick={() => setCreatingPages(linked.filter(user => ticked.has(user.profile_id!))
          .map(user => ({ profile_id: user.profile_id!, name: user.profile_name || user.profile_id! })))}>
        <Flag className="h-3.5 w-3.5" aria-hidden="true" />Create Page{ticked.size ? ` (${ticked.size})` : ''}</Button>}
      {linked.length > 0 && <Button size="sm" variant="outline" loading={switchingPages}
        disabled={removing || batchRunning || switchingPages || ticked.size === 0}
        title={ticked.size === 0 ? 'Tick linked accounts in the table first' : 'Each ticked account on the person’s profile switches into its first Page. An account already on a Page is marked done.'}
        onClick={() => void switchTickedToPage()}>
        {!switchingPages && <ArrowLeftRight className="h-3.5 w-3.5" aria-hidden="true" />}Switch to Page{ticked.size ? ` (${ticked.size})` : ''}</Button>}
      {linked.length > 0 && <Button size="sm" variant="outline" loading={checkingFollowers}
        disabled={removing || batchRunning || checkingFollowers || ticked.size === 0}
        title={ticked.size === 0 ? 'Tick linked accounts in the table first' : 'Each ticked account opens its Page’s profile and reads the follower count once. No browsing, so it is quick.'}
        onClick={() => void checkTickedFollowers()}>
        {!checkingFollowers && <BarChart3 className="h-3.5 w-3.5" aria-hidden="true" />}Check followers{ticked.size ? ` (${ticked.size})` : ''}</Button>}
      {linked.length > 0 && <Button size="sm" variant="outline" className="text-red-300 hover:text-red-200" loading={removing}
        disabled={removing || ticked.size === 0 || device.state !== 'device' || !!device.health?.adb_root}
        title={device.state !== 'device' ? 'Connect the phone to clean its users first.' : device.health?.adb_root ? 'Turn off rooted ADB before cleaning accounts.' : ticked.size === 0 ? 'Tick linked accounts in the table first' : 'Clear every app’s data and media in the selected users, then remove their PC accounts and free their proxies.'}
        onClick={() => void removeTicked()}>
        {!removing && <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />}Clean and remove{ticked.size ? ` (${ticked.size})` : ''}</Button>}
    </div>}
    <div className="overflow-x-auto rounded-control border border-zinc-800 lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
      <table className="w-full min-w-[44rem] text-left text-xs">
        <thead className="sticky top-0 z-10 bg-zinc-900 text-[11px] text-zinc-500">
          <tr><th className="w-8 py-2 pl-3 pr-0">
              <Checkbox checked={allTicked ? true : tickedCount ? 'indeterminate' : false} disabled={!tickable || removing || batchRunning}
                ariaLabel="Tick every user" onCheckedChange={on => {
                  const all = on && !allTicked;
                  setTicked(all ? new Set(linked.map(user => user.profile_id!)) : new Set());
                  setSetupTicked(all ? new Set(setupable.map(user => user.user_id)) : new Set());
                }} />
            </th>
            {USER_COLUMNS.map(([key, label]) => <th key={key} className="px-3 py-2 font-medium">
              <SortButton label={label} column={key} sort={userSort} onToggle={sortUsersBy} /></th>)}
            <th className="px-3 py-2" /></tr>
        </thead>
        <tbody>
          {users.map(user => <tr key={user.user_id} className={cn('border-t border-zinc-800/70', online && user.current && 'bg-emerald-500/5')}>
            <td className="w-8 py-2.5 pl-3 pr-0">
              {!user.control_user && user.profile_id && <Checkbox checked={ticked.has(user.profile_id)} disabled={removing}
                ariaLabel={`Tick ${user.profile_name || 'account'}`} onCheckedChange={(on, { shiftKey }) => tick(user.profile_id!, on, shiftKey)} />}
              {canSetUp(user) && <Checkbox checked={setupTicked.has(user.user_id)} disabled={batchRunning}
                ariaLabel={`Tick ${user.name || `user ${user.user_id}`} for setup`}
                onCheckedChange={(on, { shiftKey }) => tickSetup(user.user_id, on, shiftKey)} />}
            </td>
            <td className="px-3 py-2.5">
              <p className="flex items-center gap-2 font-medium text-zinc-100">{user.name && user.name !== 'null' ? user.name : user.user_id === 0 ? 'Owner' : `User ${user.user_id}`}
                {online && user.current && <span className="inline-flex items-center gap-1 rounded-md bg-emerald-500/10 px-1.5 py-0.5 text-[11px] font-normal text-emerald-300">
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />Active</span>}</p>
              <p className="text-[11px] text-zinc-500">User {user.user_id}{online ? (user.current ? ' · on screen' : user.running ? ' · running in background' : ' · stopped') : ''}</p>
            </td>
            <td className="px-3 py-2.5 text-zinc-300">
              {user.control_user ? <span className="text-zinc-500">—</span>
                : user.facebook_installed == null ? <span className="text-zinc-500">Unknown</span>
                  : user.facebook_installed ? user.facebook_identity?.uid
                    ? <FacebookIdentity identity={user.facebook_identity}
                      attention={user.profile_id && health[user.profile_id]?.stage === 'attention' ? health[user.profile_id].reason : null}
                      email={(user.profile_id ? profiles.find(p => p.id === user.profile_id) : undefined)?.account?.email} />
                    : <>
                      <FacebookCell profile={user.profile_id ? profiles.find(p => p.id === user.profile_id) : undefined} />
                      {user.facebook_identity && <span className="block text-[11px] text-zinc-500"
                        title={`${user.facebook_identity.how === 'cleaned' ? 'Cleaned' : 'Manager read this user'} on ${new Date(user.facebook_identity.at * 1000).toLocaleString()}`}>
                        {user.facebook_identity.how === 'cleaned' ? 'Cleaned · no account' : 'No account logged in'}</span>}
                    </>
                    : <span className="text-amber-300">Not installed</span>}
            </td>
            <td className="px-3 py-2.5"><PagesCell pages={user.control_user ? [] : user.facebook_pages ?? []} onOpen={onOpenPage} /></td>
            <td className="px-3 py-2.5">
              {user.control_user ? <span className="text-zinc-500">Control user</span> : <AgentCell user={user} profile={user.profile_id ? profiles.find(p => p.id === user.profile_id) : undefined} proxies={proxies} />}
              {user.agent_note && <p className="mt-1 max-w-72 text-[11px] text-amber-300">{user.agent_note}</p>}
            </td>
            <td className="px-3 py-2.5">
              {user.control_user ? <span className="text-zinc-500">Not used for accounts</span>
                : user.profile_id ? <>
                  <button type="button" title="Open this account" className="inline-flex max-w-full items-center gap-1.5 text-blue-300 underline-offset-2 hover:underline" onClick={() => onOpenAccount(user.profile_id!)}>
                    <UserRound className="h-3.5 w-3.5 shrink-0" aria-hidden="true" /><span className="truncate">{user.profile_name}</span></button>
                  {(() => { const profile = profiles.find(p => p.id === user.profile_id); return profile && <SetupStatusLine profile={profile} onChanged={onAccountsChanged} />; })()}
                </>
                  : user.agent?.account?.profile_id || user.facebook_identity?.uid
                      ? <Button size="sm" variant="outline" loading={settingUpUserId === user.user_id} disabled={settingUpUserId !== null || batchRunning}
                          title="Set up this phone account: initialize the companion app and account settings on a free proxy."
                          onClick={() => onSetUp(user)}>Set up account</Button>
                      : <Button size="sm" variant="outline" onClick={() => onImport(user)}>Create account</Button>}
            </td>
            <td className="px-3 py-2.5 text-right">
              <div className="flex items-center justify-end gap-2">
              {online && user.current
                ? <Button size="sm" variant="outline" onClick={() => onView(user)}>View screen</Button>
                : <Button size="sm" variant="outline" disabled={!online || switchingUserId !== null}
                    title={online ? 'Show this user on the phone. The screen is not opened here.' : 'Connect the phone first.'}
                    onClick={() => onSwitch(user)}>
                    {switchingUserId === user.user_id ? <><Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />Switching…</> : 'Switch to'}
                  </Button>}
              </div>
              {switchError?.userId === user.user_id && <p role="alert" className="ml-auto mt-1 max-w-64 text-right text-[11px] text-red-300">{switchError.message}</p>}
            </td>
          </tr>)}
        </tbody>
      </table>
    </div>
    <p className="mt-2 shrink-0 text-[11px] text-zinc-500">
      Scanned {new Date(scan.scanned_at).toLocaleString()}. Stopped users show their companion app details from {scan.full_scan_at
        ? `the full scan of ${new Date(scan.full_scan_at).toLocaleString()}` : 'their last read'}; use Full scan to read them again. Accounts set up by another PC are read from the phone; adding one here doesn’t change the phone. Automation for phone accounts isn’t available yet.
    </p>
  </div>;
}

const READINESS_TONE: Record<Readiness['tone'], { text: string; dot: string }> = {
  ready: { text: 'text-emerald-300', dot: 'bg-emerald-400' },
  busy: { text: 'text-blue-300', dot: 'bg-blue-400' },
  warn: { text: 'text-amber-300', dot: 'bg-amber-400' },
  muted: { text: 'text-zinc-400', dot: 'bg-zinc-500' },
};

type PageOfUser = NonNullable<AndroidUserRow['facebook_pages']>[number];

/** The Pages this user's Facebook account belongs to, from Page Manager, each with its live/all admins. */
function PagesCell({ pages, onOpen }: { pages: PageOfUser[]; onOpen?: (pageId: string) => void }) {
  if (pages.length === 0) return <span className="text-zinc-500">—</span>;
  const working = pages.find(page => page.working);
  const others = pages.filter(page => !page.working);
  const label = (page: PageOfUser) => page.name ?? `Page ${page.page_id}`;
  const counted = (page: PageOfUser) => page.admin_count != null && page.live_admins != null;
  const link = (page: PageOfUser) => {
    const name = <>{label(page)}{counted(page) && <span className={cn('ml-1 tabular-nums', page.live_admins! < 2 ? 'text-amber-300' : 'text-zinc-500')}
      >({page.live_admins}/{page.admin_count})</span>}</>;
    return onOpen
      ? <button type="button" title={`Open ${label(page)} in Page Manager`} onClick={() => onOpen(page.page_id)}
          className="min-w-0 truncate text-left underline-offset-2 hover:text-blue-300 hover:underline">{name}</button>
      : <span className="min-w-0 truncate">{name}</span>;
  };
  return <span className="block min-w-0 max-w-64" title={pages.map(page => `${label(page)} (${page.page_id})${page.working ? ': works as it' : ': admin'}`
    + (counted(page) ? `, ${page.live_admins} of ${page.admin_count} admins live` : '')).join('\n')}>
    {working && <span className="flex items-center gap-1.5 text-zinc-100"><Flag className="h-3 w-3 shrink-0 text-blue-300" aria-hidden="true" />
      {link(working)}</span>}
    {others.length > 0 && <span className="flex min-w-0 flex-wrap gap-x-1 text-zinc-300">
      {others.map((page, index) => <span key={page.page_id} className="flex min-w-0 max-w-full">{link(page)}{index < others.length - 1 && ','}</span>)}</span>}
  </span>;
}

/** Who is logged in to Facebook on this user, as Phone Manager last read it. */
function FacebookIdentity({ identity, email, attention }: {
  identity: { uid: string | null; name: string | null; at: number }; email?: string;
  /** Why the account needs attention (a checkpoint, a lock); null when it does not. */
  attention?: string | null;
}) {
  const read = `Read by Manager on ${new Date(identity.at * 1000).toLocaleString()}`;
  return <span className="block min-w-0" title={attention ? `Needs attention: ${attention}\n${read}` : read}>
    <span className={cn('inline-flex max-w-56 items-center gap-1.5', attention ? 'text-red-300' : 'text-zinc-100')}>
      <span className={cn('h-1.5 w-1.5 shrink-0 rounded-full', attention ? 'bg-red-500' : 'bg-emerald-400')}
        role={attention ? 'img' : undefined} aria-label={attention ? 'Needs attention' : undefined} aria-hidden={attention ? undefined : true} />
      <span className="truncate">{identity.name ?? 'Logged in'}</span></span>
    {identity.uid && <CopyUid uid={identity.uid} className="flex" />}
    {email && <span className="flex max-w-64 items-center gap-1 text-[11px] text-zinc-400" title={email}>
      <Mail className="h-3 w-3 shrink-0 text-zinc-500" aria-hidden="true" /><span className="truncate">{email}</span></span>}
  </span>;
}

function FacebookCell({ profile }: { profile?: Profile }) {
  const state = facebookReadiness(profile);
  const tone = READINESS_TONE[state.tone];
  return <span className={tone.text}>
    <span className="inline-flex items-center gap-1.5">
      <span className={cn('h-1.5 w-1.5 shrink-0 rounded-full', tone.dot)} aria-hidden="true" />{state.label}</span>
    {profile && <span className="block text-[11px] text-zinc-500" title={state.detail}>
      <span className="block max-w-56 truncate">{state.detail ?? 'Installed'}</span></span>}
  </span>;
}

const PROXY_NAME = /^[A-Z]{2,5}-[1-9]\d*$/;

/** Central proxies all share the relay's address, so name them (NY-2) as the server does. The relay
 * login is the name itself; a lease login (ls_…) is found in this PC's pool. */
function agentProxyLabel(saved: { host: string; port: number; username: string }, proxies: ProxyItem[]) {
  if (PROXY_NAME.test(saved.username)) return saved.username;
  const entry = proxies.find(p => p.host === saved.host && p.port === saved.port && p.username === saved.username);
  return entry ? proxyAddressLabel(entry) : `${saved.host}:${saved.port}`;
}

/** What the user's companion app holds: set up (here or by another PC), or nothing yet. */
type UserSortKey = 'user' | 'facebook' | 'page' | 'network' | 'linked';
const USER_COLUMNS: [UserSortKey, string][] = [['user', 'Android user'], ['facebook', 'Facebook'], ['page', 'Page'], ['network', 'Network'], ['linked', 'Linked account']];

function sortUsers(users: AndroidUserRow[], sort: SortState<UserSortKey> | null, profiles: Profile[], proxies: ProxyItem[]): AndroidUserRow[] {
  if (!sort) return users;
  const value = (user: AndroidUserRow, key: UserSortKey): string | number | null => {
    switch (key) {
      case 'user': return user.user_id;
      case 'facebook': return user.facebook_identity?.name || user.facebook_identity?.uid || null;
      case 'page': {
        const pages = user.facebook_pages ?? [];
        const page = pages.find(entry => entry.working) ?? pages[0];
        return page ? page.name ?? page.page_id : null;
      }
      case 'network': return user.agent?.readable ? networkLine(user, profiles.find(p => p.id === user.profile_id), proxies).text : null;
      case 'linked': return user.profile_name || null;
    }
  };
  const control = users.filter(user => user.control_user);
  return [...control, ...sortRows(users.filter(user => !user.control_user), sort, value)];
}

/** The user's network as one line. The phone's reading wins; with none, the linked account says
 *  whether it is Direct on purpose or has a proxy the last scan did not see. A scan keeps a
 *  stopped user's old reading, so "no proxy" alone would wrongly read as Direct. */
function networkLine(user: AndroidUserRow, profile: Profile | undefined, proxies: ProxyItem[]): { text: string; warn?: boolean; title?: string } {
  const saved = user.agent?.readable ? user.agent.proxy : null;
  if (saved) return { text: agentProxyLabel(saved, proxies) };
  if (profile?.network.mode === 'direct') return { text: 'Direct · phone’s internet', title: 'This account has no proxy on purpose: it uses the phone’s own Wi‑Fi or mobile data.' };
  if (profile) {
    const proxy = proxyOfProfile(profile, proxies);
    return { text: `${proxy ? proxyAddressLabel(proxy) : 'Proxy'} · not seen on phone`, warn: true,
      title: 'The account has a proxy, but the last reading of this user’s companion app showed none. It may be an old reading: press Verify now on the account, or run Full scan.' };
  }
  return { text: 'No proxy on phone', warn: true, title: 'The companion app holds no proxy, so this user uses the phone’s own internet.' };
}

function AgentCell({ user, profile, proxies }: { user: AndroidUserRow; profile: Profile | undefined; proxies: ProxyItem[] }) {
  const agent = user.agent;
  if (!agent) return <span className="text-zinc-400">Not set up</span>;
  if (!agent.readable) return <span className="text-amber-300" title={agent.reason}>Companion app not answering</span>;
  const network = networkLine(user, profile, proxies);
  const rest = [agent.account?.timezone, agent.pin_set && 'PIN'].filter(Boolean);
  return <span className="text-zinc-300">
    {user.profile_id ? 'Set up' : 'Set up by another PC'}
    <span className="block text-[11px] text-zinc-500">
      <span className={network.warn ? 'text-amber-300' : undefined} title={network.title}>{network.text}</span>
      {rest.length > 0 && ` · ${rest.join(' · ')}`}
    </span>
  </span>;
}
