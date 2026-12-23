import { KeyboardEvent, PointerEvent, useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, Circle, ClipboardCopy, Eye, Hourglass, ImagePlus, Maximize2, Minimize2, MonitorSmartphone, Square, Upload, X } from 'lucide-react';
import { AndroidRuntime } from '../../types/device';
import { deviceLiveUrl, droppedPaths } from '../../services/devices';
import { isDesktopApp } from '../../services/desktopEnvironment';
import { writeHostClipboardText } from '../../services/clipboard';
import { useAppDialog } from '../ui/AppDialogProvider';
import type { PhoneDrop } from '../accounts/PhoneFilesDialog';
import { Button } from '../ui/Button';
import { IconButton } from '../ui/IconButton';
import { Spinner } from '../ui/Spinner';
import { h264DecoderConfig, h264Frame } from './phoneVideo';
import { needsSmoothScreen } from '../../services/smoothScreen';
import { planSwipe, wheelPixels } from './phoneSwipe';

const smooth = needsSmoothScreen();

type ViewState = { kind: 'idle' } | { kind: 'connecting'; message: string } | { kind: 'live' } | { kind: 'asleep' } | { kind: 'error'; message: string }
  // A queued job holds the phone for another account: the viewer tries again on its own.
  | { kind: 'busy'; message: string };

const BUSY_RETRY_MS = 5000;

const KEY_HOME = 3;
const KEY_BACK = 4;
const KEY_RECENT = 187;
const KEY_WAKEUP = 224;
const KEYCODES: Record<string, number> = {
  Enter: 66, Backspace: 67, Delete: 112, Tab: 61, Escape: KEY_BACK,
  ArrowUp: 19, ArrowDown: 20, ArrowLeft: 21, ArrowRight: 22,
};
const CONFIG_FLAG = 1n << 63n;
const KEY_FRAME_FLAG = 1n << 62n;
const PTS_MASK = KEY_FRAME_FLAG - 1n;
/** Shape of the empty frame until the phone's first video frame gives its real one. */
const DEFAULT_SCREEN_RATIO = 9 / 20;

/** Opens Send files to phone for the account on screen. Sits in the screen's top bar. */
export function SendFilesButton({ onClick }: { onClick: () => void }) {
  return <Button size="sm" variant="outline" onClick={onClick} title="Copy photos or videos into this account’s gallery. You can also drop them on the screen.">
    <ImagePlus className="h-3.5 w-3.5" />Send files
  </Button>;
}

const hasFiles = (types: readonly string[]) => types.includes('Files') || types.includes('text/uri-list');

export function PhoneLiveView({ runtime, autoStart = false, screenOnly = false, onClose, onSendFiles, onCanSendFiles, onScreen = false }: {
  runtime: AndroidRuntime; autoStart?: boolean; screenOnly?: boolean; onClose?: () => void;
  /** Set when the screen belongs to an account: shows Send files (unless screenOnly, where the
   * parent's header shows it) and lets files be dropped on the screen. */
  onSendFiles?: (dropped?: PhoneDrop[]) => void;
  /** Told whether files can be sent now: only while the screen is live and no job is driving it. */
  onCanSendFiles?: (can: boolean) => void;
  /** The account's Android user is on the phone's screen now, even before this viewer is started. */
  onScreen?: boolean;
}) {
  const [state, setState] = useState<ViewState>({ kind: 'idle' });
  const { showToast } = useAppDialog();
  // Waiting for the phone's clipboard after Copy from phone.
  const [copying, setCopying] = useState(false);
  const [screenRatio, setScreenRatio] = useState(DEFAULT_SCREEN_RATIO);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  // The phone's own screen size in pixels; touches are sent in these coordinates.
  const phoneSizeRef = useRef({ width: 0, height: 0 });
  const socketRef = useRef<WebSocket | null>(null);
  const decoderRef = useRef<VideoDecoder | null>(null);
  const pointerDown = useRef(false);
  const videoWaitRef = useRef<number | null>(null);
  const busyRetryRef = useRef<number | null>(null);
  const reconnectRef = useRef<number | null>(null);
  const stableRef = useRef<number | null>(null);
  const reconnectAttempts = useRef(0);
  const onScreenRef = useRef(onScreen);
  onScreenRef.current = onScreen;
  // Set while a queued job drives the phone: the screen is shown but taps and keys are off.
  const [viewOnly, setViewOnly] = useState<string | null>(null);
  const userName = runtime.android_user_name || `User ${runtime.android_user_id}`;
  const frameRef = useRef<HTMLDivElement>(null);
  // Full screen shows the phone as tall as the monitor. The same element goes full screen, so the
  // stream, the canvas and its touch mapping carry on without reconnecting.
  const rootRef = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  useEffect(() => {
    if (typeof document === 'undefined') return;
    const update = () => setExpanded(!!rootRef.current && document.fullscreenElement === rootRef.current);
    document.addEventListener('fullscreenchange', update);
    return () => document.removeEventListener('fullscreenchange', update);
  }, []);
  const toggleExpanded = () => {
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => {});
    else void rootRef.current?.requestFullscreen().then(() => canvasRef.current?.focus()).catch(() => {});
  };
  const [dropping, setDropping] = useState(false);
  const sendFilesRef = useRef(onSendFiles);
  sendFilesRef.current = onSendFiles;
  // Files go only to the account on the phone's screen, and a running job refuses copies anyway.
  const usable = !viewOnly && state.kind !== 'busy' && (state.kind === 'live' || onScreen);
  const canDrop = !!onSendFiles && usable;
  const canSendRef = useRef(onCanSendFiles);
  canSendRef.current = onCanSendFiles;
  useEffect(() => { canSendRef.current?.(usable); }, [usable]);

  // The desktop app's window receives dropped files (the web view isn't given them), with the
  // pointer's position: only drops over the screen count, and not while the files dialog is open.
  useEffect(() => {
    if (!canDrop || !isDesktopApp()) return;
    let stop: (() => void) | undefined;
    let closed = false;
    const overScreen = (position: { x: number; y: number }) => {
      const rect = frameRef.current?.getBoundingClientRect();
      if (!rect || document.querySelector('[data-phone-files-dialog]')) return false;
      const x = position.x / window.devicePixelRatio, y = position.y / window.devicePixelRatio;
      return x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom;
    };
    void import('@tauri-apps/api/webview').then(({ getCurrentWebview }) => getCurrentWebview().onDragDropEvent(event => {
      const drag = event.payload;
      if (drag.type === 'leave') setDropping(false);
      else if (drag.type === 'enter' || drag.type === 'over') setDropping(overScreen(drag.position));
      else {
        setDropping(false);
        if (drag.paths.length && overScreen(drag.position)) sendFilesRef.current?.(drag.paths);
      }
    })).then(unlisten => { if (closed) unlisten(); else stop = unlisten; }).catch(() => undefined);
    return () => { closed = true; stop?.(); setDropping(false); };
  }, [canDrop]);

  const stop = useCallback(() => {
    setCopying(false);
    if (videoWaitRef.current !== null) window.clearTimeout(videoWaitRef.current);
    videoWaitRef.current = null;
    if (busyRetryRef.current !== null) window.clearTimeout(busyRetryRef.current);
    busyRetryRef.current = null;
    if (reconnectRef.current !== null) window.clearTimeout(reconnectRef.current);
    reconnectRef.current = null;
    if (stableRef.current !== null) window.clearTimeout(stableRef.current);
    stableRef.current = null;
    socketRef.current?.close();
    socketRef.current = null;
    if (decoderRef.current && decoderRef.current.state !== 'closed') decoderRef.current.close();
    decoderRef.current = null;
  }, []);

  useEffect(() => stop, [stop]);

  const send = (message: object) => {
    if (socketRef.current?.readyState === WebSocket.OPEN) socketRef.current.send(JSON.stringify(message));
  };

  const start = (retrying = false) => {
    stop();
    if (!retrying) reconnectAttempts.current = 0;
    if (typeof VideoDecoder === 'undefined') {
      setState({ kind: 'error', message: 'This app’s web view can’t decode video (WebCodecs is unavailable), so the phone screen can’t be shown.' });
      return;
    }
    setState({ kind: 'connecting', message: 'Connecting…' });
    setViewOnly(null);
    let lastConfig: VideoDecoderConfig | null = null;
    let lastKeyFrame: { data: Uint8Array; timestamp: number } | null = null;
    let waitingForKeyFrame = true;
    let receivedFrame = false;
    let screenAwake = true;
    // The web view may pick a hardware decoder that refuses the stream; the software ones decode it.
    let acceleration: HardwareAcceleration = 'no-preference';
    const fail = (message: string) => { setState({ kind: 'error', message }); stop(); };
    const reconnect = (message: string) => {
      fail(message);
      // Only retry while this account is still reported on screen.
      if (!onScreenRef.current || reconnectAttempts.current >= 3) return;
      const attempt = ++reconnectAttempts.current;
      const delay = 1000 * 2 ** (attempt - 1);
      setState({ kind: 'error', message: `${message} Retrying in ${delay / 1000}s (${attempt}/3)…` });
      reconnectRef.current = window.setTimeout(() => {
        reconnectRef.current = null;
        if (onScreenRef.current) startRef.current(true);
        else setState({ kind: 'error', message: `${message} Automatic reconnect stopped because this account is no longer on screen.` });
      }, delay);
    };

    const draw = (frame: VideoFrame) => {
      if (socketRef.current !== socket) { frame.close(); return; }
      const canvas = canvasRef.current;
      if (canvas) {
        const phone = phoneSizeRef.current;
        if (phone.width !== frame.displayWidth || phone.height !== frame.displayHeight) {
          phoneSizeRef.current = { width: frame.displayWidth, height: frame.displayHeight };
          setScreenRatio(frame.displayWidth / frame.displayHeight);
        }
        // WebKit (the desktop app, Safari) scales a constantly redrawn canvas with blocky
        // nearest-pixel sampling, so there each frame is drawn at its on-screen size, smoothly.
        const ratio = window.devicePixelRatio || 1;
        const width = smooth && canvas.clientWidth ? Math.round(canvas.clientWidth * ratio) : frame.displayWidth;
        const height = smooth && canvas.clientHeight ? Math.round(canvas.clientHeight * ratio) : frame.displayHeight;
        if (canvas.width !== width || canvas.height !== height) {
          canvas.width = width;
          canvas.height = height;
        }
        const context = canvas.getContext('2d');
        if (!context) { frame.close(); fail('The phone screen could not be drawn. Close this viewer and try again.'); return; }
        // Fit the frame inside the canvas the way object-contain does, so touches map the same.
        const fit = Math.min(width / frame.displayWidth, height / frame.displayHeight);
        const drawWidth = frame.displayWidth * fit;
        const drawHeight = frame.displayHeight * fit;
        context.imageSmoothingEnabled = true;
        context.imageSmoothingQuality = 'high';
        if (fit !== 1) context.clearRect(0, 0, width, height);
        context.drawImage(frame, (width - drawWidth) / 2, (height - drawHeight) / 2, drawWidth, drawHeight);
        if (!receivedFrame) {
          receivedFrame = true;
          if (videoWaitRef.current !== null) window.clearTimeout(videoWaitRef.current);
          videoWaitRef.current = null;
          setState({ kind: screenAwake ? 'live' : 'asleep' });
          // A single frame does not prove a stable connection: avoid endless reconnect loops.
          stableRef.current = window.setTimeout(() => { reconnectAttempts.current = 0; }, 10000);
        }
      }
      frame.close();
    };
    const configure = (config: VideoDecoderConfig) => decoder.configure({ ...config, hardwareAcceleration: acceleration });
    const decodeFailed = (error: DOMException) => {
      if (socketRef.current !== socket) return;
      if (acceleration !== 'prefer-software' && lastConfig) {
        // A decoder that failed is closed: start a software one and resume at the next key frame.
        acceleration = 'prefer-software';
        if (decoder.state !== 'closed') decoder.close();
        decoder = new VideoDecoder({ output: draw, error: decodeFailed });
        decoderRef.current = decoder;
        configure(lastConfig);
        waitingForKeyFrame = true;
        // A still screen sends no frames: show the last picture now and ask the phone for a new key frame.
        if (lastKeyFrame) decoder.decode(new EncodedVideoChunk({ type: 'key', ...lastKeyFrame }));
        send({ type: 'reset_video' });
        return;
      }
      fail(`The phone’s video couldn’t be decoded${error?.message ? ` (${error.message})` : ''}.`);
    };

    let decoder = new VideoDecoder({ output: draw, error: decodeFailed });
    decoderRef.current = decoder;

    const socket = new WebSocket(deviceLiveUrl(runtime.device_serial, runtime.android_user_id));
    socket.binaryType = 'arraybuffer';
    socketRef.current = socket;
    videoWaitRef.current = window.setTimeout(() => {
      if (socketRef.current === socket && !receivedFrame) reconnect('The local screen connection did not open within 30 seconds.');
    }, 30000);
    socket.onopen = () => {
      if (socketRef.current !== socket) return;
      if (videoWaitRef.current !== null) window.clearTimeout(videoWaitRef.current);
      // Switching Android users can take longer than opening the local WebSocket.
      videoWaitRef.current = window.setTimeout(() => {
        if (socketRef.current === socket && !receivedFrame) fail('The phone did not finish starting the screen within 180 seconds. Check the phone, then reconnect.');
      }, 180000);
    };
    // Handle messages strictly in order: configuring the decoder is async.
    let queue = Promise.resolve();
    const handle = async (event: MessageEvent) => {
      if (socketRef.current !== socket) return;
      if (typeof event.data === 'string') {
        const message = JSON.parse(event.data) as { type: string; message?: string; width?: number; height?: number; awake?: boolean; on?: boolean; text?: string | null; auto?: boolean };
        if (message.type === 'clipboard') {
          setCopying(false);
          if (!message.text) showToast(message.message ?? 'Couldn’t read the phone’s clipboard.', 'error');
          else writeHostClipboardText(message.text)
            .then(() => showToast(message.auto ? 'Copied from the phone to this PC' : 'Copied the phone’s clipboard to this PC', 'success'))
            .catch(() => showToast('Couldn’t write to this PC’s clipboard', 'error'));
          return;
        }
        if (message.type === 'view_only') setViewOnly(message.on ? message.message || 'A queued job is using the phone. View only until it finishes.' : null);
        if (message.type === 'busy') {
          stop();
          setState({ kind: 'busy', message: message.message ?? 'This phone is running a queued job. The screen opens when it finishes.' });
          busyRetryRef.current = window.setTimeout(() => startRef.current(), BUSY_RETRY_MS);
          return;
        }
        if (message.type === 'status') setState({ kind: 'connecting', message: message.message ?? 'Connecting…' });
        if (message.type === 'error') fail(message.message ?? 'The phone screen stopped.');
        if (message.type === 'screen') {
          screenAwake = message.awake !== false;
          if (screenAwake) {
            // The last picture is from the sleeping screen, and a still screen sends no new frames.
            send({ type: 'reset_video' });
            setState(receivedFrame ? { kind: 'live' } : { kind: 'connecting', message: 'Waiting for the phone’s video…' });
          } else setState({ kind: 'asleep' });
        }
        if (message.type === 'meta') {
          setState({ kind: 'connecting', message: 'Waiting for the phone’s video…' });
          if (videoWaitRef.current !== null) window.clearTimeout(videoWaitRef.current);
          videoWaitRef.current = window.setTimeout(() => {
            if (socketRef.current !== socket || receivedFrame) return;
            if (lastConfig) decodeFailed(new DOMException('No video frame received'));
            if (socketRef.current !== socket) return;
            send({ type: 'reset_video' });
            videoWaitRef.current = window.setTimeout(() => {
              if (socketRef.current === socket && !receivedFrame) fail('The phone connected but did not show a video frame. Unlock the phone, then reconnect.');
            }, 10000);
          }, 8000);
        }
        return;
      }
      const view = new DataView(event.data as ArrayBuffer);
      const flags = view.getBigUint64(0);
      const payload = new Uint8Array(event.data as ArrayBuffer, 12, view.getUint32(8));
      if (flags & CONFIG_FLAG) {
        const config = h264DecoderConfig(payload);
        const support = await VideoDecoder.isConfigSupported({ ...config, hardwareAcceleration: acceleration });
        if (socketRef.current !== socket || decoder.state === 'closed') return;
        if (!support.supported) return fail(`This app’s web view can’t decode the phone’s video (${config.codec}). Install the H.264 decoder on this PC (sudo apt install gstreamer1.0-libav), then restart the app.`);
        // A reset/rotation may change SPS/PPS while the codec string remains the same.
        lastConfig = config;
        lastKeyFrame = null;
        configure(config);
        waitingForKeyFrame = true;
        return;
      }
      const key = (flags & KEY_FRAME_FLAG) !== 0n;
      if (!lastConfig || (waitingForKeyFrame && !key)) return;
      waitingForKeyFrame = false;
      const data = h264Frame(payload);
      if (key) lastKeyFrame = { data: data.slice(), timestamp: Number(flags & PTS_MASK) };
      if (decoder.state === 'configured') {
        decoder.decode(new EncodedVideoChunk({ type: key ? 'key' : 'delta', timestamp: Number(flags & PTS_MASK), data }));
      }
    };
    socket.onmessage = (event) => {
      queue = queue.then(() => handle(event)).catch(error => {
        if (socketRef.current === socket) fail(`The phone’s video couldn’t be decoded (${error instanceof Error ? error.message : String(error)}).`);
      });
    };
    socket.onerror = () => { if (socketRef.current === socket) reconnect('Couldn’t connect to the phone screen. Check that the local service is running.'); };
    socket.onclose = event => {
      if (socketRef.current !== socket) return;
      const message = `The phone screen disconnected (WebSocket ${event.code}${event.reason ? `: ${event.reason}` : ''}).`;
      if ([1006, 1011, 1012, 1013].includes(event.code)) reconnect(message);
      else fail(message);
    };
  };

  const startRef = useRef(start);
  startRef.current = start;
  useEffect(() => {
    if (!autoStart) return;
    // StrictMode replays mount effects. Cancel the first scheduled start before
    // it opens a socket and leaves a user switch running on the backend.
    const timer = window.setTimeout(() => startRef.current(), 0);
    return () => window.clearTimeout(timer);
  }, [autoStart]);

  // A point on the viewer in the phone's own pixels (outside the picture when unbounded).
  const toPhone = (clientX: number, clientY: number) => {
    const canvas = canvasRef.current;
    const phone = phoneSizeRef.current;
    if (!canvas || !phone.width) return null;
    const rect = canvas.getBoundingClientRect();
    const scale = Math.min(rect.width / phone.width, rect.height / phone.height);
    if (!scale) return null;
    return {
      x: (clientX - rect.left - (rect.width - phone.width * scale) / 2) / scale,
      y: (clientY - rect.top - (rect.height - phone.height * scale) / 2) / scale,
    };
  };

  // The mouse wheel scrolls the phone with finger swipes, so it only ever sees touchscreen input.
  const live = state.kind === 'live' && !viewOnly;
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !live) return;
    let pending = 0;
    let cursor: { x: number; y: number } | undefined;
    let swiping = false;
    let lastTouch: { x: number; y: number; width: number; height: number } | null = null;
    let waitTimer: number | undefined;
    let stepTimers: number[] = [];
    const swipe = () => {
      const phone = phoneSizeRef.current;
      if (swiping || !pending || !phone.width || pointerDown.current) return;
      // Start near the cursor, so the wheel scrolls whatever is under it.
      const points = planSwipe(pending, phone.width, phone.height, Math.random, cursor);
      pending = 0;
      swiping = true;
      stepTimers = points.map(point => window.setTimeout(() => {
        send({ type: 'touch', action: point.action, width: phone.width, height: phone.height, x: point.x, y: point.y });
        lastTouch = point.action === 1 ? null : { x: point.x, y: point.y, width: phone.width, height: phone.height };
        if (point.action !== 1) return;
        swiping = false;
        stepTimers = [];
        // A short, uneven pause before the next swipe, like a finger lifting and landing again.
        waitTimer = window.setTimeout(swipe, 60 + Math.random() * 120);
      }, point.at));
    };
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      if (pointerDown.current) return;
      pending += wheelPixels(event.deltaY, event.deltaMode, canvas.clientHeight || 800);
      cursor = toPhone(event.clientX, event.clientY) ?? undefined;
      // One flick of the wheel arrives as many small events: gather them into one swipe.
      if (!swiping) {
        window.clearTimeout(waitTimer);
        waitTimer = window.setTimeout(swipe, 70);
      }
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => {
      canvas.removeEventListener('wheel', onWheel);
      window.clearTimeout(waitTimer);
      stepTimers.forEach(timer => window.clearTimeout(timer));
      // Never leave the finger pressed on the phone halfway through a swipe.
      if (lastTouch) send({ type: 'touch', action: 1, ...lastTouch });
    };
  }, [live]);

  const touch = (event: PointerEvent<HTMLCanvasElement>, action: 0 | 1 | 2) => {
    if (state.kind !== 'live' || viewOnly) return;
    const phone = phoneSizeRef.current;
    const point = toPhone(event.clientX, event.clientY);
    if (!point) return;
    const { x, y } = point;
    if (action === 0 && (x < 0 || y < 0 || x >= phone.width || y >= phone.height)) { pointerDown.current = false; return; }
    send({ type: 'touch', action, width: phone.width, height: phone.height,
      x: Math.round(Math.max(0, Math.min(phone.width - 1, x))),
      y: Math.round(Math.max(0, Math.min(phone.height - 1, y))) });
  };

  const copyFromPhone = (type: 'copy' | 'get_clipboard') => {
    setCopying(true);
    send({ type });
  };

  const onKeyDown = (event: KeyboardEvent<HTMLCanvasElement>) => {
    if (state.kind !== 'live') return;
    // Ctrl+C copies what is selected on the phone to this PC; view only, it takes the phone's clipboard as it is.
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'c') {
      event.preventDefault();
      if (!copying) copyFromPhone(viewOnly ? 'get_clipboard' : 'copy');
      return;
    }
    if (viewOnly) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (KEYCODES[event.key] !== undefined) send({ type: 'key', keycode: KEYCODES[event.key] });
    else if (event.key.length === 1) send({ type: 'text', text: event.key });
    else return;
    event.preventDefault();
  };

  return <div ref={rootRef} className={`flex min-h-0 min-w-0 flex-1 flex-col gap-3 ${expanded ? 'bg-zinc-950 p-4' : screenOnly ? '' : 'p-4'}`}>
    {!screenOnly && <div className="flex items-center gap-2 text-xs text-zinc-400">
      <span className="min-w-0 flex-1 truncate">{state.kind === 'live' ? `Live · ${userName}` : userName}</span>
      {onSendFiles && usable && <SendFilesButton onClick={() => onSendFiles()} />}
      <IconButton aria-label="Close phone screen" onClick={() => { stop(); setState({ kind: 'idle' }); onClose?.(); }}><X className="h-4 w-4" /></IconButton>
    </div>}
    <div className="flex min-h-0 w-full flex-1 items-center justify-center [container-type:size]" aria-busy={state.kind === 'connecting'}>
      <div ref={frameRef} className={`relative overflow-hidden rounded-[1.75rem] bg-black ring-4 ring-inset ${dropping ? 'ring-blue-500' : 'ring-zinc-800'}`}
        style={{ width: `min(100cqw, calc(100cqh * ${screenRatio}))`, aspectRatio: screenRatio }}
        onDragOver={canDrop ? (event) => { if (!hasFiles(event.dataTransfer.types)) return; event.preventDefault(); setDropping(true); } : undefined}
        onDragLeave={canDrop ? (event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropping(false); } : undefined}
        onDrop={canDrop ? (event) => {
          if (!hasFiles(event.dataTransfer.types)) return;
          event.preventDefault();
          setDropping(false);
          // In the desktop app the window's own drop event brings the files.
          if (isDesktopApp()) return;
          const dropped: PhoneDrop[] = event.dataTransfer.files.length ? Array.from(event.dataTransfer.files) : droppedPaths(event.dataTransfer);
          onSendFiles?.(dropped.length ? dropped : undefined);
        } : undefined}>
        <canvas ref={canvasRef} tabIndex={state.kind === 'live' ? 0 : -1}
          aria-label={viewOnly ? `Screen of ${userName}’s phone, view only.` : `Screen of ${userName}’s phone. Click to tap, type to enter text.`}
          className="absolute inset-1 h-[calc(100%-0.5rem)] w-[calc(100%-0.5rem)] touch-none rounded-[1.5rem] object-contain outline-none focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-blue-500"
          onPointerDown={(event) => { if (event.button !== 0) return; pointerDown.current = true; event.currentTarget.setPointerCapture(event.pointerId); event.currentTarget.focus(); touch(event, 0); }}
          onPointerMove={(event) => { if (pointerDown.current) touch(event, 2); }}
          onPointerUp={(event) => { if (!pointerDown.current) return; pointerDown.current = false; touch(event, 1); }}
          onPointerCancel={(event) => { if (!pointerDown.current) return; pointerDown.current = false; touch(event, 1); }}
          onKeyDown={onKeyDown}
          onPaste={(event) => { const text = event.clipboardData.getData('text'); if (state.kind === 'live' && !viewOnly && text) send({ type: 'text', text: text.slice(0, 100) }); event.preventDefault(); }} />
        {viewOnly && state.kind === 'live' && <div role="status" className="pointer-events-none absolute inset-x-3 top-3 z-10 flex items-center gap-2 rounded-lg bg-zinc-950/85 px-3 py-2 text-xs text-zinc-100 ring-1 ring-amber-500/40">
          <Eye className="h-3.5 w-3.5 shrink-0 text-amber-300" /><span className="min-w-0 flex-1">{viewOnly}</span>
        </div>}
        {dropping && <div aria-hidden="true" className="pointer-events-none absolute inset-1 z-10 flex flex-col items-center justify-center gap-2 rounded-[1.5rem] border-2 border-dashed border-blue-400 bg-blue-500/25 px-4 text-center text-white">
          <Upload className="h-6 w-6" />
          <span className="text-sm font-semibold">Drop to send to {userName}</span>
          <span className="text-xs text-blue-100">JPEG, PNG or MP4</span>
        </div>}
        {state.kind !== 'live' && <div className="absolute inset-1 flex flex-col items-center justify-center gap-4 rounded-[1.5rem] bg-black px-6 text-center">
          {state.kind === 'connecting' ? <Spinner label="Connecting to phone screen" className="h-7 w-7 text-blue-400" />
            : state.kind === 'busy' ? <Hourglass className="h-7 w-7 text-amber-300" />
            : <MonitorSmartphone className="h-7 w-7 text-zinc-400" />}
          <p role={state.kind === 'error' ? 'alert' : 'status'} className="max-w-xs text-sm text-zinc-200">
            {state.kind === 'idle' ? `View ${userName}’s screen` : state.kind === 'asleep' ? 'The phone’s screen is off.' : state.message}
          </p>
          {state.kind === 'busy' && <p className="-mt-2 flex items-center gap-1.5 text-xs text-zinc-500"><Spinner className="h-3 w-3" />Checking every few seconds</p>}
          {state.kind === 'asleep' && !viewOnly && <Button size="sm" onClick={() => send({ type: 'key', keycode: KEY_WAKEUP })}>Wake phone</Button>}
          {(state.kind === 'idle' || state.kind === 'error' || state.kind === 'busy') && <Button size="sm" variant={state.kind === 'busy' ? 'outline' : 'primary'} onClick={() => start()}>{state.kind === 'error' ? 'Reconnect' : state.kind === 'busy' ? 'Try now' : 'View screen'}</Button>}
        </div>}
      </div>
    </div>
    <div className="flex shrink-0 items-center justify-center gap-6" role="toolbar" aria-label="Phone buttons">
      <IconButton aria-label="Back" disabled={state.kind !== 'live' || !!viewOnly} onClick={() => send({ type: 'key', keycode: KEY_BACK })}><ArrowLeft className="h-4 w-4" /></IconButton>
      <IconButton aria-label="Home" disabled={state.kind !== 'live' || !!viewOnly} onClick={() => send({ type: 'key', keycode: KEY_HOME })}><Circle className="h-4 w-4" /></IconButton>
      <IconButton aria-label="Recent apps" disabled={state.kind !== 'live' || !!viewOnly} onClick={() => send({ type: 'key', keycode: KEY_RECENT })}><Square className="h-3.5 w-3.5" /></IconButton>
      <IconButton aria-label="Copy from phone" title="Copy the phone’s clipboard to this PC. Text you copy on the phone, or select and press Ctrl+C, comes over by itself while the screen is open."
        disabled={state.kind !== 'live' || copying} onClick={() => copyFromPhone('get_clipboard')}>
        {copying ? <Spinner className="h-4 w-4" /> : <ClipboardCopy className="h-4 w-4" />}</IconButton>
      <IconButton aria-label={expanded ? 'Exit full screen' : 'Full screen'} title={expanded ? 'Exit full screen (Esc)' : 'Full screen'}
        aria-pressed={expanded} onClick={toggleExpanded}>
        {expanded ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}</IconButton>
    </div>
  </div>;
}
