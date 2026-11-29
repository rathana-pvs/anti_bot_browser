import { useState } from 'react';
import { ArrowDown, ArrowUp, ClipboardPaste, Frame, ImagePlus, Loader2, Lock, LockOpen, Paintbrush, Plus, RefreshCw, Sparkles, Trash2, Wand2, X } from 'lucide-react';
import { Button } from '../ui/Button';
import { IconButton } from '../ui/IconButton';
import { Input } from '../ui/Input';
import { Select } from '../ui/Select';
import { Textarea } from '../ui/Textarea';
import { KIND_NAMES, MAX_SCENES, highlightPhrases, posterTiers, sceneIsStyled, sceneLengths } from '../../services/reelDocument';
import type { Reel, ReelScene, SceneInset, SceneKind } from '../../types/reelCreator';
import { Thumb } from './Thumb';

interface Props {
  reel: Reel;
  hooks: string[];
  selected: number;
  busy: boolean;
  writing: boolean;
  adding: boolean;
  canWrite: boolean;
  /** Which types the reel's article can be rewritten into. */
  supports: Record<SceneKind, boolean>;
  /** The scene being rewritten, if any. */
  rewriting: number | null;
  /** The scene whose last rewrite can still be undone. */
  undoable: number | null;
  onUndo: () => void;
  onSelect: (index: number) => void;
  onEdit: (index: number, patch: Partial<ReelScene>) => void;
  onHook: (hook: string) => void;
  onMoreHooks: () => void;
  onPhoto: (index: number) => void;
  onPhotos: () => void;
  /** Choose the scene's inset photo (every look; on Politics and Editorial it sits on the scene's photo). */
  onInset: (index: number) => void;
  /** Poster: choose, paste or remove the photo under the text. */
  onLower: (index: number) => void;
  onLowerPaste: (index: number) => void;
  onLowerRemove: (index: number) => void;
  /** Use the photo on the clipboard as the scene's inset. */
  onInsetPaste: (index: number) => void;
  /** Change the inset's shape or corner; null removes it. */
  onInsetChange: (index: number, patch: Partial<SceneInset> | null) => void;
  addingPhotos?: boolean;
  onMove: (from: number, to: number) => void;
  onRemove: (index: number) => void;
  onAdd: () => void;
  /** New words for the scene in its current type, from the article. */
  onRewrite: (index: number) => void;
  /** Scenes the AI director changed in its last answer (by position). */
  changed?: ReadonlySet<number>;
}

const kinds = (Object.keys(KIND_NAMES) as SceneKind[]).map(value => ({ value, label: KIND_NAMES[value] }));
const imageSeconds = [2, 3, 4, 5, 6, 8, 10, 15].map(n => ({ value: String(n), label: `${n} seconds` }));
const insetShapes = [{ value: 'circle', label: 'Circle' }, { value: 'square', label: 'Square' }];
const insetCorners = [{ value: 'top_right', label: 'Top right' }, { value: 'top_left', label: 'Top left' },
  { value: 'bottom_right', label: 'Bottom right' }, { value: 'bottom_left', label: 'Bottom left' }];
/** Every highlighted phrase is in the headline, and there are at most three. */
const highlightFits = (headline: string, highlight = '') => {
  const phrases = highlightPhrases(highlight);
  return phrases.length <= 3 && phrases.every(phrase => includesWords(headline, phrase));
};
const headlineHint: Record<SceneKind, string> = { story: 'Headline', stat: 'What the figure counts', quote: 'Quoted words', end: 'Question or where to read more' };

/** Mirrors the renderer: whole words, any case; a highlight that is not in the headline is simply not drawn. */
const includesWords = (headline: string, phrase: string) => {
  const escaped = phrase.trim().split(/\s+/).map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
  return !!escaped && new RegExp(`(?<![\\p{L}\\p{N}_])${escaped}(?![\\p{L}\\p{N}_])`, 'iu').test(headline);
};

export function SceneList(p: Props) {
  const poster = p.reel.look === 'poster';
  const imageLook = p.reel.look === 'image';
  const card = p.reel.look === 'breaking_card' || poster;
  const first = p.reel.scenes[0]?.headline ?? '';
  // Changing a type keeps the words; the scene then offers to rewrite them for the new type.
  const [retyped, setRetyped] = useState<number | null>(null);
  // The preview shows the selected scene, so the one being rewritten is selected first.
  const rewrite = (index: number) => { setRetyped(null); p.onSelect(index); p.onRewrite(index); };
  return <section aria-label="Scenes" className="space-y-3">
    {(p.hooks.length > 0 || p.canWrite) && <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Hook">
      {p.hooks.map(hook => <button key={hook} type="button" onClick={() => p.onHook(hook)} aria-pressed={hook === first}
        className={`max-w-full truncate rounded-full border px-3 py-1.5 text-xs transition-colors ${hook === first ? 'border-violet-500 bg-violet-950/40 text-violet-100' : 'border-zinc-800 text-zinc-400 hover:border-zinc-600 hover:text-zinc-200'}`}>{hook}</button>)}
      {p.canWrite && <IconButton aria-label="More hooks" title="More hooks" loading={p.writing} disabled={p.busy} onClick={p.onMoreHooks}><RefreshCw className="h-4 w-4" /></IconButton>}
    </div>}

    <ol className="space-y-2">
      {p.reel.scenes.map((scene, i) => <li key={i} onFocusCapture={() => p.onSelect(i)} onClick={() => p.onSelect(i)}
        className={`flex gap-3 rounded-xl border p-3 transition-colors ${i === p.selected ? 'border-violet-600/70 bg-zinc-900/60' : p.changed?.has(i) ? 'border-sky-700/60' : 'border-zinc-800'}`}>
        <button type="button" aria-label={scene.image_id ? `Change photo for scene ${i + 1}` : `Add photo for scene ${i + 1}`} disabled={p.busy}
          title="Choose a photo, or select this scene and press Ctrl+V to paste a copied one"
          onClick={event => { event.stopPropagation(); p.onPhoto(i); }}
          className="group relative h-[72px] w-[72px] shrink-0 overflow-hidden rounded-lg border border-zinc-800 hover:border-zinc-600">
          <Thumb id={scene.image_id} className="h-full w-full" />
          <span className="absolute inset-0 flex items-center justify-center bg-black/50 opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"><ImagePlus className="h-4 w-4" /></span>
        </button>
        <div className="min-w-0 flex-1 space-y-1.5">
          {imageLook ? <div className="flex items-center gap-2 text-xs text-zinc-400">
            <span>Image {i + 1}, shown as it is</span>
            <div className="w-28"><Select value={String(scene.seconds ?? 4)} options={imageSeconds} ariaLabel={`Scene ${i + 1} seconds`}
              onValueChange={value => p.onEdit(i, { seconds: Number(value) })} /></div>
          </div> : <>
          {/* Every look is all headline: as long as it needs, sized down to fit; there is no detail line. */}
          <Textarea value={scene.headline} onChange={event => p.onEdit(i, { headline: event.target.value })} disabled={p.rewriting === i} maxLength={600} rows={card ? 4 : 3}
            aria-label={`Scene ${i + 1} headline`} placeholder={poster ? 'A punchy first sentence (the big line), then the context' : card ? 'The whole card: what happened, the tension, and a question' : headlineHint[scene.kind ?? 'story']}
            className="resize-y text-sm font-medium" />
          <div className="flex gap-1.5">
            <div className="w-28 shrink-0"><Select value={scene.kind ?? 'story'} options={kinds} ariaLabel={`Scene ${i + 1} type`}
              onValueChange={value => { p.onEdit(i, { kind: value as SceneKind }); setRetyped(i); }} /></div>
            {scene.kind === 'stat' && <Input value={scene.stat ?? ''} onChange={event => p.onEdit(i, { stat: event.target.value })} maxLength={24}
              aria-label={`Scene ${i + 1} figure`} placeholder="Figure, e.g. 7-2" className="w-32 shrink-0" />}
            {scene.kind === 'quote' && <Input value={scene.attribution ?? ''} onChange={event => p.onEdit(i, { attribution: event.target.value })} maxLength={60}
              aria-label={`Scene ${i + 1} speaker`} placeholder="Who said it" className="min-w-0 flex-1" />}
            <Input value={scene.highlight ?? ''} onChange={event => p.onEdit(i, { highlight: event.target.value })} maxLength={80}
              aria-label={`Scene ${i + 1} highlighted words`} placeholder="Highlight words | more words"
              title="Words from the headline shown in the accent color. Separate up to three phrases with |"
              className={`min-w-0 flex-1 ${scene.highlight && !highlightFits(scene.headline, scene.highlight) ? 'border-amber-600' : ''}`} />
          </div>
          {poster && <div className="flex items-center gap-1.5">
            <button type="button" disabled={p.busy} aria-label={scene.lower_image_id ? `Change lower photo for scene ${i + 1}` : `Add lower photo for scene ${i + 1}`}
              title="A second photo under the text" onClick={event => { event.stopPropagation(); p.onLower(i); }}
              className="relative h-8 w-12 shrink-0 overflow-hidden rounded-md border border-zinc-700 hover:border-zinc-500">
              <Thumb id={scene.lower_image_id ?? null} className="h-full w-full" />
            </button>
            <IconButton aria-label={`Paste lower photo for scene ${i + 1}`} title="Paste a copied photo under the text" disabled={p.busy}
              onClick={event => { event.stopPropagation(); p.onLowerPaste(i); }}><ClipboardPaste className="h-3.5 w-3.5" /></IconButton>
            {scene.lower_image_id
              ? <IconButton aria-label={`Remove lower photo from scene ${i + 1}`} title="Remove lower photo"
                  onClick={event => { event.stopPropagation(); p.onLowerRemove(i); }}><X className="h-3.5 w-3.5" /></IconButton>
              : <span className="text-xs text-zinc-500">Lower photo (optional): under the text; choose or paste</span>}
          </div>}
          {!poster && (card || scene.image_id || scene.inset) && <div className="flex items-center gap-1.5">
            <button type="button" disabled={p.busy} aria-label={scene.inset ? `Change inset photo for scene ${i + 1}` : `Add inset photo for scene ${i + 1}`}
              title="A second, smaller photo over the main one" onClick={event => { event.stopPropagation(); p.onInset(i); }}
              className={`group relative h-8 w-8 shrink-0 overflow-hidden border border-zinc-700 hover:border-zinc-500 ${scene.inset?.shape === 'square' ? 'rounded-md' : 'rounded-full'}`}>
              <Thumb id={scene.inset?.image_id ?? null} className="h-full w-full" />
            </button>
            <IconButton aria-label={`Paste inset photo for scene ${i + 1}`} title="Paste a copied photo as the inset" disabled={p.busy}
              onClick={event => { event.stopPropagation(); p.onInsetPaste(i); }}><ClipboardPaste className="h-3.5 w-3.5" /></IconButton>
            {scene.inset ? <>
              <div className="w-24 shrink-0"><Select value={scene.inset.shape} options={insetShapes} ariaLabel={`Scene ${i + 1} inset shape`}
                onValueChange={value => p.onInsetChange(i, { shape: value as SceneInset['shape'] })} /></div>
              <div className="w-32 shrink-0"><Select value={scene.inset.position} options={insetCorners} ariaLabel={`Scene ${i + 1} inset corner`}
                onValueChange={value => p.onInsetChange(i, { position: value as SceneInset['position'] })} /></div>
              <IconButton aria-label={`Remove inset photo from scene ${i + 1}`} title="Remove inset photo"
                onClick={event => { event.stopPropagation(); p.onInsetChange(i, null); }}><X className="h-3.5 w-3.5" /></IconButton>
            </> : <span className="text-xs text-zinc-500">Inset photo (optional): choose or paste</span>}
          </div>}
          {scene.image_id && <Input value={scene.credit ?? ''} onChange={event => p.onEdit(i, { credit: event.target.value })} maxLength={60}
            aria-label={`Scene ${i + 1} photo credit`} placeholder="Photo credit, e.g. Photo: AP" className="h-8 text-xs" />}
          </>}
          {poster && scene.headline.trim() && !posterTiers(scene.headline)[1] && p.rewriting !== i && <div className="flex flex-wrap items-center gap-2 text-xs text-amber-300">
            The Poster sets a short first sentence large and a second sentence smaller; this headline shows as one block.
            {p.canWrite && <button type="button" disabled={p.busy} onClick={event => { event.stopPropagation(); rewrite(i); }}
              className="text-violet-300 underline underline-offset-2 hover:text-violet-200">Rewrite for Poster</button>}
          </div>}
          {p.rewriting === i && <div role="status" className="flex items-center gap-2 text-xs text-violet-300">
            <Loader2 className="h-3 w-3 animate-spin" />Rewriting this {KIND_NAMES[scene.kind ?? 'story'].toLowerCase()} from the article…</div>}
          {p.undoable === i && p.rewriting !== i && <div className="flex items-center gap-2 text-xs text-zinc-500">
            Rewritten from the article.
            <button type="button" onClick={event => { event.stopPropagation(); p.onUndo(); }} className="text-violet-300 hover:text-violet-200">Undo</button>
          </div>}
          {p.canWrite && retyped === i && p.rewriting !== i && !p.supports[scene.kind ?? 'story'] && <p className="text-xs text-amber-400/90">
            {scene.kind === 'stat' ? 'The article has no numbers, so the AI cannot write a figure for it. Type one in, or use another type.'
              : 'The article quotes no one directly, so the AI cannot write a quote for it. Type the exact words, or use another type.'}</p>}
          {p.canWrite && retyped === i && p.rewriting !== i && p.supports[scene.kind ?? 'story'] && <div className="flex items-center gap-2 text-xs text-zinc-500">
            The text was kept.
            <button type="button" disabled={p.busy} onClick={event => { event.stopPropagation(); rewrite(i); }}
              className="inline-flex items-center gap-1 text-violet-300 hover:text-violet-200 disabled:opacity-50"><Sparkles className="h-3 w-3" />Rewrite for {KIND_NAMES[scene.kind ?? 'story']}</button>
            <button type="button" onClick={event => { event.stopPropagation(); setRetyped(null); }} className="hover:text-zinc-300">Keep it</button>
          </div>}
        </div>
        <div className="flex shrink-0 flex-col items-center justify-between">
          <span className="flex items-center gap-1 text-[11px] tabular-nums text-zinc-500">
            {p.changed?.has(i) && <Wand2 className="h-3 w-3 text-sky-400" aria-label="Changed by the director" />}
            {sceneIsStyled(scene) && <Paintbrush className="h-3 w-3 text-violet-400" aria-label="Has its own style" />}{sceneLengths(p.reel)[i]}s</span>
          <div className="flex">
            <IconButton aria-label={scene.locked ? `Unlock scene ${i + 1}` : `Lock scene ${i + 1}`} aria-pressed={!!scene.locked}
              title={scene.locked ? 'Locked: the AI director leaves this scene alone' : 'Lock so the AI director leaves this scene alone'}
              className={scene.locked ? 'text-amber-300' : undefined}
              onClick={event => { event.stopPropagation(); p.onEdit(i, { locked: scene.locked ? null : true }); }}>
              {scene.locked ? <Lock className="h-3.5 w-3.5" /> : <LockOpen className="h-3.5 w-3.5" />}</IconButton>
            {p.canWrite && <IconButton aria-label={`Rewrite scene ${i + 1}`} title={`Rewrite this ${KIND_NAMES[scene.kind ?? 'story'].toLowerCase()} from the article`}
              loading={p.rewriting === i} disabled={p.busy} onClick={event => { event.stopPropagation(); rewrite(i); }}><Sparkles className="h-3.5 w-3.5" /></IconButton>}
            {scene.image_id && <IconButton aria-label="Show whole photo" title="Show whole photo (blurred fill)" aria-pressed={scene.fit === 'blur'}
              className={scene.fit === 'blur' ? 'text-violet-300' : undefined}
              onClick={event => { event.stopPropagation(); p.onEdit(i, { fit: scene.fit === 'blur' ? 'cover' : 'blur' }); }}><Frame className="h-3.5 w-3.5" /></IconButton>}
            <IconButton aria-label="Move up" disabled={i === 0} onClick={event => { event.stopPropagation(); p.onMove(i, i - 1); }}><ArrowUp className="h-3.5 w-3.5" /></IconButton>
            <IconButton aria-label="Move down" disabled={i === p.reel.scenes.length - 1} onClick={event => { event.stopPropagation(); p.onMove(i, i + 1); }}><ArrowDown className="h-3.5 w-3.5" /></IconButton>
            <IconButton aria-label="Delete scene" disabled={p.reel.scenes.length < 2} onClick={event => { event.stopPropagation(); p.onRemove(i); }}><Trash2 className="h-3.5 w-3.5" /></IconButton>
          </div>
        </div>
      </li>)}
    </ol>

    <div className="flex gap-2">
      <Button variant="outline" size="sm" loading={p.adding} disabled={p.busy || p.reel.scenes.length >= MAX_SCENES} onClick={p.onAdd}><Plus className="h-3.5 w-3.5" />Scene</Button>
      <Button variant="outline" size="sm" loading={p.addingPhotos} disabled={p.busy} onClick={p.onPhotos} title="Choose photos, or copy one and press Ctrl+V"><ImagePlus className="h-3.5 w-3.5" />Photos</Button>
    </div>
  </section>;
}
