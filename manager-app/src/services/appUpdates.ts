import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import { API_BASE } from './api';

/** The release this page was built from (vite.config.ts). */
declare const __APP_VERSION__: string;
export const PAGE_VERSION: string = typeof __APP_VERSION__ === 'string' ? __APP_VERSION__ : '';

export interface AppUpdateInfo {
  currentVersion: string;
  version: string | null;
  notes: string | null;
  downloaded: boolean;
  notice: string | null;
}
export interface AppUpdateProgress { downloaded: number; total: number | null }
export const getAppVersion = () => invoke<string>('app_update_version');
/** The installed app's version as the backend reports it: what web access shows, where Tauri is absent. */
export async function getRunningVersion(): Promise<string> {
  const response = await fetch(`${API_BASE}/system/runtime-version`, { cache: 'no-store' });
  if (!response.ok) throw new Error(`Could not read the app version (${response.status})`);
  const data = await response.json();
  return typeof data?.version === 'string' && data.version !== 'unknown' ? data.version : '';
}
/** The latest release, or with `version` that published release, even one older than this app. */
export const checkAppUpdate = (version?: string) => invoke<AppUpdateInfo>('check_app_update', { version: version ?? null });
export const downloadAppUpdate = () => invoke<void>('download_app_update');
export const installAppUpdate = () => invoke<void>('install_app_update');
export const listenToAppUpdateProgress = (callback: (progress: AppUpdateProgress) => void) =>
  listen<AppUpdateProgress>('app-update-progress', event => callback(event.payload));
/** The newest published version when it is newer than this app, else null. Changes nothing. */
export const latestAppVersion = () => invoke<string | null>('latest_app_version');
/** Opens Settings at App updates. */
export const OPEN_APP_UPDATES = 'open-app-updates';
export const openAppUpdates = () => window.dispatchEvent(new Event(OPEN_APP_UPDATES));
