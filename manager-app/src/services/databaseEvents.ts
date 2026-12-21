import { API_BASE } from './api';
import { isDesktopApp } from './desktopEnvironment';

interface ChangeFrame {
  sequence: number;
  sync?: boolean;
  domains?: string[];
  topics?: string[];
}

/** Subscribe first, then reload after the server's sync frame or relevant commits. */
export function watchDatabase(domains: string[], topics: string[], refresh: () => Promise<unknown>) {
  const controller = new AbortController();
  let live = false;
  let refreshing = false;
  let pending = false;
  let retry: number | undefined;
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
      if (!controller.signal.aborted) {
        refreshTimer = window.setTimeout(() => {
          refreshing = false;
          if (pending) void invalidate();
        }, 250);
      }
    }
  }

  async function connect() {
    try {
      const response = await fetch(`${API_BASE}/events`, {
        signal: controller.signal, headers: { Accept: 'text/event-stream' }, cache: 'no-store',
      });
      if (!response.ok || !response.body) return;
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let sequence = -1;
      try {
        while (!controller.signal.aborted) {
          const { done, value } = await reader.read();
          if (done) break;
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
              live = domains.every(domain => frame.domains?.includes(domain));
              if (live) void invalidate();
            } else if (live && frame.topics?.some(topic => topics.includes(topic))) {
              void invalidate();
            }
          }
        }
      } finally {
        await reader.cancel().catch(() => undefined);
      }
    } catch {
      // Reconnect while the panel's fallback polling continues.
    } finally {
      live = false;
      if (!controller.signal.aborted) retry = window.setTimeout(() => void connect(), 2500);
    }
  }

  if (isDesktopApp()) void connect();
  return {
    live: () => live,
    close: () => {
      controller.abort();
      if (retry !== undefined) window.clearTimeout(retry);
      if (refreshTimer !== undefined) window.clearTimeout(refreshTimer);
    },
  };
}
