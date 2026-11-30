import { useState } from 'react';
import { AlertTriangle, ArrowLeft, ExternalLink, Pause, Play, Smartphone, Square } from 'lucide-react';
import { openAccountOnPhone } from '../../services/devices';
import { Profile, ProfileUpdateRequest } from '../../types/profile';
import { ProxyItem } from '../../types/proxy';
import { QueueExecutionItem } from '../../types/automation';
import { AndroidDevice } from '../../types/device';
import { VncViewer } from '../VncViewer';
import { PhoneLiveView } from '../devices/PhoneLiveView';
import { MediaLightbox, LightboxMedia } from '../MediaLightbox';
import { ActionMenu } from '../ui/ActionMenu';
import { Button } from '../ui/Button';
import { useAppDialog } from '../ui/AppDialogProvider';
import { cn } from '../ui/cn';
import { AccountHandlers, accountMenu } from './accountActions';
import { AccountTab, STATUS_LABEL, STATUS_TONE, activityFor, isAndroid, isOnScreen, phoneStatus } from './accountModel';
import { DeviceChip } from './DeviceChip';
import { AccountOverview } from './AccountOverview';
import { AccountActivityTab } from './AccountActivityTab';
import { ProfileSettings } from './ProfileSettings';

const TABS: { value: AccountTab; label: string }[] = [
  // The browser on PC accounts, the live phone screen on phone accounts.
  { value: 'browser', label: 'Screen' },
  { value: 'overview', label: 'Overview' },
  { value: 'settings', label: 'Settings' },
  { value: 'activity', label: 'Activity' },
];

export function AccountPage({ active = true, profile, devices, tab: requestedTab, onTabChange, onBack, backLabel = 'Accounts', onOpenDevice, handlers, busy, executions, proxies, profiles, groups, onSave, onOpenQueue, onReload, poppedOut = false, onPopOut }: {
  active?: boolean;
  profile: Profile; devices: AndroidDevice[]; tab: AccountTab; onTabChange: (tab: AccountTab) => void; onBack: () => void;
  /** Opens the Devices page on this phone serial, or on This PC when null. */
  backLabel?: string; onOpenDevice?: (serial: string | null) => void;
  handlers: AccountHandlers; busy: boolean; executions: QueueExecutionItem[];
  proxies: ProxyItem[]; profiles?: Profile[]; groups: string[];
  onSave: (profileId: string, updates: ProfileUpdateRequest) => Promise<void>;
  onOpenQueue: (executionId?: string) => void;
  onReload: () => Promise<void> | void;
  /** The account's screen is showing in its own window, so this page doesn't stream it too. */
  poppedOut?: boolean;
  /** Opens the screen in its own window, or brings that window forward. */
  onPopOut?: () => void;
}) {
  const { showAlert, showToast } = useAppDialog();
  const [opening, setOpening] = useState(false);
  const [lightbox, setLightbox] = useState<LightboxMedia | null>(null);
  const activity = activityFor(profile.id, executions);
  const run = (action: 'start' | 'stop' | 'pause' | 'unpause') => handlers.run([profile], action);
  const android = isAndroid(profile);
  // Phone accounts show the phone screen instead of a browser and have no editable runtime settings yet.
  const tabs = android ? TABS.filter(option => option.value !== 'settings') : TABS;
  const tab = tabs.some(option => option.value === requestedTab) ? requestedTab : 'overview';
  const phone = android ? phoneStatus(profile, devices) : null;

  const openOnPhone = async () => {
    setOpening(true);
    try {
      const result = await openAccountOnPhone(profile.id);
      await onReload();
      if (result.ready) {
        const done = [result.stopped_users.length && `stopped ${result.stopped_users.length} other ${result.stopped_users.length === 1 ? 'account' : 'accounts'}`,
          result.timezone_set && `phone time set to ${result.timezone_set}`, result.network?.status === 'verified' && 'proxy verified'].filter(Boolean);
        showToast(`${profile.name} is on screen${done.length ? `: ${done.join(', ')}` : ''}.`, 'success');
        onTabChange('browser');
      } else {
        await showAlert(`${result.reason ?? 'The phone didn’t confirm it.'} Don’t use Facebook on this account until this is fixed.`,
          { title: `${profile.name} isn’t ready`, variant: 'warning' });
      }
    } catch (error) {
      await showAlert(error instanceof Error ? error.message : 'Open failed', { title: 'Could not open on the phone', variant: 'danger' });
    } finally {
      setOpening(false);
    }
  };

  return <div className="flex min-h-0 flex-1 flex-col">
    <header className="shrink-0 border-b border-border bg-surface/50 px-6 pt-3">
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" variant="ghost" onClick={onBack} className="-ml-2"><ArrowLeft className="h-3.5 w-3.5" />{backLabel}</Button>
        <h1 className="min-w-0 truncate text-sm font-semibold text-zinc-100">{profile.name}</h1>
        <DeviceChip profile={profile} devices={devices} onClick={onOpenDevice && (() => onOpenDevice(profile.runtime?.device_serial ?? null))} />
        <span className={cn('flex items-center gap-1.5 text-xs', phone ? phone.tone : STATUS_TONE[profile.status])}><span className="h-1.5 w-1.5 rounded-full bg-current" />{phone ? phone.label : STATUS_LABEL[profile.status]}</span>
        {profile.group && <span className="text-xs text-zinc-500">{profile.group}</span>}
        <div className="ml-auto flex items-center gap-2">
          {android ? <Button size="sm" loading={opening} onClick={() => void openOnPhone()}
              title="Shows this account on the phone and checks its proxy. With one account at a time, other accounts on the phone stop and the phone takes this proxy’s time.">
              <Smartphone className="h-3 w-3" />{opening ? 'Opening on phone…' : 'Open on phone'}</Button>
            : profile.status === 'stopped' || profile.status === 'error'
            ? <Button size="sm" loading={busy} onClick={() => run('start')}><Play className="h-3 w-3" />Start</Button>
            : <>
              {profile.status === 'paused'
                ? <Button size="sm" variant="outline" loading={busy} onClick={() => run('unpause')}><Play className="h-3 w-3" />Resume</Button>
                : <Button size="sm" variant="outline" loading={busy} onClick={() => run('pause')} title="Pause keeps memory but uses no CPU"><Pause className="h-3 w-3" />Pause</Button>}
              <Button size="sm" variant="outline" disabled={busy} onClick={() => run('stop')}><Square className="h-3 w-3" />Stop</Button>
            </>}
          {onPopOut && <Button size="sm" variant="outline" onClick={onPopOut}
            title={poppedOut ? 'Bring this account’s screen window to the front' : 'Show this account’s screen in its own window'}>
            <ExternalLink className="h-3 w-3" />{poppedOut ? 'Show window' : 'Pop out'}</Button>}
          <ActionMenu ariaLabel={`More actions for ${profile.name}`}
            items={accountMenu(profile, handlers, { includeOpen: false, onScreen: isOnScreen(profile, devices) }).filter(item => !['Start', 'Stop', 'Pause', 'Resume', 'Edit settings'].includes(item.label))} />
        </div>
      </div>
      <nav role="tablist" aria-label="Account sections" className="mt-2 flex gap-1">
        {tabs.map(option => <button key={option.value} type="button" role="tab" aria-selected={tab === option.value} onClick={() => onTabChange(option.value)}
          className={cn('border-b-2 px-3 pb-2.5 pt-1 text-xs font-semibold transition-colors',
            tab === option.value ? 'border-blue-500 text-white' : 'border-transparent text-zinc-400 hover:text-zinc-200')}>
          {option.label}{option.value === 'overview' && activity.attention.length > 0 && <span className="ml-1.5 rounded-full bg-amber-500/20 px-1.5 text-[10px] text-amber-300">{activity.attention.length}</span>}
        </button>)}
      </nav>
    </header>

    {profile.restart_required && <div className="mx-6 mt-3 flex shrink-0 items-center gap-2 rounded-xl border border-amber-800/50 bg-amber-950/20 px-3 py-2 text-xs text-amber-300">
      <AlertTriangle className="h-4 w-4 shrink-0" />
      <span className="flex-1">Saved settings aren’t active yet. {profile.status === 'running' ? 'Stop and start' : 'Start'} this account to apply them.</span>
    </div>}

    {tab === 'browser' && !active
      ? <div className="min-h-0 flex-1" />
      : tab === 'browser' && poppedOut
      ? <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-3 p-6 text-center">
        <ExternalLink aria-hidden="true" className="h-6 w-6 text-zinc-500" />
        <p className="text-sm font-semibold text-zinc-200">This screen is open in its own window</p>
        <p className="max-w-sm text-xs text-zinc-500">One view at a time keeps the stream smooth. Dock that window back to see the screen here.</p>
        {onPopOut && <Button size="sm" variant="outline" onClick={onPopOut}>Bring to front</Button>}
      </div>
      : tab === 'browser' && android && profile.runtime
      ? <div className="flex min-h-0 flex-1"><PhoneLiveView key={profile.id} runtime={profile.runtime} onScreen={isOnScreen(profile, devices)}
        onSendFiles={(dropped) => handlers.phoneFiles(profile, dropped)} /></div>
      : tab === 'browser'
      ? <div className="flex min-h-0 flex-1"><VncViewer profile={profile} onAction={(_id, action) => run(action)} embedded
        onSendFiles={(dropped) => handlers.phoneFiles(profile, dropped)} /></div>
      : <div className="min-h-0 flex-1 overflow-y-auto p-6">
        {tab === 'overview' && <AccountOverview active={active} profile={profile} proxies={proxies} profiles={profiles} devices={devices} activity={activity} onOpenQueue={onOpenQueue} onOpenTab={onTabChange} onToggleHold={() => handlers.toggleHold(profile)} onOpenDevice={onOpenDevice} onChanged={onReload} />}
        {tab === 'settings' && <ProfileSettings profile={profile} onSave={onSave} proxies={proxies} groups={groups} profiles={profiles} />}
        {tab === 'activity' && <AccountActivityTab profile={profile} recent={activity.recent}
          onOpenImage={(url, label) => setLightbox({ url, type: 'photo', name: label })} onToast={showToast} />}
      </div>}
    <MediaLightbox media={lightbox} onClose={() => setLightbox(null)} />
  </div>;
}
