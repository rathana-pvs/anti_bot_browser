import { API_BASE, apiError } from './api';
import type { AIRequestConfig } from './aiSettings';
import { isDesktopApp } from './desktopEnvironment';

export const PAGE_FIELDS = ['bio', 'website', 'email', 'phone', 'address', 'profile_photo', 'cover_photo'] as const;
export type PageField = typeof PAGE_FIELDS[number];
export type PageTopic = 'usa' | 'world' | 'usa_world';

export const FIELD_LABEL: Record<PageField, string> = {
  bio: 'Bio', website: 'Website', email: 'Email', phone: 'Phone', address: 'Address', profile_photo: 'Profile photo', cover_photo: 'Cover photo',
};

/** What the user entered once and reuses every time, saved on this computer. */
export interface PageInfoKit {
  websites: string[];
  profile_folder: string;
  cover_folder: string;
  topic: PageTopic;
  fields: Record<PageField, boolean>;
  /** Off (default): fill only what is empty. On: replace every chosen field with the plan's value. */
  overwrite?: boolean;
  /** Read only: photos in each folder, and how many no account has yet. */
  profile_photos?: { total: number; unused: number };
  cover_photos?: { total: number; unused: number };
  topics?: { value: PageTopic; label: string }[];
}

export interface PageAddress { street: string; city: string; region: string; country: string; zip: string }

export interface PagePlan {
  profile_id: string;
  page_name?: string;
  status: 'none' | 'planned' | 'queued' | 'done' | 'partial' | 'failed';
  plan?: { bio: string; website: string; email: string; phone?: string; address: PageAddress; profile_photo: string | null; cover_photo: string | null; topic: PageTopic };
  fields?: Record<PageField, boolean>;
  location?: { city?: string; region?: string; country?: string; country_code?: string };
  made_at?: string;
  execution_id?: string;
  /** Per field: filled, already_set, or "failed: why". */
  last_run?: { at: string; execution_id: string; fields: Partial<Record<PageField, string>>; error?: string | null } | null;
}

async function json<T>(res: Response, fallback: string): Promise<T> {
  if (!res.ok) throw await apiError(res, fallback);
  return res.json();
}

export async function fetchPageInfoKit(): Promise<PageInfoKit> {
  return json(await fetch(`${API_BASE}/page-info/kit`), 'Could not load the Page info settings');
}

export async function savePageInfoKit(kit: PageInfoKit): Promise<PageInfoKit> {
  const { websites, profile_folder, cover_folder, topic, fields } = kit;
  return json(await fetch(`${API_BASE}/page-info/kit`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ websites, profile_folder, cover_folder, topic, fields }),
  }), 'Could not save the Page info settings');
}

export async function fetchPagePlans(profileIds: string[]): Promise<PagePlan[]> {
  const res = await fetch(`${API_BASE}/page-info/plans?ids=${encodeURIComponent(profileIds.join(','))}`);
  return (await json<{ plans: PagePlan[] }>(res, 'Could not load the plans')).plans;
}

export async function makePagePlans(profileIds: string[], ai: AIRequestConfig): Promise<{ plans: PagePlan[]; errors: Record<string, string> }> {
  return json(await fetch(`${API_BASE}/page-info/plans`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ profile_ids: profileIds, ai }),
  }), 'Could not make the plans');
}

export async function editPagePlan(profileId: string, changes: Partial<{ bio: string; website: string; email: string; phone: string; address: Partial<PageAddress> }>): Promise<PagePlan> {
  return json(await fetch(`${API_BASE}/page-info/plans/${encodeURIComponent(profileId)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(changes),
  }), 'Could not save the change');
}

export async function runPageInfo(profileIds: string[]): Promise<{ queued: Record<string, { execution_id: string; created: boolean }>; errors: Record<string, string> }> {
  return json(await fetch(`${API_BASE}/page-info/run`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ profile_ids: profileIds }),
  }), 'Could not start Fill Page info');
}

/** The desktop app's folder picker; null when cancelled or outside the desktop app. */
export async function pickFolder(title: string): Promise<string | null> {
  if (!isDesktopApp()) return null;
  const { invoke } = await import('@tauri-apps/api/core');
  return invoke<string | null>('pick_folder', { title });
}
