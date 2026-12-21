# Performance Plan

Make the app feel faster without changing frameworks. This plan is independent of the
[single database plan](SINGLE_DATABASE_PLAN.md): it can start now, and every item ships on its
own. Where the two overlap (the queue file), the database plan holds the real fix and this plan
only removes the worst symptom in the meantime.

Status (December 21, 2026): P1 slow-request recording, P2, P3 and P4 are built on
`codex/performance`. Still open: the P1 baseline on a real working session (loop profile, slow
requests, UI traces), which decides whether P5 and P6 are needed. Measured on synthetic data:

| Measure | Before | After |
|---|---|---|
| Event-loop stall while a route waits 0.4 s for the queue claim | 400 ms | 1 ms |
| Docker calls when 5 views ask for container statuses at once | 5 | 1 |
| Unchanged profile list poll (100 accounts) | 200, 99 KB | 304, 0 bytes |

Notes from building it:
- Routes that start background tasks stay `async` and run their blocking part with
  `asyncio.to_thread`; making them plain `def` would silently skip `asyncio.create_task`.
- Recovery reads container state fresh (`get_container_statuses(max_age=0)`); the 2 s cache
  serves the polled account list.
- Request sharing works within one window. Mini status and Live windows are separate web views,
  so each still makes its own requests; the ETag makes those cheap.
- Turn on slow-request recording by creating `data/debug_slow_requests` and restarting; entries
  go to `data/slow_requests.txt` with route templates only.

---

## 1. Principles

1. **Measure first, then fix the top item.** No change without a before and after number.
2. **The code's I/O is the main cost, not the frameworks.** FastAPI and React 18 stay. The real
   limits on throughput are physical (browser containers, phones, Facebook's pacing) and are
   managed by admission, not code speed.
3. **Don't optimise what the database plan replaces.** Queue and account storage get only
   stopgap fixes here.

---

## 2. Already in place (keep, don't redo)

| What | Where |
|---|---|
| ETag on the queue poll; unchanged polls come back as `304` | `backend/routers/queue.py`, `manager-app/src/services/api.ts` |
| Polling paused while the window is hidden | `manager-app/src/services/visibleInterval.ts`, used by 16 components |
| Phone list reads phones in parallel | `android_devices.list_devices` (`ThreadPoolExecutor`) |
| Proxy status and geo checks run in parallel (4 workers) | `proxy_service.py` |
| One Docker call for all container statuses | `routers/profiles.py` `list_profiles` |
| Faster polling only while something runs (700 ms vs 15 s) | `StorageControl.tsx` |
| Opt-in event-loop profiler | `backend/loop_profiler.py` (`data/debug_loop_profile` flag) |

---

## 3. Work items

### P1. Measure (first)

- **Event loop:** turn on `loop_profiler` during a normal working session with a batch running;
  keep `data/loop_profile.txt`.
- **Request timing:** add a small middleware that logs any request slower than 500 ms with its
  route, method and duration (route templates only, no query strings or bodies). Off unless a debug
  flag is set, like the loop profiler.
- **UI:** record the network waterfall and a React Profiler trace for the slowest screens (queue,
  proxies, Phone Manager, batch creator).
- **Exit:** a short ranked list of the slowest routes and screens, with numbers, kept in
  `data/perf-baseline.md` (local only, not committed). P2–P5 are reordered by what it shows.

### P2. Unblock the event loop (likely the largest gain)

An `async def` route runs on the event loop itself; any blocking call inside it freezes **every**
request until it returns. A scan of `backend/routers/` found async routes that call blocking code
directly:

| Route | Blocking call |
|---|---|
| `queue.py`: `create_batch`, `append_batch_posts`, `update_batch`, `update_execution`, `rerun_batch`, `run_execution_now`, `retry_comment` | `with_queue_claim_lock(...)` → whole-file queue read, backup rotation and rewrite, under a lock that may also wait for the scheduler |
| `profiles.py`: `check_profile` | queue save under the claim lock |
| `page_info.py`: `run`, `email_update.py`: `run` | queue load/save under the claim lock |
| `media.py`: `upload_media`, `brains.py`: `upload_brain`, `profiles.py`: `import_profile` | file writes of uploads |
| `devices.py`: `copy_phone_file`, `profiles.py`: `copy_container_file` | file writes |

The scan is a heuristic; each route is confirmed by reading it before it is changed.

**Fix**, per route:
- A route that awaits nothing real becomes a plain `def`; FastAPI then runs it in its threadpool.
- A route that must stay `async` (it awaits something) moves the blocking part into
  `await run_in_threadpool(...)`.
- Uploads write in chunks inside the threadpool, or with an async file API.

**Guard test:** an AST check over `backend/routers/` fails if an `async def` route calls a known
blocking function (`with_queue_claim_lock`, `load_posting_queue`, `save_posting_queue`,
`load_proxy_pool`, `open`, `subprocess.*`, `time.sleep`, ADB and Docker clients) outside
`run_in_threadpool` / `asyncio.to_thread`. New blocking calls can't creep back in.

**Exit:** loop profiler shows no route handler among the busiest event-loop stacks during a
running batch; the UI stays responsive while a batch is being created or edited.

### P3. Cheaper hot endpoints

The profile list (`GET /api/profiles`) is polled every few seconds by several views
(`MiniStatus`, `LiveWindowApp`, the main app) and each call runs a Docker status call and reads
every account folder.

- **Single-flight + short cache for container statuses:** concurrent callers share one Docker call;
  the result is reused for ~2 s. Any container start/stop clears it at once.
- **ETag on the profile list and the device list**, the same way the queue does it: hash the body,
  answer `304` when unchanged. Extend the client helper in `api.ts` that already does this for the
  queue to these two endpoints.
- **Shared client cache:** views that poll the same endpoint share one request and one result
  instead of each polling on its own timer (one small hook in `services/`).
- **Exit:** with the app idle on the main screen, profile-list requests per minute drop by at least
  half and most return `304`; P1 timings for these routes improve.

### P4. Fewer, smarter polls

Polling now (from the code): `ProxyCheck` 1 s, `CleanPhoneDialog` 1 s, `MiniStatus` 1 s and 3 s,
`SetupCenter` 1 s, `PhoneSetupCard` 2 s, `PhoneManagerPage` 2 s, `SetupStatusLine` 3 s,
`WebAccessSettings` 3 s, `SettingsModal`, `SetupCenter`, `PixelImagesSection` and
`LiveWindowApp` 5 s, `StorageControl` 0.7 s / 15 s.

- Every remaining raw `setInterval` that polls the backend moves to `setVisibleInterval`.
- Fast intervals apply only while something is running; idle intervals slow down (the
  `StorageControl` pattern).
- Dialogs stop polling when closed (verify each).
- These polls are replaced by change events in Phase 6 of the database plan; this item only cuts
  the cost until then.
- **Exit:** request count over 5 idle minutes on each main screen, before and after, recorded.

### P5. Rendering (only where P1 shows it)

Largest components: `BatchPostCreator.tsx` (965 lines), `ProxyPanel.tsx` (693),
`VncViewer.tsx` (670), `PostingQueuePanel.tsx` (629).

- Use the React Profiler trace from P1. Change only components with measurable render time.
- **Memoised rows:** list rows (`React.memo`) with stable props and callbacks, so a change to one
  row or an unrelated poll doesn't redraw the whole list.
- **Split state:** a panel-wide state object that every poll replaces becomes smaller pieces, so a
  poll that changes nothing changes no state (pairs with ETags: a `304` keeps the previous
  object).
- **Virtualise** only lists measured above ~200 rows (queue history, proxy list on large pools).
- **Exit:** profiler shows the targeted components re-render only when their own data changes.

### P6. Parallel work (low priority)

Phone scans and proxy checks are already parallel. Remaining options, only if P1 shows waiting:
- Proxy checks use 4 workers. More workers would finish faster on large pools but could hit provider
  rate limits; if raised, it becomes a setting with a safe default, not a hard-coded jump.
- Any other loop that probes several targets one at a time (found in P1) gets the same bounded
  thread pool.
- How much automation runs at once stays an admission decision (`max_publishers`,
  `max_preparers`, CPU/RAM), not part of this plan.

---

## 4. Non-goals

- Replacing FastAPI, React or Vite. Their overhead is milliseconds; the waits users feel come from
  I/O and polling.
- Rewriting queue or account storage. That is the database plan (Phases 2–4).
- Raising automation concurrency limits.

---

## 5. Order

| Item | Size | Expected gain | Depends on |
|---|---|---|---|
| P1 Measure | S | decides the order of the rest | — |
| P2 Event loop | S–M | high: no more whole-app freezes during queue edits and uploads | P1 |
| P3 Hot endpoints | S | medium: far fewer Docker calls and full reads | P1 |
| P4 Polling | S | medium: fewer requests, quieter backend | — |
| P5 Rendering | M | screen-specific | P1 trace |
| P6 Parallel | S | low, only if measured | P1 |

Each item is its own change and leaves the app working. Unrelated working-tree edits are left
alone.
