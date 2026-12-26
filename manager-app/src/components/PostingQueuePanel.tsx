import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { setIds, useRangeSelect } from '../hooks/useRangeSelect';
import {
  AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, Clock, Copy, Download, ExternalLink, Eye, Loader2, MessageCircle, Pause, Pencil, Play, Plus,
  RotateCcw, Search, ShieldAlert, Square, Trash2, User, X,
} from 'lucide-react';
import { QueueListBatch, QueueDataResponse, QueueExecutionItem } from '../types/automation';
import { Profile } from '../types/profile';
import type { AndroidDevice } from '../types/device';
import { AppendBatchPostsDialog } from './AppendBatchPostsDialog';
import { EditBatchDialog } from './EditBatchDialog';
import { EditJobDialog } from './queue/EditJobDialog';
import { MediaLightbox, LightboxMedia } from './MediaLightbox';
import { stopLive } from '../services/live';
import { useAppDialog } from './ui/AppDialogProvider';
import { ActionMenu, ActionMenuItem } from './ui/ActionMenu';
import { useContextMenu } from './ui/ContextMenu';
import { writeHostClipboardText } from '../services/clipboard';
import { Button } from './ui/Button';
import { Checkbox } from './ui/Checkbox';
import { EmptyState } from './ui/EmptyState';
import { Input } from './ui/Input';
import { Select } from './ui/Select';
import { cn } from './ui/cn';
import { QueueRow, QueueRowActions } from './queue/QueueRow';
import { isAndroid, phoneOf } from './accounts/accountModel';
import { QueueDetailDrawer, DrawerActions } from './queue/QueueDetailDrawer';
import { SupportReportDialog } from './queue/SupportReportDialog';
import {
  ACTIVE_STATUSES, QueueSectionKey, QueueTypeFilter, UNCERTAIN_STATUSES, WAITING_STATUSES, commentNeedsRetry, hasOpenRecovery, isVideoFile,
  isInterruptedRetry, isWarmingInProgress, itemKind, kindLabel, matchesSearch, sectionOf,
} from './queue/queueModel';
import {
  backfillExecutionPermalink, cancelAllQueuePosts, cancelNetworkRecovery, deleteBatch, deleteExecutions, fetchQueue,
  getSharedMediaUrl, rerunBatch, resolveUncertainExecution, retryExecutionComment, runExecutionNow, setBatchPaused, stopExecutionWarming,
} from '../services/api';
import { setVisibleInterval } from '../services/visibleInterval';
import { watchDatabase } from '../services/databaseEvents';

interface PostingQueuePanelProps {
  active?: boolean;
  profiles: Profile[];
  /** The phones, so a phone account's rows name its phone. */
  devices?: AndroidDevice[];
  /** Reports how many items need the user, so the parent can badge its tab. */
  onAttentionChange?: (count: number) => void;
  /** Opens the profile's browser so the user can watch a running job. */
  onWatchProfile?: (profileId: string) => void;
  onOpenAccount?: (profileId: string) => void;
  onCreate?: () => void;
  /** Set from other pages to show one account's items; a new `key` re-applies it. */
  /** Show one account's items, with one item's details open when `executionId` is given. */
  focusAccount?: { profileId: string; executionId?: string; key: number } | null;
}

const TYPE_FILTERS: { value: QueueTypeFilter; label: string }[] = [
  { value: 'all', label: 'All' },
  { value: 'photo', label: 'Posts' },
  { value: 'reel', label: 'Reels' },
  { value: 'live', label: 'Live' },
  { value: 'warming', label: 'Warm-up' },
];
const ALL_BATCHES = '__all__';
type DateFilter = 'all' | '1' | '3' | '7';
const DATE_FILTERS: { value: DateFilter; label: string }[] = [
  { value: 'all', label: 'Any date' },
  { value: '1', label: 'Today' },
  { value: '3', label: 'Last 3 days' },
  { value: '7', label: 'Last 7 days' },
];
/** Start of the local day `days - 1` days ago, so "Today" starts at midnight today. */
const dateFilterStart = (filter: DateFilter): number | null => {
  if (filter === 'all') return null;
  const start = new Date();
  start.setHours(0, 0, 0, 0);
  start.setDate(start.getDate() - (Number(filter) - 1));
  return start.getTime();
};
const endOfToday = () => { const end = new Date(); end.setHours(23, 59, 59, 999); return end.getTime(); };
const NEXT_PAGE = 25;
// Finished history the queue loads by default; older finished jobs load on request.
const RECENT_FINISHED_DAYS = 3;
const FINISHED_PAGE = 25;

const sortTime = (item: QueueExecutionItem) => new Date(item.published_at || item.stage_updated_at || item.scheduled_at).getTime() || 0;
const scheduledTime = (item: QueueExecutionItem) => new Date(item.scheduled_at).getTime() || 0;

const NO_DEVICES: AndroidDevice[] = [];

export const PostingQueuePanel: React.FC<PostingQueuePanelProps> = ({ active = true, profiles, devices = NO_DEVICES, onAttentionChange, onWatchProfile, onOpenAccount, onCreate, focusAccount }) => {
  const { showConfirm, showPrompt, showToast } = useAppDialog();
  const [queueData, setQueueData] = useState<QueueDataResponse | null>(null);
  const [loaded, setLoaded] = useState(false);
  // When the list last came back, and whether the newest try failed: a busy backend let the page show
  // an old list for minutes with no sign that it was old.
  const [refreshedAt, setRefreshedAt] = useState<number | null>(null);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [typeFilter, setTypeFilter] = useState<QueueTypeFilter>('all');
  const [chosenBatch, setBatchFilter] = useState<string | null>(null);
  const batches = useMemo(() => [...(queueData?.batches || [])].sort((a, b) =>
    (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0)), [queueData?.batches]);
  // Follow the newest batch until the user explicitly chooses another view.
  const batchFilter = chosenBatch ?? batches[0]?.batch_id ?? ALL_BATCHES;
  const [search, setSearch] = useState('');
  const [dateFilter, setDateFilter] = useState<DateFilter>('all');
  const [accountFilter, setAccountFilter] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [nextLimit, setNextLimit] = useState(NEXT_PAGE);
  const [finishedLimit, setFinishedLimit] = useState(FINISHED_PAGE);
  const [finishedOpen, setFinishedOpen] = useState(false);
  const [attentionOpen, setAttentionOpen] = useRememberedOpen('queue_attention_open');
  const [nextOpen, setNextOpen] = useRememberedOpen('queue_next_open');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [batchBusy, setBatchBusy] = useState(false);
  const [lightbox, setLightbox] = useState<LightboxMedia | null>(null);
  const [appendBatch, setAppendBatch] = useState<QueueListBatch | null>(null);
  const [editBatch, setEditBatch] = useState<QueueListBatch | null>(null);
  const [editJob, setEditJob] = useState<QueueExecutionItem | null>(null);
  const [report, setReport] = useState<{ open: boolean; item: QueueExecutionItem | null; batch?: QueueListBatch }>({ open: false, item: null });
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const lastAttention = useRef(0);
  const menu = useContextMenu();

  const fail = useCallback((err: unknown, fallback: string) => {
    showToast(err instanceof Error && err.message ? err.message : fallback, 'error');
  }, [showToast]);

  const [fullHistory, setFullHistory] = useState(false);
  // Enough history for the date filter (plus a day for time zones), or everything once asked.
  const finishedDays = fullHistory ? undefined
    : Math.max(RECENT_FINISHED_DAYS, dateFilter === 'all' ? 0 : Number(dateFilter) + 1);
  const loadQueue = useCallback(async () => {
    try {
      setQueueData(await fetchQueue(finishedDays));
      setRefreshedAt(Date.now());
      setRefreshFailed(false);
    } catch (err) {
      console.error('Failed to load queue:', err);
      setRefreshFailed(true);
    } finally {
      setLoaded(true);
    }
  }, [finishedDays]);

  useEffect(() => {
    loadQueue();
    const stream = watchDatabase(['queue'], ['queue'], loadQueue);
    const stop = setVisibleInterval(() => { if (!stream.live()) void loadQueue(); }, active ? 5000 : 30000);
    return () => { stream.close(); stop(); };
  }, [loadQueue, active]);

  useEffect(() => { setNextLimit(NEXT_PAGE); setFinishedLimit(FINISHED_PAGE); }, [typeFilter, batchFilter, search, accountFilter, dateFilter]);

  // Arriving from an account: show only its items, with nothing else filtered out.
  useEffect(() => {
    if (!focusAccount) return;
    setAccountFilter(focusAccount.profileId);
    setTypeFilter('all');
    setBatchFilter(ALL_BATCHES);
    setSearch('');
    setDateFilter('all');
    setSelectedId(focusAccount.executionId ?? null);
  }, [focusAccount?.key]);

  const profileById = useMemo(() => new Map(profiles.map(p => [p.id, p])), [profiles]);
  const profileName = useCallback((id: string) => profileById.get(id)?.name || id, [profileById]);
  const deviceOf = useCallback((id: string) => {
    const profile = profileById.get(id);
    return profile ? (isAndroid(profile) ? 'phone' as const : 'pc' as const) : undefined;
  }, [profileById]);
  // Which phone: its name, else its serial; the Android user goes in the tooltip.
  const phoneOfAccount = useCallback((id: string) => {
    const profile = profileById.get(id);
    if (!profile?.runtime) return undefined;
    const name = phoneOf(profile, devices)?.label || profile.runtime.device_serial;
    return { name, detail: `${name} · User ${profile.runtime.android_user_id}` };
  }, [profileById, devices]);
  const executions = queueData?.executions || [];

  const filtered = useMemo(() => {
    const dateStart = dateFilterStart(dateFilter);
    const dateEnd = endOfToday();
    return executions.filter(item =>
      (typeFilter === 'all' || itemKind(item) === typeFilter)
      && (batchFilter === ALL_BATCHES || item.batch_id === batchFilter)
      && (!accountFilter || item.profile_id === accountFilter)
      && (dateStart === null || (scheduledTime(item) >= dateStart && scheduledTime(item) <= dateEnd))
      && matchesSearch(item, search.trim(), profileName(item.profile_id)));
  }, [executions, typeFilter, batchFilter, search, accountFilter, dateFilter, profileName]);

  const sections = useMemo(() => {
    const result: Record<QueueSectionKey, QueueExecutionItem[]> = { attention: [], now: [], next: [], finished: [] };
    for (const item of filtered) result[sectionOf(item)].push(item);
    result.attention.sort((a, b) => sortTime(b) - sortTime(a));
    result.now.sort((a, b) => scheduledTime(a) - scheduledTime(b));
    result.next.sort((a, b) => scheduledTime(a) - scheduledTime(b));
    result.finished.sort((a, b) => sortTime(b) - sortTime(a));
    return result;
  }, [filtered]);

  // Any shown item that isn't running can be picked and removed, in every section.
  const removable = useMemo(() => filtered.filter(item => !removeBlockedReason(item)), [filtered]);
  const pickedItems = removable.filter(item => picked.has(item.execution_id));
  const allPicked = removable.length > 0 && pickedItems.length === removable.length;
  const runningShown = filtered.length - removable.length;

  // The tab badge and warning toast always count the whole queue, not the current filter.
  const attentionTotal = useMemo(() => executions.filter(item => sectionOf(item) === 'attention').length, [executions]);
  useEffect(() => {
    onAttentionChange?.(attentionTotal);
    if (loaded && attentionTotal > lastAttention.current) {
      showToast(`${attentionTotal} item${attentionTotal === 1 ? '' : 's'} in the queue need${attentionTotal === 1 ? 's' : ''} you.`, 'warning');
    }
    lastAttention.current = attentionTotal;
  }, [attentionTotal, loaded, onAttentionChange, showToast]);

  const selected = selectedId ? executions.find(item => item.execution_id === selectedId) || null : null;
  const remaining = executions.filter(item => WAITING_STATUSES.has(item.status) || ACTIVE_STATUSES.has(item.status));
  const lastScheduled = remaining.reduce<QueueExecutionItem | null>((last, item) => !last || scheduledTime(item) > scheduledTime(last) ? item : last, null);
  const hasStoppable = remaining.length > 0 || executions.some(hasOpenRecovery);

  const olderFinished = queueData?.history?.older_finished ?? 0;
  const batchStats = useCallback((batchId: string) => {
    const items = executions.filter(item => item.batch_id === batchId);
    // Totals come from the backend: finished history older than the list is only counted there.
    const counts = queueData?.batches.find(batch => batch.batch_id === batchId)?.job_counts;
    return {
      total: counts?.total ?? items.length,
      done: counts?.done ?? items.filter(item => ['published', 'completed'].includes(item.status)).length,
      active: items.filter(item => ACTIVE_STATUSES.has(item.status)).length,
      waiting: items.filter(item => WAITING_STATUSES.has(item.status)).length,
      attention: items.filter(item => sectionOf(item) === 'attention').length,
      recovering: items.filter(hasOpenRecovery).length,
    };
  }, [executions, queueData?.batches]);
  const batchOptions = useMemo(() => [{ value: ALL_BATCHES, label: 'All batches' }, ...batches.map(batch => {
    const stats = batchStats(batch.batch_id);
    return { value: batch.batch_id, label: `${batch.name} · ${stats.done}/${stats.total} done` };
  })], [batches, batchStats]);
  const activeBatch = batches.find(batch => batch.batch_id === batchFilter) || null;

  // ---- actions ----------------------------------------------------------

  const withBusy = async (item: QueueExecutionItem, task: () => Promise<void>) => {
    setBusyId(item.execution_id);
    try { await task(); } finally { setBusyId(null); await loadQueue(); }
  };

  const runNow = async (item: QueueExecutionItem) => {
    if (UNCERTAIN_STATUSES.has(item.status) && !await showConfirm(
      'This post may already be on Facebook. Running it again could post it twice. Check the page first, or record the outcome instead.',
      { title: 'Re-run an unconfirmed post?', confirmLabel: 'Re-run anyway', variant: 'danger' },
    )) return;
    await startNow(item);
  };
  const startNow = (item: QueueExecutionItem) => withBusy(item, async () => {
    try {
      const result = await runExecutionNow(item.execution_id);
      showToast(result.message || (result.queued ? 'Retry queued.' : 'Started.'), 'success');
    } catch (err) { fail(err, 'Couldn’t start this item.'); }
  });

  const retryComment = async (item: QueueExecutionItem) => {
    if (!await showConfirm('Retry only the first comment? The post itself won’t be posted again.', { title: 'Retry first comment', confirmLabel: 'Retry comment' })) return;
    await withBusy(item, async () => {
      try { await retryExecutionComment(item.execution_id); } catch (err) { fail(err, 'Couldn’t retry the comment.'); }
    });
  };

  const stopLiveItem = (item: QueueExecutionItem) => withBusy(item, async () => {
    try { await stopLive(item.profile_id, item.execution_id); } catch (err) { fail(err, 'Couldn’t stop Live.'); }
  });

  const stopWarming = async (item: QueueExecutionItem) => {
    if (!await showConfirm(`Stop ${profileName(item.profile_id)}’s warm-up? This job is cancelled${item.post_type === 'warming' ? '' : ' and won’t be posted'}. You can re-run it later.`,
      { title: 'Stop warm-up', confirmLabel: 'Stop warm-up', variant: 'danger' })) return;
    await withBusy(item, async () => {
      try { showToast((await stopExecutionWarming(item.execution_id)).message, 'success'); } catch (err) { fail(err, 'Couldn’t stop the warm-up.'); }
    });
  };

  const cancelRecovery = (item: QueueExecutionItem) => withBusy(item, async () => {
    try { await cancelNetworkRecovery(item.execution_id); } catch (err) { fail(err, 'Couldn’t cancel recovery.'); }
  });

  const addPermalink = async (item: QueueExecutionItem) => {
    const postUrl = await showPrompt('Paste the Facebook link for this post:', {
      title: 'Add post link', confirmLabel: 'Add link', placeholder: 'https://www.facebook.com/...',
    });
    if (!postUrl?.trim()) return;
    await withBusy(item, async () => {
      try {
        await backfillExecutionPermalink(item.execution_id, postUrl.trim(), 1.0, 'Operator-supplied verified permalink', 'dashboard_manual_backfill');
      } catch (err) { fail(err, 'Couldn’t save the link.'); }
    });
  };

  const resolve: DrawerActions['resolve'] = async (item, outcome) => {
    if (item.post_type === 'live' && !await showConfirm('Check Facebook and confirm this broadcast has ended before recording its outcome.', {
      title: 'Has the broadcast ended?', confirmLabel: 'Broadcast has ended',
    })) return;
    try {
      await resolveUncertainExecution(item.execution_id, outcome, undefined,
        undefined, item.post_type === 'live' ? true : undefined);
      showToast(outcome === 'published' ? 'Marked as posted.' : 'Marked as not posted. You can retry it now.', 'success');
    } catch (err) {
      fail(err, 'Couldn’t save the outcome.');
    } finally {
      await loadQueue();
    }
  };

  const remove = async (item: QueueExecutionItem) => {
    const warning = UNCERTAIN_STATUSES.has(item.status)
      ? ' It may already be on Facebook: removing the record doesn’t delete the post there, and you won’t be asked about it again.' : '';
    if (!await showConfirm(`Remove this item from the queue?${warning}`, { title: 'Remove item', confirmLabel: 'Remove', variant: 'danger' })) return;
    try {
      const result = await deleteExecutions([item.execution_id], true);
      if (result.locked.length > 0) showToast('Kept: it started running. Remove it once it finishes.', 'warning');
      else setSelectedId(null);
    } catch (err) { fail(err, 'Couldn’t remove this item.'); }
    await loadQueue();
  };

  // What a row's own Retry button would retry; an item that may already be on Facebook never is.
  const canRetry = (item: QueueExecutionItem) => !UNCERTAIN_STATUSES.has(item.status)
    && (['failed', 'failed_before_publish'].includes(item.status) || isInterruptedRetry(item));
  const retryablePicked = pickedItems.filter(canRetry).length;
  const retryPicked = async () => {
    const items = pickedItems.filter(canRetry);
    if (items.length === 0) return;
    setBulkBusy(true);
    const queued = new Set<string>();
    const failed: string[] = [];
    try {
      // One at a time, like pressing each row's Retry: the backend admits each on its own.
      for (const item of items) {
        try { await runExecutionNow(item.execution_id); queued.add(item.execution_id); } catch (err) {
          failed.push(`${profileName(item.profile_id)}: ${err instanceof Error ? err.message : String(err)}`);
        }
      }
      setPicked(current => new Set([...current].filter(id => !queued.has(id))));
      const skipped = pickedItems.length - items.length;
      const note = skipped > 0 ? ` ${skipped} skipped: only failed items can be retried here.` : '';
      if (failed.length) showToast(`Retried ${queued.size} of ${items.length}.${note} ${failed[0]}${failed.length > 1 ? ` (and ${failed.length - 1} more)` : ''}`, 'warning');
      else showToast(`Retry queued for ${queued.size} item${queued.size === 1 ? '' : 's'}.${note}`, skipped > 0 ? 'warning' : 'success');
    } finally { setBulkBusy(false); await loadQueue(); }
  };

  const removePicked = async () => {
    const ids = pickedItems.map(item => item.execution_id);
    if (ids.length === 0) return;
    const unconfirmed = pickedItems.filter(item => UNCERTAIN_STATUSES.has(item.status)).length;
    const warning = unconfirmed === 0 ? '' : ` ${unconfirmed === ids.length ? (unconfirmed === 1 ? 'It' : 'They') : `${unconfirmed} of them`} may already be on Facebook: `
      + 'removing the record doesn’t delete the post there, and you won’t be asked about it again. Check the page first if you’re not sure.';
    if (!await showConfirm(`Remove ${ids.length} item${ids.length === 1 ? '' : 's'} from the queue? This can’t be undone.${warning}`,
      { title: 'Remove selected items', confirmLabel: `Remove ${ids.length}`, variant: 'danger' })) return;
    setBulkBusy(true);
    try {
      // Unconfirmed posts were warned about above; running work is always kept by the backend.
      const result = await deleteExecutions(ids, true);
      setPicked(new Set());
      if (selectedId && result.removed.includes(selectedId)) setSelectedId(null);
      const kept = result.locked.length;
      showToast(kept > 0
        ? `Removed ${result.removed.length}. ${kept} kept because ${kept === 1 ? 'it is' : 'they are'} still running or being checked.`
        : `Removed ${result.removed.length} item${result.removed.length === 1 ? '' : 's'}.`, kept > 0 ? 'warning' : 'success');
    } catch (err) { fail(err, 'Couldn’t remove these items.'); }
    finally { setBulkBusy(false); await loadQueue(); }
  };

  const preview = (item: QueueExecutionItem) => {
    if (!item.media_file) return;
    const video = item.post_type === 'reel' || item.post_type === 'live' || isVideoFile(item.media_file);
    setLightbox({
      url: getSharedMediaUrl(item.media_file), type: video ? 'reel' : 'photo', name: item.media_file,
      caption: item.spun_caption || item.base_caption, comment: item.first_comment || undefined,
    });
  };

  const stopAndCancel = async (batch?: QueueListBatch) => {
    const confirmed = await showConfirm(
      `${batch ? `Stop running work and cancel everything still waiting in “${batch.name}”? Other batches keep going.` : 'Stop running work and cancel everything still waiting in every batch?'} Items hidden by filters are included. Active Live broadcasts will be ended. Posts already sent can’t be undone, and an interrupted post may need review. Cloud jobs aren’t affected.`,
      { title: batch ? 'Stop and cancel this batch?' : 'Stop and cancel everything?', confirmLabel: batch ? 'Stop and cancel batch' : 'Stop and cancel all', variant: 'danger' },
    );
    if (!confirmed) return;
    setBatchBusy(true);
    try {
      const result = await cancelAllQueuePosts(batch?.batch_id);
      showToast(result.message, 'success');
    } catch (err) { fail(err, 'Couldn’t cancel the queue.'); }
    finally { setBatchBusy(false); await loadQueue(); }
  };

  const rerun = async (batch: QueueListBatch) => {
    setBatchBusy(true);
    try {
      const result = await rerunBatch(batch.batch_id);
      showToast(result.message, result.queued ? 'success' : 'info');
    } catch (err) { fail(err, 'Couldn’t re-run this batch.'); }
    finally { setBatchBusy(false); await loadQueue(); }
  };

  const togglePause = async (batch: QueueListBatch) => {
    setBatchBusy(true);
    try {
      const result = await setBatchPaused(batch.batch_id, !batch.paused);
      showToast(result.paused ? `Paused “${batch.name}”. Jobs already working finish; nothing new starts.` : `Resumed “${batch.name}”.`, 'success');
    } catch (err) { fail(err, batch.paused ? 'Couldn’t resume this batch.' : 'Couldn’t pause this batch.'); }
    finally { setBatchBusy(false); await loadQueue(); }
  };

  const removeBatch = async (batch: QueueListBatch) => {
    if (!await showConfirm(`Remove “${batch.name}” and all its queue records?`, { title: 'Remove batch', confirmLabel: 'Remove batch', variant: 'danger' })) return;
    try {
      await deleteBatch(batch.batch_id);
      setBatchFilter(null);
    } catch (err) { fail(err, 'Couldn’t remove this batch.'); }
    await loadQueue();
  };

  const rowActions: QueueRowActions = {
    open: (item) => setSelectedId(current => current === item.execution_id ? null : item.execution_id),
    runNow, retryComment, stopLive: stopLiveItem, stopWarming, preview,
    watch: (item) => onWatchProfile?.(item.profile_id),
  };
  const drawerActions: DrawerActions = {
    openProfile: onOpenAccount ? (item) => {
      setSelectedId(null);
      onOpenAccount(item.profile_id);
    } : undefined,
    watch: onWatchProfile ? (item) => {
      setSelectedId(null);
      onWatchProfile(item.profile_id);
    } : undefined,
    runNow, retryComment, stopLive: stopLiveItem, stopWarming, cancelRecovery, addPermalink, resolve, remove, preview,
    edit: (item) => setEditJob(item),
    report: (item) => setReport({ open: true, item }),
    openImage: (url, label) => setLightbox({ url, type: 'photo', name: label }),
  };

  const menuItems: ActionMenuItem[] = [];
  if (activeBatch) {
    const stats = batchStats(activeBatch.batch_id);
    if (stats.attention > 0 || stats.waiting > 0 || stats.done < stats.total) {
      menuItems.push({ label: 'Re-run safe retries in batch', icon: <RotateCcw className="h-3.5 w-3.5" />, onSelect: () => rerun(activeBatch), disabled: batchBusy,
        hint: 'Published posts stay done. Unconfirmed posts need review first.' });
    }
    if (stats.waiting > 0 || activeBatch.paused) {
      menuItems.push(
        { label: 'Edit batch…', icon: <Pencil className="h-3.5 w-3.5" />, onSelect: () => setEditBatch(activeBatch),
          hint: 'Changes only jobs that haven’t started.' },
        { label: activeBatch.paused ? 'Resume batch' : 'Pause batch', icon: activeBatch.paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />,
          disabled: batchBusy, onSelect: () => togglePause(activeBatch),
          hint: activeBatch.paused ? undefined : 'Nothing new starts; jobs already working finish.' },
      );
    }
    if (stats.attention === 0 && stats.active + stats.waiting > 0 && !isLiveBatch(activeBatch)) {
      menuItems.push({ label: 'Add posts to batch', icon: <Plus className="h-3.5 w-3.5" />, onSelect: () => setAppendBatch(activeBatch) });
    }
    menuItems.push(
      { label: 'Export batch report ZIP', icon: <Download className="h-3.5 w-3.5" />, onSelect: () => setReport({ open: true, item: null, batch: activeBatch }) },
      { label: 'Stop and cancel batch', icon: <X className="h-3.5 w-3.5" />, danger: true, disabled: batchBusy || stats.active + stats.waiting + stats.recovering === 0, onSelect: () => stopAndCancel(activeBatch) },
      { label: 'Remove batch', icon: <Trash2 className="h-3.5 w-3.5" />, danger: true, onSelect: () => removeBatch(activeBatch) },
    );
  } else {
    menuItems.push({ label: 'Stop and cancel all', icon: <X className="h-3.5 w-3.5" />, danger: true, disabled: batchBusy || !hasStoppable, onSelect: () => stopAndCancel() });
  }
  menuItems.push({ label: 'Export diagnostics', icon: <Download className="h-3.5 w-3.5" />, onSelect: () => setReport({ open: true, item: null }) });

  const filtersActive = typeFilter !== 'all' || batchFilter !== ALL_BATCHES || search.trim() !== '' || accountFilter !== null || dateFilter !== 'all';
  // Right-click mirrors what the row and its detail panel offer; nothing is right-click only.
  const itemMenu = (item: QueueExecutionItem): ActionMenuItem[] => {
    const uncertain = UNCERTAIN_STATUSES.has(item.status);
    const icon = 'h-3.5 w-3.5';
    const items: ActionMenuItem[] = [{ label: 'View details', icon: <Eye className={icon} />, onSelect: () => setSelectedId(item.execution_id) }];
    if (uncertain) items.push({ label: item.post_type === 'live' ? 'Confirm outcome…' : 'Was it posted?…', icon: <ShieldAlert className={icon} />, onSelect: () => setSelectedId(item.execution_id) });
    if (item.status === 'pending') items.push({ label: 'Run now', icon: <Play className={icon} />, onSelect: () => runNow(item) });
    if (item.status === 'pending') items.push({ label: 'Edit job…', icon: <Pencil className={icon} />, onSelect: () => setEditJob(item) });
    if (['failed', 'failed_before_publish'].includes(item.status) || isInterruptedRetry(item)) items.push({ label: 'Retry', icon: <RotateCcw className={icon} />, onSelect: () => runNow(item) });
    if (uncertain && item.post_type !== 'live') items.push({ label: 'Re-run anyway', icon: <RotateCcw className={icon} />, onSelect: () => runNow(item) });
    if (item.status.startsWith('skipped')) items.push({ label: 'Re-run', icon: <RotateCcw className={icon} />, onSelect: () => runNow(item) });
    if (commentNeedsRetry(item)) items.push({ label: 'Retry comment only', icon: <MessageCircle className={icon} />, onSelect: () => retryComment(item) });
    if (isWarmingInProgress(item)) items.push({ label: 'Stop warm-up', icon: <Square className={icon} />, danger: true, onSelect: () => stopWarming(item) });
    if (item.post_type === 'live' && item.status === 'running') items.push({ label: 'Stop Live', icon: <Square className={icon} />, onSelect: () => stopLiveItem(item) });
    if (item.post_url) {
      const url = item.post_url;
      items.push(
        { label: 'View on Facebook', icon: <ExternalLink className={icon} />, divider: true, onSelect: () => { window.open(url, '_blank', 'noreferrer'); } },
        { label: 'Copy post link', icon: <Copy className={icon} />, onSelect: () => {
          writeHostClipboardText(url).then(() => showToast('Post link copied.', 'success')).catch(() => showToast('Clipboard access was blocked.', 'error'));
        } },
      );
    }
    if (ACTIVE_STATUSES.has(item.status) && onWatchProfile) items.push({ label: 'Watch browser', icon: <Eye className={icon} />, divider: !item.post_url, onSelect: () => onWatchProfile(item.profile_id) });
    if (onOpenAccount) items.push({ label: 'Open account', icon: <User className={icon} />, divider: !item.post_url && !ACTIVE_STATUSES.has(item.status), onSelect: () => onOpenAccount(item.profile_id) });
    if (!removeBlockedReason(item)) items.push({ label: 'Remove from queue', icon: <Trash2 className={icon} />, danger: true, divider: true, onSelect: () => remove(item) });
    return items;
  };

  // Shift+click picks every removable item between this one and the last one clicked.
  // Shift-click picks the rows between two clicks as they appear on screen: the sections in order, only
  // the rows each one shows. The queue's own order mixes sections, so a range there took hidden rows too.
  const shownPickable = useMemo(() => [
    ...(attentionOpen ? sections.attention : []),
    ...sections.now,
    ...(nextOpen ? sections.next.slice(0, nextLimit) : []),
    ...(finishedOpen ? sections.finished.slice(0, finishedLimit) : []),
  ].filter(item => !removeBlockedReason(item)).map(item => item.execution_id),
  [sections, attentionOpen, nextOpen, nextLimit, finishedOpen, finishedLimit]);
  const pickRange = useRangeSelect(shownPickable,
    (ids, on) => setPicked(current => setIds(current, ids, on)));
  const pickFor = (item: QueueExecutionItem) => ({
    checked: picked.has(item.execution_id),
    disabledReason: removeBlockedReason(item),
    onChange: (checked: boolean, { shiftKey }: { shiftKey: boolean }) => pickRange(item.execution_id, checked, shiftKey),
  });
  const renderRows = (items: QueueExecutionItem[], pickable = false) => <div className="divide-y divide-zinc-800/70">
    {items.map(item => <QueueRow key={item.execution_id} item={item} profileName={profileName(item.profile_id)}
      device={deviceOf(item.profile_id)} phone={phoneOfAccount(item.profile_id)}
      selected={item.execution_id === selectedId} actions={rowActions} busy={busyId === item.execution_id}
      pick={pickable ? pickFor(item) : undefined}
      onContextMenu={(e) => menu.open(e, itemMenu(item), `${profileName(item.profile_id)} · ${kindLabel(item)}`)}
      onMenuKey={menu.keyboardTrigger(() => itemMenu(item), `${profileName(item.profile_id)} · ${kindLabel(item)}`)} />)}
  </div>;

  return (
    <div className="mx-auto flex h-full min-h-0 max-w-7xl flex-col gap-3">
      {/* Toolbar: filters on the left, queue summary and overflow actions on the right */}
      <div className="flex flex-wrap items-center gap-2">
        <div role="tablist" aria-label="Filter by type" className="flex rounded-control border border-zinc-800 bg-zinc-950 p-0.5">
          {TYPE_FILTERS.map(option => <button key={option.value} type="button" role="tab" aria-selected={typeFilter === option.value}
            onClick={() => setTypeFilter(option.value)}
            className={cn('rounded-md px-2.5 py-1 text-xs transition-colors', typeFilter === option.value ? 'bg-zinc-800 text-white' : 'text-zinc-400 hover:text-zinc-200')}>
            {option.label}
          </button>)}
        </div>
        <Select value={batchFilter} onValueChange={setBatchFilter} options={batchOptions} ariaLabel="Filter by batch" className="min-h-8 w-full shrink-0 whitespace-nowrap py-1 sm:w-80 [&>span:first-child]:truncate" />
        <Select value={dateFilter} options={DATE_FILTERS} ariaLabel="Filter by date"
          onValueChange={(value) => {
            const next = value as DateFilter;
            setDateFilter(next);
            // A date range spans several daily batches, so stop narrowing to one batch.
            if (next !== 'all') setBatchFilter(ALL_BATCHES);
          }}
          className="min-h-8 w-full shrink-0 whitespace-nowrap py-1 sm:w-36" />
        <div className="relative w-full sm:w-56">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-500" />
          <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Account or caption" aria-label="Search the queue" className="min-h-8 py-1 pl-8" />
        </div>
        {accountFilter && <span className="inline-flex items-center gap-1 rounded-full border border-blue-800 bg-blue-950/40 py-0.5 pl-2.5 pr-1 text-xs text-blue-200">
          Account: {profileName(accountFilter)}
          <button type="button" aria-label="Show all accounts" onClick={() => setAccountFilter(null)} className="rounded-full p-0.5 hover:bg-blue-900"><X className="h-3 w-3" /></button>
        </span>}
        {filtersActive && <button type="button" className="text-xs text-blue-400 hover:text-blue-300" onClick={() => { setTypeFilter('all'); setBatchFilter(ALL_BATCHES); setSearch(''); setAccountFilter(null); setDateFilter('all'); }}>Clear filters</button>}
        <div className="ml-auto flex items-center gap-3">
          {refreshFailed && refreshedAt !== null && <span className="inline-flex items-center gap-1 text-xs text-amber-300"
            title="The app is busy and did not answer in time. The list refreshes again on its own.">
            <AlertTriangle className="h-3.5 w-3.5" />
            Not updated since {new Date(refreshedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
          </span>}
          <span className="text-xs text-zinc-400">
            {remaining.length > 0
              ? <>{remaining.length} left{lastScheduled ? <> · last at {new Date(lastScheduled.scheduled_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</> : null}</>
              : 'Nothing waiting'}
          </span>
          <ActionMenu items={menuItems} ariaLabel={activeBatch ? `Actions for ${activeBatch.name}` : 'Queue actions'} label={activeBatch ? 'Batch' : undefined} />
        </div>
      </div>

      {!loaded ? (
        <div className="flex flex-1 items-center justify-center gap-2 text-xs text-zinc-500"><Loader2 className="h-4 w-4 animate-spin" />Loading queue…</div>
      ) : executions.length === 0 && olderFinished === 0 ? (
        <EmptyState icon={<Clock className="h-6 w-6" />} title="Your queue is empty"
          description="Go to Post to schedule posts, reels, Live broadcasts, or warm-ups."
          action={onCreate && <Button onClick={onCreate}><Plus className="h-3.5 w-3.5" />New post</Button>} />
      ) : (
        <div className={cn('grid min-h-0 flex-1 gap-4', selected ? 'lg:grid-cols-[minmax(0,1fr)_22rem]' : 'grid-cols-1')}>
          <div className="min-h-0 space-y-4 overflow-y-auto pb-4 pr-1">
            {activeBatch?.paused && <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-800/60 bg-amber-950/30 px-3 py-2 text-xs text-amber-100">
              <Pause className="h-3.5 w-3.5" />
              <span className="flex-1">This batch is paused. Nothing new starts until you resume it; jobs already working finish.</span>
              <Button size="sm" variant="outline" onClick={() => setEditBatch(activeBatch)}><Pencil className="h-3.5 w-3.5" />Edit</Button>
              <Button size="sm" onClick={() => togglePause(activeBatch)} loading={batchBusy}><Play className="h-3 w-3" />Resume</Button>
            </div>}
            {filtered.length === 0 && <EmptyState title="Nothing matches these filters" description="Try another type, batch, date, or search." />}

            {filtered.length > 0 && <div className="flex items-center gap-3 rounded-xl border border-zinc-800 bg-zinc-900/40 px-3 py-2">
              <Checkbox checked={allPicked ? true : pickedItems.length > 0 ? 'indeterminate' : false}
                disabled={removable.length === 0 || bulkBusy} ariaLabel="Select all shown items"
                onCheckedChange={() => setPicked(allPicked ? new Set() : new Set(removable.map(item => item.execution_id)))} />
              <span className="text-xs text-zinc-400">
                {pickedItems.length > 0 ? `${pickedItems.length} selected` : `Select all ${removable.length}`}
                {runningShown > 0 && <span className="text-zinc-600"> · {runningShown} running can’t be removed</span>}
              </span>
              {retryablePicked > 0 && <Button size="sm" variant="outline" className="ml-auto" loading={bulkBusy} onClick={retryPicked}
                title={retryablePicked < pickedItems.length ? `${pickedItems.length - retryablePicked} selected can't be retried: they may already be posted or aren't failed.` : undefined}>
                <RotateCcw className="h-3.5 w-3.5" />Retry {retryablePicked}
              </Button>}
              <Button size="sm" variant="outline" className={cn(retryablePicked > 0 ? '' : 'ml-auto', 'border-red-900 text-red-300 hover:bg-red-950/40')}
                disabled={pickedItems.length === 0} loading={bulkBusy} onClick={removePicked}>
                <Trash2 className="h-3.5 w-3.5" />Delete{pickedItems.length > 0 ? ` ${pickedItems.length}` : ''}
              </Button>
            </div>}

            {sections.attention.length > 0 && <Section title="Needs you" count={sections.attention.length} tone="warning" icon={<AlertTriangle className="h-3.5 w-3.5" />}
              collapsible open={attentionOpen} onToggle={() => setAttentionOpen(!attentionOpen)}>
              {renderRows(sections.attention, true)}
            </Section>}

            {sections.now.length > 0 && <Section title="Now" count={sections.now.length} tone="accent" icon={<Loader2 className="h-3.5 w-3.5 animate-spin" />}>
              {renderRows(sections.now, true)}
            </Section>}

            {sections.next.length > 0 && <Section title="Up next" count={sections.next.length} icon={<Clock className="h-3.5 w-3.5" />}
              collapsible open={nextOpen} onToggle={() => setNextOpen(!nextOpen)}>
              {renderRows(sections.next.slice(0, nextLimit), true)}
              {sections.next.length > nextLimit && <ShowMore remaining={sections.next.length - nextLimit} onClick={() => setNextLimit(nextLimit + NEXT_PAGE * 2)} />}
            </Section>}

            {(sections.finished.length > 0 || olderFinished > 0) && <Section title="Finished" count={sections.finished.length} icon={<CheckCircle2 className="h-3.5 w-3.5" />}
              collapsible open={finishedOpen} onToggle={() => setFinishedOpen(!finishedOpen)}>
              {renderRows(sections.finished.slice(0, finishedLimit), true)}
              {sections.finished.length > finishedLimit && <ShowMore remaining={sections.finished.length - finishedLimit} onClick={() => setFinishedLimit(finishedLimit + FINISHED_PAGE * 2)} />}
              {olderFinished > 0 && <button type="button" onClick={() => setFullHistory(true)}
                className="w-full border-t border-zinc-800/70 py-2 text-xs text-zinc-400 hover:bg-zinc-900/60 hover:text-zinc-200">
                Load older history · {olderFinished} finished job{olderFinished === 1 ? '' : 's'}
              </button>}
            </Section>}
          </div>

          {selected && <>
            {/* Below lg the drawer floats over the list instead of taking a column. */}
            <div className="fixed inset-0 z-40 bg-black/60 lg:hidden" onClick={() => setSelectedId(null)} />
            <div className="fixed inset-y-4 right-4 z-50 w-[min(22rem,calc(100vw-2rem))] lg:static lg:z-auto lg:w-auto lg:min-h-0">
              <QueueDetailDrawer item={selected} profile={profileById.get(selected.profile_id)} profileName={profileName(selected.profile_id)}
                actions={drawerActions} onClose={() => setSelectedId(null)} />
            </div>
          </>}
        </div>
      )}

      {appendBatch && <AppendBatchPostsDialog batch={appendBatch} onClose={() => setAppendBatch(null)} onAppended={loadQueue} />}
      {editBatch && <EditBatchDialog batch={editBatch} profileName={profileName} onClose={() => setEditBatch(null)} onSaved={loadQueue} />}
      {editJob && <EditJobDialog item={editJob} profileName={profileName(editJob.profile_id)} onClose={() => setEditJob(null)}
        onSaved={async () => { showToast('Job changed.', 'success'); await loadQueue(); }} />}
      <SupportReportDialog open={report.open} item={report.item} batch={report.batch} profileName={report.item ? profileName(report.item.profile_id) : undefined}
        onClose={() => setReport({ open: false, item: null })}
        onSaved={(location) => { setReport({ open: false, item: null }); showToast(`Support ZIP saved to ${location}. Review it before sending.`, 'success'); }}
        onError={(message) => showToast(message, 'error')} />
      <MediaLightbox media={lightbox} onClose={() => setLightbox(null)} />
      {menu.element}
    </div>
  );
};

/** Open by default; the viewer's choice is remembered on this computer. */
function useRememberedOpen(key: string): [boolean, (open: boolean) => void] {
  const [open, setOpen] = useState(() => {
    try { return localStorage.getItem(key) !== 'false'; } catch { return true; }
  });
  const change = (next: boolean) => {
    setOpen(next);
    try { localStorage.setItem(key, String(next)); } catch { /* not remembered, still works */ }
  };
  return [open, change];
}

/** Running items can't be removed; unconfirmed posts can, after a warning. */
const removeBlockedReason = (item: QueueExecutionItem): string | undefined =>
  ACTIVE_STATUSES.has(item.status) ? 'Running items can’t be removed.' : undefined;

const isLiveBatch = (batch: QueueListBatch) => batch.posts.length > 0 && batch.posts.every(post => post.type === 'live');

function Section({ title, count, icon, tone, children, collapsible, open = true, onToggle }: {
  title: string; count: number; icon: React.ReactNode; tone?: 'warning' | 'accent'; children: React.ReactNode;
  collapsible?: boolean; open?: boolean; onToggle?: () => void;
}) {
  const heading = <span className={cn('flex items-center gap-1.5 text-xs font-semibold',
    tone === 'warning' ? 'text-amber-300' : tone === 'accent' ? 'text-blue-300' : 'text-zinc-300')}>
    {icon}{title}<span className="font-normal text-zinc-500">· {count}</span>
  </span>;
  return <section className="space-y-1.5">
    {collapsible
      ? <button type="button" aria-expanded={open} onClick={onToggle} className="flex items-center gap-1 hover:text-white">
        {open ? <ChevronDown className="h-3.5 w-3.5 text-zinc-500" /> : <ChevronRight className="h-3.5 w-3.5 text-zinc-500" />}{heading}
      </button>
      : heading}
    {open && <div aria-label={title} role="group" className={cn('overflow-hidden rounded-xl border bg-zinc-950/50',
      tone === 'warning' ? 'border-amber-800/60' : 'border-zinc-800')}>{children}</div>}
  </section>;
}

function ShowMore({ remaining, onClick }: { remaining: number; onClick: () => void }) {
  return <button type="button" onClick={onClick} className="w-full border-t border-zinc-800/70 py-2 text-xs text-zinc-400 hover:bg-zinc-900/60 hover:text-zinc-200">
    Show more · {remaining} hidden
  </button>;
}
