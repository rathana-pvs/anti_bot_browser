import { useId, useState, type DragEvent, type ReactNode } from 'react';
import { Folder, FolderPlus, Inbox, Layers, Pencil, Trash2 } from 'lucide-react';
import { ActionMenu, type ActionMenuItem } from '../../components/ui/ActionMenu';
import { Button } from '../../components/ui/Button';
import { Checkbox } from '../../components/ui/Checkbox';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import type { BackupFolder } from '../../services/phoneManager';

export const LIBRARY_DRAG_TYPE = 'application/x-phone-manager-identities';
export const LIBRARY_PLACES = [
  { value: 'on_device', label: 'On device', hint: 'Accounts used on the PC, a phone, or by a Page' },
  { value: 'unused', label: 'Unused', hint: 'Accounts with no device, phone user, or Page using them' },
  { value: 'all', label: 'All accounts', hint: 'Every account, on a device or unused' },
] as const;

export type LibraryPlace = typeof LIBRARY_PLACES[number]['value'];
export type LibraryFolder = 'all' | 'other' | `f:${string}`;
export type LibraryStatuses = { attention: boolean; pages: boolean; unidentified: boolean };
/** Per folder: accounts in scope, those needing attention, those admin of a Page, those matching the
 * ticked account statuses (any of them; plain accounts when none is ticked), and unidentified backups. */
export type LibraryFolderCounts = { accounts: number; attention: number; pages: number; matched: number; unidentified: number };

const placeOptions = [...LIBRARY_PLACES];
const folderFilterFrom = 8;

interface LibrarySidebarProps {
  place: LibraryPlace;
  onPlaceChange: (place: LibraryPlace) => void;
  statuses: LibraryStatuses;
  onStatusChange: (status: keyof LibraryStatuses, checked: boolean) => void;
  folder: LibraryFolder;
  onFolderChange: (folder: LibraryFolder) => void;
  folders: BackupFolder[];
  counts: ReadonlyMap<LibraryFolder, LibraryFolderCounts>;
  onCreateFolder: () => void;
  onRenameFolder: (folder: BackupFolder) => void;
  onDeleteFolder: (folder: BackupFolder) => void;
  onDropAccounts: (folderId: string | null, event: DragEvent) => void;
}

export function LibrarySidebar({
  place, onPlaceChange, statuses, onStatusChange, folder, onFolderChange, folders, counts,
  onCreateFolder, onRenameFolder, onDeleteFolder, onDropAccounts,
}: Readonly<LibrarySidebarProps>) {
  const [folderFilter, setFolderFilter] = useState('');
  const statusId = useId();
  const folderCounts = counts.get(folder);
  const accounts = folderCounts?.accounts ?? 0;
  const attention = folderCounts?.attention ?? 0;
  const pages = folderCounts?.pages ?? 0;
  const matched = folderCounts?.matched ?? 0;
  const unidentified = folderCounts?.unidentified ?? 0;
  const accountStatus = statuses.attention || statuses.pages;
  // With no box ticked the list holds plain accounts only, so the count is always what it shows.
  const accountCount = matched;
  const scopeHint = LIBRARY_PLACES.find(item => item.value === place)?.hint;
  const canFilterFolders = folders.length > folderFilterFrom;
  const needle = canFilterFolders ? folderFilter.trim().toLocaleLowerCase() : '';
  const shownFolders = needle ? folders.filter(item => item.name.toLocaleLowerCase().includes(needle)) : folders;
  const accountLabel = `${accountCount.toLocaleString()} account${accountCount === 1 ? '' : 's'}`;
  const backupLabel = `${unidentified.toLocaleString()} backup${unidentified === 1 ? '' : 's'}`;
  const summary = statuses.unidentified
    ? accountStatus ? `${accountLabel} · ${backupLabel}` : backupLabel
    : matched < accounts ? `${matched.toLocaleString()} of ${accounts.toLocaleString()}` : accountLabel;

  function countOf(key: LibraryFolder) {
    const current = counts.get(key);
    if (!current) return 0;
    if (!statuses.unidentified) return current.matched;
    return current.unidentified + (accountStatus ? current.matched : 0);
  }

  return <aside aria-label="Library accounts" className="sticky top-0 w-56 shrink-0 rounded-panel border border-border bg-zinc-950/40 p-2 text-xs">
    <div className="mb-2 flex items-baseline justify-between gap-2 px-1">
      <h3 className="font-semibold text-zinc-100">Accounts</h3>
      <span className="text-right text-[11px] tabular-nums text-zinc-400" aria-live="polite">{summary}</span>
    </div>
    <div title={scopeHint}>
      <Select value={place} options={placeOptions} ariaLabel="Account scope"
        className="min-h-8 rounded-control px-2 py-1.5"
        onValueChange={value => {
          const next = LIBRARY_PLACES.find(item => item.value === value);
          if (next) onPlaceChange(next.value);
        }} />
    </div>
    <div role="group" aria-label="Status filters" className="mt-2 space-y-0.5">
      <StatusItem id={`${statusId}-attention`} label="Needs attention" count={attention} checked={statuses.attention}
        tone="warning" onCheckedChange={checked => onStatusChange('attention', checked)} />
      <StatusItem id={`${statusId}-pages`} label="Has page" count={pages} checked={statuses.pages}
        title="Accounts that are an admin of a Page in Page Manager"
        onCheckedChange={checked => onStatusChange('pages', checked)} />
      <StatusItem id={`${statusId}-unidentified`} label="Unidentified backups" count={unidentified} checked={statuses.unidentified}
        title="Backups with no known Facebook identity, from any device scope"
        onCheckedChange={checked => onStatusChange('unidentified', checked)} />
    </div>
    <nav aria-label="Folders" className="mt-2 space-y-0.5 border-t border-border pt-1.5">
      <div className="flex items-center justify-between px-2 pb-0.5">
        <span className="text-[11px] font-semibold text-zinc-400">Folders</span>
        <Button type="button" variant="ghost" size="icon" className="h-6 w-6" title="New folder" aria-label="New folder"
          onClick={onCreateFolder}><FolderPlus className="h-3.5 w-3.5" aria-hidden="true" /></Button>
      </div>
      <FolderItem icon={<Layers className="h-3.5 w-3.5" />} name="All folders" count={countOf('all')}
        active={folder === 'all'} onSelect={() => onFolderChange('all')} />
      {canFilterFolders && <div className="px-1 pb-1">
        <Input value={folderFilter} onChange={event => setFolderFilter(event.target.value)} placeholder="Filter folders"
          aria-label="Filter folders" className="h-7 text-[11px]" />
      </div>}
      {shownFolders.map(item => {
        const key = `f:${item.id}` as const;
        return <FolderItem key={item.id} icon={<Folder className="h-3.5 w-3.5" />} name={item.name} count={countOf(key)}
          active={folder === key} onSelect={() => onFolderChange(key)} onDrop={event => onDropAccounts(item.id, event)}
          actions={[
            { label: 'Rename folder', icon: <Pencil className="h-3.5 w-3.5" />, onSelect: () => onRenameFolder(item) },
            { label: 'Delete folder', icon: <Trash2 className="h-3.5 w-3.5" />, danger: true, onSelect: () => onDeleteFolder(item) },
          ]} />;
      })}
      <FolderItem icon={<Inbox className="h-3.5 w-3.5" />} name="No folder" count={countOf('other')}
        active={folder === 'other'} onSelect={() => onFolderChange('other')} onDrop={event => onDropAccounts(null, event)} />
    </nav>
  </aside>;
}

interface StatusItemProps {
  id: string;
  label: string;
  count: number;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  /** `warning`: the count is amber while above zero. */
  tone?: 'warning';
  title?: string;
}

/** A status filter row, laid out like a folder row: no box around it, the tick shows the choice. */
function StatusItem({ id, label, count, checked, onCheckedChange, tone, title }: Readonly<StatusItemProps>) {
  const countClass = count === 0 ? 'text-zinc-600' : tone === 'warning' ? 'font-medium text-amber-300' : 'text-zinc-400';
  return <label htmlFor={id} title={title}
    className={`flex min-h-7 cursor-pointer items-center gap-2 rounded px-2 py-1.5 ${checked ? 'text-zinc-100' : 'text-zinc-300'} hover:bg-zinc-900`}>
    <Checkbox id={id} checked={checked} onCheckedChange={onCheckedChange} />
    <span className="min-w-0 flex-1 truncate">{label}</span>
    <span aria-hidden="true" className={`text-[11px] tabular-nums ${countClass}`}>{count.toLocaleString()}</span>
  </label>;
}

interface FolderItemProps {
  icon: ReactNode;
  name: string;
  count: number;
  active: boolean;
  onSelect: () => void;
  onDrop?: (event: DragEvent) => void;
  actions?: ActionMenuItem[];
}

function FolderItem({ icon, name, count, active, onSelect, onDrop, actions }: Readonly<FolderItemProps>) {
  const [over, setOver] = useState(false);
  return <div className={`flex items-center rounded ${active ? 'bg-blue-500/15 text-blue-100'
    : over ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-300 hover:bg-zinc-900'} ${over ? 'ring-1 ring-blue-500/60' : ''}`}
    onDragOver={onDrop ? event => {
      if (event.dataTransfer.types.includes(LIBRARY_DRAG_TYPE)) { event.preventDefault(); setOver(true); }
    } : undefined}
    onDragLeave={onDrop ? () => setOver(false) : undefined}
    onDrop={onDrop ? event => { setOver(false); onDrop(event); } : undefined}>
    <button type="button" onClick={onSelect} aria-current={active ? 'true' : undefined}
      className="flex min-w-0 flex-1 items-center gap-2 rounded px-2 py-1.5 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-blue-400">
      <span aria-hidden="true" className={active ? 'text-blue-300' : 'text-zinc-500'}>{icon}</span>
      <span className="min-w-0 flex-1 truncate" title={name}>{name}</span>
      <span className="text-[11px] tabular-nums text-zinc-400">{count.toLocaleString()}</span>
    </button>
    {actions && <ActionMenu items={actions} ariaLabel={`Actions for folder ${name}`}
      className="mr-1 [&>button]:min-h-6 [&>button]:border-transparent [&>button]:px-1" />}
  </div>;
}
