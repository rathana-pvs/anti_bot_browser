import { API_BASE, apiError } from './api';

const BASE = () => `${API_BASE}/page-manager`;

/** Where an admin is now: an active account (live, held, attention), only a backup, or neither. */
export type AdminState = 'live' | 'held' | 'attention' | 'backup_only' | 'missing';

export interface PageAccount {
  profile_id: string;
  name: string;
  uid: string | null;
  page_id: string | null;
  state: 'live' | 'held' | 'attention';
  stage: string | null;
  hold_note: string | null;
  where: { surface: 'pc' | 'phone'; label: string; phone?: string; android_user_id?: number };
  /** The Page the last warming visit saw, when it is not the working Page. */
  shows_other_page: string | null;
  proxy_id: string | null;
}

export interface PageAdmin {
  uid: string | null;
  name: string | null;
  source: 'manual' | 'account' | 'seen';
  /** False for an account that works as the Page but whose UID is not known yet. */
  listed: boolean;
  first_seen: number | null;
  last_seen: number | null;
  removed_at: number | null;
  state: AdminState;
  account: PageAccount | null;
  backups: { count: number; latest: number | null; sources: ('phone_manager' | 'hybrid')[] };
  /** The newest restore of this admin from a backup, if any. */
  restore: AdminRestore | null;
  /** What Phone Manager saved for this identity's login (only whether, never the values); null when nothing. */
  saved_login?: { password: boolean; two_factor: boolean } | null;
}

export interface AdminRestore {
  job_id: string;
  state: 'running' | 'linked' | 'failed' | 'needs_attention';
  message: string | null;
  profile_id: string | null;
  account_name: string;
  created: number;
  settled: number | null;
}

export interface RestoreOptions {
  backups: { source: 'phone_manager' | 'hybrid'; backup_id: string; filename: string; size: number; created: number | null; kind: string; from: string }[];
  /** Every verified user but the owner; `account` is the account on it, which a restore there replaces. */
  users: { phone: string; phone_label: string; user_id: number; user_serial: number; user_name: string | null; holds_uid: string | null;
    holds_owner: { profile_id: string; name: string } | null;
    account: { profile_id: string; name: string } | null }[];
}
export interface RestoreAdminRequest {
  source: string; backup_id: string; phone: string; user_id: number; user_serial: number; account_name: string;
  /** The person confirmed that restoring into a user with an account replaces that account. */
  replace_account?: boolean;
}

export interface FacebookPage {
  page_id: string;
  name: string;
  username: string | null;
  category: string | null;
  group_name: string | null;
  tags: string[];
  notes: string;
  status: 'active' | 'archived';
  /** How the Page became known: added by hand, or found by a warming visit. */
  source: 'manual' | 'seen';
  followers: number | null;
  followers_seen_at: string | null;
  created: number;
  updated: number;
  admins: PageAdmin[];
  admin_count: number;
  live_admins: number;
  at_risk: boolean;
  health: PageHealth;
}

export type HealthLevel = 'ok' | 'warning' | 'danger';
/** What could lose a Page, worst first. An archived Page is always ok. */
export interface PageHealth {
  level: HealthLevel;
  issues: { code: 'no_live_admin' | 'few_live_admins' | 'same_proxy' | 'same_phone' | 'not_seen'; level: HealthLevel; text: string }[];
}

/** A Page an account shows whose Facebook ID is not known yet: listed with its accounts until its link is added. */
export interface PageSuggestion {
  name: string;
  followers: number | null;
  accounts: { profile_id: string; name: string; uid: string | null; where: PageAccount['where']; state: AdminState; hold_note: string | null }[];
  /** Known Pages with the same name: the accounts may belong there. */
  matching_pages: string[];
  /** The name is also the Facebook login name on an account's phone user: the app there works as
   * the Page, or it is a personal profile with followers. The person checks before saving it. */
  own_login_name?: boolean;
}

export interface PagesOverview {
  pages: FacebookPage[];
  suggestions: PageSuggestion[];
  min_live_admins: number;
  not_seen_days: number;
}

export type CandidateKind = 'pc' | 'phone' | 'on_phone' | 'backup';
export interface AdminCandidate {
  uid: string; name: string | null; profile_id: string | null; where: string;
  kind: CandidateKind; phone: string | null; phone_label: string | null; user: string | null;
  state: string | null; page_id: string | null; backups: number; latest_backup: number | null;
  /** Every phone it is on now or was seen on or backed up from. */
  phones: { serial: string; label: string; now: boolean; connected: boolean }[];
}
export interface AccountChoice { profile_id: string; name: string; uid: string | null; page_id: string | null; state: string; where: string; surface: 'pc' | 'phone' }

/** Whether a Page ID is the local one of a Page whose link (Facebook's ID) is not known yet. */
export const isLocalPage = (pageId: string | null | undefined) => !!pageId && /^unlinked-[0-9a-f]{12}$/.test(pageId);

export interface NewPage {
  /** The Page's link or ID; empty when not known yet (the Page gets a local ID until it is). */
  page_id?: string;
  name: string;
  username?: string | null;
  category?: string | null;
  group_name?: string | null;
  notes?: string;
  tags?: string[];
  followers?: number | null;
  profile_ids?: string[];
}

async function send<T>(path: string, method: string, body: unknown, fallback: string): Promise<T> {
  const res = await fetch(`${BASE()}${path}`, {
    method, headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw await apiError(res, fallback);
  return res.json();
}

const get = <T>(path: string, fallback: string) => send<T>(path, 'GET', undefined, fallback);
const page = (pageId: string) => `/pages/${encodeURIComponent(pageId)}`;

export interface PageName {
  page_id: string; name: string; status: 'active' | 'archived';
  /** UIDs of its current admins. */
  admins?: string[];
}
export const fetchPageNames = () => get<PageName[]>('/pages/names', 'Could not load Page names');
export const fetchPages = () => get<PagesOverview>('/pages', 'Could not load Pages');
export const fetchAdminCandidates = () => get<AdminCandidate[]>('/candidates', 'Could not load identities');
export interface FollowerReading { seen_at: string; followers: number; profile_id: string | null }
export const fetchFollowerHistory = (pageId: string) =>
  get<FollowerReading[]>(`${page(pageId)}/followers`, 'Could not load the follower history');
export const fetchPageAccounts = () => get<AccountChoice[]>('/accounts', 'Could not load accounts');

export const createPage = (value: NewPage) => send<FacebookPage>('/pages', 'POST', value, 'Could not add the Page');
export const updatePage = (pageId: string, changes: Partial<Pick<FacebookPage, 'name' | 'username' | 'category' | 'group_name' | 'notes' | 'tags' | 'status'>> & { link?: string }) =>
  send<FacebookPage>(page(pageId), 'PATCH', changes, 'Could not save the Page');
export const deletePage = (pageId: string) => send<{ deleted: string }>(page(pageId), 'DELETE', undefined, 'Could not delete the Page');

export const addPageAdmin = (pageId: string, uid: string) =>
  send(`${page(pageId)}/admins`, 'POST', { uid }, 'Could not add the admin');
export const removePageAdmin = (pageId: string, uid: string) =>
  send(`${page(pageId)}/admins/${encodeURIComponent(uid)}`, 'DELETE', undefined, 'Could not remove the admin');

const adminPath = (pageId: string, uid: string) => `${page(pageId)}/admins/${encodeURIComponent(uid)}`;
export const fetchRestoreOptions = (pageId: string, uid: string) =>
  get<RestoreOptions>(`${adminPath(pageId, uid)}/restore-options`, 'Could not load the backups');
export const restorePageAdmin = (pageId: string, uid: string, request: RestoreAdminRequest) =>
  send<{ job_id: string }>(`${adminPath(pageId, uid)}/restore`, 'POST', request, 'Could not start the restore');

export interface PcIdentityScan {
  read: number;
  unreadable: number;
  uids_recorded: number;
  linked: number;
  held: { profile_id: string; name: string; reason: 'held_duplicate' | 'held_mismatch' }[];
}
export const readPcIdentities = () => send<PcIdentityScan>('/read-pc-identities', 'POST', undefined, 'Could not read the PC identities');

export const setWorkingPage = (profileId: string, pageId: string | null) =>
  send<{ profile_id: string; page_id: string | null }>(`/accounts/${encodeURIComponent(profileId)}/page`, 'PUT',
    { page_id: pageId }, "Could not change the account's Page");

export interface PagesExportResult { path: string; pages: number; admins: number; csv?: string | null }
/** Writes the Pages (all when `pageIds` is left out) into one .csv in `folder`: a row per Page and admin, with
 *  the admin's UID and where it is. Import reads the same file. With no folder (a browser), the .csv text comes
 *  back in `csv` and `path` is its file name. */
export const exportPages = (folder: string | null, pageIds?: string[]) =>
  send<PagesExportResult>('/pages/export', 'POST', { folder, page_ids: pageIds ?? null }, 'Could not export the Pages');

export interface PagesImportResult {
  created: number; updated: number; unchanged: number; admins_added: number; followers_added: number; accounts_linked: number;
  skipped: { line: number; page_id: string | null; name: string | null; error: string }[];
}
/** Adds and fills Pages from a Page export's .csv text. Nothing is removed. */
export const importPages = (csv: string) =>
  send<PagesImportResult>('/pages/import', 'POST', { csv }, 'Could not import the Pages');

/** How generated Page names look: NTN, NTN News, or Daily Lens News. */
export type PageNameStyle = 'letters' | 'letters_word' | 'words';
/** New Page names from Gemini, none already in Page Manager or in `avoid`. */
export const suggestPageNames = (request: { ai: unknown; count: number; style: PageNameStyle; topic: string; avoid: string[] }) =>
  send<{ names: string[] }>('/create-on-phone/names', 'POST', request, 'Could not get names from Gemini');

/** A phone account's last Create Page run. `unknown`: a queued run ended without reporting back. */
export interface CreateOnPhoneState {
  profile_id: string;
  account_name: string;
  name: string;
  category: string;
  status: 'none' | 'queued' | 'running' | 'created' | 'rehearsed' | 'failed' | 'uncertain' | 'unknown';
  /** The run queued last was a rehearsal: every screen up to Create, nothing made. */
  rehearse: boolean;
  page_id: string | null;
  switched: boolean | null;
  last_run: { at: string; outcome: string | null; stage: string | null; error: string | null } | null;
  /** Why another run cannot start now; null when it can. */
  blocked_reason: string | null;
}
export const fetchCreateOnPhone = (profileId: string) =>
  get<CreateOnPhoneState>(`/create-on-phone/${encodeURIComponent(profileId)}`, "Could not read the account's last run");
/** Each account's last run in one request: the backend reads the queue once for all of them. */
export const fetchCreateOnPhoneStates = (profileIds: string[]) =>
  send<{ states: Record<string, CreateOnPhoneState> }>('/create-on-phone/states', 'POST', { profile_ids: profileIds }, "Could not read the accounts' last runs")
    .then(result => result.states);
/** Queues the run: the phone account creates the Page and switches into it; Page Manager gets the Page when it is made. */
export const createOnPhone = (request: { profile_id: string; name: string; category: string; confirm_retry?: boolean; rehearse?: boolean }) =>
  send<{ profile_id: string; execution_id: string; name: string; category: string; rehearse: boolean }>('/create-on-phone', 'POST', request, 'Could not queue the Page');

/** Queues Switch to Page for each account: one on the person's profile switches into its first Page, one already
 *  on a Page is marked done without a tap. `refused` holds why an account was not queued. */
export const switchOnPhone = (profileIds: string[]) =>
  send<{ queued: { profile_id: string; execution_id: string }[]; refused: Record<string, string> }>(
    '/switch-on-phone', 'POST', { profile_ids: profileIds }, 'Could not queue Switch to Page');

/** Queues Check followers for each account: the phone reads its Page's follower count once, without browsing,
 *  and Page Manager adds it to the Page's follower history. `refused` holds why an account was not queued. */
export const checkFollowersOnPhone = (profileIds: string[]) =>
  send<{ queued: { profile_id: string; execution_id: string }[]; refused: Record<string, string> }>(
    '/check-followers-on-phone', 'POST', { profile_ids: profileIds }, 'Could not queue Check followers');
