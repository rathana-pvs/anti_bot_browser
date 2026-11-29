import { useEffect, useMemo, useState } from 'react';
import { Plus } from 'lucide-react';
import { useAIReelStudio } from '../hooks/useAIReelStudio';
import { useReelStudio } from '../hooks/useReelStudio';
import { recipeOptions } from '../services/compositionDocument';
import { draftTitle, hasContent } from '../services/reelDocument';
import type { CreatedReelMedia } from '../types/reelCreator';
import { AIReelStudio } from './ai-reel-studio/AIReelStudio';
import { ReelCreator } from './reel-creator/ReelCreator';
import { ReelCreatorBoundary } from './reel-creator/ReelCreatorBoundary';
import { StudioStart, type StudioKind } from './StudioStart';
import { Alert } from './ui/Alert';
import { Button } from './ui/Button';
import { Select } from './ui/Select';
import { Spinner } from './ui/Spinner';
import './reel-creator/reelCreator.css';

const STUDIO_KEY = 'studio_mode';
const savedStudio = (): StudioKind => { try { const kind = localStorage.getItem(STUDIO_KEY); return kind === 'ai' || kind === 'images' ? kind : 'reel'; } catch { return 'reel'; } };
const rememberStudio = (kind: StudioKind) => { try { localStorage.setItem(STUDIO_KEY, kind); } catch { /* A per-viewer convenience. */ } };
const short = (text: string) => { const line = text.replace(/\s+/g, ' ').trim(); return line.length > 48 ? line.slice(0, 47) + '…' : line; };

/**
 * One Studio for both editors: one Recent reels list, one Start screen that picks the editor, and the open reel in
 * the editor that made it. Reel Studio reels and AI Studio reels are different documents, so a reel stays in its editor.
 */
export function StudioPage({ active, onUseReel }: { active: boolean; onUseReel: (media: CreatedReelMedia) => void }) {
  const reel = useReelStudio(active, onUseReel);
  const ai = useAIReelStudio(active, onUseReel);
  const [kind, setKindState] = useState<StudioKind>(savedStudio);
  const setKind = (next: StudioKind) => { setKindState(next); rememberStudio(next); };
  /** "Write it myself": a blank Reel Studio reel opened past the Start screen. */
  const [blank, setBlank] = useState(false);
  useEffect(() => { setBlank(false); }, [reel.draftId]);

  const aiReady = ai.loaded && !!ai.catalog;
  const reelOpen = hasContent(reel.doc.reel) || reel.doc.reel.scenes.some(s => s.image_id) || blank;
  const aiOpen = aiReady && !!ai.doc;
  // An AI reel needs AI Studio's parts; without them the Start screen offers Reel Studio only.
  const editor: StudioKind = kind === 'ai' && !aiReady && ai.error ? 'reel' : kind;
  const open = editor === 'ai' ? aiOpen : reelOpen;

  const recent = useMemo(() => [
    ...reel.drafts.map(d => ({ value: `reel:${d.id}`, label: draftTitle(d.reel), at: d.updated_at })),
    ...ai.drafts.map(d => ({ value: `ai:${d.id}`, label: `AI · ${short(d.reel.scenes.find(s => s.headline)?.headline ?? '') || 'Untitled reel'}`, at: d.updated_at })),
  ].sort((a, b) => b.at - a.at), [reel.drafts, ai.drafts]);
  const current = open ? `${editor}:${editor === 'ai' ? ai.draftId : reel.draftId}` : '';
  const busy = !!reel.busy || !!ai.busy;

  const pick = (value: string) => {
    const [which, id] = value.split(':') as [StudioKind, string];
    if (which === 'ai') ai.open(ai.drafts.find(d => d.id === id) ?? null);
    else reel.open(reel.drafts.find(d => d.id === id) ?? null);
    setKind(which);
  };
  /** A new reel starts on the Start screen; the drafts already open are saved and stay in Recent reels. */
  const startNew = () => { reel.open(null); if (aiReady) ai.open(null); setBlank(false); };

  const nav = <>
    {recent.length > 0 && <div className="w-80 max-w-full shrink-0"><Select className="whitespace-nowrap [&>span:first-child]:min-w-0 [&>span:first-child]:flex-1 [&>span:first-child]:truncate"
      value={recent.some(r => r.value === current) ? current : ''} options={recent} placeholder="Recent reels" ariaLabel="Recent reels" disabled={busy} onValueChange={pick} /></div>}
    {open && <Button variant="outline" size="sm" disabled={busy} onClick={startNew}><Plus className="h-3.5 w-3.5" />New</Button>}
  </>;

  if (!reel.loaded || (!aiReady && !ai.error)) return <div className="flex h-full w-full items-center justify-center p-10">
    {reel.error || ai.error ? <Alert variant="danger" className="max-w-md">{reel.error || ai.error}</Alert> : <Spinner label="Loading Studio" className="text-zinc-500" />}
  </div>;
  if (!reel.capabilities?.ready) return <div className="p-6"><Alert variant="warning" className="max-w-xl">
    Rendering is not ready. {reel.capabilities?.missing.join(', ')}. {reel.capabilities?.repair}</Alert></div>;

  if (!open) {
    const error = editor === 'ai' ? ai.error : reel.error;
    return <div className="h-full w-full overflow-y-auto">
      <div className="reel-creator-shell mx-auto flex w-full max-w-6xl flex-col gap-4 p-4 lg:p-6">
        <header className="flex items-center gap-3">{nav}</header>
        {error && <Alert variant="danger" role="alert">{error}</Alert>}
        <StudioStart active={active} busy={reel.busy === 'write' || ai.busy === 'compose'} editor={editor} onEditor={setKind} aiReady={aiReady}
          looks={reel.capabilities.looks} houseStyles={reel.houseStyles} recipes={recipeOptions(ai.catalog)}
          goal={reel.doc.goal} onGoal={reel.setGoal} importImages={reel.importImages}
          onCreate={(...args) => { void reel.create(...args); }} onCompose={(...args) => { void ai.compose(...args); }}
          onBlank={() => setBlank(true)} onImages={reel.createFromImages} />
      </div>
    </div>;
  }

  return <div className="h-full w-full overflow-y-auto">
    <ReelCreatorBoundary>
      {editor === 'ai'
        ? <AIReelStudio active={active} studio={ai} nav={nav} />
        : <ReelCreator active={active} studio={reel} nav={nav} />}
    </ReelCreatorBoundary>
  </div>;
}
