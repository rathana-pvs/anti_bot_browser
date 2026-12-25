import { AndroidNetwork, Profile } from '../types/profile';
import { AndroidDevice, AndroidUserRow, DeviceListResponse, SetupProgress, SetupStepStatus, SwitchReadiness, TakeOverResult } from '../types/device';
import { API_BASE, apiError, backendWebSocketUrl, fetchPolledJson, lastPolledJson } from './api';

const devicePath = (serial: string) => `${API_BASE}/devices/${encodeURIComponent(serial)}`;

/** The phones as last listed in this window, at once: a fresh list asks every phone and can be slow. */
export function cachedDevices(): DeviceListResponse | undefined {
  return lastPolledJson<DeviceListResponse>(`${API_BASE}/devices`);
}

/** The phones, each with its last health read: a phone is read once after it connects, then only by `readDeviceHealth`. */
export function fetchDevices(): Promise<DeviceListResponse> {
  return fetchPolledJson<DeviceListResponse>(`${API_BASE}/devices`, res => apiError(res, 'Failed to load phones'));
}

/** Reads one phone's battery, storage, root and the rest now, for the phone opened on the Devices screen. */
export async function readDeviceHealth(serial: string): Promise<AndroidDevice> {
  const res = await fetch(`${devicePath(serial)}/health`);
  if (!res.ok) throw await apiError(res, 'Failed to read the phone');
  return res.json();
}

/** A quick scan reads only running users' companion apps; `full` also starts each stopped user to read it. */
export async function scanDevice(serial: string, full = false): Promise<AndroidDevice> {
  const res = await fetch(`${devicePath(serial)}/scan${full ? '?full=true' : ''}`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to scan the phone');
  return res.json();
}

export async function renameDevice(serial: string, label: string): Promise<AndroidDevice> {
  const res = await fetch(devicePath(serial), {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ label }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to rename the phone');
  return res.json();
}

export async function forgetDevice(serial: string): Promise<void> {
  const res = await fetch(devicePath(serial), { method: 'DELETE' });
  if (!res.ok) throw await apiError(res, 'Failed to remove the phone');
}

export async function restartDevice(serial: string): Promise<void> {
  const res = await fetch(`${devicePath(serial)}/restart`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to restart the phone');
}

export interface RunningUsers { current_user: number | null; running: number[] }

/** Which Android users run right now, read live from the phone, and which one is on screen. */
export async function fetchRunningUsers(serial: string): Promise<RunningUsers> {
  const res = await fetch(`${devicePath(serial)}/running-users`);
  if (!res.ok) throw await apiError(res, 'Failed to read which users are running');
  return res.json();
}

export interface StopUsersResult { switched_to_main: boolean; stopped: number[]; failed: { user_id: number; error: string }[] }

/** Stops every user but the main one; the phone first switches to the main user if another is on screen. */
export async function stopAllUsers(serial: string): Promise<StopUsersResult> {
  const res = await fetch(`${devicePath(serial)}/stop-users`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to stop the users');
  return res.json();
}

export async function setDeviceTimezone(serial: string, timezone: string): Promise<{ zone: string | null; auto: boolean | null }> {
  const res = await fetch(`${devicePath(serial)}/timezone`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ timezone }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to set the phone’s time zone');
  return res.json();
}

export interface AccountNetworkStatus {
  state: AndroidNetwork['status'];
  reason: string | null;
  agent: { version: string | null; tunnel_up: boolean | null; proxy: string | null; always_on: boolean | null; lockdown: boolean | null } | null;
}

/** A route-level 404 means the running service predates this screen, not that the phone lacks something. */
async function networkError(res: Response, fallback: string): Promise<Error> {
  const error = await apiError(res, fallback);
  return res.status === 404 && error.message === 'Not Found'
    ? new Error('The app’s background service is older than this screen. Quit and reopen the app, then try again.')
    : error;
}

/** Quick read of the companion app in the account's Android user; nothing is saved. */
export async function fetchAccountNetwork(profileId: string): Promise<AccountNetworkStatus> {
  const res = await fetch(`${API_BASE}/devices/accounts/${encodeURIComponent(profileId)}/network`);
  if (!res.ok) throw await networkError(res, 'Failed to read the phone’s network');
  return res.json();
}

/** Checks from inside the Android user that traffic leaves through the proxy, and saves the result. */
export async function verifyAccountNetwork(profileId: string): Promise<AndroidNetwork> {
  const res = await fetch(`${API_BASE}/devices/accounts/${encodeURIComponent(profileId)}/network/verify`, { method: 'POST' });
  if (!res.ok) throw await networkError(res, 'Failed to verify the phone’s network');
  return res.json();
}

export interface OpenAccountResult {
  ready: boolean;
  reason: string | null;
  stopped_users: number[];
  timezone_set: string | null;
  network: AndroidNetwork | { status: 'no_proxy'; reason: null } | null;
}

/** Shows the account's Android user, matches its proxy timezone and verifies its proxy.
 *  With one account at a time, also stops the phone's other users. Takes up to about two minutes. */
export async function openAccountOnPhone(profileId: string): Promise<OpenAccountResult> {
  const res = await fetch(`${API_BASE}/devices/accounts/${encodeURIComponent(profileId)}/open`, { method: 'POST' });
  if (!res.ok) throw await networkError(res, 'Failed to open the account on the phone');
  return res.json();
}

export async function updateDeviceSettings(serial: string,
  settings: { one_account_at_a_time?: boolean; switch_from_app_only?: boolean; active_hours?: boolean; auto_warming?: boolean }): Promise<AndroidDevice> {
  const res = await fetch(`${devicePath(serial)}/settings`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(settings),
  });
  if (!res.ok) throw await networkError(res, 'Failed to save the phone’s settings');
  return res.json();
}

export async function switchDeviceUser(serial: string, userId: number): Promise<SwitchReadiness> {
  const res = await fetch(`${devicePath(serial)}/switch-user`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ user_id: userId }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to switch Android user');
  return res.json();
}

/** The Android user's Facebook identity is already another account. `canShare`: it is on another device,
 *  so a second account may be made for it, but only on that account's `proxy`. */
export class IdentityTakenError extends Error {
  constructor(message: string, readonly owner: { profile_id: string; name: string },
    readonly proxy: { id: string; label: string } | null, readonly canShare: boolean) {
    super(message);
  }
}

export async function importDeviceUser(serial: string, userId: number, name: string, group: string, proxyId: string | null = null,
  shareIdentity = false): Promise<Profile> {
  const res = await fetch(`${devicePath(serial)}/users/${userId}/import`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, group, proxy_id: proxyId, share_identity: shareIdentity }),
  });
  if (res.status === 409) {
    const payload = await res.clone().json().catch(() => null);
    const detail = payload?.detail;
    if (detail?.code === 'identity_taken') throw new IdentityTakenError(detail.error, detail.owner, detail.proxy, !!detail.can_share);
  }
  if (!res.ok) throw await apiError(res, 'Failed to import the Android user');
  return res.json();
}

export class PhoneProxyUnavailableError extends Error {}

/** Makes a local account from the user's known Facebook identity or existing companion label,
 *  on a free proxy. The caller then starts ordinary account setup. */
export async function setUpPhoneAccount(serial: string, userId: number): Promise<{ profile: Profile; page_id: string | null }> {
  const res = await fetch(`${API_BASE}/phone-manager/phones/${encodeURIComponent(serial)}/users/${userId}/set-up-account`, { method: 'POST' });
  if (res.status === 409) {
    const payload = await res.clone().json().catch(() => null);
    if (payload?.detail?.code === 'phone_proxy_unavailable') throw new PhoneProxyUnavailableError(payload.detail.error);
  }
  if (!res.ok) throw await apiError(res, 'Could not set up the account');
  return res.json();
}

export function deviceLiveUrl(serial: string, userId: number): string {
  return backendWebSocketUrl(`/devices/${encodeURIComponent(serial)}/live`, { user_id: String(userId) });
}

const accountPath = (profileId: string) => `${API_BASE}/devices/accounts/${encodeURIComponent(profileId)}`;

async function post<T>(url: string, body: unknown, fallback: string, method = 'POST'): Promise<T> {
  const res = await fetch(url, {
    method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw await networkError(res, fallback);
  return res.json();
}

/** Creates a new Android user on the phone to hold one account. */
export function createDeviceUser(serial: string, name: string): Promise<AndroidUserRow> {
  return post(`${devicePath(serial)}/users`, { name }, 'Failed to create the Android user');
}

/** Creates this PC's account for an Android user another PC set up, from the phone's details. */
export function adoptDeviceUser(serial: string, userId: number): Promise<Profile> {
  return post(`${devicePath(serial)}/users/${userId}/adopt`, undefined, 'Failed to add the account');
}

export async function fetchAccountSetup(profileId: string): Promise<SetupProgress> {
  const res = await fetch(`${accountPath(profileId)}/setup`);
  if (!res.ok) throw await networkError(res, 'Failed to read the setup');
  return res.json();
}

/** Starts or resumes setup on the phone; it runs in the background. */
export function startAccountSetup(profileId: string): Promise<SetupProgress> {
  return post(`${accountPath(profileId)}/setup`, undefined, 'Failed to start the setup');
}

/** Facebook's first screens (camera roll consent) answered once by taps; nothing is posted. */
export function startFacebookReady(profileId: string): Promise<SetupProgress> {
  return post(`${accountPath(profileId)}/setup/get-ready`, undefined, 'Failed to get Facebook ready');
}

export function confirmAccountLogin(profileId: string): Promise<SetupProgress> {
  return post(`${accountPath(profileId)}/setup/login-done`, undefined, 'Failed to confirm the login');
}

export interface CleanProgress {
  profile_id: string;
  android_user_id: number;
  state: 'running' | 'done' | 'failed';
  reason: string | null;
  steps: { key: string; label: string; status: SetupStepStatus; detail: string | null }[];
  /** Once done; `media_left` counts gallery files the phone did not delete. */
  result: { cleared_apps: string[]; media_left: number } | null;
}

/** Starts clearing every app and the gallery in the account's Android user, then deleting the account
 * on this PC. It runs in the background; the Android user stays on the phone, empty. */
export function startPhoneClean(profileId: string): Promise<CleanProgress> {
  return post(`${accountPath(profileId)}/clean`, undefined, 'Failed to clean the phone user');
}

export async function fetchPhoneClean(profileId: string): Promise<CleanProgress> {
  const res = await fetch(`${accountPath(profileId)}/clean`);
  if (!res.ok) throw await networkError(res, 'Failed to read the clean progress');
  return res.json();
}

/** Gives a phone account another proxy; the phone keeps it only if traffic gets through. */
export function replaceAccountProxy(profileId: string, proxyId: string): Promise<AndroidNetwork> {
  return post(`${accountPath(profileId)}/proxy`, { proxy_id: proxyId }, 'Failed to change the proxy');
}

export function makeDevicePrimary(serial: string, options: { pin?: string; forgotPin?: boolean }): Promise<TakeOverResult> {
  return post(`${devicePath(serial)}/make-primary`, { pin: options.pin ?? null, forgot_pin: Boolean(options.forgotPin) },
    'Failed to make this PC primary');
}

/** Sets the phone's PIN, or clears it with null. */
export function setDevicePin(serial: string, pin: string | null): Promise<{ pin_set: boolean }> {
  return post(`${devicePath(serial)}/pin`, { pin }, 'Failed to save the PIN', 'PUT');
}

/** A photo or video copied by hand into one phone account's gallery (not posting media). */
export interface PhoneFile {
  id: string;
  name: string;
  original_name: string;
  mime: string;
  size_bytes: number;
  album: 'Pictures' | 'Movies';
  copied_at: string;
}

export const PHONE_FILE_TYPES = '.jpg,.jpeg,.png,.mp4';
export const isPhoneFileType = (name: string) => /\.(jpe?g|png|mp4)$/i.test(name);

const accountFilesPath = (profileId: string) => `${API_BASE}/devices/accounts/${encodeURIComponent(profileId)}/files`;

/** The account's copied files, and whether it is on its phone's screen now (null: the phone couldn't be asked). */
export async function fetchPhoneFiles(profileId: string): Promise<{ files: PhoneFile[]; on_screen: boolean | null }> {
  const res = await fetch(accountFilesPath(profileId));
  if (!res.ok) throw await networkError(res, 'Failed to load the files on the phone');
  const body = await res.json();
  return { files: body.files, on_screen: body.on_screen ?? null };
}

export async function copyFileToPhone(profileId: string, file: File): Promise<PhoneFile> {
  const body = new FormData();
  body.append('file', file, file.name);
  const res = await fetch(accountFilesPath(profileId), { method: 'POST', body });
  if (!res.ok) throw await networkError(res, `Failed to copy ${file.name} to the phone`);
  return res.json();
}

/** A file dropped from this computer that the web view handed over by its path only (Linux). */
export async function copyPathToPhone(profileId: string, path: string): Promise<PhoneFile> {
  const res = await fetch(`${accountFilesPath(profileId)}/from-path`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }),
  });
  if (!res.ok) throw await networkError(res, `Failed to copy ${path.split('/').pop()} to the phone`);
  return res.json();
}

/** Local paths of dropped files from the drop's file:// addresses; empty when it has none. */
export function droppedPaths(data: Pick<DataTransfer, 'getData'>): string[] {
  const text = data.getData('text/uri-list') || data.getData('text/plain') || '';
  return text.split(/\r?\n/).map(line => line.trim()).filter(line => line.startsWith('file://'))
    .map(line => { try { return decodeURIComponent(new URL(line).pathname); } catch { return ''; } })
    .filter(Boolean);
}

export async function removePhoneFile(profileId: string, fileId: string): Promise<void> {
  const res = await fetch(`${accountFilesPath(profileId)}/${encodeURIComponent(fileId)}`, { method: 'DELETE' });
  if (!res.ok) throw await networkError(res, 'Failed to remove the file from the phone');
}
