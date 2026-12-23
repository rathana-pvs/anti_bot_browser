import { useEffect, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { Check, Copy, Monitor, PanelRightClose, Pin, PinOff, Smartphone } from 'lucide-react';
import { BACKEND_BASE, executeProfileAction, fetchProfiles, initializeBackendSession } from './services/api';
import { openAccountOnPhone } from './services/devices';
import { writeHostClipboardText } from './services/clipboard';
import { setVisibleInterval } from './services/visibleInterval';
import type { Profile } from './types/profile';
import { VncViewer } from './components/VncViewer';
import { PhoneLiveView } from './components/devices/PhoneLiveView';
import { useDevices } from './components/devices/useDevices';
import { PhoneDrop, PhoneFilesDialog } from './components/accounts/PhoneFilesDialog';
import { STATUS_LABEL, STATUS_TONE, isAndroid, isOnScreen, phoneOf, phoneStatus } from './components/accounts/accountModel';
import { IconButton } from './components/ui/IconButton';
import { Spinner } from './components/ui/Spinner';
import { Button } from './components/ui/Button';
import { Select } from './components/ui/Select';
import { cn } from './components/ui/cn';
import { useAppDialog } from './components/ui/AppDialogProvider';

const PROFILE_POLL_MS = 5000;

/**
 * The page of an account's pop-out live window (Tauri label `live-<profile id>`): only that
 * account's screen. Start, stop and the rest stay in the main window.
 */
export function LiveWindowApp({ profileId }: { profileId: string }) {
  const [profile, setProfile] = useState<Profile | null | undefined>(undefined);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [profiles, setProfiles] = useState<Profile[]>([]);
  // The account the phone is switching to, while Open on phone runs for it.
  const [switchingTo, setSwitchingTo] = useState<string | null>(null);
  const [onTop, setOnTop] = useState(false);
  const [phoneFiles, setPhoneFiles] = useState<{ files?: PhoneDrop[] } | null>(null);
  const { devices } = useDevices(5000);
  const { showAlert, showToast } = useAppDialog();
  const [uidCopied, setUidCopied] = useState(false);
  useEffect(() => {
    if (!uidCopied) return;
    const timer = window.setTimeout(() => setUidCopied(false), 1500);
    return () => window.clearTimeout(timer);
  }, [uidCopied]);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let loading = false;
    setLoadError(null);
    const load = async () => {
      if (loading) return;
      loading = true;
      try {
        // Startup may have failed to obtain the private service session. Retrying must recover it too.
        if (!BACKEND_BASE) await initializeBackendSession();
        const list = await fetchProfiles();
        if (cancelled) return;
        setProfiles(list);
        setProfile(list.find(item => item.id === profileId) ?? null);
        setLoadError(null);
      } catch (error) {
        if (!cancelled) setLoadError(error instanceof Error ? error.message : String(error));
      } finally {
        loading = false;
      }
    };
    load();
    const stop = setVisibleInterval(load, PROFILE_POLL_MS);
    return () => { cancelled = true; stop(); };
  }, [profileId, reloadKey]);

  // The screen's own Start/Resume buttons (shown over a stopped or paused browser).
  const runAction = (id: string, action: 'start' | 'stop' | 'pause' | 'unpause') => {
    executeProfileAction(id, action)
      .then(() => setReloadKey(key => key + 1))
      .catch(error => void showAlert(error instanceof Error ? error.message : String(error), { title: 'Couldn’t do that', variant: 'danger' }));
  };

  // A window switched in from another account keeps that window's Keep on top.
  useEffect(() => {
    void import('@tauri-apps/api/webviewWindow')
      .then(({ getCurrentWebviewWindow }) => getCurrentWebviewWindow().isAlwaysOnTop())
      .then(setOnTop).catch(() => undefined);
  }, []);

  // Puts another account of the same phone on screen (the same checks as Open on phone), then
  // this window becomes that account's live window.
  const switchAccount = async (target: Profile) => {
    setSwitchingTo(target.id);
    try {
      const result = await openAccountOnPhone(target.id);
      if (!result.ready) {
        await showAlert(`${result.reason ?? 'The phone didn’t confirm it.'} Don’t use Facebook on this account until this is fixed.`,
          { title: `${target.name} isn’t ready`, variant: 'warning' });
        setReloadKey(key => key + 1);
        return;
      }
      await invoke('switch_live_window', { profileId: target.id, title: target.name });
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : String(error), { title: 'Could not switch the phone', variant: 'danger' });
    } finally {
      setSwitchingTo(null);
    }
  };

  const copyUid = (uid: string) => {
    writeHostClipboardText(uid).then(() => setUidCopied(true)).catch(() => showToast('Couldn’t copy the UID', 'error'));
  };

  const toggleOnTop = () => {
    const next = !onTop;
    invoke('set_window_on_top', { onTop: next }).then(() => setOnTop(next)).catch(() => undefined);
  };
  const dock = () => void invoke('dock_live_window').catch(() => undefined);

  if (profile === undefined) return <div className="flex h-screen flex-col items-center justify-center gap-3 bg-background p-6 text-center text-sm text-muted">
    {loadError ? <>
      <p className="font-semibold text-foreground">Could not load this account</p>
      <p role="alert" className="max-w-full whitespace-pre-wrap break-words">{loadError}</p>
      <p>Checking again every few seconds while this window is visible.</p>
      <Button variant="outline" onClick={() => setReloadKey(key => key + 1)}>Retry</Button>
    </> : <><Spinner /><p>Loading account…</p></>}
  </div>;
  if (profile === null) return <div className="flex h-screen flex-col items-center justify-center gap-2 bg-background p-6 text-center text-sm text-muted">
    <p className="font-semibold text-foreground">This account no longer exists</p>
    <p>It was deleted or moved. Close this window.</p>
  </div>;

  const android = isAndroid(profile);
  const phone = android ? phoneStatus(profile, devices) : null;
  const onScreen = android && isOnScreen(profile, devices);
  const device = android ? phoneOf(profile, devices) : undefined;
  // Whether something runs on the phone: this account's job, another account's, or nothing (Idle).
  const job = device?.state === 'device' ? device.job ?? null : undefined;
  // The accounts on this phone (one per Android user), for switching the phone from here.
  const siblings = android && profile.runtime ? profiles
    .filter(item => item.runtime?.kind === 'android_user' && item.runtime.device_serial === profile.runtime!.device_serial)
    .sort((a, b) => (a.runtime!.android_user_id) - (b.runtime!.android_user_id)) : [];
  const jobLabel = job === undefined ? null : job === null ? 'Idle'
    : job.profile_id === profile.id || !job.account_name ? cap(job.activity) : `${cap(job.activity)} for ${job.account_name}`;

  return <div onContextMenu={event => event.preventDefault()} className="flex h-screen flex-col overflow-hidden bg-background font-sans text-zinc-100">
    {loadError && <div role="alert" className="flex shrink-0 items-center gap-2 border-b border-amber-800 bg-amber-950 p-2 text-xs text-amber-200">
      <span className="min-w-0 flex-1 break-words">Could not refresh this account: {loadError}</span>
      <Button variant="outline" size="sm" onClick={() => setReloadKey(key => key + 1)}>Retry</Button>
    </div>}
    <header className="flex h-10 shrink-0 items-center gap-2 border-b border-border bg-surface pl-3 pr-1 text-xs">
      {android ? <Smartphone aria-hidden="true" className="h-4 w-4 text-muted" /> : <Monitor aria-hidden="true" className="h-4 w-4 text-muted" />}
      {android && siblings.length > 1
        ? <Select value={switchingTo ?? profile.id} ariaLabel="Switch the phone to another account"
          disabled={switchingTo !== null || !!job || device?.state !== 'device'}
          options={siblings.map(item => ({ value: item.id, label: accountLabel(item) }))}
          onValueChange={id => { const target = siblings.find(item => item.id === id); if (target && id !== profile.id) void switchAccount(target); }}
          className="min-h-7 w-auto min-w-0 max-w-52 border-transparent bg-transparent px-1.5 py-1 font-semibold hover:border-zinc-700" />
        : <span className="min-w-0 truncate font-semibold">{profile.name}</span>}
      {switchingTo && <span className="flex shrink-0 items-center gap-1.5 text-amber-300"><Spinner className="h-3 w-3" />Switching…</span>}
      <span className={cn('flex shrink-0 items-center gap-1.5', phone ? phone.tone : STATUS_TONE[profile.status])}>
        <span className="h-1.5 w-1.5 rounded-full bg-current" />{phone ? phone.label : STATUS_LABEL[profile.status]}
      </span>
      {jobLabel && <span className={cn('flex min-w-0 items-center gap-1.5', job ? 'text-amber-300' : 'text-muted')}
        title={job ? 'A job is using this phone' : 'No job is running on this phone'}>
        {job ? <Spinner className="h-3 w-3 shrink-0" /> : <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-current" />}
        <span className="truncate">{jobLabel}</span></span>}
      <div className="flex-1" />
      {profile.account?.facebook_uid && <IconButton aria-label={uidCopied ? `UID ${profile.account?.facebook_uid} copied` : `Copy UID ${profile.account?.facebook_uid}`}
        title={uidCopied ? 'Copied' : `Copy UID ${profile.account?.facebook_uid}`} className="h-8 w-8" onClick={() => copyUid(profile.account.facebook_uid!)}>
        {uidCopied ? <Check className="h-4 w-4 text-emerald-400" /> : <Copy className="h-4 w-4" />}
      </IconButton>}
      <IconButton aria-label={onTop ? 'Stop keeping on top' : 'Keep on top'} title={onTop ? 'Stop keeping on top' : 'Keep on top'}
        className="h-8 w-8" onClick={toggleOnTop}>
        {onTop ? <Pin className="h-4 w-4" /> : <PinOff className="h-4 w-4" />}
      </IconButton>
      <IconButton aria-label="Dock back into the app" title="Dock back into the app" className="h-8 w-8" onClick={dock}>
        <PanelRightClose className="h-4 w-4" />
      </IconButton>
    </header>

    <div className="flex min-h-0 flex-1">
      {android && profile.runtime
        // Starts by itself only when the account is already on the phone's screen, so opening
        // this window never switches the phone away from another account.
        ? <PhoneLiveView key={profile.id} runtime={profile.runtime} onScreen={onScreen} autoStart={onScreen}
          onSendFiles={files => setPhoneFiles({ files })} />
        : <VncViewer profile={profile} onAction={runAction} embedded onSendFiles={files => setPhoneFiles({ files })} />}
    </div>

    {phoneFiles && <PhoneFilesDialog profile={profile} initialFiles={phoneFiles.files} onClose={() => setPhoneFiles(null)} />}
  </div>;
}

const accountLabel = (item: Profile) => {
  const user = item.runtime?.kind === 'android_user' ? item.runtime.android_user_name || `User ${item.runtime.android_user_id}` : null;
  return user ? `${item.name} · ${user}` : item.name;
};

const cap = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
