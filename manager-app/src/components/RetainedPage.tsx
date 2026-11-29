import { memo, useRef, type ReactNode } from 'react';

interface Props { active: boolean; eager?: boolean; children: ReactNode }

/** Keep drafts and scroll positions, without rendering unvisited pages or forwarding
 * every app refresh into hidden tables. Visibility remains the parent element's job.
 * The active → inactive update still reaches children so they can pause their polling.
 */
export const RetainedPage = memo(function RetainedPage({ active, eager = false, children }: Props) {
  const visited = useRef(false);
  if (active || eager) visited.current = true;
  return visited.current ? children : null;
}, (previous, next) => !previous.active && !next.active && previous.eager === next.eager);
