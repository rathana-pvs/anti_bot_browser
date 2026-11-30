import React, { useEffect, useRef, useState } from 'react';
import { Profile } from '../types/profile';
import RFB from '@novnc/novnc';
import { startVncConnection } from '../services/vncConnection';
import { vncWebSocketUrl } from '../services/vncUrl';
import { mirrorScreenSmoothly, needsSmoothScreen } from '../services/smoothScreen';
import { pasteToProfile } from '../services/api';
import { readHostClipboardText, writeHostClipboardText } from '../services/clipboard';
import { droppedPaths } from '../services/devices';
import { isDesktopApp } from '../services/desktopEnvironment';
import type { PhoneDrop } from './accounts/PhoneFilesDialog';
import {
  Play,
  Pause,
  Square,
  RotateCcw,
  Maximize2,
  ShieldCheck,
  ClipboardPaste,
  ClipboardCopy,
  Send,
  Check,
  X,
  Loader2,
  FilePlus2,
} from 'lucide-react';
import { Checkbox } from './ui/Checkbox';
import { useAppDialog } from './ui/AppDialogProvider';

interface VncViewerProps {
  profile: Profile | null;
  onAction: (profileId: string, action: 'start' | 'stop' | 'pause' | 'unpause') => void;
  /** Inside an account page, which already shows the name and start/pause/stop. */
  embedded?: boolean;
  /** Opens Send files to browser, with any files dropped on the screen. */
  onSendFiles?: (dropped?: PhoneDrop[]) => void;
}

const hasFiles = (types: readonly string[]) => types.includes('Files') || types.includes('text/uri-list');

export const VncViewer: React.FC<VncViewerProps> = ({
  profile,
  onAction,
  embedded = false,
  onSendFiles,
}) => {
  const { showAlert } = useAppDialog();
  const containerRef = useRef<HTMLDivElement>(null);
  const rfbRef = useRef<RFB | null>(null);
  const [connectionStatus, setConnectionStatus] = useState<'connecting' | 'connected' | 'disconnected'>('disconnected');
  const [reconnectTrigger, setReconnectTrigger] = useState(0);
  const [retryCount, setRetryCount] = useState(0);

  // Clipboard synchronization state
  const [isClipboardOpen, setIsClipboardOpen] = useState(false);
  const [clipboardInput, setClipboardInput] = useState('');
  const [isInjecting, setIsInjecting] = useState(false);
  const [clipboardToast, setClipboardToast] = useState<string | null>(null);
  const [autoSyncCtrlV, setAutoSyncCtrlV] = useState(true);
  const [containerClipboardText, setContainerClipboardText] = useState('');

  useEffect(() => {
    setContainerClipboardText('');
    setClipboardToast(null);
  }, [profile?.id]);

  // Auto-sync host clipboard on Ctrl+V via capture-phase interception
  useEffect(() => {
    const handleKeyDownCapture = async (e: KeyboardEvent) => {
      if (!autoSyncCtrlV || !profile || profile.status !== 'running') return;

      if ((e.ctrlKey || e.metaKey) && (e.key === 'v' || e.key === 'V')) {
        const activeEl = document.activeElement;
        // Don't intercept if user is typing in our own UI text inputs
        if (activeEl && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA')) {
          return;
        }

        // Prevent the embedded viewer from forwarding an unsynchronized Ctrl+V.
        e.preventDefault();
        e.stopPropagation();

        try {
          const text = await readHostClipboardText();
          if (text) {
            rfbRef.current?.clipboardPasteFrom(text);
            await pasteToProfile(profile.id, text, 'paste');
            const preview = text.length > 24 ? text.slice(0, 24) + '...' : text;
            setClipboardToast(`Pasted from host: "${preview}"`);
            setTimeout(() => setClipboardToast(null), 3000);
          }
        } catch (err: any) {
          console.warn('Could not read host clipboard automatically:', err);
          // If browser blocked permission, open the paste drawer so user can paste into textarea
          setIsClipboardOpen(true);
        }
      }
    };

    window.addEventListener('keydown', handleKeyDownCapture, { capture: true });
    return () => {
      window.removeEventListener('keydown', handleKeyDownCapture, { capture: true });
    };
  }, [profile?.id, profile?.status, autoSyncCtrlV]);

  // Determine WebSocket port (default 6080 + port offset)
  const wsPort = profile?.container.ws_port || (profile ? profile.container.vnc_port + 180 : 6081);

  useEffect(() => {
    if (!profile || profile.status !== 'running' || !containerRef.current) {
      if (rfbRef.current) {
        try {
          rfbRef.current.disconnect();
        } catch (_) {}
        rfbRef.current = null;
      }
      if (containerRef.current) containerRef.current.innerHTML = '';
      setConnectionStatus('disconnected');
      setRetryCount(0);
      return;
    }

    const screenUrl = vncWebSocketUrl(profile.id, wsPort, window.location);
    const stopConnection = startVncConnection({
      createClient: () => {
        const container = containerRef.current!;
        container.innerHTML = '';
        const rfb = new RFB(container, screenUrl, { wsProtocols: ['binary'] });
        rfb.scaleViewport = true;
        rfb.resizeSession = false;
        if (needsSmoothScreen()) mirrorScreenSmoothly(rfb, container);
        setContainerClipboardText('');
        rfb.addEventListener('clipboard', async (event: { detail?: { text?: string } }) => {
          if (rfbRef.current !== rfb || typeof event.detail?.text !== 'string') return;
          const text = event.detail.text;
          setContainerClipboardText(text);
          try {
            await writeHostClipboardText(text);
            if (rfbRef.current !== rfb) return;
            setClipboardToast('Copied from Chrome to host clipboard');
            setTimeout(() => setClipboardToast(null), 3000);
          } catch {
            if (rfbRef.current !== rfb) return;
            setClipboardToast('Text received — open Clipboard and click Copy to host');
            setTimeout(() => setClipboardToast(null), 5000);
          }
        });
        return rfb;
      },
      onClient: (client) => { rfbRef.current = client; },
      onStatus: (status, retries) => {
        setConnectionStatus(status);
        setRetryCount(retries);
      },
    });

    const handleContextMenu = (e: MouseEvent) => {
      e.preventDefault();
    };

    const containerEl = containerRef.current;
    if (containerEl) {
      containerEl.addEventListener('contextmenu', handleContextMenu);
    }

    return () => {
      stopConnection();
      if (containerEl) {
        containerEl.removeEventListener('contextmenu', handleContextMenu);
        containerEl.innerHTML = '';
      }
    };
  }, [profile?.id, profile?.status, wsPort, reconnectTrigger]);

  const handleReconnect = () => {
    setRetryCount(0);
    setReconnectTrigger((prev) => prev + 1);
  };

  const handleFullscreen = () => {
    if (containerRef.current) {
      if (!document.fullscreenElement) {
        containerRef.current.requestFullscreen();
      } else {
        document.exitFullscreen();
      }
    }
  };

  // noVNC is mounted directly in this container, so we can force its local
  // scale calculation after native-window, fullscreen, or panel size changes.
  // Toggling scaleViewport avoids reconnecting and preserves the fixed remote
  // resolution used by the profile fingerprint.
  useEffect(() => {
    const container = containerRef.current;
    if (!container || profile?.status !== 'running' || connectionStatus !== 'connected') {
      return;
    }

    let settledWidth = Math.round(container.clientWidth);
    let settledHeight = Math.round(container.clientHeight);
    let scaleTimer: ReturnType<typeof setTimeout> | null = null;
    let scaleFrame: number | null = null;
    const MIN_RESIZE_PX = 2;
    const RESIZE_SETTLE_MS = 180;

    const rescale = () => {
      const rfb = rfbRef.current;
      if (!rfb) return;
      rfb.scaleViewport = false;
      scaleFrame = window.requestAnimationFrame(() => {
        if (rfbRef.current === rfb) rfb.scaleViewport = true;
      });
    };

    const observer = new ResizeObserver((entries) => {
      const entry = entries[entries.length - 1];
      const width = Math.round(entry.contentRect.width);
      const height = Math.round(entry.contentRect.height);
      const changedMeaningfully =
        Math.abs(width - settledWidth) >= MIN_RESIZE_PX ||
        Math.abs(height - settledHeight) >= MIN_RESIZE_PX;

      if (!changedMeaningfully) {
        if (scaleTimer) {
          clearTimeout(scaleTimer);
          scaleTimer = null;
        }
        return;
      }

      if (scaleTimer) clearTimeout(scaleTimer);
      scaleTimer = setTimeout(() => {
        settledWidth = width;
        settledHeight = height;
        rescale();
      }, RESIZE_SETTLE_MS);
    });

    observer.observe(container);
    return () => {
      observer.disconnect();
      if (scaleTimer) clearTimeout(scaleTimer);
      if (scaleFrame !== null) window.cancelAnimationFrame(scaleFrame);
    };
  }, [profile?.id, profile?.status, connectionStatus]);

  const canDrop = !!onSendFiles && profile?.status === 'running';
  const [dropping, setDropping] = useState(false);
  const stageRef = useRef<HTMLDivElement>(null);
  const sendFilesRef = useRef(onSendFiles);
  sendFilesRef.current = onSendFiles;

  // In the desktop app the window itself receives dropped files and reports their paths; the
  // web view is not given them. Only drops over the screen count, and none while the dialog is open.
  useEffect(() => {
    if (!canDrop || !isDesktopApp()) return;
    let stop: (() => void) | undefined;
    let closed = false;
    const overScreen = (position: { x: number; y: number }) => {
      const rect = stageRef.current?.getBoundingClientRect();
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

  if (!profile) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center bg-background text-zinc-500 relative">
        <p className="text-sm">Choose an account to see its browser</p>
      </div>
    );
  }

  return (
    <div
      onContextMenu={(e) => e.preventDefault()}
      className="flex-1 flex flex-col h-full bg-background overflow-hidden relative"
    >
      {/* Top Bar for Active Profile */}
      <div className="h-11 px-4 border-b border-border bg-surface flex items-center justify-between shrink-0">
        <div className="flex items-center gap-3">
          {!embedded && <><div className="flex items-center gap-2">
            <span
              className={`w-2 h-2 rounded-full ${
                profile.status === 'running'
                  ? 'bg-green-500'
                  : profile.status === 'paused'
                  ? 'bg-amber-500'
                  : 'bg-zinc-500'
              }`}
            />
            <span className="font-medium text-xs text-zinc-100">{profile.name}</span>
          </div>
          <span className="text-zinc-600">|</span></>}
          <div className="flex items-center gap-1.5 text-xs text-zinc-400">
            <ShieldCheck className="w-3.5 h-3.5 text-zinc-400" />
            <span className="font-mono">{profile.fingerprint.screen_resolution}</span>
          </div>
          <span className="text-zinc-600">|</span>
          <span className="text-xs text-zinc-400 font-mono">
            {profile.network.proxy_host ? `Proxy: ${profile.network.proxy_host}` : 'Direct Network'}
          </span>
        </div>

        {/* Action Controls Toolbar */}
        <div className="flex items-center gap-1.5">
          {profile.status === 'stopped' ? (!embedded &&
            <button
              onClick={() => onAction(profile.id, 'start')}
              className="flex items-center gap-1 px-3 py-1 rounded bg-white text-zinc-950 font-semibold text-xs hover:bg-zinc-200 transition-colors shadow-sm"
            >
              <Play className="w-3 h-3 fill-current" />
              <span>Launch</span>
            </button>
          ) : (
            <>
              {!embedded && <>{profile.status === 'running' ? (
                <button
                  onClick={() => onAction(profile.id, 'pause')}
                  className="flex items-center gap-1 px-2.5 py-1 rounded bg-zinc-800 border border-zinc-700 text-zinc-300 hover:text-white text-xs transition-colors"
                  title="Pause (0% CPU, retains RAM)"
                >
                  <Pause className="w-3 h-3" />
                  <span>Pause</span>
                </button>
              ) : (
                <button
                  onClick={() => onAction(profile.id, 'unpause')}
                  className="flex items-center gap-1 px-2.5 py-1 rounded bg-zinc-800 border border-amber-600/50 text-amber-400 hover:text-white text-xs transition-colors"
                >
                  <Play className="w-3 h-3 fill-current" />
                  <span>Resume</span>
                </button>
              )}

              <button
                onClick={() => onAction(profile.id, 'stop')}
                className="flex items-center gap-1 px-2.5 py-1 rounded bg-zinc-800 border border-zinc-700 text-zinc-400 hover:text-red-400 text-xs transition-colors"
                title="Stop profile container"
              >
                <Square className="w-3 h-3" />
                <span>Stop</span>
              </button></>}

              <button
                onClick={handleReconnect}
                className="p-1.5 rounded bg-zinc-800 border border-zinc-700 text-zinc-400 hover:text-zinc-200 transition-colors"
                title="Reconnect embedded display"
              >
                <RotateCcw className="w-3.5 h-3.5" />
              </button>

              <button
                onClick={handleFullscreen}
                className="p-1.5 rounded bg-zinc-800 border border-zinc-700 text-zinc-400 hover:text-zinc-200 transition-colors"
                title="Fullscreen"
              >
                <Maximize2 className="w-3.5 h-3.5" />
              </button>

              {onSendFiles && profile.status === 'running' && <button
                onClick={() => onSendFiles()}
                className="p-1.5 rounded border bg-zinc-800 border-zinc-700 text-zinc-300 hover:text-white hover:bg-zinc-700 transition-colors flex items-center gap-1.5 text-xs"
                title="Copy files from this computer into the browser’s Downloads folder. You can also drop them on the screen."
              >
                <FilePlus2 className="w-3.5 h-3.5 text-blue-400" />
                <span className="text-[11px] font-medium hidden md:inline">Send files</span>
              </button>}

              {/* Clipboard Sync Button & Dropdown */}
              <div className="relative">
                <button
                  onClick={() => setIsClipboardOpen(!isClipboardOpen)}
                  className={`p-1.5 rounded border transition-colors flex items-center gap-1.5 text-xs ${
                    isClipboardOpen
                      ? 'bg-zinc-700 border-zinc-500 text-white shadow-sm'
                      : 'bg-zinc-800 border-zinc-700 text-zinc-300 hover:text-white hover:bg-zinc-700'
                  }`}
                  title="Host-to-Container Clipboard (Paste credentials, links, 2FA codes)"
                >
                  <ClipboardPaste className="w-3.5 h-3.5 text-emerald-400" />
                  <span className="text-[11px] font-medium hidden md:inline">Paste</span>
                </button>

                {isClipboardOpen && (
                  <div
                    onClick={(e) => e.stopPropagation()}
                    className="absolute right-0 top-9 w-80 p-3 bg-zinc-950 border border-zinc-700 rounded-xl shadow-2xl z-50 space-y-2.5 animate-in fade-in zoom-in-95 duration-150"
                  >
                    <div className="flex items-center justify-between pb-1 border-b border-zinc-800">
                      <span className="text-xs font-semibold text-zinc-200 flex items-center gap-1.5">
                        <ClipboardPaste className="w-3.5 h-3.5 text-emerald-400" />
                        Clipboard sharing
                      </span>
                      <button
                        onClick={() => setIsClipboardOpen(false)}
                        className="text-zinc-500 hover:text-zinc-300 p-0.5 rounded"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    </div>

                    <button
                      type="button"
                      disabled={!containerClipboardText}
                      onClick={async () => {
                        try {
                          await writeHostClipboardText(containerClipboardText);
                          setClipboardToast('Copied from Chrome to host clipboard');
                          setTimeout(() => setClipboardToast(null), 3000);
                        } catch {
                          await showAlert('Clipboard access was blocked. Allow clipboard access for this app and try again.', { title: 'Copy failed', variant: 'warning' });
                        }
                      }}
                      className="w-full flex items-center justify-center gap-1.5 rounded border border-zinc-700 bg-zinc-800 py-1.5 text-xs text-zinc-200 hover:bg-zinc-700 disabled:opacity-50"
                    >
                      <ClipboardCopy className="h-3 w-3" /> Copy to host
                    </button>
                    <p className="text-[10px] text-zinc-400">Copy text in Chrome first, then paste outside the container.</p>

                    {/* Direct Host Clipboard Action Button */}
                    <button
                      type="button"
                      onClick={async () => {
                        if (!profile) return;
                        setIsInjecting(true);
                        try {
                          const text = await readHostClipboardText();
                          if (!text) {
                            await showAlert('Host clipboard is empty.', { title: 'Nothing to paste', variant: 'warning' });
                            return;
                          }
                          rfbRef.current?.clipboardPasteFrom(text);
                          await pasteToProfile(profile.id, text, 'paste');
                          setClipboardToast(`Pasted "${text.slice(0, 20)}..." to browser!`);
                          setTimeout(() => setClipboardToast(null), 3000);
                          setIsClipboardOpen(false);
                        } catch (err: any) {
                          await showAlert('The desktop clipboard could not be read. Please paste directly into the box below.', { title: 'Clipboard unavailable', variant: 'danger' });
                        } finally {
                          setIsInjecting(false);
                        }
                      }}
                      disabled={isInjecting}
                      className="w-full flex items-center justify-center gap-1.5 py-2 px-3 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-zinc-950 font-bold text-xs transition-colors shadow-sm"
                    >
                      {isInjecting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ClipboardCopy className="w-3.5 h-3.5" />}
                      <span>Paste Host Clipboard Now</span>
                    </button>

                    <div className="space-y-1.5 pt-1">
                      <label className="text-[11px] text-zinc-400 block">Or manually paste / type text below:</label>
                      <textarea
                        autoFocus
                        value={clipboardInput}
                        onChange={(e) => setClipboardInput(e.target.value)}
                        onPaste={async (e) => {
                          const text = e.clipboardData?.getData('text');
                          if (text && profile) {
                            setClipboardInput(text);
                            try {
                              rfbRef.current?.clipboardPasteFrom(text);
                              await pasteToProfile(profile.id, text, 'paste');
                              setClipboardToast(`Pasted "${text.slice(0, 20)}..." to browser!`);
                              setTimeout(() => setClipboardToast(null), 3000);
                              setIsClipboardOpen(false);
                              setClipboardInput('');
                            } catch (err: any) {
                              console.error('Failed to paste from textarea:', err);
                            }
                          }
                        }}
                        placeholder="Paste here (Ctrl+V) to immediately send to browser..."
                        rows={2}
                        className="w-full p-2 bg-zinc-900 border border-zinc-800 rounded text-xs text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-emerald-500 font-mono resize-none select-text"
                      />
                    </div>

                    <div className="grid grid-cols-2 gap-2 pt-1">
                      <button
                        onClick={async () => {
                          if (!clipboardInput || !profile) return;
                          setIsInjecting(true);
                          try {
                            await pasteToProfile(profile.id, clipboardInput, 'type');
                            setClipboardToast(`Typed ${clipboardInput.length} chars into browser!`);
                            setTimeout(() => setClipboardToast(null), 3000);
                            setIsClipboardOpen(false);
                            setClipboardInput('');
                          } catch (err: any) {
                            await showAlert(`Failed to type: ${err.message}`, { title: 'Typing failed', variant: 'danger' });
                          } finally {
                            setIsInjecting(false);
                          }
                        }}
                        disabled={isInjecting || !clipboardInput.trim()}
                        className="flex items-center justify-center gap-1.5 py-1.5 px-2 rounded bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-zinc-200 text-xs font-medium transition-colors disabled:opacity-50"
                        title="Directly type text into the currently active element"
                      >
                        {isInjecting ? <Loader2 className="w-3 h-3 animate-spin" /> : <Send className="w-3 h-3" />}
                        <span>Type at Cursor</span>
                      </button>

                      <button
                        onClick={async () => {
                          if (!clipboardInput || !profile) return;
                          setIsInjecting(true);
                          try {
                            rfbRef.current?.clipboardPasteFrom(clipboardInput);
                            await pasteToProfile(profile.id, clipboardInput, 'paste');
                            setClipboardToast('Pasted to container browser!');
                            setTimeout(() => setClipboardToast(null), 3000);
                            setIsClipboardOpen(false);
                            setClipboardInput('');
                          } catch (err: any) {
                            await showAlert(`Failed to paste: ${err.message}`, { title: 'Paste failed', variant: 'danger' });
                          } finally {
                            setIsInjecting(false);
                          }
                        }}
                        disabled={isInjecting || !clipboardInput.trim()}
                        className="flex items-center justify-center gap-1.5 py-1.5 px-2 rounded bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-zinc-200 text-xs font-medium transition-colors disabled:opacity-50"
                        title="Set container X11 clipboard and send Ctrl+V"
                      >
                        <ClipboardCopy className="w-3 h-3 text-zinc-400" />
                        <span>Paste (Ctrl+V)</span>
                      </button>
                    </div>

                    <div className="pt-1.5 border-t border-zinc-800/80 flex items-center justify-between text-[10px] text-zinc-400">
                      <span>Auto-sync on Ctrl+V:</span>
                      <label htmlFor="auto-sync-clipboard" className="flex items-center gap-1.5 cursor-pointer">
                        <Checkbox
                          id="auto-sync-clipboard"
                          checked={autoSyncCtrlV}
                          onCheckedChange={setAutoSyncCtrlV}
                          className="h-3 w-3 data-[state=checked]:border-emerald-500 data-[state=checked]:bg-emerald-600"
                        />
                        <span className="text-zinc-300">Enabled</span>
                      </label>
                    </div>
                  </div>
                )}
              </div>
            </>
          )}

        </div>
      </div>

      {/* Main Display Stage */}
      <div ref={stageRef} className="flex-1 min-h-0 relative bg-black flex items-center justify-center overflow-hidden"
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
        {dropping && <div className="pointer-events-none absolute inset-0 z-20 flex items-center justify-center border-2 border-blue-500 bg-blue-500/10">
          <span className="rounded-md bg-zinc-950/90 px-3 py-1.5 text-xs font-medium text-zinc-100">Drop to send to the browser’s Downloads</span>
        </div>}
        {/* Direct noVNC RFB canvas container */}
        <div
          ref={containerRef}
          onContextMenu={(e) => e.preventDefault()}
          className="vnc-screen absolute inset-0 flex items-center justify-center select-none"
        />

        {/* State Overlays */}
        {profile.status === 'stopped' && (
          <div className="absolute inset-0 bg-zinc-950/90 flex flex-col items-center justify-center p-6 text-center z-10">
            <div className="w-12 h-12 rounded-full bg-zinc-900 border border-zinc-800 flex items-center justify-center mb-3">
              <Square className="w-5 h-5 text-zinc-500" />
            </div>
            <h3 className="text-sm font-medium text-zinc-200">Profile Container Stopped</h3>
            <p className="text-xs text-zinc-500 max-w-sm mt-1 mb-4">
              All cookies and session storage are safely preserved in the persistent volume.
            </p>
            <button
              onClick={() => onAction(profile.id, 'start')}
              className="flex items-center gap-1.5 px-4 py-2 rounded-md bg-white text-zinc-950 font-semibold text-xs hover:bg-zinc-200 transition-colors"
            >
              <Play className="w-3.5 h-3.5 fill-current" />
              <span>Launch Chrome</span>
            </button>
          </div>
        )}

        {profile.status === 'paused' && (
          <div className="absolute inset-0 bg-zinc-950/75 backdrop-blur-[2px] flex flex-col items-center justify-center p-6 text-center z-10">
            <div className="w-12 h-12 rounded-full bg-amber-950/50 border border-amber-600/40 flex items-center justify-center mb-3">
              <Pause className="w-5 h-5 text-amber-400" />
            </div>
            <h3 className="text-sm font-medium text-zinc-200">Profile Paused</h3>
            <p className="text-xs text-zinc-400 max-w-sm mt-1 mb-4">
              Consuming 0% CPU. Memory state is preserved for instant resume.
            </p>
            <button
              onClick={() => onAction(profile.id, 'unpause')}
              className="flex items-center gap-1.5 px-4 py-2 rounded-md bg-amber-500 hover:bg-amber-400 text-zinc-950 font-semibold text-xs transition-colors"
            >
              <Play className="w-3.5 h-3.5 fill-current" />
              <span>Resume Profile</span>
            </button>
          </div>
        )}

        {profile.status === 'running' && connectionStatus === 'connecting' && (
          <div className="absolute inset-0 bg-zinc-950/80 backdrop-blur-[1px] flex flex-col items-center justify-center z-10">
            <RotateCcw className="w-6 h-6 text-emerald-400 animate-spin mb-2" />
            <p className="text-xs text-zinc-300 font-medium">Connecting to browser display...</p>
            <p className="text-[11px] text-zinc-500 mt-1 font-mono">
              Port {wsPort} {retryCount > 0 ? `· Retrying display (attempt ${retryCount + 1})...` : '· Connecting WebSocket...'}
            </p>
            <button
              onClick={handleReconnect}
              className="mt-4 px-3 py-1.5 rounded border border-zinc-700 text-xs text-zinc-300 hover:bg-zinc-800"
            >
              Reconnect Display
            </button>
          </div>
        )}

        {profile.status === 'running' && connectionStatus === 'disconnected' && (
          <div className="absolute inset-0 bg-zinc-950/85 flex flex-col items-center justify-center p-6 text-center z-10">
            <div className="w-12 h-12 rounded-full bg-zinc-900 border border-zinc-800 flex items-center justify-center mb-3">
              <RotateCcw className="w-5 h-5 text-amber-400" />
            </div>
            <h3 className="text-sm font-medium text-zinc-200">Display Disconnected</h3>
            <p className="text-xs text-zinc-400 max-w-sm mt-1 mb-4">
              noVNC on port {wsPort} was closed or not ready yet.
            </p>
            <button
              onClick={handleReconnect}
              className="flex items-center gap-1.5 px-4 py-2 rounded-md bg-zinc-800 hover:bg-zinc-700 text-zinc-200 font-semibold text-xs border border-zinc-700 transition-colors"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              <span>Reconnect Display</span>
            </button>
          </div>
        )}

        {/* Clipboard Toast Notification */}
        {clipboardToast && (
          <div className="absolute bottom-6 bg-zinc-900/95 border border-emerald-500/50 text-emerald-300 text-xs px-4 py-2 rounded-full shadow-2xl flex items-center gap-2 z-50 pointer-events-none animate-in fade-in slide-in-from-bottom-2 duration-150">
            <Check className="w-3.5 h-3.5 text-emerald-400" />
            <span className="font-mono">{clipboardToast}</span>
          </div>
        )}
      </div>
    </div>
  );
};
