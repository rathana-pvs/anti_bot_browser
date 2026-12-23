/** Conditional, shared GETs for lists the app polls. */

// The last body the backend sent for each polled URL: an unchanged one comes back as 304 with no
// body, and the same object is returned again, so React sees no change.
const lastBodies = new Map<string, { etag: string; data: unknown }>();
// Views in this window that ask for the same list at the same moment share one request.
const inFlight = new Map<string, Promise<unknown>>();

/** The last body fetched for a polled URL, without asking the backend again; undefined if none yet. */
export function lastPolledJson<T>(url: string): T | undefined {
  return lastBodies.get(url)?.data as T | undefined;
}

/** GET a list the app polls, with `If-None-Match` and one shared request per URL at a time. */
export function fetchPolledJson<T>(url: string, onError: (res: Response) => Error | Promise<Error>, timeoutMs = 60000): Promise<T> {
  const running = inFlight.get(url);
  if (running) return running as Promise<T>;
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  // Race the whole operation: headers can arrive while reading the body still hangs.
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(new Error(`Request timed out after ${timeoutMs / 1000} seconds. Try again.`));
      controller.abort();
    }, timeoutMs);
  });
  const operation = (async () => {
    const last = lastBodies.get(url);
    const res = await fetch(url, {
      signal: controller.signal,
      // This module owns conditional requests; do not share the browser's cache across windows.
      cache: 'no-store',
      ...(last ? { headers: { 'If-None-Match': last.etag } } : {}),
    });
    if (res.status === 304 && last) return last.data as T;
    if (res.status === 304) throw new Error('The server returned HTTP 304 without cached data. Try again.');
    if (!res.ok) throw await onError(res);
    const data = await res.json();
    if (controller.signal.aborted) throw new Error('Request cancelled');
    const etag = res.headers.get('ETag');
    if (etag) lastBodies.set(url, { etag, data });
    else lastBodies.delete(url);
    return data as T;
  })();
  const request = Promise.race([operation, timeout]).finally(() => {
    clearTimeout(timer);
    inFlight.delete(url);
  });
  inFlight.set(url, request);
  return request;
}
