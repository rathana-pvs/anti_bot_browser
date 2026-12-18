import { RefObject, createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

/** The element that scrolls a section, so long tables inside it can draw only the rows in view. */
export const ScrollParentContext = createContext<RefObject<HTMLDivElement> | null>(null);

const FIRST_ROWS = 40;
/** Layout passes allowed before a frame is painted; React's own limit is 50 nested updates. */
const MAX_PASSES_PER_FRAME = 8;

/** Draws only the rows of a long table that are in view, plus `overscan` pixels above and below.
 * Row heights are measured as rows are drawn (rows may differ in height); rows not yet drawn count
 * as `estimate` pixels. Outside a ScrollParentContext every row is drawn. Use it as:
 * `<tbody ref={bodyRef}>`, a spacer row of `padTop`, rows `start`..`end` each with
 * `ref={measure(key)}`, then a spacer row of `padBottom`. */
export function useWindowedRows(keys: string[], estimate: number, overscan = 800) {
  const scrollerRef = useContext(ScrollParentContext);
  const bodyRef = useRef<HTMLTableSectionElement>(null);
  const heights = useRef(new Map<string, number>());
  const dirty = useRef(false);
  const [measured, setMeasured] = useState(0);
  const [range, setRange] = useState<[number, number]>([0, FIRST_ROWS]);

  const offsets = useMemo(() => {
    const result = new Array<number>(keys.length + 1);
    result[0] = 0;
    for (let i = 0; i < keys.length; i++) result[i + 1] = result[i] + (heights.current.get(keys[i]) ?? estimate);
    return result;
  }, [keys, estimate, measured]); // eslint-disable-line react-hooks/exhaustive-deps
  const offsetsRef = useRef(offsets);
  offsetsRef.current = offsets;

  const update = useCallback(() => {
    const scroller = scrollerRef?.current;
    const body = bodyRef.current;
    // A hidden section has no size: keep the rows it had, for when it is shown again.
    if (!scroller || !body || scroller.clientHeight === 0) return;
    const at = offsetsRef.current;
    const count = at.length - 1;
    // How far the viewport's top is below the table body's top, in the body's own pixels.
    const top = scroller.getBoundingClientRect().top - body.getBoundingClientRect().top;
    const from = top - overscan;
    const to = top + scroller.clientHeight + overscan;
    let low = 0;
    let high = count;
    while (low < high) { const mid = (low + high + 1) >> 1; if (at[mid] <= from) low = mid; else high = mid - 1; }
    const start = Math.min(low, count);
    let end = start;
    while (end < count && at[end] < to) end++;
    setRange(previous => previous[0] === start && previous[1] === end ? previous : [start, end]);
  }, [scrollerRef, overscan]);

  // Heights measured while drawing move the rows below them; settle before the browser paints.
  // A table whose auto layout keeps changing row heights as rows come and go (seen in WebKitGTK when
  // switching views quickly) would measure and re-range forever, and React then unmounts the whole
  // page. So only a few passes run per frame; the rest waits for the next scroll, resize or change.
  const passes = useRef(0);
  const passReset = useRef(0);
  useEffect(() => () => window.cancelAnimationFrame(passReset.current), []);
  useLayoutEffect(() => {
    if (!passReset.current) {
      passReset.current = window.requestAnimationFrame(() => { passReset.current = 0; passes.current = 0; });
    }
    if (passes.current >= MAX_PASSES_PER_FRAME) return;
    passes.current += 1;
    if (dirty.current) {
      dirty.current = false;
      setMeasured(value => value + 1);
      return;
    }
    update();
  });

  useEffect(() => {
    const scroller = scrollerRef?.current;
    if (!scroller) return;
    let frame = 0;
    const later = () => { if (!frame) frame = window.requestAnimationFrame(() => { frame = 0; update(); }); };
    scroller.addEventListener('scroll', later, { passive: true });
    // A hidden section has no height; this also fires when it is shown again.
    const observer = new ResizeObserver(later);
    observer.observe(scroller);
    return () => { scroller.removeEventListener('scroll', later); observer.disconnect(); window.cancelAnimationFrame(frame); };
  }, [scrollerRef, update]);

  const measure = useCallback((key: string) => (element: HTMLElement | null) => {
    if (!element) return;
    const height = element.offsetHeight;
    if (height && heights.current.get(key) !== height) {
      heights.current.set(key, height);
      dirty.current = true;
    }
  }, []);

  const count = keys.length;
  const windowed = !!scrollerRef;
  const start = windowed ? Math.min(range[0], count) : 0;
  const end = windowed ? Math.min(Math.max(range[1], start), count) : count;
  return { bodyRef, start, end, padTop: offsets[start], padBottom: offsets[count] - offsets[end], measure };
}
