import { ReactNode } from 'react';
import { Activity, Clock, Film, Flag, Globe, Send, MonitorSmartphone, Settings, Smartphone, Users } from 'lucide-react';
import { cn } from './ui/cn';

export type AppPage = 'accounts' | 'post' | 'queue' | 'studio' | 'devices' | 'phone-manager' | 'pages' | 'proxies';

const ITEMS: { value: AppPage; label: string; icon: ReactNode }[] = [
  { value: 'accounts', label: 'Accounts', icon: <Users className="h-5 w-5" /> },
  { value: 'pages', label: 'Pages', icon: <Flag className="h-5 w-5" /> },
  { value: 'queue', label: 'Queue', icon: <Clock className="h-5 w-5" /> },
  { value: 'post', label: 'Post', icon: <Send className="h-5 w-5" /> },
  { value: 'studio', label: 'Studio', icon: <Film className="h-5 w-5" /> },
  { value: 'devices', label: 'Devices', icon: <MonitorSmartphone className="h-5 w-5" /> },
  { value: 'phone-manager', label: 'Phone Manager', icon: <Smartphone className="h-5 w-5" /> },
  { value: 'proxies', label: 'Proxies', icon: <Globe className="h-5 w-5" /> },
];

/** App-wide navigation. Badges show counts that need the user on that page. */
export function NavRail({ page, onPageChange, onOpenSettings, onOpenUpdates, updateVersion, badges = {}, statusOpen, onToggleStatus }: {
  page: AppPage; onPageChange: (page: AppPage) => void; onOpenSettings: () => void;
  badges?: Partial<Record<AppPage, number>>;
  /** The worker status panel: shown (docked or in its own window) or not. */
  statusOpen?: boolean; onToggleStatus?: () => void;
  /** A newer published app version: a dot on Settings and a pill that opens App updates. */
  updateVersion?: string | null; onOpenUpdates?: () => void;
}) {
  const item = (label: string, icon: ReactNode, active: boolean, onClick: () => void, badge?: number, dot?: string) => (
    <button key={label} type="button" onClick={onClick} aria-current={active ? 'page' : undefined}
      className={cn('relative flex w-14 flex-col items-center gap-1 rounded-xl py-2 text-center text-[10px] font-medium leading-tight transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500',
        active ? 'bg-zinc-800 text-white' : 'text-zinc-500 hover:bg-zinc-900 hover:text-zinc-200')}>
      {icon}{label}
      {dot && <span className="absolute right-3 top-1.5 h-2 w-2 rounded-full bg-blue-500 ring-2 ring-surface" aria-label={dot} />}
      {!!badge && <span className="absolute right-1.5 top-1 min-w-4 rounded-full bg-amber-500 px-1 text-[9px] leading-4 text-zinc-950" aria-label={`${badge} need attention`}>{badge}</span>}
    </button>
  );
  return <nav aria-label="Main" className="flex w-[4.5rem] shrink-0 flex-col items-center gap-1 border-r border-border bg-surface py-3 select-none">
    {ITEMS.map(entry => item(entry.label, entry.icon, page === entry.value, () => onPageChange(entry.value), badges[entry.value]))}
    <div className="flex-1" />
    {onToggleStatus && item('Status', <Activity className="h-5 w-5" />, !!statusOpen, onToggleStatus)}
    {updateVersion && <button type="button" onClick={onOpenUpdates ?? onOpenSettings} title={`Version ${updateVersion} is available`}
      aria-label={`Version ${updateVersion} is available. Open App updates`}
      className="mb-1 max-w-14 truncate rounded-full border border-blue-500/40 bg-blue-500/15 px-1.5 py-0.5 text-[9px] font-semibold leading-3 text-blue-300 hover:bg-blue-500/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500">
      v{updateVersion}
    </button>}
    {item('Settings', <Settings className="h-5 w-5" />, false, onOpenSettings, undefined, updateVersion ? `Version ${updateVersion} is available` : undefined)}
  </nav>;
}
