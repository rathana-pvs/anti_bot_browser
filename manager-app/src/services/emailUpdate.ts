import { API_BASE, apiError } from './api';

/** One Yandex mailbox in the pool. Its app password never comes back. */
export interface PoolMailbox {
  address: string;
  status: 'ok' | 'failed' | 'untested';
  error?: string | null;
  tested_at?: string | null;
  /** How many accounts use it, each through its own +UID address. */
  accounts: number;
}

export interface MailboxPool { mailboxes: PoolMailbox[]; working: number }

export interface ImportResult extends MailboxPool {
  added: string[];
  updated: string[];
  /** Per bad line: why it was skipped. */
  errors: Record<string, string>;
  results: { address: string; status: 'ok' | 'failed'; error?: string | null }[];
}

export type EmailUpdateStatus = 'none' | 'queued' | 'confirmed' | 'rehearsed' | 'needs_password' | 'otp_required' | 'failed';

export interface EmailUpdateAccount {
  profile_id: string;
  name?: string;
  phone?: boolean;
  has_password?: boolean;
  /** Where the Facebook password comes from: saved for this account, or the Phone Manager backup library. */
  password_source?: 'account' | 'backup' | null;
  /** The account's email as saved here before. */
  current_email?: string;
  facebook_uid?: string;
  /** The pool mailbox picked for this account, once queued. */
  mailbox?: string;
  /** mailbox name+<Facebook UID>@yandex.com, once queued */
  new_email?: string;
  status: EmailUpdateStatus;
  error?: string;
  last_run?: { at: string; execution_id: string; outcome?: string | null; stage?: string | null; error?: string | null } | null;
}

async function json<T>(res: Response, fallback: string): Promise<T> {
  if (!res.ok) throw await apiError(res, fallback);
  return res.json();
}

const put = (body: unknown) => ({ method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

/** Opens Settings › Mailboxes from anywhere in the app. */
export const OPEN_MAILBOX_SETTINGS = 'open-mailbox-settings';
export const openMailboxSettings = () => window.dispatchEvent(new Event(OPEN_MAILBOX_SETTINGS));

/** Opens the Update email dialog for these accounts from anywhere in the app (the phone page's ticked users). */
export const OPEN_EMAIL_UPDATE = 'open-email-update';
export const openEmailUpdate = (profileIds: string[]) =>
  window.dispatchEvent(new CustomEvent<string[]>(OPEN_EMAIL_UPDATE, { detail: profileIds }));

export async function fetchMailboxes(): Promise<MailboxPool> {
  return json(await fetch(`${API_BASE}/email-update/mailboxes`), 'Could not load the mailboxes');
}

/** `address|app_password` lines; each login is tested before it is saved. */
export async function importMailboxes(text: string): Promise<ImportResult> {
  return json(await fetch(`${API_BASE}/email-update/mailboxes/import`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
  }), 'Could not import the mailboxes');
}

export async function testMailboxes(addresses?: string[]): Promise<MailboxPool> {
  return json(await fetch(`${API_BASE}/email-update/mailboxes/test`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ addresses: addresses ?? null }),
  }), 'Could not test the mailboxes');
}

export async function removeMailbox(address: string): Promise<MailboxPool> {
  return json(await fetch(`${API_BASE}/email-update/mailboxes/${encodeURIComponent(address)}`, { method: 'DELETE' }),
    'Could not remove the mailbox');
}

export async function fetchEmailAccounts(profileIds: string[]): Promise<EmailUpdateAccount[]> {
  const res = await fetch(`${API_BASE}/email-update/accounts?ids=${encodeURIComponent(profileIds.join(','))}`);
  return (await json<{ accounts: EmailUpdateAccount[] }>(res, 'Could not load the accounts')).accounts;
}

/** An empty password removes the saved one. */
export async function saveFacebookPassword(profileId: string, password: string): Promise<{ has_password: boolean }> {
  return json(await fetch(`${API_BASE}/email-update/accounts/${encodeURIComponent(profileId)}/password`, put({ password })),
    'Could not save the password');
}

export async function runEmailUpdate(profileIds: string[]): Promise<{ queued: Record<string, { execution_id: string; created: boolean }>; errors: Record<string, string> }> {
  return json(await fetch(`${API_BASE}/email-update/run`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ profile_ids: profileIds }),
  }), 'Could not start Update email');
}
