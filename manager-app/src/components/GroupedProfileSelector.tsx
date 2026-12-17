import { useId, useState } from 'react';
import { ChevronDown, ChevronRight, Folder, Loader2 } from 'lucide-react';
import { Profile } from '../types/profile';
import { groupProfiles } from '../utils/profileGroups';
import { Checkbox } from './ui/Checkbox';
import { useRangeSelect } from '../hooks/useRangeSelect';
import { STAGE_META, STAGE_ORDER, StageBadge, StageView } from './accounts/accountHealth';

export function GroupedProfileSelector({ profiles, selectedIds, onChange, busyProfileIds = [], disabledProfileIds = [], maxHeightClass = 'max-h-[45vh]', stages }: {
  profiles: Profile[]; selectedIds: string[]; onChange: (ids: string[]) => void;
  disabledProfileIds?: string[]; busyProfileIds?: string[]; maxHeightClass?: string;
  /** Account stages: shown as icons, and offered as quick selections. */
  stages?: Record<string, StageView>;
}) {
  const selectorId = useId();
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set());
  // Accounts on hold can't be selected: the user stopped all automatic work on them.
  const held = new Set(profiles.filter(p => p.account?.on_hold || stages?.[p.id]?.stage === 'on_hold').map(p => p.id));
  const blocked = (id: string) => held.has(id) || disabledProfileIds.includes(id);
  const eligible = profiles.filter(p => !blocked(p.id));
  const groups = groupProfiles(profiles);
  const toggle = (ids: string[]) => {
    ids = ids.filter(id => !blocked(id));
    if (!ids.length) return;
    const allSelected = ids.every((id) => selectedIds.includes(id));
    onChange(allSelected ? selectedIds.filter((id) => !ids.includes(id)) : [...new Set([...selectedIds, ...ids])]);
  };
  // Shift+click selects every account between this one and the last one clicked, across open folders.
  const pick = useRangeSelect(groups.filter(group => expandedGroups.has(group.name)).flatMap(group => group.members.map(p => p.id)),
    (ids, on) => {
      const allowed = ids.filter(id => !blocked(id));
      onChange(on ? [...new Set([...selectedIds, ...allowed])] : selectedIds.filter(id => !allowed.includes(id)));
    });
  return <div className="space-y-3">
    <div className="flex flex-wrap items-center gap-3 text-xs">
      <button type="button" className="text-blue-400" onClick={() => onChange([...new Set([...selectedIds, ...eligible.map((p) => p.id)])])}>Select all</button>
      <button type="button" className="text-zinc-400" onClick={() => onChange(eligible.filter((p) => p.status === 'running').map((p) => p.id))}>Running only</button>
      <button type="button" className="text-zinc-400" onClick={() => onChange([])}>Clear all</button>
      <span className="ml-auto text-zinc-500">{profiles.filter((p) => selectedIds.includes(p.id)).length} selected</span>
    </div>
    {stages && <div className="flex flex-wrap items-center gap-1.5 text-[11px]" aria-label="Select by account stage">
      <span className="text-zinc-500">By stage:</span>
      {STAGE_ORDER.map(stage => {
        const Icon = STAGE_META[stage].icon;
        if (stage === 'on_hold') {
          return held.size > 0 && <span key={stage} title="Accounts on hold can't be selected. Release the hold in Accounts first."
            className="inline-flex items-center gap-1 rounded-full border border-dashed border-zinc-800 px-2 py-0.5 text-zinc-500">
            <Icon className={`h-3 w-3 ${STAGE_META[stage].tone}`} aria-hidden="true" />{STAGE_META[stage].label} <span>{held.size}</span>
          </span>;
        }
        const ids = eligible.filter(p => stages[p.id]?.stage === stage).map(p => p.id);
        if (!ids.length) return null;
        const allSelected = ids.every(id => selectedIds.includes(id));
        return <button key={stage} type="button" onClick={() => toggle(ids)} aria-pressed={allSelected}
          title={`${allSelected ? 'Deselect' : 'Add'} ${STAGE_META[stage].label} accounts. Other selections stay selected. ${STAGE_META[stage].suggestion}`}
          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${allSelected ? 'border-blue-500/50 bg-blue-500/15 text-blue-200' : 'border-zinc-800 text-zinc-300 hover:border-zinc-600'}`}>
          <Icon className={`h-3 w-3 ${STAGE_META[stage].tone}`} aria-hidden="true" />{STAGE_META[stage].label} <span className="text-zinc-500">{ids.length}</span>
        </button>;
      })}
    </div>}
    <div className={`${maxHeightClass} space-y-1 overflow-y-auto pr-1`}>
      {groups.map((group) => {
        const ids = group.members.filter(p => !blocked(p.id)).map((p) => p.id);
        const count = ids.filter((id) => selectedIds.includes(id)).length;
        const collapsed = !expandedGroups.has(group.name);
        const groupId = `${selectorId}-group-${encodeURIComponent(group.name)}`;
        return <section key={group.name} className="overflow-hidden rounded-xl border border-zinc-800 bg-zinc-900/30">
          <div className="flex items-center gap-2 bg-zinc-900/70 px-3 py-2">
            <Checkbox disabled={!ids.length} checked={ids.length > 0 && count === ids.length ? true : count > 0 ? 'indeterminate' : false} onCheckedChange={() => toggle(ids)} ariaLabel={`Select all accounts in ${group.label}`} />
            <button type="button" aria-label={`${collapsed ? 'Expand' : 'Collapse'} ${group.label}`} aria-expanded={!collapsed} aria-controls={groupId}
              onClick={() => setExpandedGroups((previous) => {
                const next = new Set(previous);
                if (next.has(group.name)) next.delete(group.name); else next.add(group.name);
                return next;
              })}
              className="flex min-w-0 flex-1 items-center gap-2 rounded-md py-1 text-left outline-none hover:text-white focus-visible:ring-2 focus-visible:ring-blue-500">
              {collapsed ? <ChevronRight className="h-3.5 w-3.5 shrink-0 text-zinc-500" /> : <ChevronDown className="h-3.5 w-3.5 shrink-0 text-zinc-500" />}
              <Folder className="h-4 w-4 shrink-0 text-blue-400" />
              <span className="min-w-0 flex-1 truncate text-xs font-semibold text-zinc-200">{group.label}</span>
              <span className="shrink-0 text-[10px] text-zinc-500">{count}/{ids.length} selected</span>
            </button>
          </div>
          <div id={groupId} hidden={collapsed} className="border-t border-zinc-800">
            {group.members.map((p) => <label htmlFor={`${selectorId}-profile-${p.id}`} key={p.id}
              className={`flex items-center gap-3 px-3 py-2.5 transition-colors ${blocked(p.id) ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'} ${selectedIds.includes(p.id) ? 'bg-blue-500/10' : 'hover:bg-zinc-800/40'}`}>
              <Checkbox id={`${selectorId}-profile-${p.id}`} disabled={blocked(p.id)} checked={selectedIds.includes(p.id)} onCheckedChange={(on, { shiftKey }) => pick(p.id, on, shiftKey)} ariaLabel={`Select ${p.name}`} />
              <div className="min-w-0 flex-1"><div className="flex items-center gap-1.5 text-xs font-medium text-zinc-200">
                <span className="truncate">{p.name}</span>{stages?.[p.id] && <StageBadge view={stages[p.id]} compact />}</div>
                <div className="truncate text-[10px] text-zinc-500">{p.id} · {held.has(p.id) ? `On hold${p.account?.on_hold?.note ? `: ${p.account.on_hold.note}` : ''}` : disabledProfileIds.includes(p.id) ? (p.runtime?.kind === 'android_user' ? 'Live runs on PC accounts only' : 'Check Live settings in Edit profile') : p.network?.proxy_host || 'Direct network'}</div></div>
              {busyProfileIds.includes(p.id) && <span className="flex shrink-0 items-center gap-1 text-[10px] text-amber-400"><Loader2 className="h-3 w-3 animate-spin" />Busy</span>}
              <span className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] uppercase ${p.status === 'running' ? 'bg-emerald-500/10 text-emerald-400' : 'bg-zinc-900 text-zinc-500'}`}>{p.status}</span>
            </label>)}
          </div>
        </section>;
      })}
      {!groups.length && <p className="py-8 text-center text-xs text-zinc-500">Create a profile to choose batch targets.</p>}
    </div>
    <p className="text-[11px] text-zinc-500">Combine stage buttons to select multiple stages. Click a selected stage again to deselect it. Folder checkboxes select every account in that folder.</p>
  </div>;
}
