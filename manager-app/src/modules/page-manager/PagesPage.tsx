import { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Archive, ArchiveRestore, ExternalLink, Flag, OctagonAlert, Pencil, Plus, RefreshCw, RotateCcw, ScanSearch, Search, Smartphone, Monitor, Trash2, UserMinus, UserPlus, Users } from 'lucide-react';
import {
  AccountChoice, AdminCandidate, AdminState, CandidateKind, FacebookPage, FollowerReading, NewPage, PageAdmin, PageHealth, RestoreOptions, PageSuggestion, PagesOverview,
  addPageAdmin, createPage, deletePage, fetchAdminCandidates, fetchFollowerHistory, fetchPageAccounts, fetchPages, removePageAdmin,
  fetchRestoreOptions, readPcIdentities, restorePageAdmin, setWorkingPage, updatePage,
} from '../../services/pageManager';
import { FollowersChart } from './FollowersChart';
import { Alert } from '../../components/ui/Alert';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Checkbox } from '../../components/ui/Checkbox';
import { Dialog } from '../../components/ui/Dialog';
import { EmptyState } from '../../components/ui/EmptyState';
import { Field } from '../../components/ui/Field';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import { Spinner } from '../../components/ui/Spinner';
import { useAppDialog } from '../../components/ui/AppDialogProvider';
import { cn } from '../../components/ui/cn';

const STATE: Record<AdminState, { label: string; variant: 'success' | 'warning' | 'danger' | 'info' | 'neutral'; hint: string }> = {
  live: { label: 'Live', variant: 'success', hint: 'An active account is this identity.' },
  held: { label: 'On hold', variant: 'warning', hint: 'The account is on hold: nothing automatic runs for it.' },
  attention: { label: 'Needs attention', variant: 'danger', hint: 'The account was logged out, checkpointed or refused recently.' },
  backup_only: { label: 'Backup only', variant: 'info', hint: 'No active account; a backup of this identity can be restored.' },
  missing: { label: 'Missing', variant: 'neutral', hint: 'No active account and no backup of this identity.' },
};


const errorText = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;
const fromUnix = (seconds: number | null) => seconds ? new Date(seconds * 1000).toLocaleDateString() : '—';
const daysSince = (seconds: number) => Math.floor((Date.now() / 1000 - seconds) / 86400);
const seenText = (seconds: number) => {
  const days = daysSince(seconds);
  return days <= 0 ? 'Seen today' : days === 1 ? 'Seen yesterday' : `Seen ${days} days ago`;
};
const formatFollowers = (value: number | null) => value == null ? '—' : new Intl.NumberFormat(undefined, { notation: 'compact' }).format(value);

/** Page Manager: Facebook Pages, the identities that are their admins, and the accounts working as each. */
export function PagesPage({ active, onOpenAccount }: { active: boolean; onOpenAccount: (profileId: string) => void }) {
  const [overview, setOverview] = useState<PagesOverview | null>(null);
  const [loadError, setLoadError] = useState('');
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [status, setStatus] = useState<'active' | 'archived' | 'all'>('active');
  const [attentionOnly, setAttentionOnly] = useState(false);
  const [scanning, setScanning] = useState(false);
  const { showAlert, showToast } = useAppDialog();
  const [creating, setCreating] = useState<Partial<NewPage> | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setOverview(await fetchPages());
      setLoadError('');
    } catch (error) {
      setLoadError(errorText(error, 'Could not load Pages'));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { if (active) void load(); }, [active, load]);
  // While an admin is being restored, read again every few seconds: the restore settles on its own.
  const restoring = (overview?.pages ?? []).some(page => page.admins.some(admin => admin.restore?.state === 'running'));
  useEffect(() => {
    if (!active || !restoring) return;
    const timer = window.setInterval(() => void load(), 5000);
    return () => window.clearInterval(timer);
  }, [active, restoring, load]);

  const visible = useMemo(() => (overview?.pages ?? []).filter(page => {
    const text = search.trim().toLowerCase();
    if (text && ![page.name, page.page_id, page.username ?? '', ...page.tags, ...page.admins.map(admin => `${admin.name ?? ''} ${admin.uid ?? ''}`)]
      .some(value => value.toLowerCase().includes(text))) return false;
    if (status !== 'all' && page.status !== status) return false;
    return !attentionOnly || page.health.level !== 'ok';
  }), [overview, search, status, attentionOnly]);

  const current = overview?.pages.find(page => page.page_id === selected) ?? null;
  const pageNames = useMemo(() => Object.fromEntries((overview?.pages ?? []).map(page => [page.page_id, page.name])), [overview]);
  const danger = (overview?.pages ?? []).filter(page => page.health.level === 'danger').length;
  const warning = (overview?.pages ?? []).filter(page => page.health.level === 'warning').length;

  const scanPc = async () => {
    setScanning(true);
    try {
      const scan = await readPcIdentities();
      const parts = [`${scan.read} PC account${scan.read === 1 ? '' : 's'} read`];
      if (scan.uids_recorded) parts.push(`${scan.uids_recorded} UID${scan.uids_recorded === 1 ? '' : 's'} recorded`);
      if (scan.linked) parts.push(`${scan.linked} linked to a Page`);
      if (scan.unreadable) parts.push(`${scan.unreadable} without a browser profile yet`);
      if (scan.held.length) {
        await showAlert(`${parts.join(', ')}.\n\nPut on hold, because the identity in the browser is not the one this account is:\n`
          + scan.held.map(item => `• ${item.name}: ${item.reason === 'held_duplicate' ? 'another account already is this identity' : 'the identity in the browser changed'}`).join('\n'),
          { title: 'Some accounts were put on hold', variant: 'warning' });
      } else {
        showToast(`${parts.join(', ')}.`, 'success');
      }
    } catch (error) {
      await showAlert(errorText(error, 'Could not read the PC identities'), { title: 'Not read', variant: 'warning' });
    } finally {
      setScanning(false);
      void load();
    }
  };

  return <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
    <header className="flex flex-wrap items-center gap-3 border-b border-border px-5 py-3">
      <h1 className="text-sm font-semibold text-zinc-100">Pages</h1>
      {overview && <span className="text-xs text-zinc-500">{overview.pages.length} Pages{danger > 0 && <> · <span className="text-red-400">{danger} with no live admin</span></>}{warning > 0 && <> · <span className="text-amber-400">{warning} need attention</span></>}</span>}
      <div className="flex-1" />
      <Button size="sm" variant="outline" onClick={() => void scanPc()} loading={scanning}
        title="Read each PC account's Facebook UID, and the Page it is switched into, from its browser on this computer. Nothing is uploaded.">
        <ScanSearch className="mr-1.5 h-3.5 w-3.5" />Read PC identities
      </Button>
      <Button size="sm" variant="outline" onClick={() => void load()} loading={loading}>
        <RefreshCw className="mr-1.5 h-3.5 w-3.5" />Refresh
      </Button>
      <Button size="sm" onClick={() => setCreating({})}><Plus className="mr-1.5 h-3.5 w-3.5" />Add Page</Button>
    </header>
    {loadError && <Alert variant="warning" className="m-5 mb-0">{loadError}</Alert>}
    {!overview && !loadError && <div className="p-5"><Spinner label="Loading Pages" /></div>}
    {overview && <div className="flex min-h-0 flex-1">
      <aside className="flex w-80 shrink-0 flex-col border-r border-border">
        <div className="space-y-2 border-b border-border p-3">
          <Input placeholder="Search Pages, admins or UIDs" value={search} onChange={event => setSearch(event.target.value)} aria-label="Search Pages" />
          <div className="flex gap-2">
            <Select value={status} onValueChange={value => setStatus(value as typeof status)} ariaLabel="Status"
              options={[{ value: 'active', label: 'Active' }, { value: 'archived', label: 'Archived' }, { value: 'all', label: 'All' }]} />
          </div>
          <label className="flex items-center gap-2 text-xs text-zinc-400">
            <Checkbox checked={attentionOnly} onCheckedChange={setAttentionOnly} ariaLabel="Only Pages that need attention" />
            Only Pages that need attention
          </label>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto p-2">
          {overview.suggestions.length > 0 && <Suggestions suggestions={overview.suggestions} pages={overview.pages}
            onCreate={suggestion => setCreating({ name: suggestion.name, followers: suggestion.followers, profile_ids: suggestion.accounts.map(a => a.profile_id) })}
            onChanged={load} />}
          {visible.length === 0 && <p className="px-2 py-6 text-center text-xs text-zinc-500">
            {overview.pages.length === 0 ? 'No Pages yet. Add one, or create one from a suggestion above.' : 'No Page matches these filters.'}
          </p>}
          {visible.map(page => <button key={page.page_id} type="button" onClick={() => setSelected(page.page_id)}
            className={cn('mb-1 flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left transition-colors',
              page.page_id === selected ? 'bg-zinc-800' : 'hover:bg-zinc-900')}>
            <HealthIcon health={page.health} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-xs font-medium text-zinc-100">{page.name}</span>
              <span className="block truncate text-[11px] text-zinc-500">{formatFollowers(page.followers)} followers</span>
            </span>
            <Badge variant={page.health.level === 'danger' ? 'danger' : page.at_risk ? 'warning' : 'success'} title="Live admins out of all admins">{page.live_admins}/{page.admin_count}</Badge>
          </button>)}
        </div>
      </aside>
      <section className="min-h-0 flex-1 overflow-y-auto p-5">
        {current ? <PageDetail page={current} pageNames={pageNames} notSeenDays={overview.not_seen_days} onChanged={load} onOpenAccount={onOpenAccount}
          onDeleted={() => { setSelected(null); void load(); }} onMoved={pageId => { setSelected(pageId); void load(); }} />
          : <EmptyState icon={<Flag className="h-6 w-6" />} title="Choose a Page"
            description="Each Page lists its admins by Facebook UID, and where each one is: a live account, on hold, or only in a backup." />}
      </section>
    </div>}
    {creating && <PageDialog initial={creating} onClose={() => setCreating(null)}
      onSaved={page => { setCreating(null); setSelected(page.page_id); void load(); }} />}
  </div>;
}

/** Accounts whose visits read a Page name but have no working Page yet. Names are not IDs: the person decides. */
function Suggestions({ suggestions, pages, onCreate, onChanged }: {
  suggestions: PageSuggestion[]; pages: FacebookPage[]; onCreate: (suggestion: PageSuggestion) => void; onChanged: () => void;
}) {
  const { showConfirm, showAlert, showToast } = useAppDialog();
  const addTo = async (suggestion: PageSuggestion, page: FacebookPage) => {
    const names = suggestion.accounts.map(account => account.name).join(', ');
    if (!await showConfirm(`Set ${page.name} (${page.page_id}) as the working Page of ${names}? Only do this if these accounts really are switched into that Page.`,
      { title: 'Add accounts to this Page?', confirmLabel: 'Add' })) return;
    try {
      for (const account of suggestion.accounts) await setWorkingPage(account.profile_id, page.page_id);
      showToast(`Added ${suggestion.accounts.length} account(s) to ${page.name}`, 'success');
    } catch (error) {
      await showAlert(errorText(error, 'Could not add the accounts'), { title: 'Not added', variant: 'warning' });
    }
    onChanged();
  };
  return <div className="mb-3 space-y-2 rounded-lg border border-blue-900/60 bg-blue-950/20 p-2">
    <p className="px-1 text-[11px] font-medium text-blue-200">Accounts not on a Page yet, by the Page name they show</p>
    {suggestions.map(suggestion => {
      const matches = pages.filter(page => suggestion.matching_pages.includes(page.page_id));
      return <div key={suggestion.name} className="rounded-md bg-zinc-950/60 px-2 py-1.5">
        <p className="truncate text-xs text-zinc-100">{suggestion.name}</p>
        <p className="truncate text-[11px] text-zinc-500">{suggestion.accounts.map(account => account.name).join(', ')}</p>
        <div className="mt-1 flex flex-wrap gap-1">
          {matches.map(page => <Button key={page.page_id} size="sm" variant="outline" onClick={() => void addTo(suggestion, page)}>Add to {page.name}</Button>)}
          <Button size="sm" variant="ghost" onClick={() => onCreate(suggestion)}>Create Page</Button>
        </div>
      </div>;
    })}
  </div>;
}

function PageDetail({ page, pageNames, notSeenDays, onChanged, onMoved, onDeleted, onOpenAccount }: {
  page: FacebookPage; pageNames: Record<string, string>; notSeenDays: number; onChanged: () => void; onMoved: (pageId: string) => void; onDeleted: () => void; onOpenAccount: (profileId: string) => void;
}) {
  const { showConfirm, showAlert, showToast } = useAppDialog();
  const [editing, setEditing] = useState(false);
  const [adding, setAdding] = useState<'account' | 'admin' | null>(null);
  const [restoringAdmin, setRestoringAdmin] = useState<PageAdmin | null>(null);
  const admins = page.admins.filter(admin => !admin.removed_at);
  const [history, setHistory] = useState<FollowerReading[]>([]);
  useEffect(() => {
    let current = true;
    fetchFollowerHistory(page.page_id).then(rows => { if (current) setHistory(rows); }).catch(() => { if (current) setHistory([]); });
    return () => { current = false; };
  }, [page.page_id, page.followers_seen_at]);
  const trend = followerTrend(history);

  const run = async (action: () => Promise<unknown>, failure: string, success?: string) => {
    try {
      await action();
      if (success) showToast(success, 'success');
    } catch (error) {
      await showAlert(errorText(error, failure), { title: failure, variant: 'warning' });
    }
    onChanged();
  };

  const remove = async (admin: PageAdmin) => {
    const label = admin.name ?? admin.uid ?? 'this account';
    if (admin.account?.page_id === page.page_id) {
      if (!await showConfirm(`${label} will no longer work as ${page.name}. ${admin.listed ? 'Its identity stays listed as an admin.' : ''}`,
        { title: 'Remove the account from this Page?', confirmLabel: 'Remove' })) return;
      await run(() => setWorkingPage(admin.account!.profile_id, null), 'Could not remove the account');
      return;
    }
    if (!admin.uid || !await showConfirm(`Remove ${label} (UID ${admin.uid}) from ${page.name}'s admins here? Facebook is not changed.`,
      { title: 'Remove admin?', confirmLabel: 'Remove', variant: 'danger' })) return;
    await run(() => removePageAdmin(page.page_id, admin.uid!), 'Could not remove the admin');
  };

  const toggleArchive = () => run(() => updatePage(page.page_id, { status: page.status === 'active' ? 'archived' : 'active' }),
    'Could not change the Page', page.status === 'active' ? 'Page archived' : 'Page restored');

  const confirmDeletePage = async () => {
    if (!await showConfirm(`Delete ${page.name} and its admin list from Page Manager? Accounts and backups are not touched, and Facebook is not changed.`,
      { title: 'Delete Page?', confirmLabel: 'Delete', variant: 'danger' })) return;
    try {
      await deletePage(page.page_id);
      showToast('Page deleted', 'success');
      onDeleted();
    } catch (error) {
      await showAlert(errorText(error, 'Could not delete the Page'), { title: 'Not deleted', variant: 'warning' });
    }
  };

  return <div className="space-y-5">
    <div className="flex flex-wrap items-start gap-3">
      <div className="min-w-0 flex-1">
        <h2 className="flex items-center gap-2 text-base font-semibold text-zinc-100">
          {page.name}
          {page.status === 'archived' && <Badge>Archived</Badge>}
          {page.source === 'seen' && <Badge className="whitespace-nowrap" variant="info" title="A warming visit saw an account switched into this Page and added it.">Found by warming</Badge>}
        </h2>
        <p className="mt-1 text-xs text-zinc-500">
          Page ID {page.page_id}{page.username ? ` · @${page.username}` : ''}
          {' · '}{formatFollowers(page.followers)} followers
          {trend && <span className={trend.change < 0 ? 'text-amber-400' : 'text-emerald-400'} title={`From ${trend.from.toLocaleString()} to ${trend.to.toLocaleString()} over ${trend.days} days of warming readings`}>
            {' '}({trend.change >= 0 ? '+' : ''}{formatFollowers(trend.change)} in {trend.days} days)</span>}
        </p>
      </div>
      <Button size="sm" variant="outline" onClick={() => window.open(`https://www.facebook.com/profile.php?id=${page.page_id}`, '_blank', 'noopener')}>
        <ExternalLink className="mr-1.5 h-3.5 w-3.5" />Open on Facebook
      </Button>
      <Button size="sm" variant="outline" onClick={() => setEditing(true)}><Pencil className="mr-1.5 h-3.5 w-3.5" />Edit</Button>
      <Button size="sm" variant="outline" onClick={() => void toggleArchive()}>
        {page.status === 'active' ? <><Archive className="mr-1.5 h-3.5 w-3.5" />Archive</> : <><ArchiveRestore className="mr-1.5 h-3.5 w-3.5" />Restore</>}
      </Button>
      <Button size="sm" variant="ghost" aria-label="Delete Page" onClick={() => void confirmDeletePage()}><Trash2 className="h-3.5 w-3.5" /></Button>
    </div>

    {page.health.issues.length > 0 && <div className="space-y-2">
      {page.health.issues.map(issue => <Alert key={issue.code} variant={issue.level === 'danger' ? 'danger' : 'warning'}>{issue.text}</Alert>)}
    </div>}

    {history.length > 1 && <FollowersChart history={history} />}


    <div>
      <div className="mb-2 flex items-center gap-2">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-zinc-400">Admins</h3>
        <span className="text-xs text-zinc-500">{page.live_admins} live of {page.admin_count}</span>
        <div className="flex-1" />
        <Button size="sm" variant="outline" onClick={() => setAdding('account')}><Users className="mr-1.5 h-3.5 w-3.5" />Add account</Button>
        <Button size="sm" variant="outline" onClick={() => setAdding('admin')}><UserPlus className="mr-1.5 h-3.5 w-3.5" />Add admin by UID</Button>
      </div>
      {admins.length === 0 ? <EmptyState icon={<Users className="h-6 w-6" />} title="No admins yet"
        description="Add the accounts that work as this Page, or admin identities that are only in a backup." />
        : <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-left text-xs">
            <thead className="bg-surface text-[11px] text-zinc-500">
              <tr><th className="px-3 py-2 font-medium">Admin</th>
                <th className="px-3 py-2 font-medium">Where</th><th className="px-3 py-2 font-medium">State</th>
                <th className="px-3 py-2 font-medium">Backups</th><th className="px-3 py-2" /></tr>
            </thead>
            <tbody>
              {admins.map(admin => <tr key={admin.uid ?? admin.account?.profile_id} className="border-t border-border align-middle">
                <td className="px-3 py-2">
                  <span className="block text-zinc-100">{admin.name ?? 'Unnamed identity'}</span>
                  <span className="block text-[11px] text-zinc-500">{admin.uid ? `UID ${admin.uid}` : 'UID not known yet'}</span>
                </td>
                <td className="px-3 py-2 text-zinc-300">
                  {admin.account ? <>
                    {admin.account.where.label}
                    {admin.account.page_id !== page.page_id && <span className="block text-[11px] text-amber-400">
                      {admin.account.page_id ? 'Works as another Page' : 'No working Page set'}</span>}
                    {admin.account.page_id === page.page_id && admin.account.shows_other_page && <span className="block text-[11px] text-amber-400"
                      title="The last warming visit saw this account switched into another Page. Its working Page was not changed.">
                      Facebook showed another Page (ID {admin.account.shows_other_page})</span>}
                  </> : <span className="text-zinc-500">No account</span>}
                </td>
                <td className="px-3 py-2">
                  <Badge className="whitespace-nowrap" variant={STATE[admin.state].variant} title={admin.account?.hold_note ?? STATE[admin.state].hint}>{STATE[admin.state].label}</Badge>
                  {admin.last_seen && <span className={`mt-1 block whitespace-nowrap text-[11px] ${daysSince(admin.last_seen) > notSeenDays ? 'text-amber-400' : 'text-zinc-500'}`}
                    title="When a warming visit last saw this identity working as the Page">{seenText(admin.last_seen)}</span>}
                  <RestoreStatus admin={admin} />
                </td>
                <td className="px-3 py-2 text-zinc-400">
                  {admin.backups.count > 0 ? `${admin.backups.count} · latest ${fromUnix(admin.backups.latest)}` : '—'}
                </td>
                <td className="px-3 py-2 text-right whitespace-nowrap">
                  {admin.account && <Button size="sm" variant="ghost" onClick={() => onOpenAccount(admin.account!.profile_id)}>Open account</Button>}
                  {!admin.account && admin.uid && admin.backups.count > 0 && admin.restore?.state !== 'running'
                    && <Button size="sm" variant="outline" onClick={() => setRestoringAdmin(admin)}
                      title="Restore this identity from its backup into a free Android user, then add it as an account working as this Page">
                      <RotateCcw className="mr-1.5 h-3.5 w-3.5" />Restore</Button>}
                  <Button size="sm" variant="ghost" aria-label={`Remove ${admin.name ?? admin.uid ?? 'admin'}`} onClick={() => void remove(admin)}>
                    <UserMinus className="h-3.5 w-3.5" />
                  </Button>
                </td>
              </tr>)}
            </tbody>
          </table>
        </div>}
    </div>
    {editing && <PageDialog page={page} onClose={() => setEditing(false)}
      onSaved={saved => { setEditing(false); if (saved.page_id !== page.page_id) onMoved(saved.page_id); else onChanged(); }} />}
    {adding === 'account' && <AddAccountDialog page={page} onClose={() => setAdding(null)} onSaved={() => { setAdding(null); onChanged(); }} />}
    {restoringAdmin && <RestoreAdminDialog page={page} admin={restoringAdmin} onClose={() => setRestoringAdmin(null)}
      onStarted={() => { setRestoringAdmin(null); onChanged(); }} />}
    {adding === 'admin' && <AddAdminDialog page={page} pageNames={pageNames} onClose={() => setAdding(null)} onSaved={() => { setAdding(null); onChanged(); }} />}
  </div>;
}

/** The Page's health as an icon with its label for screen readers and a hover title. */
function HealthIcon({ health }: { health: PageHealth }) {
  const title = health.issues.map(issue => issue.text).join('\n') || 'No problems found';
  if (health.level === 'danger') return <OctagonAlert className="h-4 w-4 shrink-0 text-red-400" aria-label="Danger" role="img"><title>{title}</title></OctagonAlert>;
  if (health.level === 'warning') return <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" aria-label="Needs attention" role="img"><title>{title}</title></AlertTriangle>;
  return <Flag className="h-4 w-4 shrink-0 text-zinc-500" aria-label="Healthy" role="img"><title>{title}</title></Flag>;
}

/** The follower change over the last 30 days of readings, or null with fewer than two of them. */
function followerTrend(history: FollowerReading[]) {
  const latest = history[history.length - 1];
  if (!latest) return null;
  const since = Date.parse(latest.seen_at) - 30 * 86400_000;
  const first = history.find(row => Date.parse(row.seen_at) >= since);
  if (!first || first === latest) return null;
  const days = Math.max(1, Math.round((Date.parse(latest.seen_at) - Date.parse(first.seen_at)) / 86400_000));
  return { from: first.followers, to: latest.followers, change: latest.followers - first.followers, days };
}

/** Add a Page (with `initial`, from a suggestion), or edit one (with `page`). */
function PageDialog({ page, initial, onClose, onSaved }: {
  page?: FacebookPage; initial?: Partial<NewPage>; onClose: () => void; onSaved: (page: FacebookPage) => void;
}) {
  const startLink = page ? `https://www.facebook.com/profile.php?id=${page.page_id}` : initial?.page_id ?? '';
  const [link, setLink] = useState(startLink);
  const [name, setName] = useState(page?.name ?? initial?.name ?? '');
  const [nameTouched, setNameTouched] = useState(!!(page?.name ?? initial?.name));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const accounts = initial?.profile_ids?.length ?? 0;

  const changeLink = (value: string) => {
    setLink(value);
    // facebook.com/people/Daily-News/<id> carries the Page's name: offer it until a name is typed.
    const fromLink = nameInLink(value);
    if (!nameTouched && fromLink) setName(fromLink);
  };

  const save = async () => {
    setSaving(true);
    setError('');
    try {
      onSaved(page ? await updatePage(page.page_id, link.trim() !== startLink ? { name, link: link.trim() } : { name })
        : await createPage({ name, page_id: link, followers: initial?.followers ?? null, profile_ids: initial?.profile_ids ?? [] }));
    } catch (reason) {
      setError(errorText(reason, 'Could not save the Page'));
    } finally {
      setSaving(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title={page ? 'Edit Page' : 'Add Page'} className="max-w-lg"
    description={page ? undefined : accounts ? `${accounts} account(s) will work as this Page.` : undefined}
    footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
      <Button onClick={() => void save()} loading={saving} disabled={!name.trim() || !link.trim()}>{page ? 'Save' : 'Add Page'}</Button></>}>
    <div className="space-y-3">
      {error && <Alert variant="warning">{error}</Alert>}
      <Field label="Page link" htmlFor="page-link" description={page
        ? 'A link with another Page ID moves this Page to it, with its admins, follower history and the accounts working as it.'
        : "Copy it from the Page's address bar, such as facebook.com/profile.php?id=… The Page ID alone works too."}>
        <Input id="page-link" value={link} onChange={event => changeLink(event.target.value)} autoFocus={!page} />
      </Field>
      <Field label="Page name" htmlFor="page-name">
        <Input id="page-name" value={name} onChange={event => { setName(event.target.value); setNameTouched(true); }} autoFocus={!!page} />
      </Field>
    </div>
  </Dialog>;
}

/** The Page name a /people/Name/<id> link carries, or ''. */
function nameInLink(value: string): string {
  const match = /facebook\.com\/people\/([^/?#]+)\/\d{5,}/i.exec(value);
  if (!match) return '';
  try {
    return decodeURIComponent(match[1]).replace(/-/g, ' ').trim();
  } catch {
    return '';
  }
}

/** Set this Page as an account's working Page: the Page it is switched into and posts as. */
function AddAccountDialog({ page, onClose, onSaved }: { page: FacebookPage; onClose: () => void; onSaved: () => void }) {
  const [accounts, setAccounts] = useState<AccountChoice[] | null>(null);
  const [profileId, setProfileId] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    fetchPageAccounts().then(setAccounts).catch(reason => setError(errorText(reason, 'Could not load accounts')));
  }, []);
  const options = (accounts ?? []).filter(account => account.page_id !== page.page_id)
    .map(account => ({ value: account.profile_id, label: `${account.name} · ${account.where}${account.page_id ? ' · on another Page' : ''}` }));
  const chosen = accounts?.find(account => account.profile_id === profileId);

  const save = async () => {
    setSaving(true);
    try {
      await setWorkingPage(profileId, page.page_id);
      onSaved();
    } catch (reason) {
      setError(errorText(reason, 'Could not add the account'));
      setSaving(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title={`Add an account to ${page.name}`}
    description="The account works as this Page: it is switched into it on Facebook and posts as it."
    footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
      <Button onClick={() => void save()} loading={saving} disabled={!profileId}>Add account</Button></>}>
    <div className="space-y-3">
      {error && <Alert variant="warning">{error}</Alert>}
      {!accounts && !error ? <Spinner label="Loading accounts" />
        : options.length === 0 ? <p className="text-xs text-zinc-500">Every active account already works as this Page.</p>
          : <Field label="Account"><Select value={profileId} options={options} onValueChange={setProfileId} placeholder="Choose an account" ariaLabel="Account" /></Field>}
      {chosen?.page_id && <Alert variant="warning">This account works as another Page now; it will work as {page.name} instead.</Alert>}
      {chosen && !chosen.uid && <p className="text-xs text-zinc-500">Its Facebook UID is not known yet, so it is listed under the Page without one.</p>}
    </div>
  </Dialog>;
}


/** Add an admin identity by UID: an account's, one only in a backup, or one typed by hand. */
/** Where the newest restore of this admin stands. A finished, linked one is not shown: the admin is live. */
function RestoreStatus({ admin }: { admin: PageAdmin }) {
  const restore = admin.restore;
  if (!restore || restore.state === 'linked') return null;
  if (restore.state === 'running') return <span className="mt-1 flex items-center gap-1 whitespace-nowrap text-[11px] text-sky-400">
    <Spinner className="h-3 w-3" />Restoring…</span>;
  return <span className="mt-1 block max-w-56 text-[11px] text-amber-400" title={restore.message ?? undefined}>
    {restore.state === 'failed' ? 'Restore failed' : 'Restore needs a look'}{restore.message ? `: ${restore.message}` : ''}</span>;
}

/** Restore an admin that is only in a backup: pick the backup and a free Android user. */
function RestoreAdminDialog({ page, admin, onClose, onStarted }: {
  page: FacebookPage; admin: PageAdmin; onClose: () => void; onStarted: () => void;
}) {
  const [options, setOptions] = useState<RestoreOptions | null>(null);
  const [backup, setBackup] = useState('');
  const [user, setUser] = useState('');
  const [name, setName] = useState(admin.name ?? `${page.name} admin`);
  const [error, setError] = useState('');
  const [starting, setStarting] = useState(false);
  const { showToast } = useAppDialog();
  const userKey = (row: RestoreOptions['users'][number]) => `${row.phone}|${row.user_id}`;
  const backupKey = (row: RestoreOptions['backups'][number]) => `${row.source}|${row.backup_id}`;

  useEffect(() => {
    let current = true;
    fetchRestoreOptions(page.page_id, admin.uid!).then(found => {
      if (!current) return;
      setOptions(found);
      if (found.backups[0]) setBackup(backupKey(found.backups[0]));
      if (found.users[0]) setUser(userKey(found.users[0]));
    }).catch(reason => { if (current) setError(errorText(reason, 'Could not load the backups')); });
    return () => { current = false; };
  }, [page.page_id, admin.uid]);

  const chosenBackup = options?.backups.find(row => backupKey(row) === backup);
  const chosenUser = options?.users.find(row => userKey(row) === user);

  const begin = async () => {
    if (!chosenBackup || !chosenUser) return;
    setStarting(true);
    setError('');
    try {
      await restorePageAdmin(page.page_id, admin.uid!, {
        source: chosenBackup.source, backup_id: chosenBackup.backup_id, phone: chosenUser.phone,
        user_id: chosenUser.user_id, user_serial: chosenUser.user_serial, account_name: name,
      });
      showToast('Restore started', 'success');
      onStarted();
    } catch (reason) {
      setError(errorText(reason, 'Could not start the restore'));
    } finally {
      setStarting(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title="Restore admin" className="max-w-lg"
    description={`${admin.name ?? 'This identity'} (UID ${admin.uid}) comes back as a phone account working as ${page.name}.`}
    footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
      <Button onClick={() => void begin()} loading={starting} disabled={!chosenBackup || !chosenUser || !name.trim()}>Restore</Button></>}>
    <div className="space-y-3">
      {error && <Alert variant="warning">{error}</Alert>}
      {!options && !error && <Spinner label="Loading backups" />}
      {options && <>
        {options.backups.length === 0 && <Alert variant="warning">No backup of this identity is in Phone Manager's or Hybrid's library.</Alert>}
        {options.users.length === 0 && <Alert variant="warning">
          No free Android user: every scanned user is linked to an account. Create a user on the Devices tab, install Facebook in it, scan the phone, then come back.
        </Alert>}
        {options.backups.length > 0 && <Field label="Backup" htmlFor="restore-backup">
          <Select value={backup} onValueChange={setBackup} ariaLabel="Backup"
            options={options.backups.map(row => ({ value: backupKey(row),
              label: `${row.created ? new Date(row.created * 1000).toLocaleString() : 'Unknown date'} · ${row.kind === 'before_restore' ? 'Before restore' : 'Backup'}${row.from ? ` · ${row.from}` : ''}` }))} />
        </Field>}
        {options.users.length > 0 && <Field label="Restore into" htmlFor="restore-user"
          description="Android users no account is linked to. Facebook must already be installed in the user.">
          <Select value={user} onValueChange={setUser} ariaLabel="Android user"
            options={options.users.map(row => ({ value: userKey(row), label: `${row.phone_label} · ${row.user_name ?? `User ${row.user_id}`}` }))} />
        </Field>}
        {chosenUser?.holds_uid && <Alert variant="warning">
          This user last held identity {chosenUser.holds_uid}. Its data is saved as a "Before restore" backup, then replaced.
        </Alert>}
        <Field label="Account name" htmlFor="restore-name" description="The account created for the user once the restore succeeds.">
          <Input id="restore-name" value={name} onChange={event => setName(event.target.value)} />
        </Field>
        <p className="text-[11px] text-zinc-500">
          Phone Manager runs the restore: the phone is reserved, its other users are stopped, and the user's current data is saved first.
          When the phone shows this admin's UID on the user, the account is created and set to work as {page.name}.
        </p>
      </>}
    </div>
  </Dialog>;
}

const KIND_FILTERS: { value: 'all' | CandidateKind; label: string }[] = [
  { value: 'all', label: 'All' }, { value: 'pc', label: 'PC' }, { value: 'phone', label: 'Phone account' },
  { value: 'on_phone', label: 'On a phone, no account' }, { value: 'backup', label: 'Backup only' },
];
const KIND_ORDER: Record<CandidateKind, number> = { pc: 0, phone: 1, on_phone: 2, backup: 3 };
const ALL_PHONES = '__all__';
const CONNECTED_PHONES = '__connected__';

function KindIcon({ kind }: { kind: CandidateKind }) {
  const Icon = kind === 'pc' ? Monitor : kind === 'backup' ? Archive : Smartphone;
  return <span className={cn('flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border',
    kind === 'backup' ? 'border-zinc-800 bg-zinc-900 text-zinc-500' : 'border-zinc-700 bg-zinc-800/70 text-zinc-300')}>
    <Icon className="h-4 w-4" aria-hidden /></span>;
}

function CandidateRow({ row, pageNames }: { row: AdminCandidate; pageNames: Record<string, string> }) {
  const place = row.kind === 'pc' ? 'PC' : row.kind === 'backup' ? 'Backup only'
    : [row.phone_label, row.user].filter(Boolean).join(' · ');
  const past = row.phones.filter(phone => !phone.now);
  return <div className="flex min-w-0 items-center gap-3">
    <KindIcon kind={row.kind} />
    <div className="min-w-0 flex-1">
      <div className="flex min-w-0 items-center gap-2">
        <span className="truncate text-sm font-medium text-zinc-100">{row.name ?? 'Unnamed'}</span>
        {row.state === 'held' && <Badge variant="warning">On hold</Badge>}
        {row.state === 'attention' && <Badge variant="warning">Needs attention</Badge>}
        {row.kind === 'on_phone' && <Badge>No account</Badge>}
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 text-[11px] text-zinc-500">
        <span className="font-mono">{row.uid}</span>
        <span aria-hidden>·</span><span className="truncate">{place}</span>
        {row.backups > 0 && <><span aria-hidden>·</span><span>{row.backups} backup{row.backups === 1 ? '' : 's'}</span></>}
        {past.length > 0 && <><span aria-hidden>·</span><span className="truncate">Was on {past.map(phone => phone.label).join(', ')}</span></>}
        {row.page_id && <><span aria-hidden>·</span><span className="truncate">Works as {pageNames[row.page_id] ?? row.page_id}</span></>}
      </div>
    </div>
  </div>;
}

function AddAdminDialog({ page, pageNames, onClose, onSaved }: {
  page: FacebookPage; pageNames: Record<string, string>; onClose: () => void; onSaved: () => void;
}) {
  const [candidates, setCandidates] = useState<AdminCandidate[] | null>(null);
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState<'all' | CandidateKind>('all');
  const [phone, setPhone] = useState(ALL_PHONES);
  const [chosen, setChosen] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    fetchAdminCandidates().then(setCandidates).catch(reason => setError(errorText(reason, 'Could not load identities')));
  }, []);
  const listed = useMemo(() => new Set(page.admins.filter(admin => !admin.removed_at && admin.listed).map(admin => admin.uid)),
    [page.admins]);
  const available = useMemo(() => (candidates ?? []).filter(row => !listed.has(row.uid))
    .sort((a, b) => KIND_ORDER[a.kind] - KIND_ORDER[b.kind] || (a.name ?? '~').localeCompare(b.name ?? '~')),
  [candidates, listed]);
  // Every phone any identity is on now or was on before; connected ones first.
  const phones = useMemo(() => {
    const seen = new Map<string, { label: string; connected: boolean }>();
    for (const row of available) for (const item of row.phones) seen.set(item.serial, { label: item.label, connected: item.connected });
    return [...seen].sort(([, a], [, b]) => Number(b.connected) - Number(a.connected) || a.label.localeCompare(b.label))
      .map(([value, item]) => ({ value, label: item.connected ? `${item.label} · connected` : item.label }));
  }, [available]);
  const anyConnected = phones.some(item => item.label.endsWith(' · connected'));
  const text = query.trim().toLowerCase();
  const byText = available.filter(row => !text
    || [row.name ?? '', row.uid, row.where, row.phone_label ?? ''].some(value => value.toLowerCase().includes(text)));
  const byPhone = byText.filter(row => phone === ALL_PHONES
    || (phone === CONNECTED_PHONES ? row.phones.some(item => item.connected) : row.phones.some(item => item.serial === phone)));
  const counts = Object.fromEntries(KIND_FILTERS.map(filter =>
    [filter.value, filter.value === 'all' ? byPhone.length : byPhone.filter(row => row.kind === filter.value).length]));
  const matches = byPhone.filter(row => kind === 'all' || row.kind === kind);
  const typedUid = /^[0-9]{5,30}$/.test(query.trim()) && !available.some(row => row.uid === query.trim()) ? query.trim() : null;
  const choices = [...(typedUid ? [typedUid] : []), ...matches.map(row => row.uid)];
  const picked = chosen ? available.find(row => row.uid === chosen) ?? null : null;

  const pick = (uid: string) => { setChosen(uid); setError(''); };
  const onKey = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (choices.length) setActive(index => (index + (event.key === 'ArrowDown' ? 1 : choices.length - 1)) % choices.length);
    } else if (event.key === 'Enter' && choices[active]) {
      event.preventDefault();
      pick(choices[active]);
    }
  };

  const save = async () => {
    if (!chosen) return;
    setSaving(true);
    try {
      await addPageAdmin(page.page_id, chosen);
      onSaved();
    } catch (reason) {
      setError(errorText(reason, 'Could not add the admin'));
      setSaving(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title={`Add an admin to ${page.name}`} className="max-w-2xl"
    description="Records that this Facebook identity is an admin of the Page. Facebook is not changed."
    footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
      <Button onClick={() => void save()} loading={saving} disabled={!chosen}>Add admin</Button></>}>
    <div className="space-y-3">
      {error && <Alert variant="warning">{error}</Alert>}
      {chosen ? <div className="flex items-center gap-3 rounded-lg border border-blue-800/70 bg-blue-950/30 px-3 py-2.5">
        <div className="min-w-0 flex-1">
          {picked ? <CandidateRow row={picked} pageNames={pageNames} />
            : <div className="flex items-center gap-3"><KindIcon kind="backup" />
              <div><p className="text-sm font-medium text-zinc-100">Typed UID</p><p className="font-mono text-[11px] text-zinc-500">{chosen}</p></div></div>}
        </div>
        <Button variant="ghost" size="sm" onClick={() => setChosen(null)}>Change</Button>
      </div> : <>
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[14rem] flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-500" aria-hidden />
            <Input value={query} autoFocus autoComplete="off" placeholder="Search name, UID or phone, or type a UID" className="pl-8"
              aria-label="Search identities" role="combobox" aria-expanded aria-controls="admin-choices" aria-autocomplete="list"
              aria-activedescendant={choices[active] ? `admin-choice-${active}` : undefined}
              onChange={event => { setQuery(event.target.value); setActive(0); }} onKeyDown={onKey} />
          </div>
          {phones.length > 0 && <div className="w-60">
            <Select value={phone} ariaLabel="Phone, now or before" onValueChange={value => { setPhone(value); setActive(0); }}
              options={[{ value: ALL_PHONES, label: 'Any phone or none' },
                ...(anyConnected ? [{ value: CONNECTED_PHONES, label: 'Connected phones' }] : []), ...phones]} />
          </div>}
        </div>
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Show">
          {KIND_FILTERS.map(filter => <button key={filter.value} type="button" aria-pressed={kind === filter.value}
            onClick={() => { setKind(filter.value); setActive(0); }}
            className={cn('rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors',
              kind === filter.value ? 'border-blue-700 bg-blue-950/60 text-blue-200' : 'border-zinc-800 text-zinc-400 hover:border-zinc-700 hover:text-zinc-200')}>
            {filter.label} <span className="text-zinc-500">{counts[filter.value]}</span>
          </button>)}
        </div>
        <div id="admin-choices" role="listbox" aria-label="Matching identities"
          className="h-80 overflow-y-auto rounded-lg border border-border bg-surface p-1">
          {!candidates && !error && <div className="p-3"><Spinner label="Loading identities" /></div>}
          {candidates && choices.length === 0 && <p className="px-3 py-8 text-center text-xs text-zinc-500">
            {text ? 'Nothing matches. Type a full UID (digits only) to add it.' : 'No identities here.'}</p>}
          {choices.map((uid, index) => {
            const row = available.find(candidate => candidate.uid === uid);
            return <div key={uid} id={`admin-choice-${index}`} role="option" aria-selected={index === active}
              className={cn('cursor-pointer rounded-md px-2 py-2', index === active ? 'bg-zinc-800' : 'hover:bg-zinc-900')}
              onMouseEnter={() => setActive(index)} onMouseDown={event => { event.preventDefault(); pick(uid); }}>
              {row ? <CandidateRow row={row} pageNames={pageNames} />
                : <div className="flex items-center gap-3"><KindIcon kind="backup" />
                  <div><p className="text-sm font-medium text-zinc-100">Use UID {uid}</p>
                    <p className="text-[11px] text-zinc-500">{listed.has(uid) ? 'Already an admin' : 'Not known to this app yet'}</p></div></div>}
            </div>;
          })}
        </div>
        {candidates && <p className="text-[11px] text-zinc-500">Showing {matches.length} of {available.length} identities · ↑ ↓ to move, Enter to pick</p>}
      </>}
    </div>
  </Dialog>;
}
