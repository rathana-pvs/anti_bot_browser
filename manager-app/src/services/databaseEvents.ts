import { API_BASE } from './api';
import { isDesktopApp } from './desktopEnvironment';

interface ChangeFrame {
  sequence: number;
  sync?: boolean;
  domains?: string[];
  topics?: string[];
}

interface Subscriber {
  /** The server's sync frame: the stream is (re)connected and these domains are live. */
  synced(domains: string[]): void;
  changed(topics: string[]): void;
  /** The stream dropped; fallback polling carries on until it reconnects. */
  lost(): void;
}

// One stream for the whole window. Each panel used to open its own, and the webview allows only
// about six connections to the backend: with that many panels open, every other request queued
// behind streams that stay open up to 55 s, so dialogs and pages loaded slowly.
const subscribers = new Set<Subscriber>();
let controller: AbortController | null = null;
let retry: number | undefined;
let syncedDomains: string[] | null = null;

function stop() {
  controller?.abort();
  controller = null;
  syncedDomains = null;
  if (retry !== undefined) window.clearTimeout(retry);
  retry = undefined;
}

async function connect(own: AbortController) {
  let ended = false;  // the server closed the stream at its 55 s deadline: reconnect at once
  try {
    const response = await fetch(`${API_BASE}/events`, {
      signal: own.signal, headers: { Accept: 'text/event-stream' }, cache: 'no-store',
    });
    if (!response.ok || !response.body) return;
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let sequence = -1;
    try {
      while (!own.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) { ended = true; break; }
        buffer += decoder.decode(value, { stream: true });
        let end: number;
        while ((end = buffer.indexOf('\n\n')) >= 0) {
          const event = buffer.slice(0, end);
          buffer = buffer.slice(end + 2);
          const data = event.split('\n').find(line => line.startsWith('data: '));
          if (!data) continue;
          const frame: ChangeFrame = JSON.parse(data.slice(6));
          if (frame.sequence <= sequence) continue;
          sequence = frame.sequence;
          if (frame.sync) {
            syncedDomains = frame.domains ?? [];
            for (const subscriber of [...subscribers]) subscriber.synced(syncedDomains);
          } else if (frame.topics?.length) {
            for (const subscriber of [...subscribers]) subscriber.changed(frame.topics);
          }
        }
      }
    } finally {
      await reader.cancel().catch(() => undefined);
    }
  } catch {
    // Reconnect while the panels' fallback polling continues.
  } finally {
    if (controller === own) {
      syncedDomains = null;
      for (const subscriber of [...subscribers]) subscriber.lost();
      if (!own.signal.aborted) retry = window.setTimeout(() => {
        retry = undefined;
        if (controller === own) void connect(own);
      }, ended ? 0 : 2500);
    }
  }
}

function subscribe(subscriber: Subscriber) {
  subscribers.add(subscriber);
  if (!controller) {
    controller = new AbortController();
    void connect(controller);
  } else if (syncedDomains) {
    subscriber.synced(syncedDomains);  // joined a stream that already synced
  }
  return () => {
    subscribers.delete(subscriber);
    if (!subscribers.size) stop();
  };
}

/** Subscribe first, then reload after the server's sync frame or relevant commits. */
export function watchDatabase(domains: string[], topics: string[], refresh: () => Promise<unknown>) {
  let closed = false;
  let live = false;
  let refreshing = false;
  let pending = false;
  let refreshTimer: number | undefined;

  async function invalidate() {
    pending = true;
    if (refreshing) return;
    refreshing = true;
    try {
      pending = false;
      await refresh();
    } catch {
      // The next invalidation or fallback refresh will retry.
    } finally {
      if (!closed) {
        refreshTimer = window.setTimeout(() => {
          refreshing = false;
          if (pending) void invalidate();
        }, 250);
      }
    }
  }

  const unsubscribe = isDesktopApp() ? subscribe({
    synced(available) {
      live = domains.every(domain => available.includes(domain));
      if (live) void invalidate();
    },
    changed(changedTopics) {
      if (live && changedTopics.some(topic => topics.includes(topic))) void invalidate();
    },
    lost() {
      live = false;
    },
  }) : () => undefined;

  return {
    live: () => live,
    close: () => {
      closed = true;
      unsubscribe();
      if (refreshTimer !== undefined) window.clearTimeout(refreshTimer);
    },
  };
}
