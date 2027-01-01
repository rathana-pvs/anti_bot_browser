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
  /** The build fingerprint read from the original's own footer; absent for pairs imported by hand. */
  fingerprint?: string | null;
  firmware_read?: boolean;
  /** Serials of the phones this same patch was made on. */
  made_on?: string[];
}

/** The Magisk APK saved here, which Root installs on a phone that has no Magisk app. */
export interface MagiskApk {
  version: string;
  version_code: number;
  filename: string;
  /** "imported", or "phone <serial>" when it was saved from a phone's installed app. */
  origin: string;
  saved_at: number;
  size: number;
  sha256: string;
  intact: boolean;
}

export interface PixelImageImport {
  imported: PixelImagePair[];
  already: PixelImagePair[];
  skipped: { file: string; reason: string }[];
  originals: number;
  /** The Magisk APK kept after the import; kept_new when one from this folder replaced it. */
  magisk: (MagiskApk & { kept_new: boolean }) | null;
}

export interface PixelImageMatch {
  serial: string;
  device: { manufacturer: string; product: string; build_id: string; android_version: string;
    fingerprint: string; slot: string; flash_locked: string };
  matching_ids: string[];
  reason: string;
  bootloader_unlocked: boolean;
  /** Connected by USB: fastboot can't reach a phone over Wi-Fi. */
  usb: boolean;
  /** An `su` is on the phone now (the Magisk app alone does not count). */
  magisk_root: boolean;
  /** `adb root` can work here (Rooted debugging, a debuggable build, or ADB already root). */
  adb_root_possible?: boolean;
  /** The gallery markers are off (Fix gallery is in place); null when the phone could not be asked. */
  gallery_fixed: boolean | null;
  /** The Magisk app's version code on the phone; null when it is not installed. */
  magisk_app: number | null;
  /** The APK saved here (the phone's copy is saved when newer), or null. */
  magisk_apk: MagiskApk | null;
  flashing_available: boolean;
}

export interface PixelFlashJob {
  id: string; phone: string; action: 'root' | 'unroot' | 'gallery'; pair_id: string;
  state: 'running' | 'done' | 'failed'; step: string; steps: { at: number; text: string }[];
  error: string | null; warning: string | null; started: number; finished: number | null; rooted: boolean | null;
}
export interface BootloaderPhone {
  serial: string;
  last_flash: { pair_id: string; action: 'root' | 'unroot'; slot: string; partition: string; state: string; at: number } | null;
  pair: { id: string; model: string; build_id: string; partition: string } | null;
  can_restore: boolean;
}

async function postJson<T>(path: string, fallback: string): Promise<T> {
  const res = await fetch(`${BASE()}${path}`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, fallback);
  return res.json();
}
/** Roots (writes the pair's Magisk patch) or unroots (writes its original) the phone, in the background. */
export const flashPixelImage = (serial: string, pairId: string, action: 'root' | 'unroot') =>
  postJson<PixelFlashJob>(`/phones/${encodeURIComponent(serial)}/pixel-images/${encodeURIComponent(pairId)}/${action}`,
    action === 'root' ? 'Could not start rooting' : 'Could not start unrooting');
/** Turns the phone's gallery markers off (rooting only for the change, then unrooting), in the background. */
export const startGalleryFix = (serial: string) =>
  postJson<PixelFlashJob>(`/phones/${encodeURIComponent(serial)}/gallery-fix`, 'Could not start the gallery fix');
export const fetchPixelFlash = (jobId: string) => get<PixelFlashJob>(`/pixel-images/flash/${encodeURIComponent(jobId)}`, 'Could not read the flash');
export const fetchBootloaderPhones = () => get<BootloaderPhone[]>('/pixel-images/bootloader', 'Could not list phones in the bootloader');
export const restoreFromBootloader = (serial: string) =>
  postJson<PixelFlashJob>(`/pixel-images/bootloader/${encodeURIComponent(serial)}/restore`, 'Could not start the restore');

export const fetchMagiskApk = () => get<MagiskApk | null>('/pixel-images/magisk', 'Could not read the saved Magisk app');

export const fetchPixelImages = () => get<PixelImagePair[]>('/pixel-images', 'Could not load Pixel images');

/** Imports every Magisk patch in a folder with its untouched original, read from the images' own footers. */
export async function importPixelImageFolder(folder: string): Promise<PixelImageImport> {
  const res = await fetch(`${BASE()}/pixel-images/import`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ folder }),
  });
  if (!res.ok) throw await apiError(res, 'Could not import the images');
  return res.json();
}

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
  source: 'phone' | 'restore' | 'backup' | 'restore-failed' | 'pm_read' | 'pm_captured' | 'pm_restored' | 'pm_cleaned';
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

export interface IdentityCredentials { uid: string; name: string | null; password: string; secret: string; extra: string[] }

export interface FoundIdentity { uid: string | null; name: string | null }

export interface AccountChange {
  profile_id: string;
  name: string;
  /** `named`: a stand-in name was replaced by the Facebook name (`was` the old one; also set on `recorded`). */
  change: 'recorded' | 'named' | 'held_mismatch' | 'held_duplicate';
  was?: string;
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
  /** Pages the user's identity (or its account's identity) is an admin of, from Page Manager. */
  pages?: { page_id: string; name: string }[];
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
    backup_id?: string; backup_filename?: string; account_name?: string | null; detach_profile_id?: string | null;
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
  /** Library folders made for the folder names in the ZIP's accounts.json. */
  folders_made?: number;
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
  /** The replaced account was removed; its identity is kept only in the "Before restore" backup. */
  removed_profile?: boolean;
  /** The account the restore made of the restored identity, when asked for. */
  created_profile_id?: string | null;
  created_profile_name?: string | null;
  /** Why that account could not be made (the restore itself succeeded). */
  create_error?: string | null;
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
  /** The note kept about the backup's Facebook identity; "" when none. */
  identity_notes?: string;
  collection: string | null;
  source_filename: string | null;
  /** The folder the backup is filed in; null when unfiled. */
  folder_id?: string | null;
  /** Who uses this backup's identity now: the active account that is it (and where), or only the
   * phone user last seen holding it (account null). Null when nothing uses it. */
  in_use?: { account: { profile_id: string; name: string } | null; where: string | null; surface?: 'pc' | 'phone';
    /** On a phone: its serial and the Android user, so that user can be backed up. */
    phone?: string; user_id?: number | null } | null;
  /** The Pages this backup's identity is an admin of in Page Manager. */
  pages?: { page_id: string; name: string }[];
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
  /** The active account that already is the backup's identity; no new account can be made for it. */
  identity_account: { profile_id: string; name: string } | null;
  /** Another user of this phone already holds the backup's identity: a phone holds each account once,
   *  so the restore is refused (`duplicate_refusal` says why). */
  on_other_user: { user_id: number; user_name: string | null } | null;
  duplicate_refusal: string | null;
}

/** The account a restore makes of the identity it writes. An empty name takes the Facebook name.
 *  `keep` moves the replaced account's proxy to it. */
export interface NewAccountRequest { name: string; proxy: 'fresh' | 'keep' | 'none' }

export const fetchJobs = (limit = 30) => get<MaintenanceJob[]>(`/jobs?limit=${limit}`, 'Could not load maintenance jobs');
export const fetchOwnBackups = () => get<OwnBackup[]>('/backups', 'Could not load backups from Manager');
/** A folder the person files backups into. */
export interface BackupFolder { id: string; name: string; created: number; backups: number }

async function send<T>(path: string, method: string, body: unknown, fallback: string): Promise<T> {
  const res = await fetch(`${BASE()}${path}`, {
    method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw await apiError(res, fallback);
  return res.json();
}

export const createBackupFolder = (name: string) =>
  send<BackupFolder>('/backup-folders', 'POST', { name }, 'Could not create the folder');
export const renameBackupFolder = (id: string, name: string) =>
  send<{ ok: true }>(`/backup-folders/${encodeURIComponent(id)}`, 'PATCH', { name }, 'Could not rename the folder');
/** Removes a folder; its backups are kept, unfiled. */
export const deleteBackupFolder = (id: string) =>
  send<{ unfiled: number }>(`/backup-folders/${encodeURIComponent(id)}`, 'DELETE', undefined, 'Could not delete the folder');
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
  backupId: string, replaceAccount: boolean, newAccount: NewAccountRequest | null = null): Promise<MaintenanceJob> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/users/${userId}/restore`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source, backup_id: backupId, user_serial: userSerial, replace_account: replaceAccount,
      new_account: newAccount }),
  });
  if (!res.ok) throw await apiError(res, 'Could not start the restore');
  return res.json();
}

/** Keeps a note about a Facebook identity: shown on its backups and copied to each account that is it. */
export const saveIdentityNotes = (uid: string, notes: string) =>
  send<{ uid: string; notes: string; accounts: string[] }>(`/identities/${encodeURIComponent(uid)}/notes`, 'PUT', { notes },
    'Could not save the note');
/** A phone user still logged in to Facebook although no account is on it (its account was deleted). */
export interface LeftoverLogin {
  phone: string; user_id: number; user_serial: number | null; uid: string; name: string | null; seen_at: number;
}
export const fetchLeftovers = () => get<LeftoverLogin[]>('/identities/leftovers', 'Could not list logins left on phones');
export const fetchIdentityCredentials = (uid: string) =>
  get<IdentityCredentials>(`/identities/${encodeURIComponent(uid)}/credentials`, 'Could not load the saved login');

export const fetchLatestIdentityImport = async () =>
  (await get<MaintenanceJob[]>('/jobs?operation=import_identities&limit=1', 'Could not load ZIP import status'))[0] ?? null;

/** `folderId` files every imported account in that Library folder; otherwise each goes into the
 * folder its accounts.json names, if any. */
export async function importIdentityZip(file: File, folderId?: string | null): Promise<MaintenanceJob> {
  const collection = file.name.replace(/\.zip$/i, '');
  const query = new URLSearchParams({ collection, ...(folderId ? { folder_id: folderId } : {}) });
  const res = await fetch(`${BASE()}/identities/import?${query.toString()}`, {
    method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file,
  });
  if (!res.ok) throw await apiError(res, 'Could not start the ZIP import');
  return res.json();
}

/** A run over every user of one phone: Read all, Back up all or Clean all users. */
export interface ReadAllStatus {
  running: boolean;
  operation?: AllOperation | 'read';
  total?: number;
  done?: number;
  current_user?: number | null;
  /** The users in the order they are done. */
  queue?: number[];
  failed?: { user_id: number | null; name: string | null; error: string }[];
  /** Users left alone on purpose, with why (no backup, not read yet, changed since confirming). */
  skipped?: { user_id: number; name: string | null; reason: string }[];
  finished?: number | null;
}

export type AllOperation = 'backup' | 'clean';

export interface AllPlanRow {
  user_id: number;
  user_serial: number | null;
  name: string | null;
  /** The Facebook identity known on the user (its name, or UID), if any. */
  identity: string | null;
  account: { profile_id: string; name: string } | null;
  action: AllOperation | 'skip';
  reason: string | null;
}

export interface AllPlan {
  serial: string;
  operation: AllOperation;
  library_available: boolean;
  users: AllPlanRow[];
}

/** What Back up all or Clean all would do with each Android user of the phone. */
export async function fetchAllPlan(serial: string, operation: AllOperation, onlyMissing = true): Promise<AllPlan> {
  const query = new URLSearchParams({ operation, only_missing: String(onlyMissing) });
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/all-plan?${query.toString()}`);
  if (!res.ok) throw await apiError(res, 'Could not check the users');
  return res.json();
}

/** Starts backing up the chosen users, one after another, in the background. */
export async function startBackupAll(serial: string, userIds: number[]): Promise<ReadAllStatus> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/backup-all`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ user_ids: userIds }),
  });
  if (!res.ok) throw await apiError(res, 'Could not start backing up the users');
  return res.json();
}

/** Starts cleaning the confirmed users, one after another, in the background. */
export async function startCleanAll(serial: string, userIds: number[]): Promise<ReadAllStatus> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/clean-all`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ user_ids: userIds }),
  });
  if (!res.ok) throw await apiError(res, 'Could not start cleaning the users');
  return res.json();
}

export interface RestoreManyStatus {
  running: boolean;
  total?: number;
  done?: number;
  current_user?: number | null;
  /** Each restore in the order it runs. */
  queue?: { user_id: number; backup_id: string }[];
  failed?: { user_id: number | null; backup_id: string | null; error: string }[];
  finished?: number | null;
}
export interface RestoreManyItem {
  backup_id: string; user_id: number; user_serial: number; replace_account: boolean; new_account?: NewAccountRequest | null;
}

/** Starts restoring several Phone Manager backups into users of one phone, one after another, in the background. */
export async function startRestoreMany(serial: string, items: RestoreManyItem[]): Promise<RestoreManyStatus> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/restore-many`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ items }),
  });
  if (!res.ok) throw await apiError(res, 'Could not start the restores');
  return res.json();
}

export async function fetchRestoreMany(serial: string): Promise<RestoreManyStatus> {
  const res = await fetch(`${BASE()}/phones/${encodeURIComponent(serial)}/restore-many`);
  if (!res.ok) throw await apiError(res, 'Could not check the restores');
  return res.json();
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

// --- the Library: one row per Facebook identity (docs/PHONE_LIBRARY_PLAN.md) --------------------------

/** A backup as the Library shows it: an identity's Latest, or an Unidentified one. */
export interface ShownBackup {
  id: string;
  filename: string;
  size: number;
  /** Unix seconds. */
  created: number;
  kind: OwnBackup['kind'];
  phone: string | null;
  phone_label: string | null;
  user_id: number | null;
  user_name: string | null;
  /** Unix seconds when it was found unusable; null when fine. */
  broken: number | null;
  collection: string | null;
  source_filename: string | null;
}

export interface LibraryAttention {
  /** The person's own flag; only they clear it. */
  manual: { at: number; note: string } | null;
  /** The active account's health: what warming, queued posting or Check now found. */
  system: { profile_id: string; reason: string } | null;
  /** For an identity with no account: the reason its last account had. */
  last: { reason: string; at: number | null } | null;
}

export interface LibraryIdentity {
  uid: string;
  name: string | null;
  notes: string;
  source: string;
  created: number;
  updated: number;
  email: string;
  email_confirmed: number | null;
  folder_id: string | null;
  original_backup_id: string | null;
  latest_backup_id: string | null;
  has_password: boolean;
  has_2fa: boolean;
  /** The Latest backup: the only one shown. */
  backup: ShownBackup | null;
  /** Older backups kept on disk but never listed. */
  hidden_copies: number;
  can_use_original: boolean;
  location: 'on_device' | 'unused';
  in_use: OwnBackup['in_use'];
  pages: { page_id: string; name: string }[];
  attention: LibraryAttention;
  flagged: boolean;
}

export interface LibraryListingResult {
  identities: LibraryIdentity[];
  unidentified: (ShownBackup & { folder_id: string | null })[];
  folders: BackupFolder[];
  /** Older backups kept out of sight (neither an Original nor a Latest); absent from older backends. */
  hidden_copies?: { count: number; bytes: number };
}

/** Deletes the hidden copies for good; one a running restore uses is skipped. */
export const deleteHiddenCopies = () => send<{ deleted: number; bytes: number; skipped: number }>(
  '/library/hidden-copies/delete', 'POST', undefined, 'Could not free the space');

export const fetchIdentityLibrary = () => get<LibraryListingResult>('/identities/library', 'Could not load the Library');
export const setIdentityAttention = (uid: string, on: boolean, note?: string) =>
  send<{ uid: string; on: boolean }>(`/identities/${encodeURIComponent(uid)}/attention`, 'PUT', { on, note: note ?? null },
    'Could not change the attention flag');
export const moveIdentities = (uids: string[], folderId: string | null) =>
  send<{ moved: number }>('/identities/move', 'POST', { uids, folder_id: folderId }, 'Could not move the accounts');
export const useOriginalBackup = (uid: string) =>
  send<{ uid: string; original_backup_id: string; latest_backup_id: string }>(
    `/identities/${encodeURIComponent(uid)}/use-original`, 'POST', undefined, 'Could not switch to the original backup');
export const deleteIdentities = (uids: string[]) =>
  send<{ deleted: string[]; backups: number; missing: string[] }>('/identities/delete', 'POST', { uids },
    'Could not delete the accounts');

/** A column the text export can write, in the order the person picks. */
export interface ExportColumn { id: string; label: string }
export const fetchExportColumns = () => get<{ columns: ExportColumn[]; default: string[] }>(
  '/identities/export/columns', 'Could not load the export columns');

/** Without `folder` the file comes back as `content` for the page to save. */
export const exportIdentitiesText = (uids: string[], columns: string[], header: boolean, folder?: string) =>
  send<{ path?: string; content?: string; filename?: string; accounts: number; replaced: number }>(
    '/identities/export/text', 'POST', { uids, columns, header, folder: folder ?? null }, 'Could not export the accounts');

/** A ZIP export being written, followed with fetchLibraryExport. */
export interface LibraryExportRun {
  id: string;
  state: 'running' | 'done' | 'failed';
  folder: string;
  accounts: number;
  done: number;
  total: number;
  current: string | null;
  bytes_done: number;
  bytes_total: number;
  path: string | null;
  backups?: number;
  /** UIDs whose Latest backup had no archive file left. */
  missing: string[];
  error: string | null;
}
export const exportIdentitiesZip = (uids: string[], folder: string) =>
  send<LibraryExportRun>('/identities/export/zip', 'POST', { uids, folder }, 'Could not start the ZIP export');
export const fetchLibraryExport = (id: string) =>
  get<LibraryExportRun>(`/backups/export/${encodeURIComponent(id)}`, 'Could not check the export');
