import { fetchPolledJson, lastPolledJson } from './polledJson';
export { fetchPolledJson, lastPolledJson };
import {
  AccountHealth, NetworkIntent, Profile, ProfileCreateRequest, ProfileDefaults, ProfileUpdateRequest, SystemStats,
} from '../types/profile';
import { ProxyItem, ProxySource } from '../types/proxy';
import { BrainActionResponse, BrainCatalogResponse, BrainUploadResponse } from '../types/brain';
import { invoke } from '@tauri-apps/api/core';
import { isDesktopApp } from './desktopEnvironment';
import { withRequestTimeout } from './requestTimeout';

export let BACKEND_BASE = '';
export let API_BASE = '/api';
let backendToken = '';
let authenticatedFetchInstalled = false;

interface ApiSessionInfo {
  baseUrl: string;
  token: string;
}

export async function initializeBackendSession(): Promise<void> {
  if (!isDesktopApp()) return;

  const session = await withRequestTimeout(() => invoke<ApiSessionInfo>('get_api_session'), undefined, 15000,
    'The local service session did not respond within 15 seconds. Try again.');
  BACKEND_BASE = session.baseUrl;
  API_BASE = `${BACKEND_BASE}/api`;
  backendToken = session.token;

  if (authenticatedFetchInstalled) return;
  const nativeFetch = window.fetch.bind(window);
  window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const target = typeof input === 'string'
      ? input
      : input instanceof URL
        ? input.toString()
        : input.url;
    if (!target.startsWith(BACKEND_BASE)) return nativeFetch(input, init);

    const headers = new Headers(input instanceof Request ? input.headers : undefined);
    if (init?.headers) {
      new Headers(init.headers).forEach((value, key) => headers.set(key, value));
    }
    headers.set('X-Manager-Token', backendToken);
    return nativeFetch(input, { ...init, headers });
  };
  authenticatedFetchInstalled = true;
}

export async function probeBackendConnection(signal: AbortSignal): Promise<number> {
  const response = await fetch(`${API_BASE}/system/runtime-version`, { signal, cache: 'no-store' });
  if (response.ok) {
    const data = await response.json();
    return typeof data?.version === 'string' ? response.status : 503;
  }
  return response.status;
}

/** WebSocket URL for a backend API path; WebSockets cannot send the token header, so it rides in the query. */
export function backendWebSocketUrl(path: string, params: Record<string, string> = {}): string {
  const url = new URL(`${API_BASE}${path}`, window.location.href);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  Object.entries(params).forEach(([key, value]) => url.searchParams.set(key, value));
  if (backendToken) url.searchParams.set('access_token', backendToken);
  return url.toString();
}

export function getSharedMediaUrl(filename?: string | null): string {
  if (!filename) return '';
  if (filename.startsWith('http://') || filename.startsWith('https://')) return filename;
  const cleanPath = filename.startsWith('/') ? filename : `/shared_media/${filename}`;
  const url = `${BACKEND_BASE}${cleanPath}`;
  if (!backendToken) return url;
  return `${url}?access_token=${encodeURIComponent(backendToken)}`;
}

export function fetchProfiles(): Promise<Profile[]> {
  return fetchPolledJson<Profile[]>(`${API_BASE}/profiles`, async res => {
    const error = await apiError(res, 'Failed to load accounts');
    return new Error(`${error.message} (HTTP ${res.status})`);
  }, 15000);
}

export async function apiError(res: Response, fallback: string): Promise<Error> {
  try {
    const text = await res.text();
    try {
      const payload = JSON.parse(text);
      const detail =
        typeof payload.detail === 'string'
          ? payload.detail
          : payload.detail?.error || payload.message || payload.error;
      return new Error(detail || fallback);
    } catch {
      return new Error(text && text.length < 200 ? text : `${fallback} (${res.status} ${res.statusText || 'Error'})`);
    }
  } catch {
    return new Error(fallback);
  }
}

export async function fetchProfileGroups(): Promise<string[]> {
  const res = await fetch(`${API_BASE}/profiles/groups`);
  if (!res.ok) throw await apiError(res, 'Failed to fetch profile groups');
  return res.json();
}

export async function fetchAccountHealth(): Promise<{ profiles: Record<string, AccountHealth>; daily_limits: Record<string, number> }> {
  const res = await fetch(`${API_BASE}/profiles/health`);
  if (!res.ok) throw await apiError(res, 'Failed to fetch account health');
  return res.json();
}

export async function renameProfileGroup(name: string, newName: string): Promise<{ name: string; moved: number }> {
  const res = await fetch(`${API_BASE}/profiles/groups/${encodeURIComponent(name)}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: newName }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to rename folder');
  return res.json();
}

export async function deleteProfileGroup(name: string): Promise<{ name: string; unfiled: number }> {
  const res = await fetch(`${API_BASE}/profiles/groups/${encodeURIComponent(name)}`, { method: 'DELETE' });
  if (!res.ok) throw await apiError(res, 'Failed to delete folder');
  return res.json();
}

export async function createProfileGroup(name: string): Promise<{ name: string }> {
  const res = await fetch(`${API_BASE}/profiles/groups`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to create profile group');
  return res.json();
}

export interface TimezoneDetection {
  detected: boolean;
  timezone: string;
  source: 'host' | 'proxy';
  timezone_options: string[];
}

export async function detectNetworkTimezone(network: NetworkIntent): Promise<TimezoneDetection> {
  if (network.mode === 'direct') {
    const defaults = await fetchProfileDefaults();
    return {
      // Older backends cannot distinguish detection from a guessed default.
      // Require confirmation rather than silently trusting that timezone.
      detected: defaults.host_timezone_detected === true,
      timezone: defaults.host_timezone_detected === true
        ? defaults.default_environment.timezone!
        : 'America/Guatemala',
      source: 'host',
      timezone_options: defaults.timezone_options || FALLBACK_TIMEZONE_OPTIONS,
    };
  }
  const res = await fetch(`${API_BASE}/profiles/detect-timezone`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(network),
  });
  if (res.status === 404 || res.status === 405) {
    throw new Error('The running backend does not support proxy timezone detection. Restart the manager to load the updated backend, then try again.');
  }
  if (!res.ok) throw await apiError(res, 'Could not detect timezone');
  return res.json();
}

// Compatibility for a frontend loaded while the previous backend is still running.
const FALLBACK_TIMEZONE_OPTIONS = [
  'America/Guatemala', 'Asia/Phnom_Penh',
  'America/New_York', 'America/Detroit', 'America/Kentucky/Louisville',
  'America/Kentucky/Monticello', 'America/Indiana/Indianapolis',
  'America/Indiana/Vincennes', 'America/Indiana/Winamac', 'America/Indiana/Marengo',
  'America/Indiana/Petersburg', 'America/Indiana/Vevay', 'America/Chicago',
  'America/Indiana/Tell_City', 'America/Indiana/Knox', 'America/Menominee',
  'America/North_Dakota/Center', 'America/North_Dakota/New_Salem',
  'America/North_Dakota/Beulah', 'America/Denver', 'America/Boise', 'America/Phoenix',
  'America/Los_Angeles', 'America/Anchorage', 'America/Juneau', 'America/Sitka',
  'America/Metlakatla', 'America/Yakutat', 'America/Nome', 'America/Adak',
  'Pacific/Honolulu', 'America/Puerto_Rico', 'America/St_Thomas', 'Pacific/Guam',
  'Pacific/Saipan', 'Pacific/Pago_Pago', 'Pacific/Midway', 'Pacific/Wake',
];

export async function fetchProfileDefaults(): Promise<ProfileDefaults> {
  const res = await fetch(`${API_BASE}/profiles/defaults`);
  if (!res.ok) throw await apiError(res, 'Failed to fetch profile defaults');
  return res.json();
}

export async function createProfile(profileData: ProfileCreateRequest): Promise<Profile> {
  const res = await fetch(`${API_BASE}/profiles`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(profileData),
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to create profile');
  }
  return res.json();
}

export async function updateProfile(
  profileId: string,
  updates: ProfileUpdateRequest
): Promise<Profile> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(updates),
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to update profile');
  }
  return res.json();
}

/** Moves accounts to a folder ('' takes them out of theirs) in one request; phones take it in the background. */
export async function moveProfilesToFolder(profileIds: string[], group: string): Promise<{ moved: string[]; group: string }> {
  const res = await fetch(`${API_BASE}/profiles/move-to-folder`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ profile_ids: profileIds, group }),
  });
  if (!res.ok) {
    throw await apiError(res, 'Couldn’t move these accounts.');
  }
  return res.json();
}

/** Puts an account on hold: nothing automatic runs on it until released. */
export async function holdProfile(profileId: string, note: string): Promise<Profile> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}/hold`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ note }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to put the account on hold');
  return res.json();
}

/** Check now: one short read-only visit that confirms a fixed account. */
export async function checkProfile(profileId: string): Promise<{ execution_id: string; status: string; created: boolean }> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}/check`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to start the check');
  return res.json();
}

export async function releaseProfileHold(profileId: string): Promise<Profile> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}/release`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to release the hold');
  return res.json();
}

/** "I fixed it on the phone": clears a phone account's Facebook check from its stage; nothing is checked. */
export async function clearPhoneAttention(profileId: string): Promise<Profile> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}/attention-cleared`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Couldn’t clear the flag');
  return res.json();
}

/** Stop was refused because the account is in the middle of a job; `job` says which, e.g. "a warm-up". */
export class AccountBusyError extends Error {
  constructor(message: string, readonly job: string) { super(message); }
}

export async function executeProfileAction(
  profileId: string,
  action: 'start' | 'stop' | 'pause' | 'unpause',
  options: { force?: boolean } = {},
): Promise<{ success: boolean; message: string }> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}/action`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(options.force ? { action, force: true } : { action }),
  });
  if (res.status === 409) {
    const detail = await res.clone().json().then(body => body?.detail, () => null);
    if (detail?.code === 'account_busy') throw new AccountBusyError(detail.error, detail.job);
  }
  if (!res.ok) {
    throw await apiError(res, `Failed to ${action} profile`);
  }
  return res.json();
}

export async function pasteToProfile(
  profileId: string,
  text: string,
  mode: 'both' | 'type' | 'clipboard' | 'paste' = 'paste'
): Promise<{ success: boolean; message: string }> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}/paste`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, mode }),
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to send text to profile');
  }
  return res.json();
}

export async function deleteProfile(
  profileId: string,
  deleteData: boolean = false
): Promise<{ success: boolean }> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}?deleteData=${deleteData}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error('Failed to delete profile');
  return res.json();
}

export interface AccountExportResult {
  /** Where the desktop app saved the file, or the name a browser downloaded it under. */
  location: string;
  onHold: boolean;
}

/** Saves a stopped PC account as one file to import on another PC. */
export async function exportAccount(profileId: string, options: { hold: boolean }): Promise<AccountExportResult> {
  const desktop = isDesktopApp();
  const res = await fetch(`${API_BASE}/profiles/${encodeURIComponent(profileId)}/export`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ hold: options.hold, save_to_downloads: desktop }),
  });
  if (!res.ok) throw await apiError(res, 'Couldn’t export this account');
  if (desktop) {
    const saved = await res.json() as { path: string; on_hold: boolean };
    return { location: saved.path, onHold: saved.on_hold };
  }
  const disposition = res.headers.get('Content-Disposition') || '';
  const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || `${profileId}.abprofile`;
  const url = URL.createObjectURL(await res.blob());
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
  return { location: filename, onHold: options.hold };
}

/** Creates a new account on this PC from a file exported on another PC. */
export async function importAccount(file: File): Promise<Profile> {
  const body = new FormData();
  body.append('file', file);
  const res = await fetch(`${API_BASE}/profiles/import`, { method: 'POST', body });
  if (!res.ok) throw await apiError(res, 'Couldn’t import this account');
  return res.json();
}

export async function fetchSystemStats(): Promise<SystemStats> {
  const res = await fetch(`${API_BASE}/system/stats`);
  if (!res.ok) throw new Error('Failed to fetch system stats');
  return res.json();
}

// Workflow Brain API Functions
export async function fetchBrains(): Promise<BrainCatalogResponse> {
  const res = await fetch(`${API_BASE}/brains`);
  if (!res.ok) throw new Error('Failed to fetch workflow Brains');
  return res.json();
}

export async function validateBrain(brainId: string, version?: string): Promise<BrainActionResponse> {
  const res = await fetch(`${API_BASE}/brains/${encodeURIComponent(brainId)}/validate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ version }),
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.error || 'Brain validation failed');
  }
  return res.json();
}

export async function activateBrain(brainId: string, version: string): Promise<BrainActionResponse> {
  const res = await fetch(`${API_BASE}/brains/${encodeURIComponent(brainId)}/activate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ version }),
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.error || 'Brain activation failed');
  }
  return res.json();
}

export async function rollbackBrain(brainId: string): Promise<BrainActionResponse> {
  const res = await fetch(`${API_BASE}/brains/${encodeURIComponent(brainId)}/rollback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.error || 'Brain rollback failed');
  }
  return res.json();
}

export async function uploadBrainPackage(file: File, activate = false): Promise<BrainUploadResponse> {
  const body = new FormData();
  body.append('package', file);
  body.append('activate', String(activate));
  const res = await fetch(`${API_BASE}/brains/upload`, {
    method: 'POST',
    body,
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.error || 'Brain package upload failed');
  }
  return res.json();
}

// Proxy API Functions
export async function fetchProxies(): Promise<ProxyItem[]> {
  const res = await fetch(`${API_BASE}/proxies`);
  if (!res.ok) throw new Error('Failed to fetch proxies');
  return res.json();
}

/** Sets how many accounts one proxy may serve (1 = every account on its own proxy). */
export async function updateAccountsPerProxy(accountsPerProxy: number): Promise<{ accounts_per_proxy: number }> {
  const res = await fetch(`${API_BASE}/proxies/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ accounts_per_proxy: accountsPerProxy }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to save accounts per proxy');
  return res.json();
}

export interface ProxyChoice {
  id: string; host: string; port: number; username: string; type: string; group?: string;
  country?: string | null; country_code?: string | null; region?: string | null; city?: string | null; timezone?: string | null;
  geo_source?: string; latency_ms: number | null; reachable?: boolean | null; rating?: import('../types/proxy').ProxyRating;
  replaced_by?: string | null; replaced_by_address?: string | null; replaced_from?: string | null; accounts: number;
  account_limit?: number; source_id?: string; source_name?: string;
  central_name?: string | null; central_city?: string | null; central_down?: boolean | null;
  travel_hours?: number; rest_hours?: number; suggested?: boolean; same_country?: boolean; same_source?: boolean;
}

export interface ProxyChangeOptions {
  profile_id: string;
  phone: boolean;
  /** Set while the account runs: the change is refused until it stops. */
  running_reason: string | null;
  current: ProxyChoice | null;
  current_network: { mode: string; host: string | null; port: number | null };
  last_active: string | null;
  options: ProxyChoice[];
}

export async function fetchProxyChangeOptions(profileId: string): Promise<ProxyChangeOptions> {
  const res = await fetch(`${API_BASE}/profiles/${encodeURIComponent(profileId)}/proxy-change`);
  if (!res.ok) throw await apiError(res, 'Could not read the proxy choices');
  return res.json();
}

/** Moves the account to another proxy already in the pool. Refused while the account runs. */
export async function changeAccountProxy(profileId: string, proxyId: string): Promise<ProxyChangeOptions> {
  const res = await fetch(`${API_BASE}/profiles/${encodeURIComponent(profileId)}/proxy-change`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy_id: proxyId }),
  });
  if (!res.ok) throw await apiError(res, 'Could not change the proxy');
  return res.json();
}

export interface ProxySettings {
  accounts_per_proxy: number;
}

export async function fetchProxySettings(): Promise<ProxySettings> {
  const res = await fetch(`${API_BASE}/proxies/settings`);
  if (!res.ok) throw await apiError(res, 'Could not read proxy settings');
  return res.json();
}

export interface ProxySourceInput {
  name?: string;
  provider?: import('../types/proxy').ProxyProvider;
  protocol?: import('../types/proxy').ProxyProtocol;
  accounts_per_proxy?: number | null;
  use_on?: import('../types/proxy').ProxyUse;
  /** Checked with the provider before it is saved. On an update, leave it out to keep the saved key, or send "" to remove it. */
  api_key?: string;
}

export async function fetchProxySources(): Promise<ProxySource[]> {
  const res = await fetch(`${API_BASE}/proxies/sources`);
  if (!res.ok) throw await apiError(res, 'Could not read the proxy sources');
  return res.json();
}

export async function createProxySource(input: ProxySourceInput): Promise<ProxySource> {
  const res = await fetch(`${API_BASE}/proxies/sources`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input),
  });
  if (!res.ok) throw await apiError(res, 'Could not add the proxy source');
  return res.json();
}

export async function updateProxySource(id: string, input: ProxySourceInput): Promise<ProxySource> {
  const res = await fetch(`${API_BASE}/proxies/sources/${encodeURIComponent(id)}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input),
  });
  if (!res.ok) throw await apiError(res, 'Could not save the proxy source');
  return res.json();
}

export async function deleteProxySource(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/proxies/sources/${encodeURIComponent(id)}`, { method: 'DELETE' });
  if (!res.ok) throw await apiError(res, 'Could not delete the proxy source');
}

/** This billing period's bandwidth for a Webshare source (bytes; limits in decimal GB). */
export interface SourceUsage {
  source_id: string;
  used_bytes: number;
  /** null: the plan has no bandwidth limit. */
  limit_bytes: number | null;
  /** At this period's pace so far; null in its first hours. */
  projected_bytes: number | null;
  requests: number;
  failed: number;
  period_start: string;
  period_end: string;
  throttled: boolean;
  hourly: { t: string; bytes: number; requests: number; failed: number }[];
  updated_at: string;
  /** How far per-proxy usage has been counted; null before its first run. */
  proxy_sync: { synced_until: string; last_error: string | null } | null;
}

export async function fetchSourceUsage(id: string, refresh = false): Promise<SourceUsage> {
  const res = await fetch(`${API_BASE}/proxies/sources/${encodeURIComponent(id)}/usage${refresh ? '?refresh=true' : ''}`);
  if (!res.ok) throw await apiError(res, 'Could not read usage from Webshare');
  return res.json();
}

export interface ProxyUsage { bytes: number; requests: number; failed: number; /** Some hour had too many requests to count them all. */ partial: boolean }

export interface ProxiesUsage {
  days: number;
  since: string;
  /** Keyed by proxy IP. */
  by_address: Record<string, ProxyUsage>;
  synced: Record<string, { synced_until: string; last_error: string | null }>;
}

export async function fetchProxiesUsage(days: number): Promise<ProxiesUsage> {
  const res = await fetch(`${API_BASE}/proxies/usage?days=${days}`);
  if (!res.ok) throw await apiError(res, 'Could not read proxy usage');
  return res.json();
}

export interface WebshareReplaceResult {
  proxy_id: string;
  old?: string;
  new?: string;
  new_id?: string;
  country_code?: string | null;
  /** Accounts still on the old proxy, now marked replaced. */
  accounts?: string[];
  /** Webshare had already swapped this IP; only the pool was caught up. */
  already_replaced?: boolean;
  /** Replace and move: the accounts now on the new proxy, and those that stayed on the old one. */
  moved?: string[];
  move_failed?: { profile_id: string; name: string; error: string }[];
  /** Move to Available: where each account went. */
  moved_to?: { profile_id: string; name: string; proxy_id: string; address: string }[];
  error: string | null;
}

export interface WebshareReplaceRun {
  state: 'idle' | 'running' | 'finished';
  run_id?: string;
  /** 'webshare': IPs replaced at Webshare · 'available': accounts moved to other pool proxies. */
  kind?: 'webshare' | 'available';
  total?: number;
  done?: number;
  running_id?: string | null;
  results?: WebshareReplaceResult[];
}

/** Asks Webshare for a new IP in the same country for each proxy. With `moveAccounts`, each proxy's
 * accounts are stopped first and moved to the new proxy afterwards; otherwise they stay on the old IP. */
export async function startWebshareReplace(proxyIds: string[], moveAccounts = false): Promise<WebshareReplaceRun> {
  const res = await fetch(`${API_BASE}/proxies/webshare/replace`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy_ids: proxyIds, move_accounts: moveAccounts }),
  });
  if (!res.ok) throw await apiError(res, 'Could not start the Webshare replacement');
  return res.json();
}

/** Stops the accounts on each proxy and moves them to other pool proxies with room. Nothing is replaced. */
export async function startMoveToAvailable(proxyIds: string[]): Promise<WebshareReplaceRun> {
  const res = await fetch(`${API_BASE}/proxies/move-to-available`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy_ids: proxyIds }),
  });
  if (!res.ok) throw await apiError(res, 'Could not move the accounts');
  return res.json();
}

export async function fetchWebshareReplace(): Promise<WebshareReplaceRun> {
  const res = await fetch(`${API_BASE}/proxies/webshare/replace`);
  if (!res.ok) throw await apiError(res, 'Could not read the Webshare replacement');
  return res.json();
}

export interface ProxyImportResult { added: number; skipped: number; total: number; status_checked: number; online: number; offline: number; geo_checked: number; geo_failed: number }

/** A proxy the source's Webshare account lists that sits in another source; `reason` when it can't move. */
export interface ProxyElsewhere { id: string; host: string; port: number; from_source_id: string; from_source: string; accounts: number; reason?: string }

export type ProxySyncResult = ProxyImportResult & {
  listed: number; not_in_webshare: number; in_other_sources: ProxyElsewhere[]; kept_elsewhere: ProxyElsewhere[];
};

/** Adds the source's Webshare proxies that aren't in the pool yet; those in other sources are only reported. */
export async function syncProxySource(id: string): Promise<ProxySyncResult> {
  const res = await fetch(`${API_BASE}/proxies/sources/${encodeURIComponent(id)}/sync`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not sync from Webshare');
  return res.json();
}

/** What syncing a central server source did: leases the server ended here, and active ones added back. */
export type CentralSyncResult = Omit<ProxyImportResult, 'skipped' | 'total'> & { active: number; ended: number; restored: number };

export async function syncCentralSource(id: string): Promise<CentralSyncResult> {
  const res = await fetch(`${API_BASE}/proxies/sources/${encodeURIComponent(id)}/sync`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not sync with the central server');
  return res.json();
}

export type CentralLeaseResult = Omit<ProxyImportResult, 'skipped' | 'total'> & {
  requested: number; stopped: string | null;
  /** The new pool entries. */
  added_ids: string[];
  /** Picked names this source already has: they need no second lease. */
  already?: string[];
};

/** What to lease: `count` free names in `city` (auto mode), the picked `names`, or (servers without names) `count` of any `country`. */
export type CentralLeaseRequest = { count?: number; city?: string; names?: string[]; country?: string };

/** Leases new proxies from the central server into this source. Keeps what came if the server runs out; never another city. */
export async function leaseCentralProxies(id: string, request: CentralLeaseRequest): Promise<CentralLeaseResult> {
  const res = await fetch(`${API_BASE}/proxies/sources/${encodeURIComponent(id)}/lease`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  });
  if (!res.ok) throw await apiError(res, 'Could not get proxies from the central server');
  return res.json();
}

export type DecodoPortsRequest = { host: string; port_from: number; port_to: number; username: string; password: string };
export type DecodoPortsResult = ProxyImportResult & { requested: number; added_ids: string[] };

/** Adds one proxy per port of a Decodo ISP endpoint to a Decodo source. The login is checked through the first new port first. */
export async function addDecodoPorts(id: string, request: DecodoPortsRequest): Promise<DecodoPortsResult> {
  const res = await fetch(`${API_BASE}/proxies/sources/${encodeURIComponent(id)}/decodo-ports`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request),
  });
  if (!res.ok) throw await apiError(res, 'Could not add the Decodo ports');
  return res.json();
}

/** Cities where the central server has named proxies, and how many this user could take now. `named` is false for an older server without names. */
export async function fetchCentralCities(): Promise<{ named: boolean; cities: { city: string; free: number }[] }> {
  const res = await fetch(`${API_BASE}/central/cities`);
  if (!res.ok) throw await apiError(res, 'Could not load cities from the central server');
  return res.json();
}

/** Names this user could take now in a city, and the ones they hold. Never an IP. */
export async function fetchCentralNames(city: string): Promise<{ name: string; city: string; yours: boolean; down: boolean }[]> {
  const res = await fetch(`${API_BASE}/central/names?city=${encodeURIComponent(city)}`);
  if (!res.ok) throw await apiError(res, 'Could not load names from the central server');
  return res.json();
}

/** This PC's link to the central server. The device token never reaches the page, except through fetchCentralGemini. */
export interface CentralStatus {
  connected: boolean;
  url: string;
  user: { id: number; name: string } | null;
  device: { id: number; name: string } | null;
  /** Set when the saved link no longer works, e.g. the server removed this device. */
  error: string | null;
  /** The last report this app sent since it started; null before the first. */
  last_report: CentralReport | null;
}

/** What one report to the server held: accounts on its proxies, their phones, and leases in this PC's pool. */
export interface CentralReport {
  at: number;
  ok: boolean;
  error: string | null;
  accounts: number;
  phones: number;
  leases: number;
}

/** Sends this PC's report to the central server now, instead of waiting for the next 5-minute one. */
export async function reportCentralNow(): Promise<CentralReport> {
  const res = await fetch(`${API_BASE}/central/report`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not send the report to the central server');
  return res.json();
}

export async function fetchCentralStatus(): Promise<CentralStatus> {
  const res = await fetch(`${API_BASE}/central`);
  if (!res.ok) throw await apiError(res, 'Could not read the central server link');
  return res.json();
}

export async function connectCentral(url: string, code: string, name?: string): Promise<CentralStatus> {
  const res = await fetch(`${API_BASE}/central/connect`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url, code, ...(name ? { name } : {}) }),
  });
  if (!res.ok) throw await apiError(res, 'Could not connect to the central server');
  return res.json();
}

export async function disconnectCentral(): Promise<CentralStatus> {
  const res = await fetch(`${API_BASE}/central/disconnect`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not disconnect');
  return res.json();
}

/** The server address and this PC's device token, to send Gemini calls through the server. */
export async function fetchCentralGemini(): Promise<{ base_url: string; token: string }> {
  const res = await fetch(`${API_BASE}/central/gemini`);
  if (!res.ok) throw await apiError(res, 'Could not read the central server login');
  return res.json();
}

/** Moves proxies into this Webshare source. Only their source changes: accounts keep them, nothing is replaced. */
export async function moveProxiesIntoSource(id: string, proxyIds: string[]): Promise<{ moved: number; kept: ProxyElsewhere[]; not_movable: number }> {
  const res = await fetch(`${API_BASE}/proxies/sources/${encodeURIComponent(id)}/move-proxies`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy_ids: proxyIds }),
  });
  if (!res.ok) throw await apiError(res, 'Could not move the proxies');
  return res.json();
}

export async function importProxies(text: string, sourceId: string): Promise<{ added: number; skipped: number; total: number; status_checked: number; online: number; offline: number; geo_checked: number; geo_failed: number }> {
  const res = await fetch(`${API_BASE}/proxies/import`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, source_id: sourceId }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to import proxies');
  return res.json();
}

export async function checkProxyGeography(proxyId: string): Promise<ProxyItem> {
  const res = await fetch(`${API_BASE}/proxies/${proxyId}/geo-check`, { method: 'POST' });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.detail || 'Failed to check proxy location');
  }
  return res.json();
}

export async function checkAllProxyGeographies(): Promise<{ checked: number; failed: number }> {
  const res = await fetch(`${API_BASE}/proxies/geo-check-all`, { method: 'POST' });
  if (!res.ok) throw new Error('Failed to check proxy locations');
  return res.json();
}

export interface ProxyRefreshResult {
  total: number;
  online: number;
  offline: number;
  geo_checked: number;
  geo_failed: number;
}

export async function refreshProxyStatuses(): Promise<ProxyRefreshResult> {
  const res = await fetch(`${API_BASE}/proxies/refresh-status`, { method: 'POST' });
  if (!res.ok) throw new Error('Failed to refresh proxy status');
  return res.json();
}

export async function testProxyPing(proxyId: string): Promise<ProxyItem> {
  const res = await fetch(`${API_BASE}/proxies/${proxyId}/test`, {
    method: 'POST',
  });
  if (!res.ok) throw new Error('Failed to test proxy');
  return res.json();
}

export interface ProxyLatencyResult {
  success: boolean;
  latency_ms: number | null;
  last_checked: string;
  error?: string;
}

export interface FacebookResponseResult {
  success: boolean;
  response_ms: number | null;
  http_status: number | null;
  last_checked: string;
  error?: string | null;
}

export interface ProxySpeedResult {
  success: boolean;
  mbps: number | null;
  bytes: number;
  provider: string;
  last_checked: string;
  error?: string | null;
}

export interface NetworkSpeedResult {
  session_only?: boolean;
  latency: { success: boolean; latency_ms: number | null; error?: string };
  download: Omit<ProxySpeedResult, 'last_checked'>;
  upload: Omit<ProxySpeedResult, 'last_checked'>;
  last_checked: string;
}

export async function fetchProxyGroups(): Promise<string[]> {
  const res = await fetch(`${API_BASE}/proxies/groups`);
  if (!res.ok) throw await apiError(res, 'Failed to load proxy folders');
  return res.json();
}

export async function createProxyGroup(name: string): Promise<void> {
  const res = await fetch(`${API_BASE}/proxies/groups`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to create proxy folder');
}

export async function renameProxyGroup(name: string, replacement: string): Promise<void> {
  const res = await fetch(`${API_BASE}/proxies/groups/${encodeURIComponent(name)}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: replacement }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to rename proxy folder');
}

export async function deleteProxyGroup(name: string): Promise<void> {
  const res = await fetch(`${API_BASE}/proxies/groups/${encodeURIComponent(name)}`, { method: 'DELETE' });
  if (!res.ok) throw await apiError(res, 'Failed to delete proxy folder');
}

export async function setProxyGroup(proxyIds: string[], group: string): Promise<void> {
  const res = await fetch(`${API_BASE}/proxies/set-group`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy_ids: proxyIds, group }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to move proxies');
}

export interface ProxyCheckRun {
  state: 'idle' | 'running' | 'done' | 'stopped';
  run_id?: string;
  started_at?: string;
  finished_at?: string | null;
  total?: number;
  done?: number;
  at_once?: number;
  running_ids?: string[];
  skipped?: number;
  grades?: Record<import('../types/proxy').ProxyGrade, number>;
  baseline?: { download_mbps: number | null; upload_mbps: number | null; checked_at: string } | null;
  error?: string | null;
}

/** Starts a check of the given proxies (all when none), several at once. `force` also checks those checked in the last 24 h. */
export async function startProxyCheck(proxyIds?: string[], force = false): Promise<ProxyCheckRun> {
  const res = await fetch(`${API_BASE}/proxies/check`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy_ids: proxyIds?.length ? proxyIds : null, force }),
  });
  if (!res.ok) throw await apiError(res, 'Could not start the proxy check');
  return res.json();
}

export async function fetchProxyCheck(): Promise<ProxyCheckRun> {
  const res = await fetch(`${API_BASE}/proxies/check`);
  if (!res.ok) throw await apiError(res, 'Could not read the proxy check');
  return res.json();
}

export async function stopProxyCheck(): Promise<ProxyCheckRun> {
  const res = await fetch(`${API_BASE}/proxies/check/stop`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not stop the proxy check');
  return res.json();
}

export async function testSavedProxySpeed(proxyId: string): Promise<NetworkSpeedResult> {
  const res = await fetch(`${API_BASE}/proxies/${encodeURIComponent(proxyId)}/speed-test`, { method: 'POST' });
  const detail = (res.status === 404 || res.status === 405)
    ? (await res.clone().json().catch(() => null))?.detail : undefined;
  // Older running backends can measure a pool proxy but cannot persist its result.
  if ((res.status === 404 && detail === 'Not Found') || res.status === 405) {
    return { ...await testNetworkSpeed({ mode: 'pool', proxy_id: proxyId }), session_only: true };
  }
  if (!res.ok) throw await apiError(res, 'Failed to test proxy speed');
  return res.json();
}

export async function testNetworkSpeed(network: NetworkIntent): Promise<NetworkSpeedResult> {
  const res = await fetch(`${API_BASE}/proxies/speed-test`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(network),
  });
  const missingEndpoint = res.status === 404
    && (await res.clone().json().catch(() => null))?.detail === 'Not Found';
  if (missingEndpoint || res.status === 405) {
    throw new Error('The running backend does not support speed tests before IP assignment. Restart the backend (or the independent worker service), then reopen the manager to load the updated backend.');
  }
  if (!res.ok) throw await apiError(res, 'Failed to test proxy speed');
  return res.json();
}

export async function checkProfileProxySpeed(profileId: string, direction: 'download' | 'upload'): Promise<ProxySpeedResult> {
  const res = await fetch(`${API_BASE}/profiles/${encodeURIComponent(profileId)}/proxy-speed?direction=${direction}`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to check proxy speed');
  return res.json();
}

export async function checkProfileFacebookResponse(profileId: string): Promise<FacebookResponseResult> {
  const res = await fetch(`${API_BASE}/profiles/${encodeURIComponent(profileId)}/facebook-response`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to check Facebook response');
  return res.json();
}

export async function checkProfileProxyLatency(profileId: string): Promise<ProxyLatencyResult> {
  const res = await fetch(`${API_BASE}/profiles/${encodeURIComponent(profileId)}/proxy-latency`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to check proxy latency');
  return res.json();
}

export async function deleteProxy(proxyId: string): Promise<{ success: boolean }> {
  const res = await fetch(`${API_BASE}/proxies/${proxyId}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw await apiError(res, 'Failed to delete proxy');
  return res.json();
}

export interface ProxyDeletionResult {
  deleted_ids: string[];
  blocked_ids: string[];
  missing_ids: string[];
  /** Deleted central server proxies, given back to the server. */
  leases_returned?: { returned: number; failed: string[] };
}

export async function deleteSelectedProxies(proxyIds: string[]): Promise<ProxyDeletionResult> {
  const res = await fetch(`${API_BASE}/proxies/delete-selected`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy_ids: proxyIds }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to delete selected proxies');
  return res.json();
}

/** Has the browser download the text as a file. */
export function downloadText(contents: string, filename: string, type = 'text/plain'): void {
  const url = URL.createObjectURL(new Blob([contents], { type }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/** Saves the text to Downloads and returns where it went. */
export async function saveProxyList(contents: string): Promise<string> {
  if (isDesktopApp()) return invoke<string>('save_proxy_list', { contents });
  const filename = 'selected_proxies.txt';
  const url = URL.createObjectURL(new Blob([contents], { type: 'text/plain' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
  return filename;
}

// Automation API Functions
export async function runAutomation(
  params: import('../types/automation').RunAutomationParams
): Promise<{ success: boolean; message: string; state: import('../types/automation').AutomationTaskState }> {
  const res = await fetch(`${API_BASE}/automation/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to start automation');
  }
  return res.json();
}

export async function fetchAutomationStatus(
  profileId: string
): Promise<import('../types/automation').AutomationTaskState> {
  const res = await fetch(`${API_BASE}/automation/status/${profileId}`);
  if (!res.ok) throw new Error('Failed to fetch automation status');
  return res.json();
}

export async function stopAutomation(
  profileId: string
): Promise<{ success: boolean; message: string }> {
  const res = await fetch(`${API_BASE}/automation/stop/${profileId}`, {
    method: 'POST',
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to stop automation');
  }
  return res.json();
}

export async function fetchAutomationTasks(): Promise<
  Record<string, import('../types/automation').AutomationTaskState>
> {
  const res = await fetch(`${API_BASE}/automation/tasks`);
  if (!res.ok) throw new Error('Failed to fetch automation tasks');
  return res.json();
}

// Queue & Batch API Functions

/**
 * The queue list. `finishedDays` keeps only that many days of finished history (0: none);
 * jobs that are waiting, running or need the user always come back. Omit it for everything.
 */
export function fetchQueue(finishedDays?: number): Promise<import('../types/automation').QueueDataResponse> {
  const url = finishedDays === undefined ? `${API_BASE}/queue` : `${API_BASE}/queue?finished_days=${finishedDays}`;
  return fetchPolledJson(url, () => new Error('Failed to fetch queue'));
}

/** One queue item's logs and telemetry; the queue list leaves them out. */
export async function fetchExecutionDetails(executionId: string): Promise<{ execution_id: string; logs: string[] | null; telemetry: Record<string, unknown> | null; preparation_telemetry: Record<string, unknown> | null; stage_history?: import('../types/automation').QueueExecutionItem['stage_history'] }> {
  const res = await fetch(`${API_BASE}/queue/execution/${encodeURIComponent(executionId)}/details`);
  if (!res.ok) throw new Error('Failed to fetch item details');
  return res.json();
}

/** Stops one job that is warming up (a warm-up, or a post before it posts) and cancels it. */
export async function stopExecutionWarming(executionId: string): Promise<{ success: boolean; message: string }> {
  const res = await fetch(`${API_BASE}/queue/execution/${encodeURIComponent(executionId)}/stop-warming`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not stop the warm-up');
  return res.json();
}

export async function cancelAllQueuePosts(batchId?: string): Promise<{ success: boolean; cancelled: number; message: string }> {
  const endpoint = batchId === undefined ? '/queue/cancel-all' : `/queue/batch/${encodeURIComponent(batchId)}/cancel`;
  const res = await fetch(`${API_BASE}${endpoint}`, { method: 'POST' });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.detail || 'Could not stop and cancel the posting schedule');
  }
  return res.json();
}

export interface SupportBundleOptions {
  executionId?: string;
  batchId?: string;
  description?: string;
  includeEvidence?: boolean;
  includeContent?: boolean;
}

export async function downloadSupportBundle(options: SupportBundleOptions = {}): Promise<string> {
  const endpoint = options.executionId
    ? `${API_BASE}/support/execution/${encodeURIComponent(options.executionId)}`
    : options.batchId ? `${API_BASE}/support/batch/${encodeURIComponent(options.batchId)}`
    : `${API_BASE}/support/export`;
  const res = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      description: options.description || '',
      include_evidence: options.includeEvidence === true,
      include_content: options.includeContent === true,
    }),
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.detail || error.error || 'Failed to create support bundle');
  }

  const disposition = res.headers.get('Content-Disposition') || '';
  const filenameMatch = disposition.match(/filename="?([^";]+)"?/i);
  const filename = filenameMatch?.[1] || 'automat_fb_support.zip';
  const blob = await res.blob();
  if (isDesktopApp()) {
    const bytes = Array.from(new Uint8Array(await blob.arrayBuffer()));
    return invoke<string>('save_support_bundle', { filename, bytes });
  }
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
  return filename;
}

export async function fetchResourceMode(): Promise<import('../types/automation').ResourceModeSettings> {
  const res = await fetch(`${API_BASE}/settings/resource-mode`);
  if (!res.ok) throw new Error('Failed to fetch resource mode');
  return res.json();
}

export async function updateOcrEngine(
  engine: import('../types/automation').OcrEngine
): Promise<import('../types/automation').ResourceModeSettings> {
  const res = await fetch(`${API_BASE}/settings/ocr-engine`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ engine }),
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.detail || error.error || 'Failed to update OCR engine');
  }
  return res.json();
}

export async function updateResourceMode(
  mode: import('../types/automation').ResourceMode
): Promise<import('../types/automation').ResourceModeSettings> {
  const res = await fetch(`${API_BASE}/settings/resource-mode`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode }),
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.detail || error.error || 'Failed to update resource mode');
  }
  return res.json();
}

export async function updateAdaptiveLimits(
  limits: import('../types/automation').AdaptiveLimitsUpdate
): Promise<import('../types/automation').ResourceModeSettings> {
  const res = await fetch(`${API_BASE}/settings/resource-mode`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(limits),
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.detail || error.error || 'Failed to update automatic resource limits');
  }
  return res.json();
}

export async function createBatch(
  params: import('../types/automation').CreateBatchParams
): Promise<{ success: boolean; batch_id: string; total_executions: number; batch: import('../types/automation').DailyBatch }> {
  const res = await fetch(`${API_BASE}/queue/batch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to create batch');
  }
  return res.json();
}

export type BatchTiming = 'now' | 'auto' | 'exact';

export interface SchedulePreviewAccount {
  profile_id: string;
  name: string;
  timezone: string | null;
  awake_hours: [number, number] | null;
  awake_at_start: boolean;
  awake_at_end: boolean;
  /** Follow active hours: the times the plan would pick for this account's posts. */
  planned_at?: string[];
  error?: string;
}

export interface PostingPlanSettings {
  min_gap_hours: number;
  max_gap_hours: number;
  max_posts_per_day: number;
}

export interface SchedulePreview {
  timing: BatchTiming | null;
  plan_seed: number;
  plan: PostingPlanSettings;
  start_at: string;
  end_at: string;
  accounts: SchedulePreviewAccount[];
}

/** What the chosen timing means for each account, before the batch is made. */
export async function fetchSchedulePreview(
  profileIds: string[],
  scheduleWindow: { timing: BatchTiming; start_at?: string; spread_minutes?: number },
  postsPerAccount = 1,
  excludeBatchId?: string,
): Promise<SchedulePreview> {
  const res = await fetch(`${API_BASE}/queue/schedule-preview`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ profile_ids: profileIds, posts_per_account: postsPerAccount, schedule_window: scheduleWindow,
      ...(excludeBatchId ? { exclude_batch_id: excludeBatchId } : {}) }),
  });
  if (!res.ok) throw await apiError(res, 'Could not check the start time');
  return res.json();
}

export interface BatchEditInfo {
  batch: import('../types/automation').DailyBatch;
  total: number;
  changeable: number;
  changeable_ids: string[];
  /** Why a post's content can't be edited, by post id (null when it can). */
  content_locked: Record<string, string | null>;
}

export interface BatchPostChange {
  post_id: string;
  base_caption?: string;
  first_comment?: string;
  media_file?: string;
  ai_spin?: boolean;
}

export interface BatchChanges {
  name?: string;
  batch_iteration_delay_seconds?: number;
  session_preparation_mode?: 'off' | 'brief' | 'extended';
  posts?: BatchPostChange[];
  schedule_window?: { timing: BatchTiming; start_at?: string; spread_minutes?: number; plan_seed?: number };
  /** The changeable jobs the form showed, so the answer can name any that started meanwhile. */
  expected_ids?: string[];
}

export interface BatchEditResult {
  success: boolean;
  changes: string[];
  jobs_changed: number;
  started_while_editing: { execution_id: string; profile_id: string | null }[];
}

export async function fetchBatchEditInfo(batchId: string): Promise<BatchEditInfo> {
  const res = await fetch(`${API_BASE}/queue/batch/${encodeURIComponent(batchId)}/edit`);
  if (!res.ok) throw await apiError(res, 'Could not load the batch');
  return res.json();
}

export async function updateBatch(batchId: string, changes: BatchChanges): Promise<BatchEditResult> {
  const res = await fetch(`${API_BASE}/queue/batch/${encodeURIComponent(batchId)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(changes),
  });
  if (!res.ok) throw await apiError(res, 'Could not save the batch');
  return res.json();
}

export async function setBatchPaused(batchId: string, paused: boolean): Promise<{ batch_id: string; paused: boolean }> {
  const res = await fetch(`${API_BASE}/queue/batch/${encodeURIComponent(batchId)}/${paused ? 'pause' : 'resume'}`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, paused ? 'Could not pause the batch' : 'Could not resume the batch');
  return res.json();
}

/** One account's own start time (ISO) or caption. */
export async function updateExecution(executionId: string, changes: { scheduled_at?: string; caption?: string }): Promise<{ success: boolean; changes: string[] }> {
  const res = await fetch(`${API_BASE}/queue/execution/${encodeURIComponent(executionId)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(changes),
  });
  if (!res.ok) throw await apiError(res, 'Could not change this job');
  return res.json();
}

export async function fetchPostingPlan(): Promise<PostingPlanSettings> {
  const res = await fetch(`${API_BASE}/settings/posting-plan`);
  if (!res.ok) throw await apiError(res, 'Failed to load posting plan settings');
  return res.json();
}

export async function updatePostingPlan(changes: Partial<PostingPlanSettings>): Promise<PostingPlanSettings> {
  const res = await fetch(`${API_BASE}/settings/posting-plan`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(changes),
  });
  if (!res.ok) throw await apiError(res, 'Failed to save posting plan settings');
  return res.json();
}

export async function appendPostsToBatch(
  batchId: string,
  posts: import('../types/automation').AppendBatchPostInput[]
): Promise<{ success: boolean; batch_id: string; posts_added: number; executions_added: number }> {
  const res = await fetch(`${API_BASE}/queue/batch/${encodeURIComponent(batchId)}/posts`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ posts }),
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to append posts to batch');
  }
  return res.json();
}

export async function deleteBatch(batchId: string): Promise<{ success: boolean }> {
  const res = await fetch(`${API_BASE}/queue/batch/${batchId}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error('Failed to delete batch');
  return res.json();
}

export async function deleteExecution(executionId: string): Promise<{ success: boolean }> {
  const res = await fetch(`${API_BASE}/queue/execution/${executionId}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error('Failed to delete execution');
  return res.json();
}

/** Removes several queue items at once; running ones (and, unless `includeUnconfirmed`, unconfirmed posts) are kept and listed in `locked`. */
export async function deleteExecutions(executionIds: string[], includeUnconfirmed = false): Promise<{ success: boolean; removed: string[]; locked: string[]; not_found: string[] }> {
  const res = await fetch(`${API_BASE}/queue/executions/delete`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ execution_ids: executionIds, include_unconfirmed: includeUnconfirmed }),
  });
  if (!res.ok) throw await apiError(res, 'Could not remove these items');
  return res.json();
}

export async function cancelNetworkRecovery(executionId: string): Promise<{ success: boolean; message: string }> {
  const res = await fetch(`${API_BASE}/queue/network-recovery/${encodeURIComponent(executionId)}/cancel`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Could not cancel network recovery');
  return res.json();
}

export async function fetchExecutionEvidence(executionId: string, signal?: AbortSignal): Promise<string[]> {
  return (await fetchExecutionEvidenceReport(executionId, signal)).images;
}

export interface EvidenceDiagnostics {
  failure_code?: string;
  cleanup_failure_code?: string;
  failure_stage?: string;
  encoder_failure_reason?: string;
  encoder_exit_code?: number;
  final_browser_state?: string;
}

export async function fetchExecutionEvidenceReport(executionId: string, signal?: AbortSignal): Promise<{ images: string[]; diagnostics?: EvidenceDiagnostics }> {
  return withRequestTimeout(async requestSignal => {
    const res = await fetch(`${API_BASE}/queue/execution/${encodeURIComponent(executionId)}/evidence`, { signal: requestSignal });
    if (!res.ok) throw await apiError(res, 'Failed to load evidence screenshots');
    const data = await res.json();
    if (!Array.isArray(data.images) || !data.images.every((name: unknown) => typeof name === 'string')) {
      throw new Error('Invalid evidence response');
    }
    return { images: data.images, diagnostics: data.diagnostics };
  }, signal);
}

/** Loads a screenshot with the authenticated fetch and returns an object URL the caller must revoke. */
export async function fetchExecutionEvidenceImage(executionId: string, filename: string, signal?: AbortSignal): Promise<string> {
  const blob = await withRequestTimeout(async requestSignal => {
    const res = await fetch(`${API_BASE}/queue/execution/${encodeURIComponent(executionId)}/evidence/${encodeURIComponent(filename)}`, { signal: requestSignal });
    if (!res.ok) throw await apiError(res, 'Failed to load screenshot');
    return res.blob();
  }, signal);
  return URL.createObjectURL(blob);
}

export async function runExecutionNow(executionId: string): Promise<{ success: boolean; queued?: boolean; message?: string }> {
  const res = await fetch(`${API_BASE}/queue/run-now/${executionId}`, {
    method: 'POST',
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to run execution now');
  }
  return res.json();
}

export async function rerunBatch(batchId: string): Promise<{ success: boolean; queued: number; needs_review: number; message: string }> {
  const res = await fetch(`${API_BASE}/queue/batch/${encodeURIComponent(batchId)}/rerun`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to re-run batch');
  return res.json();
}

export async function retryExecutionComment(executionId: string): Promise<{ success: boolean; message: string }> {
  const res = await fetch(`${API_BASE}/queue/retry-comment/${executionId}`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || 'Failed to start comment-only retry');
  }
  return res.json();
}

export async function resolveUncertainExecution(
  executionId: string,
  resolution: 'published' | 'not_published',
  note?: string,
  post_url?: string,
  confirmed_ended?: boolean
): Promise<{ success: boolean; message: string; execution: import('../types/automation').QueueExecutionItem }> {
  const res = await fetch(`${API_BASE}/queue/resolve-uncertain/${executionId}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ resolution, note, post_url, confirmed_ended }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || err.error || 'Failed to resolve uncertain execution');
  }
  return res.json();
}

export async function backfillExecutionPermalink(
  executionId: string,
  post_url: string,
  match_confidence?: number,
  note?: string,
  source?: string
): Promise<{ success: boolean; message: string; execution: import('../types/automation').QueueExecutionItem }> {
  const res = await fetch(`${API_BASE}/queue/backfill-permalink/${executionId}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ post_url, match_confidence, note, source }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || 'Failed to attach verified permalink');
  }
  return res.json();
}

export async function backfillExecutionCommentStatus(
  executionId: string,
  status: 'submitted_verified' | 'submitted_unverified' | 'submission_pending',
  evidence_dir?: string,
  note?: string,
  source?: string
): Promise<{ success: boolean; message: string; execution: import('../types/automation').QueueExecutionItem }> {
  const res = await fetch(`${API_BASE}/queue/backfill-comment/${executionId}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status, evidence_dir, note, source }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || 'Failed to attach comment evidence');
  }
  return res.json();
}

export async function fetchMediaList(): Promise<import('../types/automation').MediaItem[]> {
  const res = await fetch(`${API_BASE}/media/list`);
  if (!res.ok) throw new Error('Failed to fetch media list');
  return res.json();
}

/** Copies the videos directly inside a folder picked in the desktop app into shared media, in name order. */
export async function importMediaFolder(
  folder: string
): Promise<{ success: boolean; count: number; skipped: number; files: import('../types/automation').MediaItem[] }> {
  const res = await fetch(`${API_BASE}/media/import-folder`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ folder }),
  });
  if (!res.ok) {
    throw await apiError(res, 'Could not read the videos in that folder');
  }
  return res.json();
}

export async function uploadMediaFiles(
  formData: FormData
): Promise<{ success: boolean; count: number; files: import('../types/automation').MediaItem[] }> {
  const res = await fetch(`${API_BASE}/media/upload`, {
    method: 'POST',
    body: formData,
  });
  if (!res.ok) {
    throw await apiError(res, 'Failed to upload media files');
  }
  return res.json();
}

export async function generateAiSpins(
  baseCaption: string,
  count: number,
  profileIds: string[]
): Promise<{ success: boolean; variations: { profile_id: string; spun_caption: string }[] }> {
  const res = await fetch(`${API_BASE}/ai/spin-caption`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ base_caption: baseCaption, count, profile_ids: profileIds }),
  });
  if (!res.ok) throw new Error('Failed to generate AI spins');
  return res.json();
}

export interface CleanEvidenceResult {
  success: boolean;
  profile_id?: string;
  days_kept: number;
  deleted_runs: number;
  freed_bytes: number;
  freed_mb: number;
  freed_formatted: string;
  kept_runs: number;
  new_disk_usage?: string | null;
}

export interface CleanAllEvidenceResult {
  success: boolean;
  days_kept: number;
  total_deleted_runs: number;
  total_freed_bytes: number;
  total_freed_mb: number;
  total_freed_formatted: string;
  total_kept_runs: number;
  profiles: Record<
    string,
    {
      deleted_runs: number;
      freed_bytes: number;
      freed_mb: number;
      freed_formatted: string;
      kept_runs: number;
    }
  >;
}

export async function cleanProfileEvidence(profileId: string, days = 3): Promise<CleanEvidenceResult> {
  const res = await fetch(`${API_BASE}/profiles/${profileId}/clean-evidence`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ days }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || 'Failed to clean profile evidence');
  }
  return res.json();
}

export async function cleanAllEvidence(days = 3): Promise<CleanAllEvidenceResult> {
  const res = await fetch(`${API_BASE}/evidence/clean`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ days }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || 'Failed to clean evidence across profiles');
  }
  return res.json();
}

export async function fetchAutoWarming(): Promise<import('../types/automation').AutoWarmingSummary> {
  const res = await fetch(`${API_BASE}/settings/auto-warming`);
  if (!res.ok) throw await apiError(res, 'Failed to load auto warming');
  return res.json();
}

export async function updateAutoWarming(enabled: boolean): Promise<import('../types/automation').AutoWarmingSummary> {
  const res = await fetch(`${API_BASE}/settings/auto-warming`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled }),
  });
  if (!res.ok) throw await apiError(res, 'Failed to update auto warming');
  return res.json();
}

export interface StorageRun {
  ran_at: string; reason: string; dry_run: boolean; freed_bytes: number; free_before: number; free_after: number;
  steps: Record<string, Record<string, number | string>>;
  usage: Record<'evidence' | 'chrome_cache' | 'browser_data' | 'runtime' | 'runtime_backups' | 'queue' | 'media', number>;
  busy?: boolean;
}

export interface StorageProgress {
  running: boolean; dry_run?: boolean; percent?: number; label?: string; freed_bytes?: number;
  result?: StorageRun; error?: string;
}

export interface StorageStatus {
  free_bytes: number; low_disk_bytes: number; critical_disk_bytes: number; last_run: StorageRun | null;
  progress: StorageProgress;
}

export async function fetchStorage(): Promise<StorageStatus> {
  const res = await fetch(`${API_BASE}/storage`);
  if (!res.ok) throw await apiError(res, 'Failed to load storage');
  return res.json();
}

/** Starts one housekeeping pass in the background; `dryRun` previews it without removing anything. */
export async function cleanStorage(dryRun = false): Promise<{ started: boolean; progress: StorageProgress }> {
  const res = await fetch(`${API_BASE}/storage/clean?dry_run=${dryRun}`, { method: 'POST' });
  if (!res.ok) throw await apiError(res, 'Failed to clean storage');
  return res.json();
}

/** A file in a PC account's browser Downloads folder (copied from this computer, or downloaded by the browser). */
export interface BrowserFile {
  name: string;
  size_bytes: number;
  modified_at?: string;
}

const browserFilesPath = (profileId: string) => `${API_BASE}/profiles/${encodeURIComponent(profileId)}/files`;

/** The browser's Downloads folder; `running` is false when the browser is stopped or paused. */
export async function fetchBrowserFiles(profileId: string): Promise<{ files: BrowserFile[]; running: boolean; folder: string }> {
  const res = await fetch(browserFilesPath(profileId));
  if (!res.ok) throw await apiError(res, 'Failed to load the browser’s files');
  return res.json();
}

export async function copyFileToBrowser(profileId: string, file: File): Promise<BrowserFile> {
  const body = new FormData();
  body.append('file', file, file.name);
  const res = await fetch(browserFilesPath(profileId), { method: 'POST', body });
  if (!res.ok) throw await apiError(res, `Failed to copy ${file.name} to the browser`);
  return res.json();
}

/** A file dropped from this computer that the web view handed over by its path only (Linux). */
export async function copyPathToBrowser(profileId: string, path: string): Promise<BrowserFile> {
  const res = await fetch(`${browserFilesPath(profileId)}/from-path`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }),
  });
  if (!res.ok) throw await apiError(res, `Failed to copy ${path.split('/').pop()} to the browser`);
  return res.json();
}

export async function removeBrowserFile(profileId: string, name: string): Promise<void> {
  const res = await fetch(`${browserFilesPath(profileId)}/${encodeURIComponent(name)}`, { method: 'DELETE' });
  if (!res.ok) throw await apiError(res, 'Failed to remove the file from the browser');
}
