import { useEffect, useMemo, useRef, useState } from 'react';
import type { FollowerReading } from '../../services/pageManager';

const H = 150;
const PAD = { top: 10, right: 12, bottom: 22, left: 48 };
const compact = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 });
const full = new Intl.NumberFormat();
const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });

/** A round step for about four grid lines over the range. */
function ticks(min: number, max: number): number[] {
  const span = Math.max(1, max - min);
  const raw = span / 4;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map(f => f * power).find(f => f >= raw) ?? raw;
  const start = Math.floor(min / step) * step;
  const out: number[] = [];
  for (let v = start; v <= max + step * 0.001; v += step) out.push(v);
  if (out[out.length - 1] < max) out.push(out[out.length - 1] + step);
  return out;
}

/** The Page's follower count over time, as warming visits read it. One series: no legend; hover for each reading. */
export function FollowersChart({ history }: { history: FollowerReading[] }) {
  const svg = useRef<SVGSVGElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  const [showTable, setShowTable] = useState(false);
  // Drawn at the box's own width, so text and lines keep their size at any width.
  const box = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(640);
  useEffect(() => {
    const element = box.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setW(Math.max(240, Math.round(entry.contentRect.width))));
    observer.observe(element);
    return () => observer.disconnect();
  }, [showTable]);

  const plot = useMemo(() => {
    const times = history.map(row => Date.parse(row.seen_at));
    const values = history.map(row => row.followers);
    const grid = ticks(Math.min(...values), Math.max(...values));
    const [lo, hi] = [grid[0], grid[grid.length - 1]];
    const [t0, t1] = [Math.min(...times), Math.max(...times)];
    const x = (t: number) => PAD.left + (t1 === t0 ? 0.5 : (t - t0) / (t1 - t0)) * (W - PAD.left - PAD.right);
    const y = (v: number) => PAD.top + (hi === lo ? 0.5 : 1 - (v - lo) / (hi - lo)) * (H - PAD.top - PAD.bottom);
    const points = history.map((row, index) => ({ row, x: x(times[index]), y: y(row.followers) }));
    return { grid, y, points, path: points.map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ') };
  }, [history, W]);

  const onMove = (event: React.PointerEvent<SVGSVGElement>) => {
    const box = svg.current?.getBoundingClientRect();
    if (!box) return;
    const at = ((event.clientX - box.left) / box.width) * W;
    let best = 0;
    plot.points.forEach((p, i) => { if (Math.abs(p.x - at) < Math.abs(plot.points[best].x - at)) best = i; });
    setHover(best);
  };

  const point = hover === null ? null : plot.points[hover];
  const first = plot.points[0];
  const last = plot.points[plot.points.length - 1];

  return <div>
    <div className="mb-2 flex items-center gap-2">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-zinc-400">Followers</h3>
      <span className="text-xs text-zinc-500">{history.length} readings since {day(first.row.seen_at)}</span>
      <div className="flex-1" />
      <button type="button" className="text-[11px] text-zinc-400 underline-offset-2 hover:text-zinc-200 hover:underline"
        onClick={() => setShowTable(value => !value)}>{showTable ? 'Show chart' : 'Show as table'}</button>
    </div>
    {showTable
      ? <div className="max-h-48 overflow-y-auto rounded-lg border border-border">
        <table className="w-full text-left text-xs">
          <thead className="bg-surface text-[11px] text-zinc-500"><tr><th className="px-3 py-1.5 font-medium">Read on</th><th className="px-3 py-1.5 text-right font-medium">Followers</th></tr></thead>
          <tbody>{[...history].reverse().map(row => <tr key={row.seen_at} className="border-t border-border">
            <td className="px-3 py-1.5 text-zinc-300">{new Date(row.seen_at).toLocaleString()}</td>
            <td className="px-3 py-1.5 text-right tabular-nums text-zinc-100">{full.format(row.followers)}</td>
          </tr>)}</tbody>
        </table>
      </div>
      : <div ref={box} className="relative rounded-lg border border-border bg-surface px-2 py-2">
        <svg ref={svg} width={W} height={H} viewBox={`0 0 ${W} ${H}`} className="block touch-none" role="img"
          aria-label={`Followers from ${full.format(first.row.followers)} on ${day(first.row.seen_at)} to ${full.format(last.row.followers)} on ${day(last.row.seen_at)}`}
          onPointerMove={onMove} onPointerLeave={() => setHover(null)}>
          {plot.grid.map(value => <g key={value}>
            <line x1={PAD.left} x2={W - PAD.right} y1={plot.y(value)} y2={plot.y(value)} className="stroke-zinc-800" strokeWidth={1} />
            <text x={PAD.left - 6} y={plot.y(value)} dy="0.32em" textAnchor="end" className="fill-zinc-500 text-[10px]">{compact.format(value)}</text>
          </g>)}
          <text x={first.x} y={H - 6} textAnchor="start" className="fill-zinc-500 text-[10px]">{day(first.row.seen_at)}</text>
          <text x={last.x} y={H - 6} textAnchor="end" className="fill-zinc-500 text-[10px]">{day(last.row.seen_at)}</text>
          <path d={plot.path} fill="none" className="stroke-sky-400" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          {point && <>
            <line x1={point.x} x2={point.x} y1={PAD.top} y2={H - PAD.bottom} className="stroke-zinc-500" strokeWidth={1} strokeDasharray="3 3" />
            <circle cx={point.x} cy={point.y} r={4.5} className="fill-sky-400 stroke-[#111113]" strokeWidth={2} />
          </>}
          <circle cx={last.x} cy={last.y} r={3} className="fill-sky-400" />
        </svg>
        {point && <div className="pointer-events-none absolute top-2 rounded-md border border-border bg-zinc-900 px-2 py-1 text-[11px] shadow-lg"
          style={point.x > W / 2 ? { right: `${(1 - point.x / W) * 100}%`, marginRight: 12 } : { left: `${(point.x / W) * 100}%`, marginLeft: 12 }}>
          <div className="text-zinc-400">{new Date(point.row.seen_at).toLocaleString()}</div>
          <div className="tabular-nums text-zinc-100">{full.format(point.row.followers)} followers</div>
        </div>}
      </div>}
  </div>;
}
