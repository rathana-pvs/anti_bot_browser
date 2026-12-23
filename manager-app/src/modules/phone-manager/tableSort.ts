export interface Sort<C extends string> { column: C; descending: boolean }

/** Rows in a column's order. Rows without a value (`null`) stay at the bottom either way; ties keep the
 * rows' own order. Text compares case-blind with numbers in order ("User 2" before "User 10"). */
export function sortRows<T, C extends string>(rows: T[], sort: Sort<C> | null,
  key: (row: T, column: C) => string | number | null): T[] {
  if (!sort) return rows;
  const keyed = rows.map((row, index) => ({ row, index, value: key(row, sort.column) }));
  keyed.sort((a, b) => {
    if (a.value === null || b.value === null) return a.value === b.value ? a.index - b.index : a.value === null ? 1 : -1;
    const order = typeof a.value === 'number' && typeof b.value === 'number' ? a.value - b.value
      : String(a.value).localeCompare(String(b.value), undefined, { numeric: true, sensitivity: 'base' });
    return (sort.descending ? -order : order) || a.index - b.index;
  });
  return keyed.map(item => item.row);
}

/** A click on a column: sort by it, then reverse it, then back to the rows' own order (null).
 * Columns in `newestFirst` start descending. */
export function nextSort<C extends string>(previous: Sort<C> | null, column: C, newestFirst: readonly C[] = []): Sort<C> | null {
  const first = newestFirst.includes(column);
  if (previous?.column !== column) return { column, descending: first };
  return previous.descending === first ? { column, descending: !first } : null;
}
