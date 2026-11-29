import type { ReelGoal } from '../../types/reelCreator';

/** The two kinds of reel, chosen before anything is written. */
export const goals: { id: ReelGoal; name: string; note: string }[] = [
  { id: 'engage', name: 'Engage', note: 'People share their view' },
  { id: 'readmore', name: 'Read more', note: 'People open the article' },
];

export function GoalPicker({ goal, onGoal, disabled }: { goal: ReelGoal; onGoal: (goal: ReelGoal) => void; disabled?: boolean }) {
  return <div role="radiogroup" aria-label="Goal" className="grid grid-cols-2 gap-2">
    {goals.map(item => <button key={item.id} type="button" role="radio" aria-checked={goal === item.id} disabled={disabled} onClick={() => onGoal(item.id)}
      className={`rounded-xl border p-3 text-left transition-colors ${goal === item.id ? 'border-violet-500 bg-violet-950/30' : 'border-zinc-800 hover:border-zinc-600'}`}>
      <span className="block text-sm font-medium text-zinc-100">{item.name}</span>
      <span className="block text-xs text-zinc-500">{item.note}</span>
    </button>)}
  </div>;
}
