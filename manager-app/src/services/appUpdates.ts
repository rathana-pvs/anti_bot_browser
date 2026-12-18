import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';

export interface AppUpdateInfo {
  currentVersion: string;
  version: string | null;
  notes: string | null;
  downloaded: boolean;
  notice: string | null;
}
export interface AppUpdateProgress { downloaded: number; total: number | null }
export const getAppVersion = () => invoke<string>('app_update_version');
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
