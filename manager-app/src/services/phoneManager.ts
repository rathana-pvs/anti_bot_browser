import { API_BASE, apiError } from './api';

const BASE = () => `${API_BASE}/phone-manager`;

/** Who holds a phone: a queued job ("post:…", "warming:…") or maintenance ("maintenance:…"). */
export interface PhoneReservation {
  phone: string;
  holder: string;
  profile_id: string | null;
  attempt_id: string | null;
  recovery: 'auto' | 'review';
  /** `interrupted`: maintenance stopped when the app did; the phone stays held until cleared. */
  state: 'active' | 'interrupted';
  acquired_at: string;
  interrupted_at?: string | null;
}

export interface LibraryStatus {
  data_dir: string;
  default_data_dir: string;
  custom: boolean;
  available: boolean;
  reason: string | null;
  counts: { accounts: number; backups: number; history: number } | null;
}

/** An account in Hybrid's library. Its password and 2FA secret stay in Hybrid; only whether one is saved is known here. */
export interface LibraryAccount {
  uid: string;
  name: string;
  has_password: boolean;
  has_2fa: boolean;
}

export interface LibraryDeviceRecord {
  device_kind: string;
  device_id: string;
  device_name: string;
  serial: string;
  user_id: number;
  user_name: string;
}

export interface RestoreRecord extends LibraryDeviceRecord {
  backup_id: string;
  status: string;
  /** Unix seconds. */
  restored: number;
}

export interface LibraryBackup {
  id: string;
  filename: string;
  size: number;
  collection: string;
  /** Unix seconds. */
  uploaded: number;
  account_uid: string | null;
  history: RestoreRecord[];
  restores: number;
  capture: (LibraryDeviceRecord & { backup_id: string }) | null;
}

export interface LibraryListing {
  accounts: LibraryAccount[];
  backups: LibraryBackup[];
}

/** What Hybrid last recorded on a phone user. Always `historical`: Hybrid can't tell a recreated user from the old one. */
export interface RecordedIdentity {
  uid: string | null;
  name: string | null;
  /** `pm_*`: seen by Phone Manager on the phone itself (read, backed up, restored); newer than Hybrid's records. */
  source: 'phone' | 'restore' | 'backup' | 'restore-failed' | 'pm_read' | 'pm_captured' | 'pm_restored';
  /** Unix seconds. */
  recorded_at: number;
  /** `historical`: Hybrid's record. `observed`: Phone Manager saw it on this very user. */
  binding_status: 'historical' | 'observed';
}

export interface LinkedAccount {
  profile_id: string;
  name: string;
  /** The Facebook identity the account is, once known. Never changes. */
  facebook_uid?: string | null;
  /** The phone showed another identity on the user than the account is. */
  mismatch?: boolean;
}

/** A Facebook identity. Its password and 2FA secret are only fetched by the reveal action. */
export interface Identity {
  uid: string;
  name: string | null;
  notes: string;
  source: string;
  /** Unix seconds. */
  created: number;
  updated: number;
  has_password: boolean;
  has_2fa: boolean;
  backups: number;
  on_users: { phone: string; user_id: number; user_serial: number | null; how: string; at: number }[];
  accounts: { profile_id: string; name: string; detached: boolean }[];
}

export interface IdentityCredentials { uid: string; name: string | null; password: string; secret: string; extra: string[] }

export interface FoundIdentity { uid: string | null; name: string | null }

export interface AccountChange {
  profile_id: string;
  name: string;
  change: 'recorded' | 'held_mismatch' | 'held_duplicate';
  found?: string;
  other?: { profile_id: string; name: string };
}

export interface PhoneIdentityRow {
  user_id: number;
  name: string | null;
  user_serial: number | null;
  seen_in_last_scan: boolean;
  identity: RecordedIdentity | null;
  /** The automation account linked to this user, if any. */
  account: LinkedAccount | null;
}

export interface PhoneIdentities {
  serial: string;
  scanned_at: string | null;
  /** False when Hybrid's library wasn't found: users are listed without recorded identities. */
  library_available: boolean;
  users: PhoneIdentityRow[];
}

async function get<T>(path: string, fallback: string): Promise<T> {
  const res = await fetch(`${BASE()}${path}`);
  if (!res.ok) throw await apiError(res, fallback);
  return res.json();
}

export const fetchReservations = () => get<PhoneReservation[]>('/reservations', 'Could not load phone reservations');
export const fetchLibraryStatus = () => get<LibraryStatus>('/library/status', "Could not check Hybrid's backup library");
export const fetchLibrary = () => get<LibraryListing>('/library', "Could not load Hybrid's backup library");
export const fetchPhoneIdentities = (serial: string) =>
  get<PhoneIdentities>(`/phones/${encodeURIComponent(serial)}/identities`, 'Could not load recorded identities');

export async function clearInterruptedReservation(serial: string): Promise<PhoneReservation> {
  const res = await fetch(`${BASE()}/reservations/${encodeURIComponent(serial)}/clear`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not free the phone');
  return res.json();
}

/** Where Hybrid keeps its data; null goes back to where an installed Hybrid keeps it. */
export async function setLibraryLocation(dataDir: string | null): Promise<LibraryStatus> {
  const res = await fetch(`${BASE()}/library/location`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ data_dir: dataDir }),
  });
  if (!res.ok) throw await apiError(res, "Could not use that folder for Hybrid's library");
  return res.json();
}

/** A backup, restore or repair started from Phone Manager. Recorded before it starts; never restarted on its own. */
export interface MaintenanceJob {
  id: string;
  operation: 'capture' | 'restore' | 'read';
  title: string;
  target: {
    phone: string; phone_label: string; user_id: number; user_name: string | null; profile_id: string | null; profile_name: string | null;
    /** Restore only. */
    backup_filename?: string; account_name?: string | null; detach_profile_id?: string | null;
  };
  /** `interrupted`: the worker stopped without an outcome; the phone stays held until freed on the Devices tab. */
  state: 'running' | 'succeeded' | 'failed' | 'interrupted';
  stage: string;
  messages: { at: string; text: string }[];
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  error: string | null;
  result: CaptureResult | RestoreResult | ReadResult | null;
}

export interface CaptureResult {
  backup_id: string; filename: string; size: number; warnings: string[];
  identity?: FoundIdentity; account_change?: AccountChange | null;
}

export interface ReadResult {
  identity: FoundIdentity; facebook_installed: boolean; account_change: AccountChange | null; warnings: string[];
}

export interface RestoreResult {
  /** The user's previous data, filed as a "Before restore" backup; null if it had none. */
  snapshot_backup_id: string | null;
  files?: number;
  detached_profile_id?: string | null;
  detached_profile_name?: string | null;
  data_changed?: boolean;
  warnings?: string[];
  identity?: FoundIdentity;
  account_change?: AccountChange | null;
}

/** A backup captured by Phone Manager (Hybrid's library is listed separately). */
export interface OwnBackup {
  id: string;
  filename: string;
  size: number;
  /** Unix seconds. */
  created: number;
  phone: string;
  phone_label: string | null;
  user_id: number;
  user_name: string | null;
  user_serial: number | null;
  profile_id: string | null;
  profile_name: string | null;
  version: number;
  /** `before_restore`: the user's data saved by a restore just before it wrote anything. */
  kind: 'backup' | 'before_restore';
  note: string | null;
}

export type BackupSource = 'phone_manager' | 'hybrid';

export interface RestorePreview {
  phone: string;
  phone_label: string;
  user_id: number;
  user_name: string | null;
  backup: { source: BackupSource; backup_id: string; filename: string; size: number; account_name: string | null; account_uid: string | null };
  account: LinkedAccount | null;
  /** The backup is a Phone Manager backup of the linked account itself. */
  same_identity: boolean;
  /** The linked account will be unlinked from the user and put on hold. */
  detaches_account: boolean;
}

export const fetchJobs = () => get<MaintenanceJob[]>('/jobs', 'Could not load maintenance jobs');
export const fetchOwnBackups = () => get<OwnBackup[]>('/backups', 'Could not load Phone Manager backups');

/** Starts backing up one Android user's Facebook data; the phone is held until it finishes. */
export async function startCapture(serial: string, userId: number): Promise<MaintenanceJob> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/users/${userId}/backups`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not start the backup');
  return res.json();
}

export const fetchRestorePreview = (serial: string, userId: number, source: BackupSource, backupId: string) =>
  get<RestorePreview>(`/phones/${encodeURIComponent(serial)}/users/${userId}/restore-preview?` +
    new URLSearchParams({ source, backup_id: backupId }).toString(), 'Could not check the restore');

/** Starts restoring a backup into one Android user; its current data is saved first. */
export async function startRestore(serial: string, userId: number, source: BackupSource, backupId: string,
  replaceAccount: boolean): Promise<MaintenanceJob> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/users/${userId}/restore`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source, backup_id: backupId, replace_account: replaceAccount }),
  });
  if (!res.ok) throw await apiError(res, 'Could not start the restore');
  return res.json();
}

export const fetchIdentities = () => get<Identity[]>('/identities', 'Could not load identities');
export const fetchIdentityCredentials = (uid: string) =>
  get<IdentityCredentials>(`/identities/${encodeURIComponent(uid)}/credentials`, 'Could not load the saved login');

/** Starts reading which Facebook identity a user holds; the phone is held until it finishes. */
export async function startRead(serial: string, userId: number): Promise<MaintenanceJob> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/users/${userId}/read`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not start reading the user');
  return res.json();
}
