import type { ElementStyle, HouseStyle, Reel, ReelAsset, ReelBrand, ReelRatio, ReelScene, ReelStyles, SceneInset, SceneKind, StyleRole, WrittenReel, WrittenScene } from '../types/reelCreator';

export const MAX_SCENES = 8;
export const MAX_SECONDS = 90;

export const emptyScene = (): ReelScene => ({ headline: '', detail: '', image_id: null, focal_x: .5, focal_y: .4, seconds: null, fit: 'cover', kind: 'story', stat: '', attribution: '', highlight: '', credit: '' });

export const emptyReel = (brand?: ReelBrand | null): Reel => ({
  version: 4, look: 'editorial', tag: null, accent: null, scenes: [emptyScene()],
  brand: brand?.brand ?? '', logo_id: brand?.logo_id ?? null, source: brand?.source ?? '', dateline: '',
  ratio: '2:3', motion: 'auto', show_progress: true, music: 'auto', music_id: null,
});

/** Mirrors the renderer's timing: enough time to read, within a comfortable range. */
export function sceneSeconds(scene: ReelScene): number {
  if (scene.seconds != null) return scene.seconds;
  const count = (text = '') => text.split(/\s+/).filter(Boolean).length;
  const words = count(scene.headline) + count(scene.detail) + (scene.kind === 'quote' ? count(scene.attribution) : 0) + (scene.kind === 'stat' && scene.stat ? 1 : 0);
  return Math.round(Math.min(8, Math.max(3.5, 2.6 + .3 * words)) * 10) / 10;
}

/** What a reel of auto-timed scenes lasts; mirrors REEL_SECONDS in the renderer. */
export const REEL_SECONDS: [number, number] = [10, 15];
const MIN_SCENE_SECONDS = 3.5;

/** Mirrors the renderer: auto-timed scenes are stretched or shortened together so the reel lasts 10–15 seconds;
 *  scenes given their own length keep it, and none drops below a readable 3.5 seconds. */
export function sceneLengths(reel: Reel): number[] {
  const lengths = reel.scenes.map(sceneSeconds);
  const auto = reel.scenes.flatMap((scene, i) => scene.seconds == null ? [i] : []);
  if (!auto.length) return lengths;
  const reading = auto.reduce((sum, i) => sum + lengths[i], 0);
  const fixed = lengths.reduce((sum, value) => sum + value, 0) - reading;
  const target = Math.min(Math.max(fixed + reading, REEL_SECONDS[0]), REEL_SECONDS[1]) - fixed;
  if (target <= 0 || Math.abs(target - reading) < .05) return lengths;
  const scale = target / reading;
  for (const i of auto) lengths[i] = Math.round(Math.min(20, Math.max(MIN_SCENE_SECONDS, lengths[i] * scale)) * 10) / 10;
  // Rounding each scene can leave the total a tenth off; the last auto scene takes the difference.
  const last = auto[auto.length - 1];
  const drift = Math.round((fixed + target - lengths.reduce((sum, value) => sum + value, 0)) * 10) / 10;
  if (drift && auto.every(i => lengths[i] > MIN_SCENE_SECONDS) && lengths[last] + drift >= MIN_SCENE_SECONDS && lengths[last] + drift <= 20)
    lengths[last] = Math.round((lengths[last] + drift) * 10) / 10;
  return lengths;
}

export const reelSeconds = (reel: Reel): number => Math.round(sceneLengths(reel).reduce((sum, value) => sum + value, 0) * 10) / 10;

/** Photos from the picker, in order, fill scenes that have none; extra scenes are never invented. */
export function fillPhotos(reel: Reel, assets: ReelAsset[]): Reel {
  const queue = [...assets];
  return { ...reel, scenes: reel.scenes.map(scene => {
    if (scene.image_id || scene.kind === 'end' || !queue.length) return scene;
    const asset = queue.shift()!;
    return { ...scene, image_id: asset.id, focal_x: asset.focus?.x ?? .5, focal_y: asset.focus?.y ?? .4, zoom: 1 };
  }) };
}

/**
 * New photos fill scenes that have none, then each remaining photo becomes a scene of its own.
 * `created` lists the new scenes, which still need text.
 */
export function placePhotos(reel: Reel, assets: ReelAsset[]): { reel: Reel; created: number[] } {
  let next = fillPhotos(reel, assets);
  const used = new Set(next.scenes.map(s => s.image_id));
  const created: number[] = [];
  for (const asset of assets.filter(a => !used.has(a.id))) {
    if (next.scenes.length >= MAX_SCENES) break;
    const index = insertIndex(next);
    created.push(index);
    next = setPhoto(addScene(next), index, asset);
  }
  return { reel: next, created };
}

/** Write text into specific scenes, leaving photos, timing and every other scene alone. */
export function fillScenes(reel: Reel, indexes: number[], copy: WrittenScene[]): Reel {
  return { ...reel, scenes: reel.scenes.map((scene, i) => {
    const k = indexes.indexOf(i);
    return k < 0 || !copy[k] ? scene : { ...scene, ...words(copy[k]) };
  }) };
}

/** The written fields of a scene; the photo, framing and timing stay the user's. */
const words = (copy: WrittenScene): Partial<ReelScene> => ({
  headline: copy.headline, detail: copy.detail, kind: copy.kind ?? 'story', stat: copy.stat ?? '', attribution: copy.attribution ?? '', highlight: copy.highlight ?? '',
});

export const headlines = (reel: Reel): string[] => reel.scenes.filter(s => s.kind !== 'end').map(s => s.headline.trim()).filter(Boolean).slice(0, MAX_SCENES);

/** Where a new scene goes: before the end card, which stays last. */
export const insertIndex = (reel: Reel): number => reel.scenes.at(-1)?.kind === 'end' ? reel.scenes.length - 1 : reel.scenes.length;

export function setPhoto(reel: Reel, index: number, asset: ReelAsset | null): Reel {
  return { ...reel, scenes: reel.scenes.map((scene, i) => i !== index ? scene : asset
    ? { ...scene, image_id: asset.id, focal_x: asset.focus?.x ?? .5, focal_y: asset.focus?.y ?? .4, zoom: 1 }
    : { ...scene, image_id: null }) };
}

/** A poster scene's lower photo, under the text; null removes it. */
export function setLower(reel: Reel, index: number, asset: ReelAsset | null): Reel {
  return { ...reel, scenes: reel.scenes.map((scene, i) => i !== index ? scene : { ...scene, lower_image_id: asset?.id ?? null }) };
}

/** A scene's inset photo: a new photo keeps the shape and corner already chosen; null removes it; a patch changes them. */
export function setInset(reel: Reel, index: number, asset: ReelAsset | null, patch: Partial<SceneInset> = {}): Reel {
  return { ...reel, scenes: reel.scenes.map((scene, i) => {
    if (i !== index) return scene;
    if (asset) return { ...scene, inset: { shape: 'circle', position: 'top_right', ...scene.inset, ...patch, image_id: asset.id, focal_x: asset.focus?.x ?? .5, focal_y: asset.focus?.y ?? .4 } };
    if (!scene.inset || !Object.keys(patch).length) return { ...scene, inset: null };
    return { ...scene, inset: { ...scene.inset, ...patch } };
  }) };
}

/** The phrases of a highlight, which may hold up to three separated by |. */
export const highlightPhrases = (highlight = ''): string[] => highlight.split('|').map(p => p.trim().replace(/\s+/g, ' ')).filter(Boolean);

/** How much of the photo a cover crop shows across and down, as fractions of the photo, at the scene's zoom. */
export function photoView(photo: { width: number; height: number }, box: { width: number; height: number }, zoom = 1): { x: number; y: number } {
  const wide = photo.width / photo.height > box.width / box.height;
  const across = wide ? (box.width / box.height) / (photo.width / photo.height) : 1;
  const down = wide ? 1 : (photo.width / photo.height) / (box.width / box.height);
  return { x: across / zoom, y: down / zoom };
}

/**
 * The poster's camera over the photo: the view's share of the renderer's overscanned base, and where a pan has taken
 * it across (x) or down (y) as a fraction of the spare base, or null where the view centres on the focal point.
 */
export interface PhotoCamera { size: number; x: number | null; y: number | null }
const STILL: PhotoCamera = { size: 1, x: null, y: null };

/**
 * The part of the photo the poster shows along one axis, as fractions of the photo: its start and length. The
 * renderer first cover-crops the photo to its base (shown of it, placed by the focal point), then cuts the camera's
 * view out of that base, centred on the focal point unless a pan has placed it.
 */
export function photoSpan(focal: number, shown: number, size: number, pan: number | null): { start: number; length: number } {
  const base = Math.min(1, shown), view = Math.min(1, size);
  const at = pan ?? Math.min(1 - view, Math.max(0, focal - view / 2));
  return { start: (1 - base) * focal + base * at, length: base * view };
}

/**
 * The focal point after dragging the photo by (dx, dy), as fractions of the box it shows in, so the photo moves with
 * the pointer in the renderer's own crop. 0 keeps the left (or top) edge, 1 the right (or bottom). An axis whose view
 * cannot move stays.
 */
export function dragFocal(scene: Pick<ReelScene, 'focal_x' | 'focal_y'>, dx: number, dy: number, view: { x: number; y: number }, camera: PhotoCamera = STILL): Pick<ReelScene, 'focal_x' | 'focal_y'> {
  const move = (focal: number, by: number, shown: number, pan: number | null) => {
    const span = (f: number) => photoSpan(f, shown, camera.size, pan);
    const from = span(focal);
    const target = from.start - by * from.length;
    if (!by || span(1).start - span(0).start < 1e-9) return focal;
    if (target <= span(0).start) return 0;
    if (target >= span(1).start) return 1;
    let low = 0, high = 1;   // the start only grows with the focal point, so halve toward the target
    for (let i = 0; i < 40; i++) {
      const middle = (low + high) / 2;
      if (span(middle).start < target) low = middle; else high = middle;
    }
    return (low + high) / 2;
  };
  const round = (value: number) => Math.round(value * 1000) / 1000;
  return { focal_x: round(move(scene.focal_x, dx, view.x, camera.x)), focal_y: round(move(scene.focal_y, dy, view.y, camera.y)) };
}

/** A written draft replaces the words only; photos already chosen stay with their scene position. */
export function applyWriting(reel: Reel, written: WrittenReel, keepLook = false): Reel {
  const scenes: ReelScene[] = written.scenes.slice(0, MAX_SCENES).map((copy, i) => ({
    ...(reel.scenes[i] ?? emptyScene()), ...words(copy), seconds: null,
  }));
  if (written.end && scenes.length < MAX_SCENES) {
    scenes.push({ ...emptyScene(), kind: 'end', headline: written.end.headline, detail: written.end.detail, highlight: written.end.highlight });
  }
  return { ...reel, look: keepLook ? reel.look : written.look, scenes, source: reel.source || written.source_label };
}

export const withHook = (reel: Reel, hook: string): Reel => ({ ...reel, scenes: reel.scenes.map((s, i) => i ? s : { ...s, headline: hook }) });

export function moveScene(reel: Reel, from: number, to: number): Reel {
  if (to < 0 || to >= reel.scenes.length || from === to) return reel;
  const scenes = [...reel.scenes];
  const [scene] = scenes.splice(from, 1);
  scenes.splice(to, 0, scene);
  return { ...reel, scenes };
}

export const removeScene = (reel: Reel, index: number): Reel =>
  reel.scenes.length < 2 ? reel : { ...reel, scenes: reel.scenes.filter((_, i) => i !== index) };

export function addScene(reel: Reel): Reel {
  if (reel.scenes.length >= MAX_SCENES) return reel;
  const scenes = [...reel.scenes];
  scenes.splice(insertIndex(reel), 0, emptyScene());
  return { ...reel, scenes };
}

export const hasContent = (reel: Reel): boolean => reel.scenes.some(scene => scene.headline.trim() || scene.detail.trim());

/** Stable identity of what a render shows; captions and hooks do not change the video. */
/** What a render depends on: a scene's lock is for the AI director only and never changes the video. */
export const reelKey = (reel: Reel): string => JSON.stringify({ ...reel, scenes: reel.scenes.map(({ locked: _locked, ...scene }) => scene) });

/** What a reel becomes on Live: no progress bar (a loop would restart it). */
export const liveVersion = (reel: Reel): Reel => ({ ...reel, show_progress: false });

/** What a photo post shows: the reel at the photo's own ratio, with no progress bar. The renderer makes the same change. */
export const photoVersion = (reel: Reel, ratio: ReelRatio): Reel => ({ ...reel, ratio, show_progress: false });

export function draftTitle(reel: Reel): string {
  const first = reel.scenes.find(scene => scene.headline.trim())?.headline.replace(/\s+/g, ' ').trim();
  if (!first && reel.look === 'image') return `Image reel · ${reel.scenes.length} ${reel.scenes.length === 1 ? 'image' : 'images'}`;
  return first ? (first.length > 48 ? first.slice(0, 47) + '…' : first) : 'Untitled reel';
}

/** "Oct 25, 2026" from an article's ISO publish date, or from today when it has none. */
export function datelineFor(published?: string, today = new Date()): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(published ?? '');
  const date = match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : today;
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

/** A pasted web address is fetched; anything else is the article itself. */
export function sourceKind(input: string): 'url' | 'text' | 'empty' {
  const value = input.trim();
  if (!value) return 'empty';
  return /^https?:\/\/\S+$/i.test(value) ? 'url' : 'text';
}

/** A role's style with `patch` applied; cleared fields and emptied roles are dropped so a reset reel matches simple mode. */
export function patchStyle(styles: ReelStyles | undefined, role: StyleRole, patch: Partial<Record<keyof ElementStyle, unknown>> | null): ReelStyles {
  const next: ReelStyles = { ...styles };
  const merged = Object.fromEntries(Object.entries(patch ? { ...next[role], ...patch } : {})
    .filter(([, value]) => value !== undefined && value !== null && value !== '')) as ElementStyle;
  if (Object.keys(merged).length) next[role] = merged; else delete next[role];
  return next;
}

/** What a role looks like in one scene: the scene's own overrides laid over the reel's. */
export const effectiveStyle = (reel: Reel, scene: ReelScene | undefined, role: StyleRole): ElementStyle =>
  ({ ...reel.style?.[role], ...scene?.style?.[role] });

/** Whether a scene sets anything of its own in advanced mode. */
export const sceneIsStyled = (scene: ReelScene): boolean =>
  !!(Object.keys(scene.style ?? {}).length || scene.motion || scene.transition || scene.shade != null || scene.backdrop || scene.photo_size != null || scene.text_y != null);

/** Advanced settings of a scene removed, leaving its words, photo and timing. */
export const unstyledScene = ({ style: _style, motion: _motion, transition: _transition, shade: _shade, backdrop: _backdrop, photo_size: _size, text_y: _position, ...scene }: ReelScene): ReelScene => scene;

/** Key order and absent-versus-null do not change what a style means. */
const stable = (value: unknown): string => JSON.stringify(value, (_key, v) =>
  v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).filter(([, x]) => x != null).sort(([a], [b]) => a.localeCompare(b))) : v);

/** What a house style keeps from a reel. An uploaded track is this reel's own, so the style keeps the look's music. */
export const houseStyleOf = (reel: Reel, id: string, name: string): HouseStyle => ({
  id, name: name.trim(), look: reel.look, tag: reel.tag, accent: reel.accent, ratio: reel.ratio, motion: reel.motion,
  show_progress: reel.show_progress, music: reel.music === 'custom' ? 'auto' : reel.music, style: reel.style ?? {},
});

/** The reel in a house style: its words, photos, per-scene settings and any uploaded track stay. */
export const applyHouseStyle = (reel: Reel, house: HouseStyle): Reel => ({
  ...reel, look: house.look, tag: house.tag, accent: house.accent, ratio: house.ratio, motion: house.motion,
  show_progress: house.show_progress, style: house.style, ...(reel.music === 'custom' ? {} : { music: house.music, music_id: null }),
});

/** Whether the reel currently looks exactly as the house style says (an uploaded track counts as the look's music). */
export const matchesHouseStyle = (reel: Reel, house: HouseStyle): boolean => {
  const { id: _id, name: _name, ...mine } = houseStyleOf(reel, house.id, house.name);
  const { id: _hid, name: _hname, ...theirs } = house;
  return stable(mine) === stable(theirs);
};

/** The label a reel carries once it has been updated with new reporting. */
export const UPDATE_LABEL = 'UPDATE';

/**
 * A developing story rewritten from newer reporting: every scene's words are new, while its photo, credit, timing
 * settings and styles stay in place (the end card keeps its own). The look is kept; `mark` sets the UPDATE label.
 */
export function updatedStory(reel: Reel, written: WrittenReel, dateline: string, mark: boolean): Reel {
  const end = reel.scenes.find(scene => scene.kind === 'end');
  const next = applyWriting({ ...reel, scenes: reel.scenes.filter(scene => scene.kind !== 'end') }, written, true);
  const scenes = next.scenes.map(scene => scene.kind === 'end' && end
    ? { ...end, headline: scene.headline, detail: scene.detail, highlight: scene.highlight, seconds: null } : scene);
  return { ...next, scenes, tag: mark ? UPDATE_LABEL : reel.tag, dateline: dateline || reel.dateline };
}

export const KIND_NAMES: Record<SceneKind, string> = { story: 'Story', stat: 'Figure', quote: 'Quote', end: 'End card' };

/** The words of a scene: what a rewrite replaces and Undo puts back. Photo, credit, timing and styles are not words. */
export const sceneWords = (scene: ReelScene): Partial<ReelScene> => ({
  headline: scene.headline, detail: scene.detail, kind: scene.kind ?? 'story', stat: scene.stat ?? '', attribution: scene.attribution ?? '', highlight: scene.highlight ?? '',
});

/** A one-scene rewrite as new words for that scene, or null when the AI returned nothing for it. */
export function rewrittenWords(written: WrittenReel, kind: SceneKind): Partial<ReelScene> | null {
  if (kind === 'end') {
    const end = written.end;
    return end ? { kind: 'end', headline: end.headline, detail: end.detail, highlight: end.highlight, stat: '', attribution: '' } : null;
  }
  const scene = written.scenes[0];
  return scene ? { kind: scene.kind, headline: scene.headline, detail: scene.detail, stat: scene.stat, attribution: scene.attribution, highlight: scene.highlight } : null;
}

/** Numbers an article may spell out instead of writing digits; the writer accepts the same words. */
const NUMBER_WORDS = /\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|millions?|billions?|trillion|dozens?|half|halves|thirds?|quarters?|twice|double|triple)\b/i;

/** Scene types the article can support: a Figure needs a number in it (digits or words), a Quote words it puts in quotation marks. */
export function articleSupports(text: string): Record<SceneKind, boolean> {
  return { story: true, end: true, stat: /\p{Nd}/u.test(text) || NUMBER_WORDS.test(text), quote: /"[^"]{8,}"|“[^”]{8,}”|‘[^’]{8,}’/.test(text) };
}

/** Mirrors the Poster renderer: the big first sentence and the smaller rest, or [headline, ''] when it stays one block. */
export function posterTiers(headline: string): [string, string] {
  const text = headline.trim();
  const match = /^(.+?[.!?][”"’]?)\s+(\S[\s\S]*)$/.exec(text);
  if (!match || match[1].length < 12 || match[1].length > .7 * text.length) return [text, ''];
  return [match[1], match[2]];
}

/** The ratio closest to a photo's shape, so a finished image fills the frame with the least cropped. */
export function ratioFor(asset: Pick<ReelAsset, 'width' | 'height'> | undefined): ReelRatio {
  if (!asset?.width || !asset.height) return '9:16';
  const shape = asset.width / asset.height;
  const options: [ReelRatio, number][] = [['9:16', 9 / 16], ['2:3', 2 / 3], ['4:5', 4 / 5]];
  return options.reduce((best, next) => Math.abs(next[1] - shape) < Math.abs(best[1] - shape) ? next : best)[0];
}

/** A reel made from finished images as they are: one scene each, filling the frame, no text and no AI. */
export function imageReel(photos: ReelAsset[], seconds = 4): Reel {
  return { ...emptyReel(), look: 'image', ratio: ratioFor(photos[0]), show_progress: false,
    scenes: photos.slice(0, MAX_SCENES).map(photo => ({ ...emptyScene(), image_id: photo.id, focal_x: .5, focal_y: .5, seconds })) };
}
