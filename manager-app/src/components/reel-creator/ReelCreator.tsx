import { useEffect, useState, type ReactNode } from 'react';
import { Newspaper } from 'lucide-react';
import type { useReelStudio } from '../../hooks/useReelStudio';
import { articleSupports, hasContent, reelSeconds, patchStyle, unstyledScene } from '../../services/reelDocument';
import type { StyleRole } from '../../types/reelCreator';
import { Alert } from '../ui/Alert';
import { Button } from '../ui/Button';
import { Spinner } from '../ui/Spinner';
import { DirectorPanel } from './DirectorPanel';
import { FinishPanel } from './FinishPanel';
import { HouseStylePicker } from './HouseStylePicker';
import { UpdateStoryDialog } from './UpdateStoryDialog';
import { LookPicker } from './LookPicker';
import { usePastedImages } from '../../hooks/usePastedImages';
import { OutputPanel } from './OutputPanel';
import { PhonePreview } from './PhonePreview';
import { SceneList } from './SceneList';
import { reelOnly, StylePanel } from './StylePanel';
import { useSceneLayout } from '../../hooks/useSceneLayout';
import { loadAISettings, modelLabel } from '../../services/aiSettings';
import './reelCreator.css';

interface Props {
  active: boolean;
  /** The reel being edited; the Studio page holds it, so its Recent list and Start screen serve both editors. */
  studio: ReturnType<typeof useReelStudio>;
  /** The Studio page's Recent reels and New, shown first in the header. */
  nav: ReactNode;
}

type Mode = 'simple' | 'advanced';
const savedMode = (): Mode => { try { return localStorage.getItem('reel_creator_mode') === 'advanced' ? 'advanced' : 'simple'; } catch { return 'simple'; } };

/** Reel Studio's editor, for a reel that has been started. */
export function ReelCreator({ active, studio, nav }: Props) {
  const { doc, capabilities, busy, job, fresh } = studio;
  const [scene, setScene] = useState(0);
  const [mode, setModeState] = useState<Mode>(savedMode);
  const [scope, setScope] = useState<'reel' | 'scene'>('reel');
  const [role, setRole] = useState<StyleRole>('headline');
  const [updating, setUpdating] = useState(false);
  const layout = useSceneLayout(active && studio.loaded, studio.shown, scene);
  const pick = (target: StyleRole) => {
    setMode('advanced'); setRole(target);
    setScope(reelOnly.includes(target) ? 'reel' : 'scene');
    window.requestAnimationFrame(() => document.getElementById('reel-style')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }));
  };
  const setMode = (next: Mode) => {
    setModeState(next);
    try { localStorage.setItem('reel_creator_mode', next); } catch { /* The mode is a per-viewer convenience. */ }
  };
  // A pasted photo becomes the selected scene's photo; it never adds a scene. The inset has its own Paste button.
  const pasting = usePastedImages(files => {
    if (busy) { studio.setError('Wait for the current step to finish, then paste the photo again.'); return; }
    if (!doc.reel.scenes[scene]) return;
    return studio.changePhoto(scene, files.slice(0, 1));
  }, active, studio.setError);
  useEffect(() => { setScene(0); }, [studio.draftId]);
  useEffect(() => { setScene(index => Math.min(index, doc.reel.scenes.length - 1)); }, [doc.reel.scenes.length]);

  if (!capabilities) return null;

  const writing = busy === 'write';
  const canWrite = !!(doc.sourceText || doc.sourceUrl);
  // Plain values, not a hook: this runs after the early returns above. An article only known by its link is not
  // read again here, so every type stays open for it.
  const supports = doc.sourceText ? articleSupports(doc.sourceText) : { story: true, stat: true, quote: true, end: true };
  const rendering = busy === 'render' || (!!job && fresh && ['queued', 'rendering', 'verifying'].includes(job.state));
  const done = !!job && fresh && job.state === 'completed' ? job : null;
  const changed = new Set((studio.directed?.changes ?? []).flatMap(c => c.scene ? [c.scene - 1] : []));
  const edit = (index: number, patch: Partial<typeof doc.reel.scenes[number]>) =>
    studio.setReel(reel => ({ ...reel, scenes: reel.scenes.map((s, i) => i === index ? { ...s, ...patch } : s) }));

  return <div className="reel-creator-shell mx-auto flex w-full max-w-6xl flex-col gap-4 p-4 lg:p-6">
    <header className="flex items-center gap-3">
      {nav}
      {hasContent(doc.reel) && <Button variant="outline" size="sm" disabled={!!busy} onClick={() => setUpdating(true)} title="Rewrite this reel from newer reporting as a new reel">
        <Newspaper className="h-3.5 w-3.5" />Update story</Button>}
      <UpdateStoryDialog key={studio.draftId} open={updating} busy={writing} onOpenChange={setUpdating}
        onUpdate={(source, mark) => { void studio.updateStory(source, mark).then(() => setUpdating(false)); }} />
      <span className="ml-auto text-xs text-zinc-500" aria-live="polite">{studio.saveState}</span>
      <div role="radiogroup" aria-label="Editing mode" className="flex rounded-lg border border-zinc-800 p-0.5">
        {(['simple', 'advanced'] as const).map(value => <button key={value} type="button" role="radio" aria-checked={mode === value} onClick={() => setMode(value)}
          className={`rounded-md px-3 py-1.5 text-xs capitalize transition-colors ${mode === value ? 'bg-zinc-800 text-white' : 'text-zinc-500 hover:text-zinc-200'}`}>{value}</button>)}
      </div>
    </header>

    {studio.error && <Alert variant="danger" role="alert">{studio.error}</Alert>}
    {pasting && <div className="flex items-center gap-2 text-xs text-zinc-400"><Spinner label="Adding the pasted photo" className="text-violet-400" />Adding the pasted photo…</div>}
    {studio.notice && <Alert variant="success"><div className="flex flex-1 items-center justify-between gap-3"><span>{studio.notice}</span>
      {studio.undo && <Button variant="outline" size="sm" onClick={studio.undoRewrite}>Undo</Button>}</div></Alert>}

    <div className="grid gap-6 lg:grid-cols-[320px_minmax(0,1fr)]">
        <div className="space-y-4 lg:sticky lg:top-4 lg:self-start">
          <PhonePreview active={active} reel={studio.shown} scene={scene} onScene={setScene} job={job} fresh={fresh}
            onCancel={() => { void studio.updateJob('cancel'); }} onRetry={() => { void studio.updateJob('retry'); }}
            layout={layout} selected={mode === 'advanced' ? role : null} onPick={pick} onFrame={patch => edit(scene, patch)} />
          <DirectorPanel model={modelLabel(loadAISettings(), 'direct')} busy={!!busy} directing={busy === 'direct'} result={studio.directed}
            onDirect={instruction => { void studio.direct(instruction); }} onUndo={studio.undoDirected} onScene={setScene} />
          <OutputPanel output={studio.output} onOutput={studio.setOutput} photoRatio={studio.photoRatio} onPhotoRatio={studio.setPhotoRatio}
            scene={scene} seconds={reelSeconds(doc.reel)} reelRatio={doc.reel.ratio} rendering={rendering} busy={!!busy} makingPhoto={busy === 'photo'}
            ready={done?.kind === 'final'} onCreate={kind => { void studio.startRender(kind); }}
            onSend={() => { void studio.send(scene); }} onSave={() => { void studio.saveFile(scene); }} />
        </div>

        <div className="min-w-0 space-y-6">
          <LookPicker looks={capabilities.looks} ratios={capabilities.ratios} reel={doc.reel}
            onLook={look => studio.setReel(reel => ({ ...reel, look }))}
            onRatio={ratio => studio.setReel(reel => ({ ...reel, ratio }))}
            houseStyles={<HouseStylePicker styles={studio.houseStyles} reel={doc.reel} busy={!!busy} onPick={studio.pickHouseStyle}
              onSave={name => { void studio.saveHouseStyle(name); }} onDelete={id => { void studio.deleteHouseStyle(id); }} />} />
          <SceneList reel={doc.reel} hooks={doc.hooks} selected={scene} busy={!!busy} writing={busy === 'hooks'} adding={busy === 'scene'} addingPhotos={busy === 'photos' || pasting} canWrite={canWrite}
            rewriting={studio.rewriting} onRewrite={index => { void studio.rewriteScene(index); }}
            undoable={studio.undo?.index ?? null} onUndo={studio.undoRewrite} supports={supports}
            onSelect={setScene} onEdit={edit} onHook={studio.pickHook} onMoreHooks={() => { void studio.moreHooks(); }}
            onPhoto={index => { void studio.changePhoto(index); }} onPhotos={() => { void studio.addPhotos(); }}
            onInset={index => { void studio.changeInset(index); }} onInsetChange={studio.editInset} onInsetPaste={index => { void studio.pasteInset(index); }}
            onLower={index => { void studio.changeLower(index); }} onLowerPaste={index => { void studio.pasteLower(index); }} onLowerRemove={studio.removeLower}
            onMove={studio.moveScene} onRemove={studio.removeScene} onAdd={studio.addScene} changed={changed} />
          {mode === 'advanced' && <StylePanel reel={doc.reel} looks={capabilities.looks} scene={scene} scope={scope} onScope={setScope} role={role} onRole={setRole}
            onStyle={(target, patch) => {
              if (scope === 'reel' || ['brand', 'logo'].includes(target)) studio.setReel(reel => ({ ...reel, style: patchStyle(reel.style, target, patch) }));
              else edit(scene, { style: patchStyle(doc.reel.scenes[scene]?.style, target, patch) });
            }}
            onScene={patch => edit(scene, patch)} onAccent={accent => studio.setReel(reel => ({ ...reel, accent }))}
            onResetScene={() => studio.setReel(reel => ({ ...reel, scenes: reel.scenes.map((s, i) => i === scene ? unstyledScene(s) : s) }))} layout={layout} />}
          <FinishPanel linkedArticle={studio.articleLink ? { title: studio.articleLink.article.title, url: studio.articleLink.url } : undefined} reel={doc.reel} goal={doc.goal} onGoal={studio.setGoal} comment={doc.comment} onComment={comment => studio.setDoc(d => ({ ...d, comment }))} looks={capabilities.looks} tracks={capabilities.music} caption={doc.caption} busy={!!busy} writing={busy === 'caption'} canWrite={canWrite}
            onBrand={studio.setBrand} onProgress={show_progress => studio.setReel(reel => ({ ...reel, show_progress }))}
            onMotion={motion => studio.setReel(reel => ({ ...reel, motion }))}
            onMusic={studio.setMusic} onPickMusic={() => { void studio.pickMusic(); }}
            onLogo={file => { void studio.uploadLogo(file); }} onCaption={caption => studio.setDoc(d => ({ ...d, caption }))}
            onRewrite={() => { void studio.rewriteCaption(); }} />
          <Button variant="ghost" size="sm" className="text-zinc-500" onClick={() => { void studio.discard(); }}>Delete this reel</Button>
        </div>
    </div>
  </div>;
}
