import type { ReactNode } from 'react';
import type { LookInfo, Reel, ReelLook, ReelRatio } from '../../types/reelCreator';

/** Format and look: the ratios and ready-made layouts. No look draws a label. */
export function LookPicker({ looks, ratios, reel, onLook, onRatio, houseStyles }: {
  looks: LookInfo[]; ratios: ReelRatio[]; reel: Reel;
  onLook: (look: ReelLook) => void; onRatio: (ratio: ReelRatio) => void;
  /** The house style picker, at the end of the format row. */
  houseStyles?: ReactNode;
}) {
  return <section aria-label="Look" className="space-y-3">
    <div className="flex items-center gap-3">
      <div role="radiogroup" aria-label="Ratio" className="flex rounded-lg border border-zinc-800 p-0.5">
        {ratios.map(ratio => <button key={ratio} type="button" role="radio" aria-checked={reel.ratio === ratio} onClick={() => onRatio(ratio)}
          className={`rounded-md px-3 py-1.5 text-xs tabular-nums transition-colors ${reel.ratio === ratio ? 'bg-zinc-800 text-white' : 'text-zinc-500 hover:text-zinc-200'}`}>{ratio}</button>)}
      </div>
      {houseStyles && <div className="ml-auto">{houseStyles}</div>}
    </div>
    {reel.look !== 'image' && <div role="radiogroup" aria-label="Look" className="grid max-w-lg grid-cols-4 gap-2">
      {looks.filter(look => look.id !== 'image').map(look => <button key={look.id} type="button" role="radio" aria-checked={reel.look === look.id} onClick={() => onLook(look.id)}
        className={`flex flex-col items-center gap-2 rounded-xl border p-3 text-xs transition-colors ${reel.look === look.id ? 'border-zinc-300 bg-zinc-900 text-white' : 'border-zinc-800 text-zinc-400 hover:border-zinc-600'}`}>
        <LookSketch look={look} />{look.name}
      </button>)}
    </div>}
  </section>;
}

/** A thumbnail of each look's composition, so the layouts can be told apart at a glance. */
function LookSketch({ look }: { look: LookInfo }) {
  const photo = '#475569', ink = '#e5e7eb';
  const shapes: Record<ReelLook, JSX.Element> = {
    politics: <><rect x="0" y="0" width="36" height="21" fill={photo} /><rect x="0" y="21" width="36" height="21" fill="#0c0e14" /><rect x="3" y="24" width="10" height="3" fill="#d7261e" /><rect x="3" y="29" width="28" height="2.5" fill={ink} /><rect x="3" y="33" width="24" height="2.5" fill={ink} /><rect x="3" y="37" width="16" height="2.5" fill={ink} /></>,
    breaking_card: <><rect x="0" y="0" width="36" height="22" fill={photo} /><rect x="0" y="22" width="36" height="20" fill="#000" /><circle cx="27" cy="9" r="6" fill="#94a3b8" stroke="#fff" strokeWidth="1" /><rect x="2" y="20" width="1" height="19" fill={look.accent} /><rect x="5" y="20" width="10" height="3" fill={look.accent} /><rect x="5" y="26" width="28" height="2.5" fill={ink} /><rect x="5" y="30" width="13" height="2.5" fill={look.accent} /><rect x="19" y="30" width="12" height="2.5" fill={ink} /><rect x="5" y="34" width="22" height="2.5" fill={ink} /></>,
    poster: <><rect x="0" y="0" width="36" height="42" fill="#1d4ed8" /><rect x="5" y="3" width="26" height="36" fill={photo} /><rect x="5" y="3" width="26" height="4" fill="#d7261e" /><rect x="9" y="4.5" width="18" height="1.5" fill="#facc15" /><rect x="5" y="19" width="26" height="11" fill="#0b0b0b" /><rect x="8" y="20" width="20" height="2.5" fill="#facc15" /><rect x="10" y="23.5" width="16" height="2.5" fill="#facc15" /><rect x="12" y="27" width="12" height="1.5" fill="#facc15" /><rect x="5" y="30" width="26" height="9" fill="#64748b" /></>,
    image: <rect x="0" y="0" width="36" height="42" fill={photo} />,
    editorial: <><rect x="0" y="0" width="36" height="42" fill="#faf6ee" /><rect x="3" y="3" width="10" height="3" fill="#d7261e" /><rect x="3" y="9" width="30" height="3" fill="#111827" /><rect x="3" y="14" width="26" height="3" fill="#111827" /><rect x="3" y="19" width="18" height="3" fill="#111827" /><rect x="0" y="24" width="36" height="18" fill={photo} /></>,
  };
  return <svg viewBox="0 0 36 42" className="h-14 w-12 overflow-hidden rounded-md" aria-hidden="true">
    <rect width="36" height="42" fill={photo} />{shapes[look.id]}</svg>;
}
