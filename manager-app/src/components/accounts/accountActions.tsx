import { AlertTriangle, Copy, Download, Eye, Eraser, Shuffle, FolderInput, FolderMinus, FolderPlus, Hand, ImagePlus, Mail, Pause, PencilLine, Play, Square, Trash2, ExternalLink, Wand2 } from 'lucide-react';
import { Profile } from '../../types/profile';
import type { ActionMenuItem } from '../ui/ActionMenu';
import { isAndroid, phoneHoldReleasable, type AccountTab } from './accountModel';
import type { PhoneDrop } from './PhoneFilesDialog';

export type ProfileAction = 'start' | 'stop' | 'pause' | 'unpause';

export interface AccountHandlers {
  open: (profileId: string, tab?: AccountTab) => void;
  /** The bulk actions resolve true once they have run, false when the user cancelled. */
  run: (profiles: Profile[], action: ProfileAction) => Promise<boolean>;
  moveToGroup: (profiles: Profile[]) => Promise<boolean>;
  remove: (profiles: Profile[]) => Promise<boolean>;
  copyId: (profile: Profile) => void;
  /** Asks for a new name and saves it. */
  rename: (profile: Profile) => void;
  /** Opens the Queue showing only this account's items. */
  openQueue: (profileId: string) => void;
  /** Removes failed-before-posting items older than `before` (all of them when omitted). */
  clearFailures: (profile: Profile, before?: number) => void;
  /** Puts the account on hold (asks for an optional note), or releases it. */
  toggleHold: (profile: Profile) => void;
  /** Change: move the account to another proxy already in the pool. */
  changeProxy: (profile: Profile) => void;
  /** PC accounts: save as one file to import on another PC. */
  exportAccounts: (profiles: Profile[]) => Promise<boolean> | void;
  /** Copy files by hand to the account, starting with any files dropped on its screen: photos and
   * videos into a phone account's gallery, any file into a PC account's browser Downloads folder. */
  phoneFiles: (profile: Profile, files?: PhoneDrop[]) => void;
  /** Phone accounts: fill the empty About fields and photos of their Facebook Pages. */
  fillPageInfo: (profiles: Profile[]) => Promise<boolean> | void;
  /** Phone accounts: add a new email in Accounts Center, confirmed with the code from the Yandex mailbox. */
  updateEmail: (profiles: Profile[]) => Promise<boolean> | void;
  /** Phone accounts: wipe the Android user back to empty and delete the account. */
  cleanPhone: (profile: Profile) => Promise<boolean>;
  /** Phone accounts: set or clear the person's own attention mark on its Facebook identity, as in the Library. */
  markAttention: (profile: Profile) => void;
}

const browserOpen = (profile: Profile) => profile.status === 'running' || profile.status === 'paused';

function changeProxyItem(profile: Profile, handlers: AccountHandlers): ActionMenuItem {
  const open = !isAndroid(profile) && browserOpen(profile);
  return { label: 'Change proxy…', icon: <Shuffle className={icon} />, disabled: open,
    hint: open ? 'Stop the browser first.' : 'Move this account to another proxy in the pool.',
    onSelect: () => handlers.changeProxy(profile) };
}

export interface FolderHandlers {
  create: () => void;
  rename: (folder: string) => void;
  remove: (folder: string) => void;
  /** Direct move, used by drag and drop. `folder` is '' for no folder. */
  moveTo: (profiles: Profile[], folder: string) => Promise<boolean>;
}

const icon = 'h-3.5 w-3.5';

const renameItem = (profile: Profile, handlers: AccountHandlers): ActionMenuItem =>
  ({ label: 'Rename…', icon: <PencilLine className={icon} />, onSelect: () => handlers.rename(profile) });

/** The same list backs the ⋯ button and the right-click menu, so they never drift apart. */
export function accountMenu(profile: Profile, handlers: AccountHandlers, { includeOpen = true, failureCutoff, onScreen = false }: {
  includeOpen?: boolean; failureCutoff?: number;
  /** A phone account's user is on its phone's screen: only then can files be sent to it. */
  onScreen?: boolean;
} = {}): ActionMenuItem[] {
  const items: ActionMenuItem[] = [];
  if (isAndroid(profile)) {
    if (includeOpen) items.push({ label: 'Open', icon: <ExternalLink className={icon} />, onSelect: () => handlers.open(profile.id, 'overview') });
    items.push(
      ...(onScreen ? [{ label: 'Send files to phone…', icon: <ImagePlus className={icon} />, hint: 'Copy photos or videos into this account’s gallery, e.g. for a profile picture.',
        onSelect: () => handlers.phoneFiles(profile), divider: includeOpen }] : []),
      { label: 'Fill Page info…', icon: <Wand2 className={icon} />, divider: includeOpen && !onScreen,
        hint: 'Bio, website, email, address and photos for the empty fields of this account’s Page.',
        onSelect: () => handlers.fillPageInfo([profile]) },
      { label: 'Update email…', icon: <Mail className={icon} />,
        hint: 'Add a new email from the Yandex mailbox to this Facebook account and confirm it with the mailed code.',
        onSelect: () => handlers.updateEmail([profile]) },
      changeProxyItem(profile, handlers),
      renameItem(profile, handlers),
      { label: 'Move to folder…', icon: <FolderInput className={icon} />, onSelect: () => handlers.moveToGroup([profile]) },
      { label: 'Mark attention…', icon: <AlertTriangle className={icon} />, disabled: !profile.account?.facebook_uid,
        hint: profile.account?.facebook_uid ? 'Flag this Facebook account for a later look, with an optional note; also shown in the Library. Asks to clear an existing mark.'
          : 'Its Facebook ID isn’t known yet.',
        onSelect: () => handlers.markAttention(profile) },
      ...(phoneHoldReleasable(profile) ? [{ label: 'Release hold', icon: <Play className={icon} />,
        hint: 'Do this once Facebook’s check is done on the phone: queued phone jobs and Create Page run on it again.',
        onSelect: () => handlers.toggleHold(profile) }] : []),
      { label: 'Copy account ID', icon: <Copy className={icon} />, onSelect: () => handlers.copyId(profile) },
      { label: 'Clean phone user…', icon: <Eraser className={icon} />, danger: true, divider: true,
        hint: 'Clears Facebook, the companion app and the gallery in this Android user, then deletes the account. The user stays, empty.',
        onSelect: () => { void handlers.cleanPhone(profile); } },
    );
    return items;
  }
  if (includeOpen) {
    items.push(
      { label: 'Open', icon: <ExternalLink className={icon} />, onSelect: () => handlers.open(profile.id, 'overview') },
      { label: 'Open browser', icon: <Eye className={icon} />, onSelect: () => handlers.open(profile.id, 'browser') },
    );
  }
  if (profile.status === 'stopped' || profile.status === 'error') {
    items.push({ label: 'Start', icon: <Play className={icon} />, onSelect: () => handlers.run([profile], 'start'), divider: includeOpen });
  } else {
    items.push(profile.status === 'paused'
      ? { label: 'Resume', icon: <Play className={icon} />, onSelect: () => handlers.run([profile], 'unpause'), divider: includeOpen }
      : { label: 'Pause', icon: <Pause className={icon} />, onSelect: () => handlers.run([profile], 'pause'), divider: includeOpen });
    items.push({ label: 'Stop', icon: <Square className={icon} />, onSelect: () => handlers.run([profile], 'stop') });
    if (profile.status === 'running') items.push({ label: 'Send files to browser…', icon: <ImagePlus className={icon} />,
      hint: 'Copy any file into this browser’s Downloads folder, e.g. for a profile picture or an upload.',
      onSelect: () => handlers.phoneFiles(profile) });
  }
  items.push(
    { label: 'Fill Page info…', icon: <Wand2 className={icon} />, divider: true,
      hint: 'Bio, email, phone and photos for the empty fields of this account’s Page, in its browser.',
      onSelect: () => handlers.fillPageInfo([profile]) },
    profile.account?.on_hold
      ? { label: 'Release hold', icon: <Play className={icon} />, hint: 'Automatic posts and warming start again.', onSelect: () => handlers.toggleHold(profile), divider: true }
      : { label: 'Put on hold…', icon: <Hand className={icon} />, hint: 'Stops posts, warming and cloud jobs, e.g. before changing the proxy.', onSelect: () => handlers.toggleHold(profile), divider: true },
    { label: 'Clear old failures…', icon: <Eraser className={icon} />, hint: 'Removes failed-before-posting items. Unconfirmed posts are never removed.', onSelect: () => handlers.clearFailures(profile, failureCutoff) },
    { ...changeProxyItem(profile, handlers), divider: true },
    renameItem(profile, handlers),
    { label: 'Move to folder…', icon: <FolderInput className={icon} />, onSelect: () => handlers.moveToGroup([profile]) },
    { label: 'Copy account ID', icon: <Copy className={icon} />, onSelect: () => handlers.copyId(profile) },
    { label: 'Export to another PC…', icon: <Download className={icon} />, disabled: browserOpen(profile),
      hint: browserOpen(profile) ? 'Stop the browser first.' : 'Save the login, fingerprint and proxy as one file.',
      onSelect: () => handlers.exportAccounts([profile]) },
    { label: 'Delete', icon: <Trash2 className={icon} />, danger: true, divider: true, onSelect: () => handlers.remove([profile]) },
  );
  return items;
}

const countLabel = (verb: string, count: number) => count ? `${verb} ${count} account${count === 1 ? '' : 's'}` : `${verb} accounts`;

/** `onDone` runs after an action has finished, not when it was cancelled, so the caller can clear its selection. */
export function bulkMenu(profiles: Profile[], handlers: AccountHandlers, onDone: () => void = () => {}): ActionMenuItem[] {
  const count = profiles.length;
  const then = (action: Promise<boolean> | void) => { void action?.then(done => { if (done) onDone(); }); };
  const startable = profiles.filter(p => !isAndroid(p) && (p.status === 'stopped' || p.status === 'error'));
  const stoppable = profiles.filter(p => !isAndroid(p) && (p.status === 'running' || p.status === 'paused'));
  // Phone accounts are removed one at a time with Clean phone user, which also wipes their Android user.
  const deletable = profiles.filter(p => !isAndroid(p));
  // Only a stopped PC account's login is saved completely; phone accounts stay on their phone.
  const exportable = profiles.filter(p => !isAndroid(p) && !browserOpen(p));
  const phones = profiles.filter(p => isAndroid(p));
  return [
    { label: countLabel('Start', startable.length), icon: <Play className={icon} />, disabled: !startable.length, onSelect: () => then(handlers.run(startable, 'start')) },
    { label: countLabel('Stop', stoppable.length), icon: <Square className={icon} />, disabled: !stoppable.length, onSelect: () => then(handlers.run(stoppable, 'stop')) },
    { label: `${countLabel('Fill Page info for', count)}…`, icon: <Wand2 className={icon} />, divider: true,
      hint: 'Bio, website, email, phone, address and photos for the empty fields of each Page, on phones and PC.',
      onSelect: () => then(handlers.fillPageInfo(profiles)) },
    { label: `${countLabel('Update email for', phones.length)}…`, icon: <Mail className={icon} />, disabled: !phones.length,
      hint: phones.length < count ? 'Phone accounts only for now; PC accounts are left out.' : 'Add and confirm a new email from the Yandex mailbox.',
      onSelect: () => then(handlers.updateEmail(phones)) },
    { label: `Move ${count} to folder…`, icon: <FolderInput className={icon} />, onSelect: () => then(handlers.moveToGroup(profiles)) },
    { label: `${countLabel('Export', exportable.length)} to another PC…`, icon: <Download className={icon} />, disabled: !exportable.length,
      hint: exportable.length < count ? 'Accounts with the browser open, and phone accounts, are left out.' : 'Save each login, fingerprint and proxy as its own file.',
      onSelect: () => then(handlers.exportAccounts(exportable)) },
    { label: countLabel('Delete', deletable.length), icon: <Trash2 className={icon} />, danger: true, divider: true, disabled: !deletable.length,
      hint: deletable.length < count ? 'Phone accounts are removed with Clean phone user, one at a time.' : undefined,
      onSelect: () => then(handlers.remove(deletable)) },
  ];
}

/** Right-click menu for a folder in the folder column. */
export function folderMenu(folder: string, members: Profile[], handlers: AccountHandlers, folders: FolderHandlers): ActionMenuItem[] {
  const startable = members.filter(p => !isAndroid(p) && (p.status === 'stopped' || p.status === 'error'));
  const stoppable = members.filter(p => !isAndroid(p) && (p.status === 'running' || p.status === 'paused'));
  return [
    { label: countLabel('Start', startable.length), icon: <Play className={icon} />, disabled: !startable.length, onSelect: () => handlers.run(startable, 'start') },
    { label: countLabel('Stop', stoppable.length), icon: <Square className={icon} />, disabled: !stoppable.length, onSelect: () => handlers.run(stoppable, 'stop') },
    { label: 'Rename folder…', icon: <PencilLine className={icon} />, divider: true, onSelect: () => folders.rename(folder) },
    { label: 'New folder…', icon: <FolderPlus className={icon} />, onSelect: folders.create },
    { label: 'Delete folder…', icon: <FolderMinus className={icon} />, danger: true, divider: true, hint: 'Accounts are kept and moved to No folder.', onSelect: () => folders.remove(folder) },
  ];
}
