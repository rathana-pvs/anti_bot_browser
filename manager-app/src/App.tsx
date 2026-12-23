import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { Profile, ProfileCreateRequest, ProfileUpdateRequest, SystemStats } from './types/profile';
import { ProxyItem } from './types/proxy';
import { watchDatabase } from './services/databaseEvents';
import {
  fetchProfiles,
  probeBackendConnection,
  fetchProfileGroups,
  createProfileGroup,
  renameProfileGroup,
  deleteProfileGroup,
  createProfile,
  updateProfile,
  moveProfilesToFolder,
  AccountBusyError,
  executeProfileAction,
  deleteProfile,
  deleteExecution,
  holdProfile,
  releaseProfileHold,
  fetchSystemStats,
  fetchProxies,
} from './services/api';
import { fetchIdentityLibrary, setIdentityAttention } from './services/phoneManager';
import { writeHostClipboardText } from './services/clipboard';
import { waitForBackend } from './services/backendStartup';
import { BackendConnectionScreen } from './components/BackendConnectionScreen';
import { ProxyPanel } from './components/ProxyPanel';
import { CampaignsPanel } from './components/CampaignsPanel';
import { StudioPage } from './components/StudioPage';
import type { CreatedReelMedia } from './types/reelCreator';
import { CreateProfileModal } from './components/CreateProfileModal';
import { TelemetryFooter } from './components/TelemetryFooter';
import { ProfileActionErrorModal } from './components/ProfileActionErrorModal';
import { SetupCenter } from './components/SetupCenter';
import { SettingsModal } from './components/SettingsModal';
import { RetainedPage } from './components/RetainedPage';
import { NavRail, AppPage } from './components/NavRail';
import { useAvailableUpdate } from './hooks/useAvailableUpdate';
import { openAppUpdates } from './services/appUpdates';
import { AccountsPage } from './components/accounts/AccountsPage';
import { DevicesPage } from './components/devices/DevicesPage';
import { PhoneManagerPage } from './modules/phone-manager/PhoneManagerPage';
import { PagesPage } from './modules/page-manager/PagesPage';
import { useDevices } from './components/devices/useDevices';
import { CleanProgress, createDeviceUser, startPhoneClean, importDeviceUser, startAccountSetup } from './services/devices';
import type { PhoneAccountRequest } from './components/devices/PhoneAccountForm';
import { AccountPage } from './components/accounts/AccountPage';
import { MoveToGroupDialog } from './components/accounts/MoveToGroupDialog';
import { ChangeProxyDialog } from './components/accounts/ChangeProxyDialog';
import { PageInfoDialog } from './components/accounts/PageInfoDialog';
import { EmailUpdateDialog } from './components/accounts/EmailUpdateDialog';
import { OPEN_EMAIL_UPDATE } from './services/emailUpdate';
import { ExportAccountDialog, ImportAccountDialog } from './components/accounts/AccountTransferDialogs';
import { CleanPhoneDialog } from './components/accounts/CleanPhoneDialog';
import { PhoneDrop, PhoneFilesDialog } from './components/accounts/PhoneFilesDialog';
import { PC_DEVICE } from './components/accounts/accountDevices';
import { AccountHandlers, FolderHandlers, ProfileAction } from './components/accounts/accountActions';
import { refreshAccountHealth } from './components/accounts/accountHealth';
import { FolderNameDialog, FolderDialogState } from './components/accounts/FolderNameDialog';
import { AccountTab, clearableFailures, phoneOf, useQueueExecutions } from './components/accounts/accountModel';
import { fetchSetupStatus, isDesktopApp, SetupSnapshot } from './services/setup';
import { useAppDialog } from './components/ui/AppDialogProvider';
import { setVisibleInterval } from './services/visibleInterval';
import { MiniStatus } from './components/mini/MiniStatus';
import { useStatusPanel } from './components/mini/useStatusPanel';
import { liveTargetOf, useLiveWindows } from './components/live/liveWindows';

interface ProfileActionError {
  profileId: string;
  profileName: string;
  action: ProfileAction;
  reason: string;
}

const ACTION_VERB: Record<ProfileAction, string> = { start: 'Started', stop: 'Stopped', pause: 'Paused', unpause: 'Resumed' };

/** Text fields keep the normal copy/paste menu; everything else uses the app's own menus or none. */
const allowsNativeMenu = (target: EventTarget | null) =>
  target instanceof HTMLElement && Boolean(target.closest('input, textarea, [contenteditable="true"]'));

export const App: React.FC = () => {
  const { showAlert, showConfirm, showPrompt, showToast } = useAppDialog();
  const [setupStatus, setSetupStatus] = useState<SetupSnapshot | null | undefined>(
    () => isDesktopApp() ? undefined : null,
  );
  const [backendReady, setBackendReady] = useState(false);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [connectionAttempt, setConnectionAttempt] = useState(0);
  const [statsLoaded, setStatsLoaded] = useState(false);
  const [profileGroups, setProfileGroups] = useState<string[]>([]);
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [proxies, setProxies] = useState<ProxyItem[]>([]);
  const [page, setPage] = useState<AppPage>('accounts');
  const [openAccount, setOpenAccount] = useState<{ id: string; tab: AccountTab; from?: 'devices' } | null>(null);
  const [phoneFocus, setPhoneFocus] = useState<{ serial: string | null } | null>(null);
  // Set by the Devices page's View accounts; a new object each time, so the same device can be shown again.
  const [accountsDevice, setAccountsDevice] = useState<{ key: string } | null>(null);
  const [phoneRescan, setPhoneRescan] = useState<{ serial: string } | null>(null);
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [phonePreset, setPhonePreset] = useState<{ serial: string; userId: number } | null>(null);
  const { devices, reload: reloadDevices } = useDevices();
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const updateVersion = useAvailableUpdate();
  const [moveTargets, setMoveTargets] = useState<Profile[] | null>(null);
  // Settles the bulk "Move to folder" request: true once moved, false when the dialog is cancelled.
  const moveDone = React.useRef<((moved: boolean) => void) | null>(null);
  const settleMove = (moved: boolean) => { moveDone.current?.(moved); moveDone.current = null; };
  // Fill Page info, Update email and Export resolve once their dialog queues work (true) or closes (false),
  // so the accounts list can clear its ticks.
  const dialogDone = React.useRef<((done: boolean) => void) | null>(null);
  const settleDialog = (done: boolean) => { dialogDone.current?.(done); dialogDone.current = null; };
  const openForResult = (open: () => void) => {
    settleDialog(false);
    open();
    return new Promise<boolean>((resolve) => { dialogDone.current = resolve; });
  };
  const [folderDialog, setFolderDialog] = useState<FolderDialogState>(null);
  const [changeProxyFor, setChangeProxyFor] = useState<Profile | null>(null);
  const [pageInfoFor, setPageInfoFor] = useState<Profile[] | null>(null);
  const [emailFor, setEmailFor] = useState<Profile[] | null>(null);
  const profilesRef = React.useRef(profiles);
  profilesRef.current = profiles;
  useEffect(() => {
    // The phone page opens Update email for its ticked users.
    const open = (event: Event) => {
      const ids = new Set((event as CustomEvent<string[]>).detail ?? []);
      const chosen = profilesRef.current.filter(p => ids.has(p.id));
      if (chosen.length) setEmailFor(chosen);
    };
    window.addEventListener(OPEN_EMAIL_UPDATE, open);
    return () => window.removeEventListener(OPEN_EMAIL_UPDATE, open);
  }, []);
  const [exportFor, setExportFor] = useState<Profile[] | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [cleaning, setCleaning] = useState<{ profile: Profile; initial: CleanProgress } | null>(null);
  const [phoneFilesFor, setPhoneFilesFor] = useState<{ profile: Profile; files?: PhoneDrop[] } | null>(null);
  const [busyIds, setBusyIds] = useState<Set<string>>(new Set());
  const [campaignAttention, setCampaignAttention] = useState(0);
  const [queueRequest, setQueueRequest] = useState<{ profileId?: string; executionId?: string; key: number } | null>(null);
  const [profileActionError, setProfileActionError] = useState<ProfileActionError | null>(null);

  const [systemStats, setSystemStats] = useState<SystemStats>({
    docker_running: false,
    active_profiles: 0,
    total_profiles: 0,
    used_memory_mb: 0,
    total_memory_mb: 16384,
    available_proxies: 0,
  });

  const loadData = async () => {
    const [profilesResult, statsResult, proxiesResult, groupsResult] = await Promise.allSettled([
      fetchProfiles(),
      fetchSystemStats(),
      fetchProxies(),
      fetchProfileGroups(),
    ]);

    if (profilesResult.status === 'fulfilled') {
      const profilesData = profilesResult.value;
      setProfiles(profilesData);
      // Leave an account page whose account was deleted elsewhere.
      setOpenAccount((current) => current && profilesData.some((p) => p.id === current.id) ? current : null);
    } else {
      console.error('Failed to load profiles:', profilesResult.reason);
    }

    if (statsResult.status === 'fulfilled') {
      setSystemStats(statsResult.value);
      setStatsLoaded(true);
    } else {
      console.error('Failed to load system stats:', statsResult.reason);
    }
    if (proxiesResult.status === 'fulfilled') {
      setProxies(proxiesResult.value);
    } else {
      console.error('Failed to load proxies:', proxiesResult.reason);
    }
    if (groupsResult.status === 'fulfilled') {
      setProfileGroups(groupsResult.value);
    } else {
      console.error('Failed to load profile groups:', groupsResult.reason);
    }
  };

  const isModalOpenRef = React.useRef(false);
  isModalOpenRef.current = isCreateModalOpen;

  useEffect(() => {
    if (!isDesktopApp()) return;
    fetchSetupStatus()
      .then((status) => {
        setSetupStatus(status.ready ? null : status);
      })
      .catch((error) => {
        console.error('Failed to inspect desktop setup:', error);
        setSetupStatus(null);
      });
  }, []);

  useEffect(() => {
    if (setupStatus !== null) return;
    const controller = new AbortController();
    setBackendReady(false);
    setBackendError(null);
    void waitForBackend(probeBackendConnection, { signal: controller.signal })
      .then(async () => {
        if (controller.signal.aborted) return;
        await loadData();
        if (!controller.signal.aborted) setBackendReady(true);
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) setBackendError(error.message);
      });
    return () => controller.abort();
  }, [setupStatus, connectionAttempt]);

  useEffect(() => {
    if (setupStatus !== null || !backendReady) return;
    let loading = false;
    let lastRefresh = 0;
    let deferred = false;
    const refresh = async () => {
      if (!isModalOpenRef.current && !loading) {
        loading = true;
        deferred = false;
        try { await loadData(); } finally { loading = false; lastRefresh = Date.now(); }
      } else {
        deferred = true;
      }
    };
    const stream = watchDatabase(['accounts'], ['accounts', 'proxies', 'devices'], refresh);
    const stopPolling = setVisibleInterval(() => {
      if (deferred || !stream.live() || Date.now() - lastRefresh >= 15000) void refresh();
    }, 3000);
    return () => { stream.close(); stopPolling(); };
  }, [setupStatus, backendReady]);

  const { executions, reload: reloadExecutions } = useQueueExecutions(backendReady && page === 'accounts');

  const openAccountPage = useCallback((profileId: string, tab: AccountTab = 'overview', from?: 'devices') => {
    setPage('accounts');
    setOpenAccount({ id: profileId, tab, from });
  }, []);

  /** Opens the Devices page on a phone, or on This PC when `serial` is null. */
  const openDevice = useCallback((serial: string | null) => {
    setPhoneFocus({ serial });
    setPage('devices');
  }, []);

  /** Opens Page Manager on one Page; a new object re-selects it. */
  const [pageFocus, setPageFocus] = useState<{ pageId: string } | null>(null);
  const openPageManagerPage = useCallback((pageId: string) => {
    setPageFocus({ pageId });
    setPage('pages');
  }, []);

  /** Opens the Accounts list showing only one device's accounts (This PC when `serial` is null). */
  const viewDeviceAccounts = useCallback((serial: string | null) => {
    setOpenAccount(null);
    setAccountsDevice({ key: serial ?? PC_DEVICE });
    setPage('accounts');
  }, []);

  /** Resolves true once the action has run (some accounts may have failed or been left running). */
  const runProfiles = async (targets: Profile[], action: ProfileAction): Promise<boolean> => {
    if (!targets.length) return false;
    setBusyIds((current) => new Set([...current, ...targets.map((p) => p.id)]));
    setProfileActionError(null);
    const failures: ProfileActionError[] = [];
    const working: { profile: Profile; job: string }[] = [];
    const runOne = async (profile: Profile, force = false) => {
      try {
        await executeProfileAction(profile.id, action, { force });
      } catch (err: any) {
        if (err instanceof AccountBusyError && !force) working.push({ profile, job: err.job });
        else failures.push({ profileId: profile.id, profileName: profile.name, action, reason: err?.message || `Couldn’t ${action} this account` });
      }
    };
    // One at a time, so local resource admission sees each start in order.
    for (const profile of targets) {
      await runOne(profile);
      if (!working.some((w) => w.profile.id === profile.id)) {
        setBusyIds((current) => { const next = new Set(current); next.delete(profile.id); return next; });
      }
    }
    // Accounts in the middle of a job are stopped only after asking: stopping ends the job and it fails.
    if (working.length) {
      const confirmed = await showConfirm(
        working.length === 1
          ? `${working[0].profile.name} is in the middle of ${working[0].job}. Stopping it now ends the job and it fails.`
          : `${working.length} accounts are in the middle of a job: ${working.map((w) => `${w.profile.name} (${w.job.replace(/^an? /, '')})`).join(', ')}. Stopping them now ends those jobs and they fail.`,
        { title: working.length === 1 ? 'Stop during a job?' : 'Stop during jobs?', confirmLabel: 'Stop anyway', cancelLabel: 'Let it finish', variant: 'danger' },
      );
      for (const { profile } of working) {
        if (confirmed) await runOne(profile, true);
        setBusyIds((current) => { const next = new Set(current); next.delete(profile.id); return next; });
      }
      if (!confirmed) {
        await loadData();
        const stopped = targets.length - working.length - failures.length;
        if (targets.length > 1) showToast(`Stopped ${stopped} of ${targets.length}. Left ${working.length} running to finish ${working.length === 1 ? 'its job' : 'their jobs'}.`, failures.length ? 'error' : 'success');
        return true;
      }
    }
    await loadData();
    if (targets.length === 1 && failures.length === 1) {
      setProfileActionError(failures[0]);
    } else if (failures.length) {
      showToast(`${ACTION_VERB[action]} ${targets.length - failures.length} of ${targets.length}. ${failures.map((f) => `${f.profileName}: ${f.reason}`).join(' · ')}`, 'error');
    } else if (targets.length > 1) {
      showToast(`${ACTION_VERB[action]} ${targets.length} accounts.`, 'success');
    }
    return true;
  };

  /** Resolves false when the user cancels, true once deletion has run. */
  const removeProfiles = async (targets: Profile[]): Promise<boolean> => {
    if (!targets.length) return false;
    const confirmed = await showConfirm(
      targets.length === 1
        ? `Delete “${targets[0].name}”? Its browser data, cookies, and saved sessions are deleted too. This can’t be undone.`
        : `Delete ${targets.length} accounts? Their browser data, cookies, and saved sessions are deleted too. This can’t be undone.`,
      { title: targets.length === 1 ? 'Delete account' : 'Delete accounts', confirmLabel: 'Delete', variant: 'danger' },
    );
    if (!confirmed) return false;
    const failures: string[] = [];
    const deleted = new Set<string>();
    for (const profile of targets) {
      try { await deleteProfile(profile.id, true); deleted.add(profile.id); }
      catch (err: any) { failures.push(`${profile.name}: ${err?.message || 'failed'}`); }
    }
    setOpenAccount((current) => current && deleted.has(current.id) ? null : current);
    await loadData();
    if (failures.length) await showAlert(`Couldn’t delete: ${failures.join(' · ')}`, { title: 'Delete failed', variant: 'danger' });
    return true;
  };

  const moveProfiles = async (targets: Profile[], group: string, isNew: boolean) => {
    try {
      if (isNew && !profileGroups.includes(group)) await createProfileGroup(group);
      await moveProfilesToFolder(targets.map(profile => profile.id), group);
      const who = targets.length === 1 ? targets[0].name : `${targets.length} accounts`;
      showToast(group ? `Moved ${who} to ${group}.` : `Moved ${who} out of their folder.`, 'success');
    } catch (err: any) {
      showToast(err?.message || 'Couldn’t move these accounts.', 'error');
      throw err;
    } finally {
      await loadData();
    }
  };

  const [reelRequest, setReelRequest] = useState<{ media: CreatedReelMedia; key: number } | null>(null);
  const useCreatedReel = useCallback((media: CreatedReelMedia) => {
    setReelRequest({ media, key: Date.now() });
    setPage('post');
  }, []);

  const openQueue = (profileId?: string, executionId?: string) => {
    setPage('queue');
    setQueueRequest({ profileId, executionId, key: Date.now() });
  };

  const liveWindows = useLiveWindows();
  const popOutLive = (profile: Profile) => {
    liveWindows.open?.(liveTargetOf(profile)).catch((error) => showToast(`Couldn’t open the live window: ${String(error)}`, 'error'));
  };

  const statusPanel = useStatusPanel((target) => {
    if (target.page === 'live') openAccountPage(target.profileId, 'browser');
    else openQueue(target.profileId, target.executionId);
  });

  const clearFailures = async (profile: Profile, before?: number) => {
    const items = clearableFailures(profile.id, executions, before);
    const when = before === undefined ? '' : new Date(before).toDateString() === new Date().toDateString()
      ? ' from before today' : ` from before ${new Date(before).toLocaleDateString()}`;
    if (!items.length) {
      showToast(`${profile.name} has no failed items${when} to clear.`, 'info');
      return;
    }
    const confirmed = await showConfirm(
      `Remove ${items.length} failed item${items.length === 1 ? '' : 's'}${when} for ${profile.name}? These stopped before posting, so nothing went out. Unconfirmed posts are kept.`,
      { title: 'Clear old failures', confirmLabel: 'Remove', variant: 'danger' },
    );
    if (!confirmed) return;
    let removed = 0;
    for (const item of items) {
      try { await deleteExecution(item.execution_id); removed += 1; } catch (_) { /* reported below */ }
    }
    reloadExecutions();
    showToast(removed === items.length ? `Removed ${removed} failed item${removed === 1 ? '' : 's'}.` : `Removed ${removed} of ${items.length}. Some couldn’t be removed.`,
      removed === items.length ? 'success' : 'error');
  };

  /** Resolves false when the user cancels or it can't start; the dialog then shows its progress. */
  const cleanPhone = async (profile: Profile): Promise<boolean> => {
    const userLabel = `${profile.runtime?.android_user_name || 'User'} (user ${profile.runtime?.android_user_id})`;
    if (phoneOf(profile, devices)?.state !== 'device') {
      // A lost or broken phone can't be cleaned, but its account must still be removable.
      const remove = await showConfirm(
        `The phone isn’t connected, so ${userLabel} can’t be cleaned. You can remove “${profile.name}” from this PC only: its proxy is freed, `
        + `but the phone keeps the account’s data. Connect the phone and use Clean instead if you still have it.`,
        { title: 'Phone not connected', confirmLabel: 'Remove from this PC', variant: 'danger' },
      );
      if (!remove) return false;
      try {
        await deleteProfile(profile.id, true);
        setOpenAccount((current) => current?.id === profile.id ? null : current);
        showToast(`Removed ${profile.name} from this PC.`, 'success');
        return true;
      } catch (err: any) {
        await showAlert(err?.message || 'Couldn’t remove the account.', { title: 'Remove failed', variant: 'danger' });
        return false;
      } finally {
        await loadData();
      }
    }
    const confirmed = await showConfirm(
      `Every app's data in ${userLabel} is cleared — Facebook, the companion app, Chrome, the gallery — and its photos and videos are deleted. `
      + `“${profile.name}” is then deleted on this PC and its proxy is freed. The Android user stays on the phone, empty, ready for a new account and a fresh login. This can’t be undone.`,
      { title: 'Clean phone user', confirmLabel: 'Clean', variant: 'danger' },
    );
    if (!confirmed) return false;
    try {
      setCleaning({ profile, initial: await startPhoneClean(profile.id) });
      return true;
    } catch (err: any) {
      await showAlert(err?.message || 'Couldn’t clean the phone user.', { title: 'Clean failed', variant: 'danger' });
      return false;
    }
  };

  // The dialog calls this once per finished run, so a new identity on each render is fine.
  const cleanFinished = (progress: CleanProgress) => {
    if (progress.state === 'done') {
      setOpenAccount((current) => current?.id === progress.profile_id ? null : current);
      showToast(progress.result?.media_left ? 'Cleaned, but some gallery files stayed on the phone.' : 'Phone user cleaned.',
        progress.result?.media_left ? 'error' : 'success');
    }
    void loadData();
    void reloadDevices();
  };

  const toggleHold = async (profile: Profile) => {
    try {
      if (profile.account?.on_hold) {
        await releaseProfileHold(profile.id);
        showToast(`${profile.name} is no longer on hold.`, 'success');
      } else {
        const note = await showPrompt(
          `Nothing automatic will run on ${profile.name}: no posts, no warming, no cloud jobs. A post that is already publishing finishes. You can still open its browser yourself. Release the hold when you are done.`,
          { title: 'Put on hold', confirmLabel: 'Put on hold', placeholder: 'Why? e.g. changing proxy (optional)' },
        );
        if (note === null) return;
        await holdProfile(profile.id, note);
        showToast(`${profile.name} is on hold.`, 'success');
      }
    } catch (err: any) {
      showToast(err?.message || 'Couldn’t change the hold.', 'error');
    } finally {
      refreshAccountHealth();
      await loadData();
    }
  };

  // The same mark as the Library's "Mark attention", kept on the account's Facebook identity.
  const markAttention = async (profile: Profile) => {
    const uid = profile.account?.facebook_uid;
    if (!uid) return;
    try {
      const library = await fetchIdentityLibrary();
      const mark = library.identities.find(row => row.uid === uid)?.attention.manual;
      if (mark) {
        const clear = await showConfirm(
          `${profile.name} is marked as needing attention${mark.note ? `: “${mark.note}”` : ''}. Clear the mark?`,
          { title: 'Clear attention mark', confirmLabel: 'Clear mark' },
        );
        if (!clear) return;
        await setIdentityAttention(uid, false);
        showToast(`Cleared the mark on ${profile.name}.`, 'success');
      } else {
        const note = await showPrompt(`Why does ${profile.name} need attention? (optional)`,
          { title: 'Mark as needing attention', confirmLabel: 'Mark', placeholder: 'e.g. check the email', defaultValue: '' });
        if (note === null) return;
        await setIdentityAttention(uid, true, note);
        showToast(`Marked ${profile.name} as needing attention.`, 'success');
      }
    } catch (err: any) {
      showToast(err?.message || 'Couldn’t change the attention mark.', 'error');
    }
  };

  const renameAccount = async (profile: Profile) => {
    const name = (await showPrompt('Choose a new name for this account.', { title: `Rename ${profile.name}`, confirmLabel: 'Rename', defaultValue: profile.name, placeholder: 'Account name' }))?.trim();
    if (!name || name === profile.name) return;
    try {
      await updateProfile(profile.id, { name });
      showToast(`Renamed to ${name}.`, 'success');
    } catch (err: any) {
      showToast(err?.message || 'Couldn’t rename this account.', 'error');
    } finally {
      await loadData();
    }
  };

  const handlers: AccountHandlers = {
    rename: (profile) => { void renameAccount(profile); },
    toggleHold: (profile) => { void toggleHold(profile); },
    markAttention: (profile) => { void markAttention(profile); },
    cleanPhone,
    changeProxy: setChangeProxyFor,
    fillPageInfo: (profiles) => openForResult(() => setPageInfoFor(profiles)),
    updateEmail: (profiles) => openForResult(() => setEmailFor(profiles)),
    exportAccounts: (profiles) => openForResult(() => setExportFor(profiles)),
    phoneFiles: (profile, files) => setPhoneFilesFor({ profile, files }),
    openQueue,
    clearFailures: (profile, before) => { void clearFailures(profile, before); },
    open: openAccountPage,
    run: runProfiles,
    moveToGroup: (targets) => {
      settleMove(false);
      setMoveTargets(targets);
      return new Promise<boolean>((resolve) => { moveDone.current = resolve; });
    },
    remove: removeProfiles,
    copyId: (profile) => {
      writeHostClipboardText(profile.id)
        .then(() => showToast('Account ID copied.', 'success'))
        .catch(() => showToast('Clipboard access was blocked.', 'error'));
    },
  };

  const submitFolderName = async (name: string) => {
    if (!folderDialog) return;
    try {
      if (folderDialog.mode === 'create') {
        await createProfileGroup(name);
        showToast(`Created folder ${name}.`, 'success');
      } else {
        await renameProfileGroup(folderDialog.name, name);
        showToast(`Renamed folder to ${name}.`, 'success');
      }
    } finally {
      await loadData();
    }
  };

  const deleteFolder = async (name: string) => {
    const count = profiles.filter((p) => p.group === name).length;
    const confirmed = await showConfirm(
      count
        ? `Delete the folder “${name}”? Its ${count} account${count === 1 ? ' is' : 's are'} kept and moved to No folder.`
        : `Delete the empty folder “${name}”?`,
      { title: 'Delete folder', confirmLabel: 'Delete folder', variant: 'danger' },
    );
    if (!confirmed) return;
    try {
      await deleteProfileGroup(name);
      showToast(`Deleted folder ${name}.`, 'success');
    } catch (err: any) {
      showToast(err?.message || 'Couldn’t delete this folder.', 'error');
    } finally {
      await loadData();
    }
  };

  const folderHandlers: FolderHandlers = {
    create: () => setFolderDialog({ mode: 'create' }),
    rename: (name) => setFolderDialog({ mode: 'rename', name }),
    remove: (name) => { void deleteFolder(name); },
    // Errors are already shown as a toast by moveProfiles.
    moveTo: (targets, folder) => moveProfiles(targets, folder, false).then(() => true, () => false),
  };

  const handleCreate = async (profileData: ProfileCreateRequest) => {
    try {
      const newProfile = await createProfile(profileData);
      await loadData();
      openAccountPage(newProfile.id, 'overview');
    } catch (err: any) {
      await showAlert(`Couldn’t create the account: ${err.message}`, { title: 'Account not created', variant: 'danger' });
    }
  };

  // Rethrows so the dialog can show the error next to its Create button.
  const handleCreatePhone = async (serial: string, userId: number | null, request: PhoneAccountRequest) => {
    // Android user names are short; the account keeps its full name.
    const user = userId ?? (await createDeviceUser(serial, request.name.slice(0, 40))).user_id;
    const profile = await importDeviceUser(serial, user, request.name, request.group, request.proxyId, request.shareIdentity);
    // Setup runs in the background; the account page shows its progress. Without a proxy the account
    // uses the phone's own internet, so it is set up the same way, minus the proxy and kill switch.
    await startAccountSetup(profile.id).catch(() => undefined);
    showToast(`${profile.name} added to Accounts`, 'success');
    setPhoneRescan({ serial });
    await Promise.all([loadData(), reloadDevices()]);
    openAccountPage(profile.id, 'overview', page === 'devices' ? 'devices' : undefined);
  };

  // Rethrows so the settings form can show the error next to its Save button.
  const handleUpdate = async (profileId: string, updates: ProfileUpdateRequest) => {
    await updateProfile(profileId, updates);
    await loadData();
  };

  const accountsAttention = useMemo(() => profiles.filter((p) => p.status === 'error').length, [profiles]);
  const currentAccount = openAccount ? profiles.find((p) => p.id === openAccount.id) || null : null;

  if (setupStatus === undefined) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#08090c] text-zinc-400">
        <div className="flex items-center gap-3 text-sm">
          <div className="h-4 w-4 animate-spin rounded-full border-2 border-zinc-700 border-t-blue-500" />
          Checking this computer…
        </div>
      </div>
    );
  }

  if (setupStatus !== null) {
    return (
      <SetupCenter
        initialStatus={setupStatus}
        onComplete={() => {
          setSetupStatus(null);
        }}
      />
    );
  }

  if (!backendReady) {
    return <BackendConnectionScreen error={backendError}
      onRetry={() => setConnectionAttempt(attempt => attempt + 1)}
      onOpenSetup={isDesktopApp() ? () => {
        void fetchSetupStatus().then(status => setSetupStatus(status))
          .catch(() => setBackendError('Could not open Setup and repair. Reopen the app to try again.'));
      } : undefined} />;
  }

  return (
    <div
      onContextMenu={(e) => { if (!allowsNativeMenu(e.target)) e.preventDefault(); }}
      className="relative w-screen h-screen flex flex-col bg-background text-zinc-100 overflow-hidden font-sans"
    >
      <div className="flex-1 flex overflow-hidden">
        {/* An account opened from Phones stays under Phones in the rail; leaving it by the rail closes it. */}
        <NavRail page={page === 'accounts' && openAccount?.from === 'devices' ? 'devices' : page}
          onPageChange={(next) => {
            const fromPhones = page === 'accounts' && openAccount?.from === 'devices';
            setPage(next);
            if (fromPhones || (next === 'accounts' && page === 'accounts')) setOpenAccount(null);
          }}
          onOpenSettings={() => setIsSettingsOpen(true)}
          updateVersion={updateVersion} onOpenUpdates={openAppUpdates}
          badges={{ accounts: accountsAttention, queue: campaignAttention }}
          statusOpen={statusPanel.place !== 'hidden'} onToggleStatus={statusPanel.toggle} />

        <main className={`flex-1 flex min-w-0 overflow-hidden ${page === 'accounts' ? '' : 'hidden'}`}>
          <RetainedPage active={page === 'accounts'}>
            {currentAccount && openAccount && <AccountPage active={page === 'accounts'} key={currentAccount.id} profile={currentAccount} devices={devices} tab={openAccount.tab}
                onTabChange={(tab) => setOpenAccount({ ...openAccount, id: currentAccount.id, tab })}
                backLabel={openAccount.from === 'devices' ? 'Devices' : 'Accounts'}
                onBack={() => { const from = openAccount.from; setOpenAccount(null); if (from === 'devices') setPage('devices'); }}
                onOpenDevice={openDevice} handlers={handlers} busy={busyIds.has(currentAccount.id)}
                executions={executions} proxies={proxies} profiles={profiles} groups={profileGroups} onSave={handleUpdate}
                onOpenQueue={(executionId) => openQueue(currentAccount.id, executionId)} onReload={loadData}
                poppedOut={liveWindows.popped.has(currentAccount.id)}
                onPopOut={liveWindows.open ? () => popOutLive(currentAccount) : undefined} />}
            {/* Kept mounted behind an open account, so Back returns to the same folder, filters and scroll. */}
            <div className={`flex min-h-0 min-w-0 flex-1 ${currentAccount && openAccount ? 'hidden' : ''}`}>
              <AccountsPage active={page === 'accounts'} profiles={profiles} proxies={proxies} devices={devices} onOpenDevice={openDevice} groups={profileGroups} executions={executions} handlers={handlers} folderHandlers={folderHandlers}
                busyIds={busyIds} deviceFocus={accountsDevice} onDeviceFocused={() => setAccountsDevice(null)} onCreate={() => { setPhonePreset(null); setIsCreateModalOpen(true); }} onImport={() => setImportOpen(true)} />
            </div>
          </RetainedPage>
        </main>

        <main className={`flex-1 flex min-w-0 overflow-hidden ${page === 'post' || page === 'queue' ? '' : 'hidden'}`}>
          <RetainedPage active={page === 'post' || page === 'queue'} eager>
            <CampaignsPanel
              active={page === 'post' || page === 'queue'}
              section={page === 'queue' ? 'queue' : 'post'}
              onSectionChange={setPage}
              profiles={profiles}
              devices={devices}
              queueRequest={queueRequest}
              reelRequest={reelRequest}
              onAttentionChange={setCampaignAttention}
              onEditProfile={(profileId) => openAccountPage(profileId, 'settings')}
              onSelectProfile={(profileId) => openAccountPage(profileId, 'browser')}
              onOpenAccount={(profileId) => openAccountPage(profileId, 'overview')}
            />
          </RetainedPage>
        </main>

        <main className={`flex-1 flex min-w-0 overflow-hidden bg-background ${page === 'studio' ? '' : 'hidden'}`}>
          <RetainedPage active={page === 'studio'}>
            <StudioPage active={page === 'studio'} onUseReel={useCreatedReel} />
          </RetainedPage>
        </main>

        <main className={`flex-1 flex min-w-0 overflow-hidden ${page === 'devices' ? '' : 'hidden'}`}>
          <RetainedPage active={page === 'devices'}>
            <DevicesPage active={page === 'devices'} profiles={profiles} proxies={proxies} stats={systemStats} focus={phoneFocus} rescan={phoneRescan}
              onImport={(device, user) => { setPhonePreset({ serial: device.serial, userId: user.user_id }); setIsCreateModalOpen(true); }}
              onAccountsChanged={loadData} onViewAccounts={viewDeviceAccounts}
              onOpenAccount={(profileId) => openAccountPage(profileId, 'overview', 'devices')} onOpenPage={openPageManagerPage} />
          </RetainedPage>
        </main>

        <main className={`flex-1 flex min-w-0 overflow-hidden ${page === 'pages' ? '' : 'hidden'}`}>
          <RetainedPage active={page === 'pages'}>
            <PagesPage active={page === 'pages'} focus={pageFocus} onOpenAccount={profileId => {
              // Its own live window when the desktop app can open one, else the account page.
              const profile = profiles.find(item => item.id === profileId);
              if (profile && liveWindows.open) popOutLive(profile); else openAccountPage(profileId);
            }} />
          </RetainedPage>
        </main>
        <main className={`flex-1 flex min-w-0 overflow-hidden ${page === 'phone-manager' ? '' : 'hidden'}`}>
          <RetainedPage active={page === 'phone-manager'}>
            <PhoneManagerPage active={page === 'phone-manager'} />
          </RetainedPage>
        </main>

        <main className={`flex-1 flex min-w-0 overflow-hidden ${page === 'proxies' ? '' : 'hidden'}`}>
          <RetainedPage active={page === 'proxies'}>
            <ProxyPanel
              active={page === 'proxies'}
              proxies={proxies}
              profiles={profiles}
              onRefresh={loadData}
              onSelectProfile={(profileId) => openAccountPage(profileId, 'settings')}
            />
          </RetainedPage>
        </main>
      </div>

      {statusPanel.place === 'docked' && (
        <div className="pointer-events-none absolute bottom-10 right-4 z-40 w-[340px]">
          <div className="pointer-events-auto">
            <MiniStatus mode="docked"
              onOpenQueue={(executionId, profileId) => openQueue(profileId, executionId)}
              onOpenLive={(target) => {
                if (!liveWindows.open) { openAccountPage(target.id, 'browser'); return; }
                liveWindows.open(target).catch(() => openAccountPage(target.id, 'browser'));
              }}
              onPopOut={statusPanel.popOut ? () => {
                statusPanel.popOut!().catch((error) => showToast(`Couldn’t open the status window: ${String(error)}`, 'error'));
              } : undefined}
              onClose={() => statusPanel.setPlace('hidden')} />
          </div>
        </div>
      )}

      <TelemetryFooter stats={systemStats} loading={!statsLoaded} />

      <CreateProfileModal
        isOpen={isCreateModalOpen}
        onClose={() => setIsCreateModalOpen(false)}
        onCreate={handleCreate}
        existingCount={profiles.length}
        existingNames={profiles.map((p) => p.name)}
        proxies={proxies}
        groups={profileGroups}
        devices={devices}
        phonePreset={phonePreset}
        onCreatePhone={handleCreatePhone}
        onProxiesChanged={loadData}
      />

      <FolderNameDialog state={folderDialog} onSubmit={submitFolderName} onClose={() => setFolderDialog(null)} />

      <MoveToGroupDialog profiles={moveTargets} groups={profileGroups} onMove={async (targets, group, isNew) => { await moveProfiles(targets, group, isNew); settleMove(true); }}
        onClose={() => { settleMove(false); setMoveTargets(null); }} />

      {cleaning && <CleanPhoneDialog key={cleaning.profile.id}
        profile={cleaning.profile} initial={cleaning.initial} onClose={() => setCleaning(null)} onFinished={cleanFinished} />}
      {changeProxyFor && <ChangeProxyDialog profile={changeProxyFor} onClose={() => setChangeProxyFor(null)}
        onChanged={(message) => { showToast(message, 'success'); refreshAccountHealth(); void loadData(); }} />}
      {pageInfoFor && <PageInfoDialog profiles={pageInfoFor} onClose={() => { settleDialog(false); setPageInfoFor(null); }}
        onQueued={(message) => { settleDialog(true); showToast(message, 'success'); void loadData(); }} />}
      {emailFor && <EmailUpdateDialog profiles={emailFor} onClose={() => { settleDialog(false); setEmailFor(null); }}
        onQueued={(message) => { settleDialog(true); showToast(message, 'success'); void loadData(); }} />}

      {exportFor && <ExportAccountDialog profiles={exportFor} onClose={() => { settleDialog(false); setExportFor(null); }}
        onExported={(message) => { settleDialog(true); showToast(message, 'success'); refreshAccountHealth(); void loadData(); }} />}
      {importOpen && <ImportAccountDialog onClose={() => setImportOpen(false)}
        onImported={(profile) => { showToast(`Imported ${profile.name} as ${profile.id}.`, 'success'); void loadData(); }} />}

      {phoneFilesFor && <PhoneFilesDialog profile={phoneFilesFor.profile} initialFiles={phoneFilesFor.files} onClose={() => setPhoneFilesFor(null)} />}

      <SettingsModal
        onRequestOpen={() => setIsSettingsOpen(true)}
        isOpen={isSettingsOpen}
        onClose={() => setIsSettingsOpen(false)}
        onOpenSetup={isDesktopApp() ? async () => {
          // Setup is for repairing a broken install; its steps can interrupt work in progress.
          const confirmed = await showConfirm(
            'Setup and repair is for fixing the app when something is broken. Its steps can reinstall the app runtime and restart services, which stops running browsers and posts in progress.',
            { title: 'Open Setup and repair?', confirmLabel: 'Open Setup and repair', variant: 'warning' },
          );
          if (!confirmed) return;
          void fetchSetupStatus().then(status => {
            setIsSettingsOpen(false);
            setSetupStatus(status);
          }).catch(error => window.alert(`Could not open setup: ${String(error)}`));
        } : undefined}
      />

      {profileActionError && (
        <ProfileActionErrorModal
          {...profileActionError}
          onClose={() => setProfileActionError(null)}
        />
      )}
    </div>
  );
};

export default App;
