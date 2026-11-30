import type { ReelArticleLink } from './websites';
import { invoke } from '@tauri-apps/api/core';
import { API_BASE } from './api';
import { isDesktopApp } from './desktopEnvironment';
import type { AIRequestConfig, GeminiKeyStatus } from './aiSettings';
import type { ArticleText, DirectorResult, DirectorTurn, PhotoImport, Reel, ReelAsset, ReelPhoto, ReelRatio, ReelGoal, ReelBrand, ReelCapabilities, HouseStyle, ReelDraft, ReelJob, SceneKind, SceneLayout, WrittenReel } from '../types/reelCreator';
import type { Composition } from '../types/composition';

export async function request(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(`${API_BASE}/reel-creator${path}`, init);
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body.detail === 'string') message = body.detail;
      else if (Array.isArray(body.detail)) message = body.detail.map((item: { msg: string }) => item.msg).join('; ');
    } catch { /* Keep the HTTP error when the response is not JSON. */ }
    throw new Error(message);
  }
  return response;
}

export function json(method: string, value: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) };
}

export interface DirectRequest extends AIRequestConfig {
  reel: Reel; instruction: string; source_text: string; goal: ReelGoal; history: DirectorTurn[];
}

export interface WriteRequest {
  provider?: AIRequestConfig['provider']; api_keys?: string[]; base_url?: string;
  api_key: string; model: string; text: string; source_url: string; source_title: string; publisher: string;
  look: 'auto' | Reel['look'];
  goal?: ReelGoal;
  /** One scene per photo; omit to let the AI choose. */
  scenes?: number;
  /** Headlines already in the reel, when adding scenes to it. */
  existing?: string[];
  /** The post caption is written only when this is true. */
  caption?: boolean;
  /** Write only this for a finished reel; `existing` then holds its headlines (caption) or current hooks (hooks). */
  part?: 'caption' | 'hooks';
  /** Rewrite one scene as this kind; `existing` then holds the other scenes' headlines. */
  rewrite?: SceneKind;
  /** That scene's place in the reel, 1 = the hook. */
  position?: number;
  /** Its current text, so the new text is not a copy. */
  replacing?: string;
}

/** A browser has no Downloads folder to write to: hand the file to its own download. */
function download(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export const reelApi = {
  capabilities: async (refresh = false): Promise<ReelCapabilities> => (await request(`/capabilities?refresh=${refresh}`)).json(),
  /** Reel Studio's drafts; AI Reel Studio compositions (version 5) share the store and are left out. */
  drafts: async (): Promise<ReelDraft[]> => ((await (await request('/drafts')).json()) as ReelDraft[]).filter(d => (d.reel as { version?: number }).version !== 5),
  saveDraft: async (id: string, revision: number, draft: Pick<ReelDraft, 'reel' | 'caption' | 'goal' | 'comment' | 'hooks' | 'source_text' | 'source_url' | 'source_title' | 'source_publisher'>): Promise<ReelDraft> =>
    (await request(`/drafts/${id}`, json('PUT', { revision, ...draft }))).json(),
  articleLink: async (id: string): Promise<ReelArticleLink | null> => (await request(`/drafts/${id}/article`)).json(),
  saveArticleLink: async (id: string, link: ReelArticleLink): Promise<void> => { await request(`/drafts/${id}/article`, json('PUT', link)); },
  deleteDraft: async (id: string): Promise<void> => { await request(`/drafts/${id}`, { method: 'DELETE' }); },
  article: async (url: string, signal?: AbortSignal): Promise<ArticleText> => (await request('/article', { ...json('POST', { url }), signal })).json(),
  write: async (value: WriteRequest, signal?: AbortSignal): Promise<WrittenReel> => (await request('/write', { ...json('POST', value), signal })).json(),
  checkAI: async (value: AIRequestConfig): Promise<{ ok: boolean; model: string; seconds: number }> => (await request('/ai-check', json('POST', value))).json(),
  /** What each Gemini key is doing now, in the order given. */
  keyStatus: async (apiKeys: string[]): Promise<{ keys: GeminiKeyStatus[] }> => (await request('/ai-keys/status', json('POST', { api_keys: apiKeys }))).json(),
  direct: async (value: DirectRequest): Promise<DirectorResult> => (await request('/direct', json('POST', value))).json(),
  upload: async (kind: ReelAsset['kind'], file: File): Promise<ReelAsset> => {
    const data = new FormData();
    data.append('file', file);
    return (await request(`/assets/${kind}`, { method: 'POST', body: data })).json();
  },
  /** Desktop uses the native picker; a browser falls back to a file input. Returns null when cancelled. */
  asset: async (id: string): Promise<ReelAsset> => (await request(`/assets/${id}`)).json(),
  musicPreview: async (track: string): Promise<Blob> => (await request(`/music/${track}/preview`)).blob(),
  pickAudio: async (): Promise<ReelAsset | null> => {
    if (isDesktopApp()) return invoke<ReelAsset | null>('pick_reel_audio');
    const file = await new Promise<File | undefined>(resolve => {
      const input = document.createElement('input');
      input.type = 'file'; input.accept = 'audio/*';
      input.onchange = () => resolve(input.files?.[0]);
      input.oncancel = () => resolve(undefined);
      input.click();
    });
    return file ? reelApi.upload('audio', file) : null;
  },
  /** Several tracks at once (up to 10), each imported on its own: a file that fails is listed, the rest still arrive. */
  pickAudios: async (): Promise<PhotoImport | null> => {
    if (isDesktopApp()) return invoke<PhotoImport | null>('pick_reel_audios');
    const files = await new Promise<File[]>(resolve => {
      const input = document.createElement('input');
      input.type = 'file'; input.accept = 'audio/*'; input.multiple = true;
      input.onchange = () => resolve(Array.from(input.files ?? []).slice(0, 10));
      input.oncancel = () => resolve([]);
      input.click();
    });
    if (!files.length) return null;
    const result: PhotoImport = { assets: [], errors: [] };
    for (const file of files) {
      try { result.assets.push(await reelApi.upload('audio', file)); }
      catch (err) { result.errors.push(`${file.name}: ${err instanceof Error ? err.message : 'Could not import.'}`); }
    }
    return result;
  },
  pickImages: async (maxFiles: number): Promise<PhotoImport | null> => {
    if (isDesktopApp()) return invoke<PhotoImport | null>('pick_reel_images', { maxFiles });
    const files = await new Promise<File[]>(resolve => {
      const input = document.createElement('input');
      input.type = 'file'; input.accept = 'image/*'; input.multiple = maxFiles > 1;
      input.onchange = () => resolve(Array.from(input.files ?? []).slice(0, maxFiles));
      input.oncancel = () => resolve([]);
      input.click();
    });
    return files.length ? reelApi.uploadImages(files) : null;
  },
  /** Image files pasted from the clipboard (screenshots, copied pictures), uploaded in order. */
  uploadImages: async (files: File[]): Promise<PhotoImport> => {
    const result: PhotoImport = { assets: [], errors: [] };
    for (const file of files) {
      try { result.assets.push(await reelApi.upload('image', file)); }
      catch (err) { result.errors.push(`${file.name || 'Pasted image'}: ${err instanceof Error ? err.message : 'Could not import.'}`); }
    }
    return result;
  },
  thumbnail: async (id: string): Promise<Blob> => (await request(`/assets/${id}/thumbnail`)).blob(),
  poster: async (reel: Reel, scene: number, signal?: AbortSignal): Promise<Blob> =>
    (await request(`/poster?scene=${scene}`, { ...json('POST', reel), signal })).blob(),
  layout: async (reel: Reel | Composition, scene: number, signal?: AbortSignal): Promise<SceneLayout> =>
    (await request(`/layout?scene=${scene}`, { ...json('POST', reel), signal })).json(),
  houseStyles: async (): Promise<HouseStyle[]> => (await request('/house-styles')).json(),
  saveHouseStyle: async (style: HouseStyle): Promise<HouseStyle[]> => (await request(`/house-styles/${style.id}`, json('PUT', style))).json(),
  deleteHouseStyle: async (id: string): Promise<HouseStyle[]> => (await request(`/house-styles/${id}`, { method: 'DELETE' })).json(),
  brand: async (): Promise<ReelBrand | null> => (await request('/brand')).json(),
  saveBrand: async (reel: Reel): Promise<ReelBrand> => (await request('/brand', json('PUT', reel))).json(),
  jobs: async (): Promise<ReelJob[]> => (await request('/jobs')).json(),
  render: async (reel: Reel, kind: ReelJob['kind'], request_id: string, caption = ''): Promise<ReelJob> =>
    (await request('/jobs', json('POST', { reel, kind, request_id, caption }))).json(),
  cancel: async (id: string): Promise<ReelJob> => (await request(`/jobs/${id}/cancel`, { method: 'POST' })).json(),
  retry: async (id: string): Promise<ReelJob> => (await request(`/jobs/${id}/retry`, { method: 'POST' })).json(),
  jobThumbnail: async (id: string): Promise<Blob> => (await request(`/jobs/${id}/thumbnail`)).blob(),
  video: async (id: string): Promise<Blob> => (await request(`/jobs/${id}/video`)).blob(),
  photo: async (reel: Reel, scene: number, ratio: ReelRatio): Promise<ReelPhoto> =>
    (await request(`/photo?scene=${scene}&ratio=${encodeURIComponent(ratio)}`, json('POST', reel))).json(),
  /** The first scene's uploaded photo, without text, as a file a website article can use; empty when the reel has none. */
  cover: async (reel: Reel): Promise<{ filename: string }> => (await request('/cover', json('POST', reel))).json(),
  savePhoto: async (photo: ReelPhoto): Promise<string> => {
    if (isDesktopApp()) return invoke<string>('export_reel_photo', { photoId: photo.id });
    download(await (await request(`/photos/${photo.id}/download`)).blob(), photo.filename);
    return 'Photo download started.';
  },
  export: async (id: string, filename: string): Promise<string> => {
    if (isDesktopApp()) return invoke<string>('export_reel_video', { jobId: id });
    download(await (await request(`/jobs/${id}/download`)).blob(), filename);
    return 'Video download started.';
  },
};
