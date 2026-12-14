import { API_BASE, apiError } from './api';

const BASE = () => `${API_BASE}/phone-manager`;

export interface PixelImagePair {
  id: string;
  product: string;
  model: string;
  build_id: string;
  partition: 'boot' | 'init_boot' | 'vendor_boot';
  original: { filename: string; sha256: string; size: number };
  patched: { filename: string; sha256: string; size: number };
  integrity_ok: boolean;
  patch_device_verified: boolean;
}

export interface PixelImageMatch {
  serial: string;
  device: { manufacturer: string; product: string; build_id: string; android_version: string;
    fingerprint: string; slot: string; flash_locked: string };
  matching_ids: string[];
  reason: string;
  bootloader_unlocked: boolean;
  flashing_available: boolean;
}

export const fetchPixelImages = () => get<PixelImagePair[]>('/pixel-images', 'Could not load Pixel images');

export async function matchPixelImages(serial: string): Promise<PixelImageMatch> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/pixel-images/match`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not check Pixel firmware');
  return res.json();
}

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
  operation: 'capture' | 'restore' | 'read' | 'import_identities';
  title: string;
  target: Partial<{
    phone: string; phone_label: string; user_id: number; user_name: string | null; profile_id: string | null; profile_name: string | null;
    /** Restore only. */
    backup_filename?: string; account_name?: string | null; detach_profile_id?: string | null;
  }>;
  /** `interrupted`: the worker stopped without an outcome; the phone stays held until freed on the Devices tab. */
  state: 'running' | 'succeeded' | 'failed' | 'interrupted';
  stage: string;
  messages: { at: string; text: string }[];
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  error: string | null;
  result: CaptureResult | RestoreResult | ReadResult | IdentityImportResult | null;
}

export interface IdentityImportResult {
  /** Identities new to the library, and ones already there (their saved login is updated). */
  added: number;
  existing: number;
  ignored_files: number;
  /** Absent on imports made before backups were imported. */
  accounts?: number;
  backups_added?: number;
  /** Backups whose content was already in the library. */
  duplicates?: number;
  /** Backups imported without an account: no single UID from the TXT in the file name. */
  unmatched?: number;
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

/** A backup captured or imported by Phone Manager (Hybrid's library is listed separately). */
export interface OwnBackup {
  id: string;
  filename: string;
  size: number;
  /** Unix seconds. */
  created: number;
  /** Null for an imported backup, which came from a ZIP rather than a phone. */
  phone: string | null;
  phone_label: string | null;
  user_id: number | null;
  user_name: string | null;
  user_serial: number | null;
  profile_id: string | null;
  profile_name: string | null;
  version: number | null;
  /** `before_restore`: the user's data saved by a restore just before it wrote anything. `imported`: from a ZIP. */
  kind: 'backup' | 'before_restore' | 'imported';
  note: string | null;
  identity_uid: string | null;
  identity_name: string | null;
  collection: string | null;
  source_filename: string | null;
}

export type BackupSource = 'phone_manager' | 'hybrid';

export interface RestorePreview {
  phone: string;
  phone_label: string;
  user_id: number;
  user_serial: number;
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

/** Deletes Phone Manager backups (never Hybrid's), all or none; refused while a restore uses one. */
export async function deleteOwnBackups(ids: string[]): Promise<{ deleted: string[]; missing: string[] }> {
  const res = await fetch(`${BASE()}/backups/delete`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids }),
  });
  if (!res.ok) throw await apiError(res, 'Could not delete the backups');
  return res.json();
}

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
export async function startRestore(serial: string, userId: number, userSerial: number, source: BackupSource,
  backupId: string, replaceAccount: boolean): Promise<MaintenanceJob> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/users/${userId}/restore`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source, backup_id: backupId, user_serial: userSerial, replace_account: replaceAccount }),
  });
  if (!res.ok) throw await apiError(res, 'Could not start the restore');
  return res.json();
}

export const fetchIdentities = () => get<Identity[]>('/identities', 'Could not load identities');
export const fetchIdentityCredentials = (uid: string) =>
  get<IdentityCredentials>(`/identities/${encodeURIComponent(uid)}/credentials`, 'Could not load the saved login');

export const fetchLatestIdentityImport = async () =>
  (await get<MaintenanceJob[]>('/jobs?operation=import_identities&limit=1', 'Could not load ZIP import status'))[0] ?? null;

export async function importIdentityZip(file: File): Promise<MaintenanceJob> {
  const collection = file.name.replace(/\.zip$/i, '');
  const res = await fetch(`${BASE()}/identities/import?${new URLSearchParams({ collection }).toString()}`, {
    method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file,
  });
  if (!res.ok) throw await apiError(res, 'Could not start the ZIP import');
  return res.json();
}

export interface ReadAllStatus {
  running: boolean;
  total?: number;
  done?: number;
  current_user?: number | null;
  failed?: { user_id: number | null; name: string | null; error: string }[];
  finished?: number | null;
}

/** Starts reading every Android user on the phone, one after another, in the background. */
export async function startReadAll(serial: string): Promise<ReadAllStatus> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/read-all`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not start reading the users');
  return res.json();
}

export async function fetchReadAll(serial: string): Promise<ReadAllStatus> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/read-all`);
  if (!res.ok) throw await apiError(res, 'Could not check the reads');
  return res.json();
}

/** Starts reading which Facebook identity a user holds; the phone is held until it finishes. */
export async function startRead(serial: string, userId: number): Promise<MaintenanceJob> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/users/${userId}/read`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not start reading the user');
  return res.json();
}
