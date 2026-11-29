import { useState } from 'react';
import { Bookmark, Film, Image as ImageIcon, ImagePlus, Sparkles, Wand2, X } from 'lucide-react';
import { useArticlePaste } from '../hooks/useArticlePaste';
import { useFileDrop } from '../hooks/useFileDrop';
import { usePastedImages } from '../hooks/usePastedImages';
import { loadAISettings, modelLabel } from '../services/aiSettings';
import type { WriteRequest } from '../services/reelCreator';
import { sourceKind } from '../services/reelDocument';
import type { HouseStyle, LookInfo, ReelAsset, ReelGoal } from '../types/reelCreator';
import { ArticlePasteNote } from './reel-creator/ArticlePasteNote';
import { GoalPicker } from './reel-creator/GoalPicker';
import { Thumb } from './reel-creator/Thumb';
import { Button } from './ui/Button';
import { Input } from './ui/Input';
import { Select } from './ui/Select';
import { Textarea } from './ui/Textarea';

export type StudioKind = 'reel' | 'ai' | 'images';

interface Props {
  /** The studio is on screen, so a paste is meant for it. */
  active: boolean;
  busy: boolean;
  editor: StudioKind;
  onEditor: (editor: StudioKind) => void;
  /** AI Studio's parts loaded; without them only Reel Studio can start a reel. */
  aiReady: boolean;
  looks: LookInfo[];
  houseStyles: HouseStyle[];
  recipes: { value: string; label: string }[];
  goal: ReelGoal;
  onGoal: (goal: ReelGoal) => void;
  importImages: (limit: number, files?: File[]) => Promise<ReelAsset[]>;
  onCreate: (source: string, look: WriteRequest['look'], photos: ReelAsset[], goal: ReelGoal, house?: HouseStyle) => void;
  onCompose: (source: string, photos: ReelAsset[], scenario: string, recipe: string | null, goal: ReelGoal) => void;
  onBlank: () => void;
  /** A reel from finished images as they are: no article, no AI. */
  onImages: (photos: ReelAsset[]) => void;
}

const EDITORS: { id: StudioKind; name: string; note: string; icon: JSX.Element }[] = [
  { id: 'reel', name: 'Reel Studio', note: 'Pick a look; you shape the words and style', icon: <Film className="h-4 w-4 text-violet-400" aria-hidden="true" /> },
  { id: 'ai', name: 'AI Studio', note: 'The AI picks each scene’s layout, motion and transitions', icon: <Wand2 className="h-4 w-4 text-sky-400" aria-hidden="true" /> },
  { id: 'images', name: 'From my images', note: 'Finished images as they are: no AI, no added text', icon: <ImageIcon className="h-4 w-4 text-emerald-400" aria-hidden="true" /> },
];
/** Photos a reel starts with: one per scene. */
const MAX_PHOTOS: Record<StudioKind, number> = { reel: 8, ai: 7, images: 8 };
const SCENARIOS = ['Calm explainer', 'Urgent update', 'Energetic, for younger viewers', 'Serious and respectful'];
/** The shared Select cannot hold an empty value; this stands for "let the AI choose". */
const AUTO = '__auto';

/** The one first step for both editors: the article, the goal, photos, and which editor makes the reel. */
export function StudioStart(p: Props) {
  const { busy, editor } = p;
  const [source, setSource] = useState('');
  const articlePaste = useArticlePaste(source, setSource);
  const [photos, setPhotos] = useState<ReelAsset[]>([]);
  const [loading, setLoading] = useState(false);
  const [problem, setProblem] = useState('');
  const [look, setLook] = useState<WriteRequest['look']>('auto');
  const [houseId, setHouseId] = useState<string | null>(null);
  const house = p.houseStyles.find(style => style.id === houseId);
  const [scenario, setScenario] = useState('');
  const [recipe, setRecipe] = useState('');
  const max = MAX_PHOTOS[editor];
  const room = max - photos.length;

  const addPhotos = async (files?: File[]) => {
    setProblem(''); setLoading(true);
    try { const added = await p.importImages(room, files); setPhotos(old => [...old, ...added]); }
    catch (err) { setProblem(err instanceof Error ? err.message : 'Could not add photos.'); }
    finally { setLoading(false); }
  };
  const drop = useFileDrop(files => { void addPhotos(files); }, busy || loading || room <= 0);
  const pasting = usePastedImages(files => addPhotos(files), p.active && !busy && !loading && room > 0, setProblem);
  const images = editor === 'images';
  const ready = images ? photos.length > 0 : sourceKind(source) !== 'empty';
  const chips = [{ id: 'auto', name: 'Auto', accent: '#a1a1aa' }, ...p.looks.filter(l => l.id !== 'image')];  // an image reel starts from its own option
  const create = () => {
    const used = photos.slice(0, max);
    if (images) p.onImages(used);
    else if (editor === 'ai') p.onCompose(source, used, scenario, recipe || null, p.goal);
    else p.onCreate(source, look, used, p.goal, house);
  };

  return <div {...drop.handlers} className={`mx-auto flex w-full max-w-2xl flex-col gap-4 rounded-2xl border p-5 transition-colors ${drop.dragging ? 'border-violet-500 bg-violet-950/20' : 'border-zinc-800 bg-zinc-950'}`}>
    <div role="radiogroup" aria-label="Editor" className="grid grid-cols-3 gap-2">
      {EDITORS.map(item => {
        const off = item.id === 'ai' && !p.aiReady;
        return <button key={item.id} type="button" role="radio" aria-checked={editor === item.id} disabled={busy || off} onClick={() => p.onEditor(item.id)}
          title={off ? 'AI Studio could not load its parts. Reopen the app to try again.' : undefined}
          className={`rounded-xl border p-3 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${editor === item.id
            ? item.id === 'ai' ? 'border-sky-500 bg-sky-950/30' : item.id === 'images' ? 'border-emerald-500 bg-emerald-950/30' : 'border-violet-500 bg-violet-950/30' : 'border-zinc-800 hover:border-zinc-600'}`}>
          <span className="flex items-center gap-2 text-sm font-medium text-zinc-100">{item.icon}{item.name}</span>
          <span className="mt-0.5 block text-xs text-zinc-500">{item.note}</span>
        </button>;
      })}
    </div>

    {images && <p className="text-sm text-zinc-400">Add your finished images. Each one becomes a scene that fills the whole video, exactly
      as it is, with music. The video takes the first image’s shape (9:16, 2:3 or 4:5) so nothing is cut off.</p>}
    {!images && <>
    <Textarea value={source} onChange={event => setSource(event.target.value)} onPaste={articlePaste.onPaste} rows={7} disabled={busy}
      aria-label="Article link or text" placeholder="Paste a news link or the article text"
      className="resize-none text-sm leading-relaxed" />
    <ArticlePasteNote restore={articlePaste.restore} />

    <GoalPicker goal={p.goal} onGoal={p.onGoal} disabled={busy} />
    </>}

    {images ? null : editor === 'reel'
      ? <div role="radiogroup" aria-label="Look" className="flex flex-wrap gap-2">
        {p.houseStyles.map(style => <button key={style.id} type="button" role="radio" aria-checked={house?.id === style.id}
          onClick={() => setHouseId(style.id)}
          className={`flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs transition-colors ${house?.id === style.id ? 'border-violet-400 bg-violet-950/40 text-white' : 'border-zinc-800 text-zinc-400 hover:border-zinc-600 hover:text-zinc-200'}`}>
          <Bookmark className="h-3 w-3" style={{ color: style.accent ?? p.looks.find(l => l.id === style.look)?.accent }} aria-hidden="true" />{style.name}
        </button>)}
        {chips.map(chip => <button key={chip.id} type="button" role="radio" aria-checked={!house && look === chip.id}
          onClick={() => { setHouseId(null); setLook(chip.id as WriteRequest['look']); }}
          className={`flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs transition-colors ${!house && look === chip.id ? 'border-zinc-300 bg-zinc-800 text-white' : 'border-zinc-800 text-zinc-400 hover:border-zinc-600 hover:text-zinc-200'}`}>
          <span className="h-2.5 w-2.5 rounded-full" style={{ background: chip.accent }} />{chip.name}
        </button>)}
      </div>
      : <div className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_12rem]">
          <label className="block text-xs font-medium text-zinc-300">Scenario <span className="font-normal text-zinc-500">(optional)</span>
            <Input value={scenario} maxLength={300} className="mt-1.5" placeholder="What should it feel like?" onChange={event => setScenario(event.target.value)} />
          </label>
          <div className="space-y-1.5"><p className="text-xs font-medium text-zinc-300">Recipe</p>
            <Select ariaLabel="Recipe" value={recipe || AUTO} options={[{ value: AUTO, label: 'Let the AI choose' }, ...p.recipes]}
              onValueChange={value => setRecipe(value === AUTO ? '' : value)} /></div>
        </div>
        <div className="flex flex-wrap gap-1.5">{SCENARIOS.map(text => <button key={text} type="button" onClick={() => setScenario(text)}
          className={`rounded-full border px-2.5 py-1 text-[11px] ${scenario === text ? 'border-sky-500 text-sky-200' : 'border-zinc-800 text-zinc-400 hover:border-zinc-600 hover:text-zinc-200'}`}>{text}</button>)}</div>
      </div>}

    <div className="flex flex-wrap items-center gap-2">
      {photos.map((photo, i) => <div key={photo.id} className={`group relative h-12 w-12 overflow-hidden rounded-lg border border-zinc-800 ${i >= max ? 'opacity-40' : ''}`}>
        <Thumb id={photo.id} className="h-full w-full" />
        <button type="button" aria-label={`Remove photo ${i + 1}`} onClick={() => setPhotos(old => old.filter(x => x.id !== photo.id))}
          className="absolute inset-0 flex items-center justify-center bg-black/60 opacity-0 transition-opacity focus:opacity-100 group-hover:opacity-100"><X className="h-4 w-4" /></button>
      </div>)}
      {photos.length > 0 && <span className="text-xs text-zinc-500">{Math.min(photos.length, max)} {Math.min(photos.length, max) === 1 ? 'scene' : 'scenes'}
        {photos.length > max && ` · AI Studio uses the first ${max}`}</span>}
      {room > 0 && <Button type="button" variant="outline" size="sm" loading={loading || pasting} disabled={busy}
        onClick={() => { void addPhotos(); }}><ImagePlus className="h-3.5 w-3.5" />Photos</Button>}
      {room > 0 && <span className="text-xs text-zinc-500">{pasting ? 'Adding the pasted photo…' : 'or copy a photo and press Ctrl+V'}</span>}
    </div>

    {problem && <p role="alert" className="text-xs text-red-400">{problem}</p>}

    <div className="flex items-center justify-between gap-3">
      {images ? <span />
        : editor === 'reel'
        ? <button type="button" onClick={p.onBlank} disabled={busy} className="text-xs text-zinc-500 underline-offset-2 hover:text-zinc-300 hover:underline">Write it myself</button>
        : <span className="text-[11px] text-zinc-500">Writing with {modelLabel(loadAISettings(), 'write')}</span>}
      <Button type="button" size="lg" loading={busy} disabled={!ready || busy} onClick={create}>
        {images ? <Film className="h-4 w-4" /> : <Sparkles className="h-4 w-4" />}{editor === 'ai' ? 'Compose reel' : 'Create reel'}
      </Button>
    </div>
  </div>;
}
