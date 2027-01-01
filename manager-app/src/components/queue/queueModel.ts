import { QueueExecutionItem } from '../../types/automation';

export type QueueSectionKey = 'attention' | 'now' | 'next' | 'finished';
export type QueueTypeFilter = 'all' | 'photo' | 'reel' | 'live' | 'warming';

export const FAILED_STATUSES = new Set(['failed', 'failed_before_publish', 'failed_after_publish']);
export const UNCERTAIN_STATUSES = new Set(['uncertain', 'needs_review']);
export const ACTIVE_STATUSES = new Set(['running', 'preparing']);
export const WAITING_STATUSES = new Set(['pending', 'ready']);
/** A warm-up item running, or a post warming up before it posts: safe to stop, nothing gets posted. */
export const isWarmingInProgress = (item: { status: string; post_type?: string }) =>
  item.status === 'preparing' || (item.status === 'running' && item.post_type === 'warming');
const OPEN_RECOVERY_STATES = new Set(['waiting_network', 'confirming_network', 'waiting_review', 'ready', 'retrying']);

export const isInterruptedRetry = (item: QueueExecutionItem) => item.status === 'cancelled'
  || (item.status === 'stopped' && item.post_type !== 'live');

export const isVideoFile = (file?: string) => /\.(mp4|mov|webm)$/i.test(file || '');
export const hasOpenRecovery = (item: QueueExecutionItem) => OPEN_RECOVERY_STATES.has(item.network_recovery?.state || '');
export const recoveryCancellable = (item: QueueExecutionItem) => Boolean(item.network_recovery)
  && !['cancelled', 'completed'].includes(item.network_recovery!.state) && !ACTIVE_STATUSES.has(item.status);

export const commentNeedsRetry = (item: QueueExecutionItem) => item.first_comment_status === 'failed_input_not_found'
  && [null, undefined, 'failed_to_start', 'failed_before_submission', 'running'].includes(item.comment_retry_status);

export const needsIdentityCheck = (item: QueueExecutionItem) =>
  item.status === 'skipped_auth_required' && item.account_block === 'identity_verification_required';

export function sectionOf(item: QueueExecutionItem): QueueSectionKey {
  if (ACTIVE_STATUSES.has(item.status)) return 'now';
  if (FAILED_STATUSES.has(item.status) || UNCERTAIN_STATUSES.has(item.status)) return 'attention';
  // Facebook asks the account to confirm its identity: an error a person must act on, not a quiet skip.
  if (needsIdentityCheck(item)) return 'attention';
  if (hasOpenRecovery(item)) return 'attention';
  if (item.status === 'published' && commentNeedsRetry(item)) return 'attention';
  if (WAITING_STATUSES.has(item.status)) return 'next';
  return 'finished';
}

export function itemKind(item: QueueExecutionItem): Exclude<QueueTypeFilter, 'all'> {
  if (item.post_type === 'live' || item.post_type === 'warming' || item.post_type === 'reel') return item.post_type;
  return 'photo';
}

export function kindLabel(item: QueueExecutionItem) {
  switch (itemKind(item)) {
    case 'live': return 'Live';
    case 'warming': return item.warming_options?.page_info ? 'Page info' : item.warming_options?.add_email ? 'Update email' : item.warming_options?.create_page ? 'Create Page' : item.warming_options?.switch_page ? 'Switch to Page' : item.warming_options?.check_followers ? 'Check followers' : 'Warm-up';
    case 'reel': return 'Reel';
    default: return isVideoFile(item.media_file) ? 'Feed video' : item.media_file ? 'Photo' : 'Text post';
  }
}

const formatClock = (seconds = 0) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;

/** An unconfirmed phone reel, with what its upload recheck is doing or found. */
function uncertainPhoneLine(item: QueueExecutionItem): string {
  const base = 'Clicked Post, but couldn’t confirm it appeared.';
  if (item.phone_recheck_status === 'pending') return `${base} The Page will be checked again once the phone is free.`;
  if (item.phone_recheck_status === 'running') return `${base} Checking the Page again now.`;
  return item.phone_recheck_note ? `${base} ${item.phone_recheck_note}.` : base;
}

/** One plain-language line that explains the row without opening it. */
export function describe(item: QueueExecutionItem): string {
  if (item.status === 'skipped_auth_required') return item.error || 'Facebook requires login or verification before this account can post.';
  if (item.status === 'skipped_personal_profile') return 'Skipped · Facebook was on the personal profile, not a Page.';
  if (item.status === 'skipped_phone_offline') return 'Skipped · the phone was not connected when the rest of the batch finished.';
  if (item.status === 'failed_after_publish') return 'Post was clicked but not found afterwards. Check before retrying.';
  if (UNCERTAIN_STATUSES.has(item.status)) return item.post_type === 'live'
    ? 'Broadcast outcome unknown. Confirm it ended.'
    : item.warming_options?.create_page ? 'Tapped Create, but couldn’t confirm the Page was made.'
      : uncertainPhoneLine(item);
  if (FAILED_STATUSES.has(item.status)) return item.error ? `Failed before posting · ${item.error}` : 'Failed before posting · safe to retry';
  if (item.status === 'published' && commentNeedsRetry(item)) return 'Post is live, first comment is missing.';
  if (hasOpenRecovery(item)) return 'Waiting for the network to recover.';
  if (item.post_type === 'live' && ACTIVE_STATUSES.has(item.status)) {
    return `${humanStage(item.stage) || 'Broadcasting'} · ${formatClock(item.elapsed_seconds)} / ${formatClock(item.duration_seconds)}`;
  }
  if (ACTIVE_STATUSES.has(item.status)) return humanStage(item.stage) || (item.status === 'preparing' ? 'Warming up before posting' : 'Starting');
  if (item.post_type === 'warming') {
    const surface = (item.warming_surface || item.warming_options?.surface) === 'profile' ? 'Profile'
      : (item.warming_surface || item.warming_options?.surface) === 'news_feed' ? 'News feed' : 'Feed or profile';
    const cycles = item.warming_scroll_actions != null ? `${item.warming_scroll_actions} scrolls`
      : item.warming_options?.random_scrolls ? `${item.warming_options.min_scrolls}–${item.warming_options.max_scrolls} cycles`
        : `${item.scrolls ?? 4} cycles`;
    return `${surface} · ${cycles}`;
  }
  if (item.post_type === 'live') return item.title || item.spun_caption || item.base_caption || 'Live broadcast';
  return item.spun_caption || item.base_caption || 'No caption';
}

/** Turns internal stage ids like `publish_clicked` into readable words. */
export function humanStage(stage?: string | null) {
  if (!stage) return '';
  const text = stage.replace(/[_-]+/g, ' ').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function statusLabel(status: string) {
  if (status === 'failed_after_publish') return 'Failed after Post';
  if (FAILED_STATUSES.has(status)) return 'Failed';
  if (status === 'needs_review') return 'Needs review';
  if (status === 'uncertain') return 'Unconfirmed';
  if (status === 'completed') return 'Warmed';
  if (status.startsWith('skipped')) return 'Skipped';
  return status.charAt(0).toUpperCase() + status.slice(1);
}

export function formatTime(iso?: string | null) {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const today = new Date();
  const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return date.toDateString() === today.toDateString()
    ? time
    : `${date.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${time}`;
}

/** "Phoenix" from "America/Phoenix". */
export function zonePlace(zone?: string | null) {
  return zone ? (zone.split('/').pop() || zone).replace(/_/g, ' ') : '';
}

/** The clock in another timezone, e.g. "04:26". */
export function clockIn(zone?: string | null, at: Date = new Date()) {
  if (!zone) return '';
  try { return at.toLocaleTimeString([], { timeZone: zone, hour: '2-digit', minute: '2-digit' }); } catch { return ''; }
}

const hourLabel = (hour: number) => `${String(hour).padStart(2, '0')}:00`;

/** When a waiting item is expected to start and why, in words. Null when there is nothing to add. */
export function waitText(item: QueueExecutionItem): string | null {
  if (!['pending', 'ready'].includes(item.status) || !item.wait_reason) return null;
  const at = item.expected_start_at ? formatTime(item.expected_start_at) : '';
  const place = zonePlace(item.account_timezone);
  const there = place ? `${clockIn(item.account_timezone)} in ${place}` : '';
  const day = item.awake_hours ? ` (awake ${hourLabel(item.awake_hours[0])}–${hourLabel(item.awake_hours[1])})` : '';
  switch (item.wait_reason) {
    case 'scheduled': return `Starts ${at}`;
    case 'planned': return `Planned ${at}${place && item.expected_start_at ? ` · ${clockIn(item.account_timezone, new Date(item.expected_start_at))} in ${place}` : ''}`;
    case 'replanning': return 'Getting a new time to keep the gap between this account’s posts';
    case 'active_hours': return `Starts ~${at} · waiting for the account's morning${there ? `, now ${there}` : ''}${day}`;
    case 'active_hours_limit': return `Starts ~${at} · latest start (8 h limit), still night for the account${there ? `, now ${there}` : ''}`;
    case 'travelling': return `Starts ~${at} · travelling after a proxy change`;
    case 'on_hold': return 'On hold · starts after you release the account';
    case 'waiting_for_visit': return 'Waits for a warm-up visit after the proxy change';
    case 'previous_post': return `Starts after this account's previous post${at ? `, not before ${at}` : ''}`;
    case 'rest_between_posts': return `Starts ~${at} · resting between posts`;
    case 'waiting_for_slot': return 'Due · waiting for a free slot';
    case 'waiting_for_phone':
    case 'waiting_for_pc': {
      const ahead = item.jobs_ahead ?? 0;
      const where = item.wait_reason === 'waiting_for_phone' ? 'the phone' : 'a PC slot';
      return `Starts ~${at} · waiting for ${where}${ahead ? `, ${ahead} ${ahead === 1 ? 'job' : 'jobs'} ahead` : ''}`;
    }
    case 'starting': return 'Starting soon';
    case 'prepared': return 'Warm-up done · waiting for a publishing slot';
    case 'paused': return 'Batch paused · starts after you resume it';
    case 'phone_rooted': return 'Waiting · ADB on the phone runs as root; turn off Rooted debugging';
    case 'phone_starting': return 'Waiting · the phone is still starting up after a restart';
    case 'phone_offline': return 'Waiting · the phone is not connected; if it is still away when the rest of the batch is done, this job is skipped';
    default: return null;
  }
}

/** Time on one line; the date goes above it when it isn't today. */
export function timeParts(iso?: string | null): { day: string | null; time: string } {
  if (!iso) return { day: null, time: '' };
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return { day: null, time: iso };
  const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return { day: date.toDateString() === new Date().toDateString() ? null : date.toLocaleDateString([], { month: 'short', day: 'numeric' }), time };
}

export function matchesSearch(item: QueueExecutionItem, query: string, profileName: string) {
  if (!query) return true;
  const q = query.toLowerCase();
  return [profileName, item.profile_id, item.batch_name, item.spun_caption, item.base_caption, item.title, item.media_file]
    .some(value => value?.toLowerCase().includes(q));
}
