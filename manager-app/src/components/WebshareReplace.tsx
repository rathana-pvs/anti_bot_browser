import React, { useEffect, useRef, useState } from 'react';
import { setVisibleInterval } from '../services/visibleInterval';
import { RefreshCw } from 'lucide-react';
import { fetchWebshareReplace, startMoveToAvailable, startWebshareReplace, WebshareReplaceRun } from '../services/api';
import { useAppDialog } from './ui/AppDialogProvider';

/** Webshare replacement state for the Proxies page. Each Webshare source keeps its own API key,
 * set in the source's settings; a proxy is replaced with its own source's key. */
export function useWebshare(onRefresh: () => void, active = true) {
  const { showAlert, showConfirm } = useAppDialog();
  const [run, setRun] = useState<WebshareReplaceRun>({ state: 'idle' });
  const lastRun = useRef<string | undefined>(undefined);
  const running = run.state === 'running';

  const refresh = useRef(onRefresh);
  refresh.current = onRefresh;
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    fetchWebshareReplace().then(next => {
      if (!cancelled) { setRun(next); refresh.current(); }
    }).catch(() => {});
    return () => { cancelled = true; };
  }, [active]);

  useEffect(() => {
    if (!active || !running) return;
    return setVisibleInterval(async () => {
      try {
        const next = await fetchWebshareReplace();
        setRun(next);
        if (next.state !== 'running') refresh.current();
      } catch { /* the next poll tries again */ }
    }, 2000);
  }, [active, running]);

  // Show what happened once, when a run this page started finishes.
  useEffect(() => {
    if (run.state !== 'finished' || !run.run_id || lastRun.current !== run.run_id) return;
    lastRun.current = undefined;
    const results = run.results || [];
    if (run.kind === 'available') {
      const done = results.filter(r => !r.error && !(r.move_failed || []).length);
      const movedCount = results.reduce((n, r) => n + (r.moved_to || []).length, 0);
      const stayed = results.reduce((n, r) => n + (r.move_failed || []).length, 0);
      const lines = results.flatMap(r => r.error ? [`✗ ${r.old || r.proxy_id}: ${r.error}`] : [
        `${(r.move_failed || []).length ? '!' : '✓'} ${r.old}`,
        ...(r.moved_to || []).map(m => `   ✓ ${m.name} → ${m.address}`),
        ...(r.move_failed || []).map(f => `   ✗ ${f.name} stayed on the old proxy: ${f.error}`)]);
      if (movedCount) lines.push('', 'Moved accounts were left stopped: start them when they have rested. The old proxies stay in the pool, empty; delete them when you are done.');
      if (stayed) lines.push('', 'Accounts that stayed: try again, add proxies, or change their proxy yourself (right-click → Change proxy).');
      void showAlert(lines.join('\n'), {
        title: `Moved ${movedCount} ${movedCount === 1 ? 'account' : 'accounts'} to available proxies`,
        variant: done.length === results.length ? 'success' : 'warning',
      });
      return;
    }
    const replaced = results.filter(r => !r.error);
    const moving = replaced.some(r => r.moved !== undefined);
    const waiting = replaced.reduce((n, r) => n + (r.moved !== undefined ? (r.move_failed || []).length : (r.accounts || []).length), 0);
    const lines = results.flatMap(r => r.error
      ? [`✗ ${r.old || r.proxy_id}: ${r.error}`]
      : [`✓ ${r.old} → ${r.new}${r.already_replaced ? ' (already replaced at Webshare)' : ''}`
        + (r.moved !== undefined ? (r.moved.length ? ` · ${r.moved.length} account(s) moved to the new IP` : '')
          : (r.accounts || []).length ? ` · ${(r.accounts || []).length} account(s) marked Proxy replaced` : ''),
        ...(r.move_failed || []).map(f => `   ✗ ${f.name} stayed on the old IP: ${f.error}`)]);
    if (moving) lines.push('', 'Moved accounts were left stopped: start them when they have rested.');
    if (waiting) lines.push('', moving ? 'Accounts that stayed on the old IP: try Replace and move again, or change their proxy (right-click → Change proxy).'
      : 'New proxies are in Available. Change the proxy of each marked account (right-click → Change proxy) when it can rest.');
    void showAlert(lines.join('\n'), {
      title: `Replaced ${replaced.length} of ${results.length} ${results.length === 1 ? 'proxy' : 'proxies'}`,
      variant: replaced.length === results.length ? 'success' : 'warning',
    });
  }, [run, showAlert]);

  /** Replace and move: each proxy's accounts are stopped first (browser closed; phone on its main user,
   * the account's user stopped), then moved to the new IP. A job on any of them leaves that proxy alone. */
  const replaceAndMove = async (ids: string[], accountCount: number) => {
    if (!ids.length) return false;
    const confirmed = await showConfirm(
      `Webshare gives ${ids.length === 1 ? 'this proxy' : `each of these ${ids.length} proxies`} a new IP in the same country, `
      + `and ${accountCount === 1 ? 'its account moves' : `their ${accountCount} accounts move`} to it. Before anything is replaced:`
      + '\n• a PC account’s browser is stopped'
      + '\n• a phone goes to its main user and the account’s Android user is stopped'
      + '\n• a proxy with a job running on any of its accounts is left alone; no job is stopped'
      + '\n\nEach phone account keeps the new proxy only if traffic gets through; one that doesn’t stays on the old IP and is listed. '
      + 'Nothing is started again afterwards. This uses your Webshare replacements and cannot be undone.',
      { title: 'Replace IP and move accounts', confirmLabel: `Replace and move ${accountCount === 1 ? '1 account' : `${accountCount} accounts`}`, variant: 'danger' },
    );
    if (!confirmed) return false;
    try {
      const started = await startWebshareReplace(ids, true);
      lastRun.current = started.run_id;
      setRun(started);
      return true;
    } catch (err: any) {
      await showAlert(err.message || String(err), { title: 'Could not replace proxies', variant: 'danger' });
    }
  };

  const replace = async (ids: string[], accountCount: number) => {
    if (!ids.length) return false;
    const confirmed = await showConfirm(
      `Webshare gives ${ids.length === 1 ? 'this proxy' : `each of these ${ids.length} proxies`} a new IP in the same country. `
      + 'This uses your Webshare replacements and cannot be undone.'
      + ' New proxies go to Available.'
      + (accountCount ? ` ${accountCount} ${accountCount === 1 ? 'account stays' : 'accounts stay'} on the old IP, marked Proxy replaced, until you change its proxy yourself. The old IP stops working right away.` : ''),
      { title: 'Replace IP with Webshare', confirmLabel: `Replace ${ids.length === 1 ? 'proxy' : `${ids.length} proxies`}`, variant: 'danger' },
    );
    if (!confirmed) return false;
    try {
      const started = await startWebshareReplace(ids);
      lastRun.current = started.run_id;
      setRun(started);
      return true;
    } catch (err: any) {
      await showAlert(err.message || String(err), { title: 'Could not replace proxies', variant: 'danger' });
    }
  };

  /** Move to Available: each proxy's accounts are stopped the same way, then moved to other pool
   * proxies with room (any source). Nothing is replaced at Webshare. */
  const moveToAvailable = async (ids: string[], accountCount: number) => {
    if (!ids.length) return false;
    const confirmed = await showConfirm(
      `${accountCount === 1 ? 'The account' : `The ${accountCount} accounts`} on ${ids.length === 1 ? 'this proxy move' : `these ${ids.length} proxies move`} `
      + 'to available proxies with room, from any source: the same source and country come first, like Change proxy. Before anything moves:'
      + '\n• a PC account’s browser is stopped'
      + '\n• a phone goes to its main user and the account’s Android user is stopped'
      + '\n• a proxy with a job running on any of its accounts is left alone; no job is stopped'
      + '\n\nEach phone account keeps a new proxy only if traffic gets through; otherwise the next one is tried. '
      + 'Nothing is replaced at Webshare and nothing is started again afterwards. The old proxies stay in the pool, empty.',
      { title: 'Move accounts to available proxies', confirmLabel: `Move ${accountCount === 1 ? '1 account' : `${accountCount} accounts`}`, variant: 'danger' },
    );
    if (!confirmed) return false;
    try {
      const started = await startMoveToAvailable(ids);
      lastRun.current = started.run_id;
      setRun(started);
      return true;
    } catch (err: any) {
      await showAlert(err.message || String(err), { title: 'Could not move the accounts', variant: 'danger' });
    }
  };

  return { run, running, replace, replaceAndMove, moveToAvailable };
}

export const WebshareRunBar: React.FC<{ run: WebshareReplaceRun }> = ({ run }) => run.state !== 'running' ? null : (
  <div role="status" className="flex items-center gap-2 rounded-lg border border-blue-900/50 bg-blue-950/20 px-3 py-2 text-xs text-blue-200">
    <RefreshCw className="h-3.5 w-3.5 animate-spin" />
    {run.kind === 'available' ? 'Moving accounts to available proxies' : 'Webshare is replacing proxies'}: {run.done ?? 0} of {run.total ?? 0} done. Each one can take a minute.
  </div>
);
