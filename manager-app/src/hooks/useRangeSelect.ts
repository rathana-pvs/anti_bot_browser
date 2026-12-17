import { useCallback, useRef } from 'react';

/**
 * Shift+click range selection for a list of checkboxes. Returns a handler for one row's checkbox:
 * a plain click ticks or unticks that row; a Shift+click gives every row between it and the row
 * clicked last (in the order shown) the same state. `apply` receives the ids to set and the state.
 */
export function useRangeSelect<T>(order: readonly T[], apply: (ids: T[], on: boolean) => void) {
  const anchor = useRef<T | null>(null);
  // The order and the setter are read when clicked, so the handler stays the same between draws.
  const latest = useRef({ order, apply });
  latest.current = { order, apply };
  return useCallback((id: T, on: boolean, shiftKey = false) => {
    const { order: rows, apply: set } = latest.current;
    const from = anchor.current === null ? -1 : rows.indexOf(anchor.current);
    const to = rows.indexOf(id);
    anchor.current = id;
    if (shiftKey && from >= 0 && to >= 0) set(rows.slice(Math.min(from, to), Math.max(from, to) + 1), on);
    else set([id], on);
  }, []);
}

/** Adds or removes ids in a Set held in state, keeping the same Set when nothing changes. */
export function setIds<T>(current: Set<T>, ids: T[], on: boolean): Set<T> {
  const next = new Set(current);
  for (const id of ids) if (on) next.add(id); else next.delete(id);
  return next.size === current.size && ids.every(id => current.has(id) === on) ? current : next;
}
