/**
 * Decides when the main window reloads its data.
 *
 * - `changed()` is a reported change (the live stream). It reloads now, or as soon as
 *   it can if a load is running or a dialog is open.
 * - `tick()` is the fallback timer. It reloads only when a change is waiting or the last
 *   load finished at least `fallbackMs` ago. A tick that lands while a load is still
 *   running is dropped: a slow backend must not be asked for back-to-back reloads.
 */
export function createRefreshGate(load: () => Promise<unknown>, blocked: () => boolean,
  fallbackMs = 15000, now: () => number = Date.now) {
  let loading = false;
  let pending = false;
  let lastRefresh = 0;

  async function run() {
    loading = true;
    pending = false;
    try { await load(); } finally { loading = false; lastRefresh = now(); }
  }

  return {
    async changed() {
      if (loading || blocked()) pending = true;
      else await run();
    },
    async tick() {
      if (loading) return;
      const due = pending || now() - lastRefresh >= fallbackMs;
      if (!due) return;
      if (blocked()) pending = true;
      else await run();
    },
  };
}
