import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { CircleAlert, Eye, Film, ImagePlus, Lock, LockOpen, Mic, Play, RefreshCw, Send, ShieldCheck, Sparkles, Trash2, X } from 'lucide-react';
import type { useAIReelStudio } from '../../hooks/useAIReelStudio';
import { recipeOptions } from '../../services/compositionDocument';
import { usePastedImages } from '../../hooks/usePastedImages';
import { compositionApi } from '../../services/compositionApi';
import { loadAISettings, modelLabel } from '../../services/aiSettings';
import { reelApi } from '../../services/reelCreator';
import type { Composition, CompositionScene, Part, PartKind, PartsCatalog } from '../../types/composition';
import type { ReelJob, StyleRole } from '../../types/reelCreator';
import { Alert } from '../ui/Alert';
import { Button } from '../ui/Button';
import { Checkbox } from '../ui/Checkbox';
import { IconButton } from '../ui/IconButton';
import { Select } from '../ui/Select';
import { Spinner } from '../ui/Spinner';
import { Textarea } from '../ui/Textarea';
import { DirectorPanel } from '../reel-creator/DirectorPanel';
import { CoachPanel } from './CoachPanel';
import { MusicPanel } from './MusicPanel';
import { Thumb } from '../reel-creator/Thumb';
import { PhotoControls, PhotoDrag } from '../reel-creator/PhonePreview';
import { useSceneLayout } from '../../hooks/useSceneLayout';

interface Props {
  active: boolean;
  /** The reel being edited; the Studio page holds it, so its Recent list and Start screen serve both editors. */
  studio: ReturnType<typeof useAIReelStudio>;
  /** The Studio page's Recent reels and New, shown first in the header. */
  nav: ReactNode;
}

const PACING = [{ value: 'calm', label: 'Calm pace' }, { value: 'normal', label: 'Normal pace' }, { value: 'fast', label: 'Fast pace' }];
const KIND_LABEL = { story: 'Story', stat: 'Figure', quote: 'Quote', end: 'End card' } as const;
/** The shared Select cannot hold an empty value; this stands for "keep the default". */
const DEFAULT = '__default';

/** The parts of one kind a scene can use, as Select options, with the recipe's own choice first. */
function options(catalog: PartsCatalog, kind: PartKind, scene: CompositionScene, keep?: string) {
  const fits = (p: Part) => p.kind === kind && p.applies_to.includes(scene.kind) && (!p.needs_photo || !!scene.background.image_id);
  const list = catalog.parts.filter(p => fits(p) && p.label !== keep).map(p => ({ value: p.id, label: p.label }));
  return keep ? [{ value: DEFAULT, label: keep }, ...list] : list;
}
const hint = (catalog: PartsCatalog, kind: PartKind, id: string | null | undefined) => catalog.parts.find(p => p.kind === kind && p.id === id)?.use_when ?? '';

function Preview({ active, composition, scene, onScene, video, onFrame }: { active: boolean; composition: Composition; scene: number; onScene: (i: number) => void; video: string;
  onFrame: (patch: Pick<CompositionScene['background'], 'focal_x' | 'focal_y'>) => void }) {
  const player = useRef<HTMLVideoElement>(null);
  useEffect(() => { if (!active) player.current?.pause(); }, [active]);
  const [poster, setPoster] = useState('');
  const [problem, setProblem] = useState('');
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let url = '';
    const timer = window.setTimeout(() => {
      compositionApi.poster(composition, Math.min(scene, composition.scenes.length - 1), controller.signal).then(blob => {
        url = URL.createObjectURL(blob);
        setPoster(old => { if (old) URL.revokeObjectURL(old); return url; });
        setProblem('');
      }).catch(err => { if (!controller.signal.aborted) setProblem(err instanceof Error ? err.message : 'Preview unavailable.'); });
    }, 300);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [active, composition, scene]);
  useEffect(() => () => { setPoster(old => { if (old) URL.revokeObjectURL(old); return ''; }); }, []);
  const [moving, setMoving] = useState(false);
  const index = Math.min(scene, composition.scenes.length - 1);
  const background = composition.scenes[index]?.background;
  useEffect(() => { setMoving(false); }, [scene, background?.image_id]);
  const layout = useSceneLayout(active && !video && !!background?.image_id, composition, index);
  const box = !video && poster ? layout?.photo ?? null : null;
  const shape = { '9:16': 'aspect-[9/16]', '4:5': 'aspect-[4/5]', '2:3': 'aspect-[2/3]' }[composition.ratio];
  return <div className="mx-auto w-full max-w-[300px] space-y-2">
    <div className={`relative overflow-hidden rounded-[28px] border-4 border-zinc-800 bg-zinc-900 ${shape}`}>
      {video ? <video ref={player} src={video} controls playsInline className="h-full w-full object-cover" />
        : poster ? <img src={poster} alt={`Scene ${scene + 1} preview`} className="h-full w-full object-cover" />
        : <div className="flex h-full items-center justify-center"><Spinner label="Drawing the preview" className="text-zinc-500" /></div>}
      {box && moving && background && <PhotoDrag scene={background} box={box} onFrame={onFrame} poster={poster} />}
    </div>
    {box && background && <div className="flex justify-center"><PhotoControls scene={background} moving={moving} onMoving={setMoving} onFrame={onFrame} /></div>}
    {problem && <p role="alert" className="text-[11px] text-amber-300">{problem}</p>}
    <div className="flex justify-center gap-1.5" role="tablist" aria-label="Scenes">
      {composition.scenes.map((_, i) => <button key={i} type="button" role="tab" aria-selected={i === scene} aria-label={`Scene ${i + 1}`} onClick={() => onScene(i)}
        className={`h-2 rounded-full transition-all ${i === scene ? 'w-6 bg-sky-400' : 'w-2 bg-zinc-700 hover:bg-zinc-500'}`} />)}
    </div>
  </div>;
}

function SceneCard({ scene, index, count, catalog, selected, busy, regenerating, onSelect, onEdit, onRemove, onRegenerate }: {
  scene: CompositionScene; index: number; count: number; catalog: PartsCatalog; selected: boolean; busy: boolean; regenerating: boolean;
  onSelect: () => void; onEdit: (patch: Partial<CompositionScene>) => void; onRemove: () => void; onRegenerate: () => void;
}) {
  const role = (r: StyleRole) => scene.styles[r]?.animation ?? '';
  const setRole = (r: StyleRole, animation: string) =>
    onEdit({ styles: { ...scene.styles, [r]: { ...(scene.styles[r] ?? {}), animation: animation || null } } });
  const chip = (label: string, kind: PartKind, value: string, change: (v: string) => void, keep?: string) =>
    <div className="min-w-0 space-y-1" title={hint(catalog, kind, value)}>
      <p className="text-[10px] uppercase tracking-wide text-zinc-500">{label}</p>
      <Select ariaLabel={`Scene ${index + 1} ${label.toLowerCase()}`} value={value || DEFAULT} options={options(catalog, kind, scene, keep)}
        onValueChange={v => change(v === DEFAULT ? '' : v)} />
    </div>;
  return <li onClick={onSelect} onFocusCapture={onSelect}
    className={`space-y-2.5 rounded-xl border p-3 transition-colors ${selected ? 'border-sky-600/70 bg-zinc-900/60' : 'border-zinc-800'}`}>
    <div className="flex items-start gap-3">
      <div className="h-[72px] w-[72px] shrink-0 overflow-hidden rounded-lg border border-zinc-800"><Thumb id={scene.background.image_id} className="h-full w-full" /></div>
      <div className="min-w-0 flex-1 space-y-1.5">
        <div className="flex items-center gap-2 text-[11px] text-zinc-500">Scene {index + 1} · {KIND_LABEL[scene.kind]}
          {scene.kind === 'stat' && scene.stat && <span className="rounded bg-zinc-800 px-1.5 text-zinc-300">{scene.stat}</span>}</div>
        {/* Every layout is all headline, sized down to fit; there is no detail line. */}
        <Textarea value={scene.headline} maxLength={600} rows={3} aria-label={`Scene ${index + 1} headline`} onChange={event => onEdit({ headline: event.target.value })} className="resize-y text-sm font-medium" />
        <Textarea value={scene.say ?? ''} maxLength={SAY_LIMIT} rows={2} aria-label={`Scene ${index + 1} voice says`}
          placeholder={`Voice says (optional): ${screenWords(scene) || 'the screen text'}`} onChange={event => onEdit({ say: event.target.value })}
          title="Narration for this scene. Leave empty to read the headline. Up to about 18 seconds." className="text-xs" />
      </div>
      <IconButton aria-label={scene.locked ? `Unlock scene ${index + 1}` : `Lock scene ${index + 1}`} aria-pressed={!!scene.locked} disabled={busy}
        title={scene.locked ? 'Locked: the AI leaves this scene alone' : 'Lock so the AI leaves this scene alone'} className={scene.locked ? 'text-amber-300' : undefined}
        onClick={event => { event.stopPropagation(); onEdit({ locked: scene.locked ? null : true }); }}>
        {scene.locked ? <Lock className="h-3.5 w-3.5" /> : <LockOpen className="h-3.5 w-3.5" />}</IconButton>
      <IconButton aria-label={`Regenerate scene ${index + 1}`} disabled={busy || !!scene.locked}
        title={scene.locked ? 'Unlock the scene to regenerate it' : 'Write this scene again from the article, with new parts. Undo is in the Director panel.'}
        onClick={event => { event.stopPropagation(); onRegenerate(); }}>
        {regenerating ? <Spinner className="h-3.5 w-3.5" /> : <RefreshCw className="h-3.5 w-3.5" />}</IconButton>
      <IconButton aria-label={`Delete scene ${index + 1}`} disabled={busy || count <= 1} title={count <= 1 ? 'A reel needs at least one scene' : 'Delete this scene'}
        className="hover:text-red-400" onClick={event => { event.stopPropagation(); onRemove(); }}><Trash2 className="h-3.5 w-3.5" /></IconButton>
    </div>
    <div className="grid grid-cols-2 gap-2 lg:grid-cols-3">
      {chip('Layout', 'layout', scene.layout, layout => onEdit({ layout: layout as CompositionScene['layout'] }))}
      {chip('Camera', 'camera', scene.camera ?? '', camera => onEdit({ camera: (camera || null) as CompositionScene['camera'] }), 'Recipe default')}
      {index > 0 && chip('Transition in', 'transition', scene.transition ?? '', t => onEdit({ transition: (t || null) as CompositionScene['transition'] }), 'Crossfade')}
      {chip('Headline', 'animation', role('headline'), a => setRole('headline', a), 'Layout default')}
      {scene.kind === 'quote' && scene.attribution && chip('Quote credit', 'animation', role('detail'), a => setRole('detail', a), 'Layout default')}
      {chip('Then', 'emphasis', scene.emphasis ?? '', e => onEdit({ emphasis: (e || null) as CompositionScene['emphasis'] }), 'Stays still')}
      {chip('Exit', 'exit', scene.exit ?? '', e => onEdit({ exit: (e || null) as CompositionScene['exit'] }), 'Fade')}
      {(scene.kind === 'stat' || scene.kind === 'quote') && chip(scene.kind === 'stat' ? 'Figure' : 'Quote mark', 'animation', role('lead'), a => setRole('lead', a), 'Layout default')}
    </div>
    {index === count - 1 && scene.kind !== 'end' && <p className="text-[11px] text-zinc-500">Tip: an end card asks viewers to comment or read on.</p>}
  </li>;
}

const VOICES = ['Kore', 'Puck', 'Charon', 'Aoede', 'Fenrir', 'Leda', 'Orus', 'Zephyr', 'Schedar', 'Sulafat'].map(v => ({ value: v, label: v }));

const SAY_LIMIT = 280;
/** The director's instruction to write one scene again: new words from the article and new parts, nothing else changed. */
const regenerate = (s: CompositionScene, i: number) => `Regenerate scene ${i + 1} only. Write it again from the article: a different headline, detail and highlight `
  + `than "${s.headline}"${s.kind === 'end' ? ', still an end card' : ''}, with facts not already used in the other scenes where possible. Then choose a layout, camera, `
  + `entrance and emphasis that suit the new words and differ from now. Change no other scene.`;
const QUALITY = [{ value: 'fhd', label: 'Full HD · 1080p' }, { value: 'hd', label: 'HD · 720p' }, { value: 'sd', label: 'SD · 480p, smallest file' }];
const fileSize = (bytes: number) => bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : bytes >= 1024 ** 2 ? `${(bytes / 1024 ** 2).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.round(seconds % 60)).padStart(2, '0')}`;
/** "1080 × 1920 · 0:42 · 12.4 MB": what the finished file is. */
const videoFacts = (o: NonNullable<ReelJob['output']>) =>
  [o.width && o.height ? `${o.width} × ${o.height}` : '', o.seconds ? clock(o.seconds) : '', fileSize(o.size_bytes)].filter(Boolean).join(' · ');
/** What a scene's screen text reads as aloud (the backend writes the same). */
const screenWords = (s: CompositionScene) => [s.kind === 'stat' ? s.stat : '', s.headline, s.detail, s.kind === 'quote' ? s.attribution : ''].filter(Boolean).join(' ');
/** What each scene will say aloud: its own script, or its screen text. */
const narrationLength = (c: Composition) => c.scenes.reduce((n, s) => n + (s.say?.trim() || screenWords(s)).length, 0);
const CAPTION_SIZES = [{ value: 'small', label: 'Small' }, { value: 'medium', label: 'Medium' }, { value: 'large', label: 'Large' }];
const CAPTION_WORDS = [2, 3, 4, 5, 6].map(n => ({ value: String(n), label: `Up to ${n} words` }));

function VoicePanel({ composition, busy, voicing, scripting, note, onAdd, onRemove, onCaptions, onChange, onScript }: { composition: Composition; busy: boolean;
  voicing: boolean; scripting: boolean; note: string; onAdd: (voice: string) => void; onRemove: () => void; onCaptions: (on: boolean) => void;
  onChange: (patch: Partial<Composition>) => void; onScript: () => void }) {
  const [voice, setVoice] = useState('Kore');
  const voiced = composition.scenes.some(s => s.voice);
  const stale = composition.scenes.some(s => s.voice && !s.voice.text.includes((s.say?.trim() || s.headline.trim()).replace(/[.!?]$/, '')));
  const captioned = voiced && composition.captions === 'voice';
  return <section aria-label="Voice and captions" className="space-y-2 rounded-xl border border-zinc-800 bg-zinc-950/60 p-3">
    <div className="flex items-center gap-2"><Mic className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" /><h3 className="text-xs font-semibold text-zinc-100">Voice and captions</h3>
      <span className="ml-auto text-[10px] text-zinc-500">Gemini voice · English</span></div>
    <div className="flex flex-wrap items-end gap-2">
      <div className="w-32 space-y-1"><p className="text-[10px] uppercase tracking-wide text-zinc-500">Voice</p>
        <Select ariaLabel="Voice" value={voice} options={VOICES} onValueChange={setVoice} /></div>
      <Button variant="outline" size="sm" loading={scripting} disabled={busy} onClick={onScript}
        title="The AI writes what each unlocked scene says aloud, from the article: fuller than the screen text, checked against it. You can edit each line."><Sparkles className="h-3.5 w-3.5" />Write voice script</Button>
      <Button size="sm" loading={voicing} disabled={busy} onClick={() => onAdd(voice)}
        title="Each scene reads its own script, or its headline and detail. Text that has not changed is not voiced again.">
        {voiced ? 'Update voiceover' : 'Add voiceover'} <span className="text-[10px] opacity-70">~{narrationLength(composition).toLocaleString()} characters</span></Button>
      {voiced && <>
        <div className="w-40 space-y-1"><p className="text-[10px] uppercase tracking-wide text-zinc-500">Captions</p>
          <Select ariaLabel="Captions" value={composition.captions === 'voice' ? 'voice' : 'off'} options={[{ value: 'voice', label: 'Follow the voice' }, { value: 'off', label: 'Off' }]}
            onValueChange={value => onCaptions(value === 'voice')} /></div>
        {captioned && <>
          <div className="w-28 space-y-1"><p className="text-[10px] uppercase tracking-wide text-zinc-500">Caption size</p>
            <Select ariaLabel="Caption size" value={composition.caption_size ?? 'medium'} options={CAPTION_SIZES}
              onValueChange={value => onChange({ caption_size: value as Composition['caption_size'] })} /></div>
          <div className="w-36 space-y-1"><p className="text-[10px] uppercase tracking-wide text-zinc-500">On screen</p>
            <Select ariaLabel="Caption words at once" value={String(composition.caption_words ?? 4)} options={CAPTION_WORDS}
              onValueChange={value => onChange({ caption_words: Number(value) })} /></div>
        </>}
        <Button variant="ghost" size="sm" disabled={busy} onClick={onRemove}>Remove voice</Button>
      </>}
    </div>
    <p className="text-[11px] text-zinc-500">Write voice script fills each scene's "Voice says" box from the article, so the voice tells more than the screen shows. Edit any line, then voice it.</p>
    {stale && <p className="text-[11px] text-amber-300">Some scenes changed after they were voiced. Update the voiceover so it matches.</p>}
    {note && <p className="text-[11px] text-zinc-400" aria-live="polite">{note}</p>}
  </section>;
}

/** AI Reel Studio: the AI composes each scene from independent parts; the operator can change any part or ask the director. */
export function AIReelStudio({ active, studio, nav }: Props) {
  const { doc, catalog, busy, job, fresh } = studio;
  const [scene, setScene] = useState(0);
  const [regenerating, setRegenerating] = useState<number | null>(null);
  const [video, setVideo] = useState('');
  useEffect(() => { setScene(0); }, [studio.draftId]);
  useEffect(() => { if (doc) setScene(i => Math.min(i, doc.composition.scenes.length - 1)); }, [doc]);
  const done = job && fresh && job.state === 'completed' ? job : null;
  useEffect(() => {
    setVideo('');
    if (!active || !done) return;
    let url = '', cancelled = false;
    reelApi.video(done.id).then(blob => { if (!cancelled) { url = URL.createObjectURL(blob); setVideo(url); } }).catch(() => undefined);
    return () => { cancelled = true; if (url) URL.revokeObjectURL(url); };
  }, [active, done?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const recipes = useMemo(() => recipeOptions(catalog), [catalog]);
  usePastedImages(files => studio.pastePhotos(files), !!(active && doc && !busy), studio.setError);
  const changed = useMemo(() => new Set((studio.directed?.changes ?? []).flatMap(c => c.scene ? [c.scene - 1] : [])), [studio.directed]);

  if (!doc || !catalog) return null;

  const rendering = busy === 'render' || studio.working;
  // In the editor each column scrolls on its own on wide screens: the preview and director stay in reach of any scene.
  return <div className="mx-auto flex w-full max-w-6xl flex-col gap-4 p-4 lg:h-full lg:p-6 lg:pb-0">
    <header className="flex items-center gap-3">
      {nav}
      <span className="ml-auto text-xs text-zinc-500" aria-live="polite">{studio.saveState}</span>
    </header>
    {studio.error && <Alert variant="danger" role="alert">{studio.error}</Alert>}

    <div className="grid gap-6 lg:min-h-0 lg:flex-1 lg:grid-cols-[320px_minmax(0,1fr)]">
        <div className="space-y-4 lg:min-h-0 lg:overflow-y-auto lg:overscroll-contain lg:pb-6 lg:pr-1" aria-label="Preview and director">
          <Preview active={active} composition={doc.composition} scene={scene} onScene={setScene} video={video}
            onFrame={patch => studio.editScene(scene, { background: { ...doc.composition.scenes[scene].background, ...patch } })} />
          <DirectorPanel model={modelLabel(loadAISettings(), 'direct')} busy={!!busy} directing={busy === 'direct'} result={studio.directed}
            onDirect={instruction => { void studio.direct(instruction); }} onUndo={studio.undoDirected} onScene={setScene} />
          <div className="mx-auto flex w-full max-w-[300px] flex-col gap-2">
            {rendering && job && <div className="flex items-center justify-between text-xs text-zinc-400"><span>{job.kind === 'preview' ? 'Making preview' : 'Rendering'}… {Math.round((job.progress ?? 0) * 100)}%</span>
              <button type="button" className="text-zinc-500 hover:text-zinc-200" onClick={() => { void studio.cancelJob(); }}>Cancel</button></div>}
            {job?.state === 'failed' && fresh && <p className="text-[11px] text-red-400">{job.error || 'The render failed.'}</p>}
            {done?.output && <p className="text-center text-[11px] text-zinc-400" aria-label="Video size">{videoFacts(done.output)}</p>}
            {done?.kind === 'preview' && <p className="text-center text-[11px] text-zinc-500">Quick preview at lower quality. Make video for the full-quality file to post.</p>}
            <Button variant="outline" loading={rendering && job?.kind === 'preview'} disabled={!!busy || rendering}
              title="A quick lower-quality video with all the motion, voice and music, to check before making the full video"
              onClick={() => { void studio.startRender('preview'); }}><Play className="h-3.5 w-3.5" />{done?.kind === 'preview' ? 'Preview again' : 'Play preview'}</Button>
            <Select ariaLabel="Video quality" value={doc.composition.quality ?? 'fhd'} options={QUALITY} disabled={!!busy || rendering}
              onValueChange={quality => studio.setComposition(c => ({ ...c, quality: quality as Composition['quality'] }))} />
            <Button loading={rendering && job?.kind === 'final'} disabled={!!busy || rendering} onClick={() => { void studio.startRender('final'); }}><Film className="h-3.5 w-3.5" />{done?.kind === 'final' ? 'Render again' : 'Make video'}</Button>
            <Button variant="outline" disabled={done?.kind !== 'final' || !!busy} loading={busy === 'send'} onClick={() => { void studio.send(); }}><Send className="h-3.5 w-3.5" />Use in Posts</Button>
          </div>
        </div>

        <div className="min-w-0 space-y-4 lg:min-h-0 lg:overflow-y-auto lg:overscroll-contain lg:pb-6 lg:pr-1" aria-label="Scenes and settings">
          <div className="flex flex-wrap items-end gap-3">
            <div className="w-48 space-y-1"><p className="text-[10px] uppercase tracking-wide text-zinc-500">Recipe</p>
              <Select ariaLabel="Recipe" value={doc.composition.recipe ?? 'editorial'} options={recipes} disabled={!!busy}
                onValueChange={recipe => { void studio.changeRecipe(recipe); }} /></div>
            <div className="w-40 space-y-1"><p className="text-[10px] uppercase tracking-wide text-zinc-500">Pacing</p>
              <Select ariaLabel="Pacing" value={doc.composition.pacing} options={PACING}
                onValueChange={pacing => studio.setComposition(c => ({ ...c, pacing: pacing as Composition['pacing'] }))} /></div>
            <label className="flex h-9 items-center gap-2 text-xs text-zinc-300" title="Text floats slowly for the whole scene once it is in, alongside each scene's own motion">
              <Checkbox checked={doc.composition.text_drift !== false} ariaLabel="Text drifts"
                onCheckedChange={on => studio.setComposition(c => ({ ...c, text_drift: on }))} />Text drifts</label>
            <Button variant="outline" size="sm" loading={busy === 'review'} disabled={!!busy} onClick={studio.reviewNow}
              title="Fix anything unreadable: text over faces, bright photos, too much motion"><ShieldCheck className="h-3.5 w-3.5" />Check quality</Button>
            <Button variant="outline" size="sm" loading={busy === 'vision'} disabled={!!busy} onClick={studio.visionCheck}
              title="Sends one picture of every scene to the director's AI, which fixes crops and layouts. Costs about 2-3k tokens."><Eye className="h-3.5 w-3.5" />Check with AI</Button>
            <Button variant="outline" size="sm" loading={busy === 'photos'} disabled={!!busy} onClick={() => { void studio.addPhotos(); }} title="Add photos to scenes that have none. You can also paste a picture with Ctrl+V."><ImagePlus className="h-3.5 w-3.5" />Photos</Button>
          </div>
          {studio.notes.length > 0 && <div className="space-y-1 rounded-xl border border-zinc-800 bg-zinc-950/60 p-3 text-[11px]" aria-live="polite">
            <div className="flex items-center justify-between"><p className="font-medium text-zinc-300">Checks</p>
              <button type="button" aria-label="Dismiss quality notes" className="text-zinc-500 hover:text-zinc-200" onClick={() => studio.setNotes([])}><X className="h-3.5 w-3.5" /></button></div>
            {studio.notes.map((note, i) => <p key={i} className={`flex gap-1.5 ${note.rule === 'fit' ? 'text-red-400' : 'text-zinc-400'}`}>
              <CircleAlert className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />{note.scene ? `Scene ${note.scene}: ` : ''}{note.message}</p>)}
          </div>}
          <CoachPanel composition={doc.composition} sourceText={doc.sourceText} goal={doc.goal} busy={!!busy}
            onHook={(headline, highlight) => studio.editScene(0, { headline, highlight })}
            onMove={(from, to) => studio.setComposition(c => { const scenes = [...c.scenes]; const [moved] = scenes.splice(from, 1); scenes.splice(to, 0, moved); return { ...c, scenes }; })}
            onCut={index => studio.removeScene(index)} onDirect={instruction => studio.direct(instruction)} />
          <MusicPanel composition={doc.composition} busy={!!busy}
            onMusic={(music, music_id) => studio.setComposition(c => ({ ...c, music, music_id }))}
            onSting={sting => studio.setComposition(c => ({ ...c, sting }))} />
          <VoicePanel composition={doc.composition} busy={!!busy} voicing={busy === 'voice'} scripting={busy === 'script'} note={studio.voiceNote}
            onScript={() => { void studio.writeScript(); }}
            onAdd={voice => { void studio.addVoiceover(voice); }} onRemove={studio.removeVoiceover}
            onCaptions={on => studio.setComposition(c => ({ ...c, captions: on ? 'voice' : 'off' }))}
            onChange={patch => studio.setComposition(c => ({ ...c, ...patch }))} />
          <ol className="space-y-2" aria-label="Scenes">
            {doc.composition.scenes.map((s, i) => <SceneCard key={i} scene={s} index={i} count={doc.composition.scenes.length} catalog={catalog}
              selected={i === scene || changed.has(i)} busy={!!busy} onSelect={() => setScene(i)} onEdit={patch => studio.editScene(i, patch)}
              regenerating={regenerating === i} onRegenerate={() => { setRegenerating(i); void studio.direct(regenerate(s, i)).finally(() => setRegenerating(null)); }}
              onRemove={() => { studio.removeScene(i); setScene(current => Math.max(0, Math.min(current > i ? current - 1 : current, doc.composition.scenes.length - 2))); }} />)}
          </ol>
          <label className="block text-xs font-medium text-zinc-300">Caption
            <Textarea value={doc.caption} rows={5} className="mt-2" onChange={event => studio.setDoc(d => ({ ...d, caption: event.target.value }))} />
          </label>
          {doc.goal === 'readmore' && <label className="block text-xs font-medium text-zinc-300">First comment
            <Textarea value={doc.comment} rows={2} className="mt-2" onChange={event => studio.setDoc(d => ({ ...d, comment: event.target.value }))} />
          </label>}
          <Button variant="ghost" size="sm" className="text-zinc-500" onClick={() => { void studio.discard(); }}>Delete this reel</Button>
        </div>
      </div>
  </div>;
}
