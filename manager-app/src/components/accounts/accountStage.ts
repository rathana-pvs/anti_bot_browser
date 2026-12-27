import type { AccountHealth, AccountStage, Profile } from '../../types/profile';
import type { AccountTab } from './accountModel';

export interface StageEvidence { label: string; detail?: string; at?: string | null; executionId?: string; tab?: AccountTab }
export interface StageView { stage: AccountStage; reason: string; health?: AccountHealth; evidence?: StageEvidence[] }

const HISTORY_KIND: Record<string, string> = { warming: 'Warm-up', reel: 'Reel', photo: 'Photo', video: 'Feed video', text: 'Text post', live: 'Live' };
const HISTORY_STATUS: Record<string, string> = {
  skipped_auth_required: 'Facebook asked to log in', skipped_personal_profile: 'Personal profile was showing',
  skipped_session_unverified: 'Session not verified', skipped_phone_offline: 'Phone was not connected', failed_before_publish: 'Failed before posting', failed: 'Failed',
  uncertain: 'Not confirmed', needs_review: 'Needs review', failed_after_publish: 'Clicked but not found', published: 'Posted', completed: 'Finished',
};

/** Account/session health comes from history; job, browser and proxy errors have their own indicators. */
export function stageView(profile: Profile, health?: AccountHealth): StageView {
  const hold = profile.account?.on_hold;
  // A Facebook checkpoint shows as Attention even while the account is held; the hold still applies.
  if ((hold || health?.stage === 'on_hold') && health?.stage !== 'attention') {
    const note = hold?.note || health?.hold_note;
    return { stage: 'on_hold', reason: `On hold${note ? `: ${note}` : ''}.`, health };
  }
  if (!health) return { stage: 'ready', reason: 'Stage not worked out yet.' };
  const evidence = (health.evidence || []).map(item => ({
    label: `${HISTORY_KIND[item.kind] || 'Post'} · ${HISTORY_STATUS[item.status] || item.status.replace(/_/g, ' ')}`,
    detail: item.error || undefined, at: item.at, executionId: item.execution_id,
  }));
  // A held account that needs attention says so: the hold still stops all automatic work.
  const reason = health.stage === 'attention' && (hold || health.held_since)
    ? `${health.reason} The account is on hold: nothing automatic runs until you release it.` : health.reason;
  return { stage: health.stage, reason, health, evidence };
}
