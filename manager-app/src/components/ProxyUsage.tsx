import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react';
import { fetchProxiesUsage, fetchSourceUsage } from '../services/api';
import type { ProxiesUsage, SourceUsage } from '../services/api';
import type { ProxySource } from '../types/proxy';
import { cn } from './ui/cn';

const SOURCE_POLL_MS = 10 * 60_000;
const PROXY_POLL_MS = 5 * 60_000;

/** Decimal units, like Webshare's own dashboard and plan limits. */
export function formatUsageBytes(bytes: number | null | undefined): string {
  if (bytes == null) return '—';
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(bytes >= 1e11 ? 0 : bytes >= 1e10 ? 1 : 2)} GB`;
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(bytes >= 1e8 ? 0 : 1)} MB`;
  if (bytes >= 1e3) return `${Math.round(bytes / 1e3)} KB`;
  return `${bytes} B`;
}

/** Green below 70% of the plan, amber up to 90%, red above. */
const tone = (share: number) => share >= 0.9 ? 'bg-red-400' : share >= 0.7 ? 'bg-amber-400' : 'bg-emerald-400';
const textTone = (share: number) => share >= 0.9 ? 'text-red-300' : share >= 0.7 ? 'text-amber-300' : 'text-zinc-100';

export type UsageEntry = { usage?: SourceUsage; error?: string; loading?: boolean };

/** This billing period's usage for every Webshare source with a key, read again every 10 minutes. */
export function useSourceUsage(sources: ProxySource[], active: boolean) {
  const [entries, setEntries] = useState<Record<string, UsageEntry>>({});
  const ids = sources.filter(s => s.provider === 'webshare' && s.key_set).map(s => s.id).sort().join(',');

  const load = useCallback(async (id: string, refresh = false) => {
    setEntries(current => ({ ...current, [id]: { ...current[id], loading: true } }));
    try {
      const usage = await fetchSourceUsage(id, refresh);
      setEntries(current => ({ ...current, [id]: { usage } }));
    } catch (err: any) {
      setEntries(current => ({ ...current, [id]: { usage: current[id]?.usage, error: err.message || String(err) } }));
    }
  }, []);

  useEffect(() => {
    if (!active || !ids) return;
    const list = ids.split(',');
    // A source that lost its key or was deleted stops showing usage.
    setEntries(current => Object.fromEntries(Object.entries(current).filter(([id]) => list.includes(id))));
    list.forEach(id => void load(id));
    const timer = window.setInterval(() => list.forEach(id => void load(id)), SOURCE_POLL_MS);
    return () => window.clearInterval(timer);
  }, [active, ids, load]);

  return { entries, refresh: (id: string) => load(id, true) };
}

/** Bytes per proxy IP over the last `days` days, read again every 5 minutes. */
export function useProxiesUsage(days: number, active: boolean, enabled: boolean) {
  const [usage, setUsage] = useState<ProxiesUsage | null>(null);
  useEffect(() => {
    if (!active || !enabled) return;
    let live = true;
    const load = () => fetchProxiesUsage(days).then(u => { if (live) setUsage(u); }).catch(() => {});
    void load();
    const timer = window.setInterval(load, PROXY_POLL_MS);
    return () => { live = false; window.clearInterval(timer); };
  }, [days, active, enabled]);
  return usage;
}

/** The thin bar under a Webshare source in the sidebar. */
export const SourceUsageBar: React.FC<{ entry?: UsageEntry }> = ({ entry }) => {
  const usage = entry?.usage;
  if (!usage) return entry?.error
    ? <p className="truncate pb-1 pl-7 pr-2 text-[10px] text-amber-300/80" title={entry.error}>Usage unavailable</p>
    : null;
  const share = usage.limit_bytes ? usage.used_bytes / usage.limit_bytes : 0;
  return <div className="pb-1.5 pl-7 pr-2" title={usageTitle(usage)}>
    {usage.limit_bytes && <div className="h-1 overflow-hidden rounded-full bg-zinc-800" aria-hidden="true">
      <div className={cn('h-full rounded-full', tone(share))} style={{ width: `${Math.min(100, Math.max(2, share * 100))}%` }} />
    </div>}
    <p className="mt-1 flex items-center gap-1 text-[10px] tabular-nums text-zinc-500">
      {usage.throttled && <AlertTriangle className="h-3 w-3 text-red-300" aria-label="Throttled" />}
      {formatUsageBytes(usage.used_bytes)}{usage.limit_bytes ? ` / ${formatUsageBytes(usage.limit_bytes)}` : ' · no limit'}
    </p>
  </div>;
};

function usageTitle(usage: SourceUsage): string {
  return `Bandwidth this billing period, ${new Date(usage.period_start).toLocaleDateString()} to ${new Date(usage.period_end).toLocaleDateString()}`
    + (usage.throttled ? '. Webshare is throttling this account.' : '');
}

const DAY_MS = 86_400_000;
const localDay = (date: Date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;

/** Daily totals in local days, from period start to today, with empty days kept. */
function dailyTotals(usage: SourceUsage) {
  const byDay = new Map<string, { bytes: number; requests: number; failed: number }>();
  usage.hourly.forEach(h => {
    const day = localDay(new Date(h.t));
    const item = byDay.get(day) ?? { bytes: 0, requests: 0, failed: 0 };
    item.bytes += h.bytes; item.requests += h.requests; item.failed += h.failed;
    byDay.set(day, item);
  });
  const start = new Date(usage.period_start);
  start.setHours(0, 0, 0, 0);
  const end = Math.min(Date.now(), new Date(usage.period_end).getTime());
  const days = [];
  for (let t = start.getTime(); t <= end; t += DAY_MS) {
    const date = new Date(t);
    days.push({ date, ...(byDay.get(localDay(date)) ?? { bytes: 0, requests: 0, failed: 0 }) });
  }
  return days;
}

/** Usage of the selected Webshare source: totals against the plan, and a bar per day this period. */
export const SourceUsageStrip: React.FC<{ entry?: UsageEntry; onRefresh: () => void }> = ({ entry, onRefresh }) => {
  const usage = entry?.usage;
  const days = useMemo(() => usage ? dailyTotals(usage) : [], [usage]);
  const [hover, setHover] = useState<number | null>(null);
  if (!usage) {
    return <div className="flex items-center gap-2 rounded-xl border border-border bg-surface px-4 py-3 text-xs text-zinc-500">
      {entry?.error ? <><AlertTriangle className="h-3.5 w-3.5 text-amber-300" /><span className="text-amber-200">Couldn't read usage from Webshare: {entry.error}</span></>
        : <><Loader2 className="h-3.5 w-3.5 animate-spin" />Reading usage from Webshare…</>}
      {entry?.error && <button onClick={onRefresh} className="ml-auto text-blue-300 hover:text-blue-200">Try again</button>}
    </div>;
  }
  const share = usage.limit_bytes ? usage.used_bytes / usage.limit_bytes : 0;
  const projectedShare = usage.limit_bytes && usage.projected_bytes ? usage.projected_bytes / usage.limit_bytes : 0;
  const resetsIn = Math.max(0, Math.ceil((new Date(usage.period_end).getTime() - Date.now()) / DAY_MS));
  const max = Math.max(1, ...days.map(d => d.bytes));
  const shown = hover != null ? days[hover] : null;
  const sync = usage.proxy_sync;

  return <section aria-label="Bandwidth this billing period" className="rounded-xl border border-border bg-surface px-4 py-3">
    <div className="flex flex-wrap items-start gap-x-8 gap-y-3">
      <div className="min-w-48 flex-1">
        <p className="text-[10px] font-medium uppercase tracking-wide text-zinc-500">Bandwidth this period</p>
        <p className="mt-1 text-lg font-semibold tabular-nums text-zinc-100">
          <span className={textTone(share)}>{formatUsageBytes(usage.used_bytes)}</span>
          <span className="text-sm font-normal text-zinc-500"> {usage.limit_bytes ? `of ${formatUsageBytes(usage.limit_bytes)} · ${Math.round(share * 100)}%` : '· no bandwidth limit'}</span>
        </p>
        {usage.limit_bytes && <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-zinc-800" role="meter"
          aria-valuemin={0} aria-valuemax={usage.limit_bytes} aria-valuenow={usage.used_bytes} aria-label="Bandwidth used of the plan">
          <div className={cn('h-full rounded-full', tone(share))} style={{ width: `${Math.min(100, share * 100)}%` }} />
        </div>}
        <p className="mt-2 text-[11px] text-zinc-500">
          {usage.projected_bytes != null && <>At this pace, <span className={cn('tabular-nums', projectedShare >= 1 ? 'text-red-300' : 'text-zinc-300')}>{formatUsageBytes(usage.projected_bytes)}</span> by the end of the period{projectedShare >= 1 ? ', over the limit' : ''}. </>}
          Resets in {resetsIn} {resetsIn === 1 ? 'day' : 'days'} ({new Date(usage.period_end).toLocaleDateString()}).
        </p>
        {usage.throttled && <p className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-red-500/30 bg-red-500/10 px-2 py-1 text-[11px] text-red-300">
          <AlertTriangle className="h-3.5 w-3.5" />Throttled: Webshare is slowing this account, usually for heavy use on few proxies.</p>}
      </div>

      <div className="min-w-64 flex-[2]">
        <div className="flex items-baseline justify-between gap-2 text-[11px]">
          <span className="text-zinc-500">{shown
            ? <><span className="text-zinc-300">{shown.date.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })}</span> · <span className="tabular-nums text-zinc-100">{formatUsageBytes(shown.bytes)}</span> · {shown.requests.toLocaleString()} requests{shown.failed ? `, ${shown.failed.toLocaleString()} failed` : ''}</>
            : 'Per day · hover a bar for details'}</span>
          <button onClick={onRefresh} disabled={entry?.loading} title="Read usage from Webshare again, and new per-proxy activity"
            className="flex items-center gap-1 text-zinc-400 hover:text-zinc-100 disabled:opacity-50">
            {entry?.loading ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}Refresh
          </button>
        </div>
        <div className="mt-2 flex h-14 items-end gap-0.5" onMouseLeave={() => setHover(null)} role="list" aria-label="Bandwidth per day">
          {days.map((d, i) => <div key={i} role="listitem" tabIndex={0} onMouseEnter={() => setHover(i)} onFocus={() => setHover(i)} onBlur={() => setHover(null)}
            aria-label={`${d.date.toLocaleDateString()}: ${formatUsageBytes(d.bytes)}`}
            className="flex h-full min-w-0 flex-1 cursor-default items-end outline-none focus-visible:ring-1 focus-visible:ring-blue-500">
            <div className={cn('w-full rounded-t-[4px] transition-colors', hover === i ? 'bg-sky-300' : 'bg-sky-500/70')}
              style={{ height: d.bytes ? `${Math.max(4, (d.bytes / max) * 100)}%` : '1px', opacity: d.bytes ? 1 : 0.3 }} />
          </div>)}
        </div>
        <p className="mt-1.5 text-[10px] text-zinc-500">
          Updated {new Date(usage.updated_at).toLocaleTimeString()}.
          {sync?.last_error ? <span className="text-amber-300"> Per-proxy usage is behind: {sync.last_error}</span>
            : sync ? ` Per-proxy usage counted up to ${new Date(sync.synced_until).toLocaleString()}.`
            : ' Per-proxy usage starts counting within 15 minutes.'}
        </p>
      </div>
    </div>
  </section>;
};
