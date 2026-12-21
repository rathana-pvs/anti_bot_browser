/** Conditional, shared GETs for lists the app polls. */

// The last body the backend sent for each polled URL: an unchanged one comes back as 304 with no
// body, and the same object is returned again, so React sees no change.
const lastBodies = new Map<string, { etag: string; data: unknown }>();
// Views in this window that ask for the same list at the same moment share one request.
const inFlight = new Map<string, Promise<unknown>>();

/** GET a list the app polls, with `If-None-Match` and one shared request per URL at a time. */
export function fetchPolledJson<T>(url: string, onError: (res: Response) => Error | Promise<Error>): Promise<T> {
  const running = inFlight.get(url);
  if (running) return running as Promise<T>;
  const request = (async () => {
    const last = lastBodies.get(url);
    const res = await fetch(url, last ? { headers: { 'If-None-Match': last.etag } } : undefined);
    if (res.status === 304 && last) return last.data as T;
    if (!res.ok) throw await onError(res);
    const data = await res.json();
    const etag = res.headers.get('ETag');
    if (etag) lastBodies.set(url, { etag, data });
    else lastBodies.delete(url);
    return data as T;
  })().finally(() => inFlight.delete(url));
  inFlight.set(url, request);
  return request;
}
