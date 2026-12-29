import { useEffect, useRef, useState } from 'react';
import { Move, Play, RotateCcw } from 'lucide-react';
import { Button } from '../ui/Button';
import { Spinner } from '../ui/Spinner';
import { reelApi } from '../../services/reelCreator';
import { dragFocal, photoSpan, photoView } from '../../services/reelDocument';
import type { Reel, ReelJob, ReelScene, SceneLayout, StyleRole } from '../../types/reelCreator';
import { roleName } from './StylePanel';
import { useThumbnail } from './Thumb';

interface Props {
  active: boolean;
  reel: Reel;
  scene: number;
  onScene: (index: number) => void;
  job: ReelJob | null;
  fresh: boolean;
  onCancel: () => void;
  onRetry: () => void;
  /** Boxes of the elements in the scene preview; clicking one selects it for styling. */
  layout: SceneLayout | null;
  selected: StyleRole | null;
  onPick: (role: StyleRole) => void;
  /** Reframes the selected scene's photo. */
  onFrame: (patch: Pick<ReelScene, 'focal_x' | 'focal_y'>) => void;
}

/** Shows the selected scene exactly as rendered, or the finished video while it matches the edits. */
export function PhonePreview({ active, reel, scene, onScene, job, fresh, onCancel, onRetry, layout, selected, onPick, onFrame }: Props) {
  const [poster, setPoster] = useState('');
  const [problem, setProblem] = useState('');
  const [video, setVideo] = useState('');
  const [cover, setCover] = useState('');
  const player = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [videoLoading, setVideoLoading] = useState(false);
  const [playPending, setPlayPending] = useState(false);
  const [videoProblem, setVideoProblem] = useState('');
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [moving, setMoving] = useState(false);
  useEffect(() => { setMoving(false); }, [scene, reel.scenes[scene]?.image_id]);
  const shown = fresh && job?.state === 'completed';
  const working = !!job && fresh && ['queued', 'rendering', 'verifying'].includes(job.state);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let url = '';
    const timer = window.setTimeout(() => {
      reelApi.poster(reel, Math.min(scene, reel.scenes.length - 1), controller.signal).then(blob => {
        url = URL.createObjectURL(blob);
        setPoster(old => { if (old) URL.revokeObjectURL(old); return url; });
        setProblem('');
      }).catch(err => { if (!controller.signal.aborted) setProblem(err instanceof Error ? err.message : 'Preview unavailable.'); });
    }, 300);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [active, reel, scene]);
  useEffect(() => () => { setPoster(old => { if (old) URL.revokeObjectURL(old); return ''; }); }, []);

  useEffect(() => {
    setVideo('');
    setCover('');
    setPlaying(false);
    setPlayPending(false);
    setVideoProblem('');
    setVideoLoading(false);
    if (!shown || !job || !active) return;
    setVideoLoading(true);
    let cancelled = false, url = '';
    let image = '';
    void reelApi.jobThumbnail(job.id).then(blob => { if (!cancelled) { image = URL.createObjectURL(blob); setCover(image); } }).catch(() => undefined);
    void reelApi.video(job.id).then(blob => {
      if (!cancelled) { url = URL.createObjectURL(blob); setVideo(url); }
    }).catch(err => {
      if (!cancelled) setVideoProblem(err instanceof Error ? err.message : 'Could not load the video preview.');
    }).finally(() => { if (!cancelled) setVideoLoading(false); });
    return () => { cancelled = true; if (url) URL.revokeObjectURL(url); if (image) URL.revokeObjectURL(image); setCover(''); };
  }, [shown, job?.id, active, previewAttempt]);  // eslint-disable-line react-hooks/exhaustive-deps

  const play = async () => {
    if (!player.current) return;
    setPlayPending(true);
    try {
      await player.current.play();
    } catch (err) {
      setPlayPending(false);
      setVideoProblem(err instanceof Error ? `Could not play the preview: ${err.message}` : 'Could not play the video preview.');
    }
  };

  const previewImage = (shown && cover) || poster;
  const current = reel.scenes[Math.min(scene, reel.scenes.length - 1)];
  const box = !video && !shown && !working && poster ? layout?.photo ?? null : null;

  const shape = reel.ratio === '4:5' ? 'aspect-[4/5]' : reel.ratio === '2:3' ? 'aspect-[2/3]' : 'aspect-[9/16]';
  return <div className="flex flex-col items-center gap-3">
    <div className="reel-phone relative w-full max-w-[300px] overflow-hidden rounded-[28px] border-4 border-zinc-800 bg-black shadow-xl">
      {video ? <video ref={player} key={video} src={video} poster={previewImage || undefined} controls loop playsInline preload="metadata"
          onPlaying={() => { setPlaying(true); setPlayPending(false); setVideoProblem(''); }}
          onError={() => {
            setPlaying(false); setPlayPending(false);
            setVideoProblem('The app could not decode this video preview. You can retry the preview or save the video to play it in another player.');
          }}
          className={`${shape} w-full bg-black`} />
        : previewImage ? <img src={previewImage} alt={`Scene ${scene + 1} preview`} className={`${shape} w-full object-cover`} draggable={false} />
        : <div className={`flex ${shape} w-full items-center justify-center`}><Spinner className="text-zinc-600" /></div>}
      {box && moving
        ? <PhotoDrag scene={current} box={box} onFrame={onFrame} poster={poster} />
        : !video && !shown && !working && poster && layout && <div className="absolute inset-0" role="group" aria-label="Elements in this scene">
        {layout.boxes.map(box => <button key={box.role} type="button" onClick={() => onPick(box.role)}
          aria-label={`Style ${roleName(box.role).toLowerCase()}, scene ${scene + 1}`} title={roleName(box.role)}
          style={{ left: `${box.x * 100}%`, top: `${box.y * 100}%`, width: `${box.w * 100}%`, height: `${box.h * 100}%` }}
          className={`absolute rounded-sm outline-none ring-inset transition-shadow hover:ring-2 hover:ring-violet-400/80 focus-visible:ring-2 focus-visible:ring-violet-400 ${selected === box.role ? 'ring-1 ring-violet-400/60' : ''}`} />)}
      </div>}
      {video && !playing && previewImage && <img src={previewImage} alt="Completed video cover" className="absolute inset-0 h-full w-full object-cover" draggable={false} />}
      {shown && !playing && <div className="absolute inset-0 flex items-center justify-center">
        {videoLoading || playPending ? <div role="status" className="rounded-full bg-black/70 p-4"><Spinner label={videoLoading ? 'Loading video preview' : 'Starting playback'} className="text-white" /></div>
          : video && !videoProblem ? <Button aria-label="Play finished video" onClick={() => { void play(); }} className="rounded-full bg-black/70 p-4 text-white hover:bg-black/90"><Play className="h-6 w-6" />Play video</Button>
          : null}
      </div>}
      {working && <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/70 p-6 text-center">
        <Spinner className="h-6 w-6" />
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-zinc-800"><div className="h-full rounded-full bg-violet-500 transition-all" style={{ width: `${Math.round((job?.progress ?? 0) * 100)}%` }} /></div>
        <p className="text-xs text-zinc-300">{job?.reason ?? (job?.state === 'queued' ? 'Waiting…' : `${Math.round((job?.progress ?? 0) * 100)}%`)}</p>
        <Button variant="outline" size="sm" onClick={onCancel}>Stop</Button>
      </div>}
    </div>
    {box && <PhotoControls scene={current} moving={moving} onMoving={setMoving} onFrame={onFrame} />}
    {!video && reel.scenes.length > 1 && <div role="tablist" aria-label="Scenes" className="flex gap-1.5">
      {reel.scenes.map((_, i) => <button key={i} role="tab" type="button" aria-selected={i === scene} aria-label={`Scene ${i + 1}`} onClick={() => onScene(i)}
        className={`h-7 w-7 rounded-full text-xs transition-colors ${i === scene ? 'bg-violet-600 text-white' : 'bg-zinc-900 text-zinc-400 hover:bg-zinc-800'}`}>{i + 1}</button>)}
    </div>}
    {shown && <p className="flex items-center gap-1.5 text-xs text-zinc-500"><Play className="h-3 w-3" />{job?.kind === 'preview' ? 'Quick preview' : 'Final video'}</p>}
    {shown && videoProblem && <div className="max-w-[300px] space-y-2 text-center">
      <p role="alert" className="text-xs text-amber-400">{videoProblem}</p>
      <Button variant="outline" size="sm" onClick={() => setPreviewAttempt(value => value + 1)}>Retry preview</Button>
    </div>}
    {problem && <p role="alert" className="max-w-[300px] text-center text-xs text-amber-400">{problem}</p>}
    {fresh && job && ['failed', 'interrupted', 'cancelled'].includes(job.state) && <div className="max-w-[300px] space-y-2 text-center">
      <p role="alert" className="text-xs text-red-400">{job.error ?? 'The video stopped.'}</p>
      <Button variant="outline" size="sm" onClick={onRetry}>Try again</Button>
    </div>}
  </div>;
}

export type Box = NonNullable<SceneLayout['photo']>;
type Focal = Pick<ReelScene, 'focal_x' | 'focal_y'>;
/** What framing needs from a scene: a Reel Studio scene, or an AI Reel Studio scene's background. */
export type FramedPhoto = Pick<ReelScene, 'image_id' | 'focal_x' | 'focal_y' | 'zoom'>;
const percent = (box: Box) => ({ left: `${box.x * 100}%`, top: `${box.y * 100}%`, width: `${box.w * 100}%`, height: `${box.h * 100}%` });

/**
 * The photo's box, dragged to reframe it. While dragging, and until the new preview arrives, it shows the photo
 * itself, cropped the way the renderer crops it.
 */
export function PhotoDrag({ scene, box, onFrame, poster }: { scene: FramedPhoto; box: Box; onFrame: (patch: Focal) => void; poster: string }) {
  const { url } = useThumbnail(scene.image_id);
  const frame = useRef<HTMLDivElement>(null);
  const photo = useRef<HTMLImageElement>(null);
  const start = useRef<{ x: number; y: number; width: number; height: number; scene: FramedPhoto } | null>(null);
  const [framing, setFramingState] = useState<Focal | null>(null);
  const latest = useRef<Focal | null>(null);   // the drag's last position, even before React has drawn it
  const setFraming = (next: Focal | null) => { latest.current = next; setFramingState(next); };
  const [natural, setNatural] = useState<{ width: number; height: number } | null>(null);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  useEffect(() => { latest.current = null; setFramingState(null); }, [poster]);
  const loaded = () => {
    const image = photo.current;
    setNatural(image?.complete && image.naturalWidth ? { width: image.naturalWidth, height: image.naturalHeight } : null);
  };
  useEffect(loaded, [url]);
  useEffect(() => {
    const element = frame.current;
    if (!element) return;
    const measure = () => { const rect = element.getBoundingClientRect(); setSize({ width: rect.width, height: rect.height }); };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const camera = box.view ?? undefined;
  const view = (width: number, height: number) => natural && width && height
    ? photoView(natural, { width, height }, scene.zoom ?? 1) : null;
  const commit = (next: Focal | null) => {
    if (next && (next.focal_x !== scene.focal_x || next.focal_y !== scene.focal_y)) { setFraming(next); onFrame(next); }
    else setFraming(null);
  };
  const shown = framing ?? scene;
  // The photo placed so the box shows exactly the part the renderer's poster shows, camera zoom and pan included.
  const shape = size && view(size.width, size.height);
  const across = shape && photoSpan(shown.focal_x, shape.x, camera?.size ?? 1, camera?.x ?? null);
  const down = shape && photoSpan(shown.focal_y, shape.y, camera?.size ?? 1, camera?.y ?? null);
  const place = across && down ? {
    width: `${100 / across.length}%`, height: `${100 / down.length}%`,
    left: `${-100 * across.start / across.length}%`, top: `${-100 * down.start / down.length}%`,
  } : { width: '100%', height: '100%', left: 0, top: 0 };
  return <div ref={frame} className="absolute overflow-hidden" style={percent(box)}>
    {url && <img ref={photo} src={url} alt="" draggable={false} onLoad={loaded}
      className={`pointer-events-none absolute max-w-none ${framing && across ? '' : 'opacity-0'}`} style={place} />}
    <div role="application" tabIndex={0} aria-label="Photo framing. Drag the photo, or use the arrow keys, to choose what stays in frame."
      className="absolute inset-0 cursor-grab rounded-sm outline-none ring-2 ring-inset ring-violet-400/70 focus-visible:ring-violet-300 active:cursor-grabbing"
      onPointerDown={event => {
        const rect = event.currentTarget.getBoundingClientRect();
        event.currentTarget.setPointerCapture(event.pointerId);
        start.current = { x: event.clientX, y: event.clientY, width: rect.width, height: rect.height, scene };
      }}
      onPointerMove={event => {
        const from = start.current, shape = from && view(from.width, from.height);
        if (from && shape) setFraming(dragFocal(from.scene, (event.clientX - from.x) / from.width, (event.clientY - from.y) / from.height, shape, camera));
      }}
      onPointerUp={() => { if (start.current) { start.current = null; commit(latest.current); } }}
      onPointerCancel={() => { start.current = null; setFraming(null); }}
      onKeyDown={event => {
        const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
        const rect = event.currentTarget.getBoundingClientRect(), shape = view(rect.width, rect.height);
        if (!step || !shape) return;
        event.preventDefault();
        commit(dragFocal({ ...scene, ...latest.current }, step[0] * .05, step[1] * .05, shape, camera));
      }} />
  </div>;
}

/** Under the preview: start or finish moving the photo, and go back to the framing the app chose from its faces. */
export function PhotoControls({ scene, moving, onMoving, onFrame }: { scene: FramedPhoto; moving: boolean; onMoving: (moving: boolean) => void; onFrame: (patch: Focal) => void }) {
  const [found, setFound] = useState<Focal | null>(null);
  useEffect(() => {
    setFound(null);
    if (!moving || !scene.image_id) return;
    let cancelled = false;
    void reelApi.asset(scene.image_id).then(asset => {
      if (!cancelled) setFound({ focal_x: asset.focus?.x ?? .5, focal_y: asset.focus?.y ?? .4 });
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [moving, scene.image_id]);
  const moved = found && (found.focal_x !== scene.focal_x || found.focal_y !== scene.focal_y);
  if (!moving) return <Button variant="outline" size="sm" onClick={() => onMoving(true)}><Move className="h-3.5 w-3.5" />Move photo</Button>;
  return <div className="flex max-w-[300px] flex-col items-center gap-2 text-center">
    <p className="text-xs text-zinc-400">Drag the photo to choose what stays in frame.</p>
    <div className="flex gap-2">
      {moved && <Button variant="outline" size="sm" onClick={() => onFrame(found)} title="Frame the photo the way the app chose from its faces">
        <RotateCcw className="h-3.5 w-3.5" />Reset</Button>}
      <Button size="sm" onClick={() => onMoving(false)}>Done</Button>
    </div>
  </div>;
}
