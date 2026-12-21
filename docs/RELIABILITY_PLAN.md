# Reliability Plan

Make automation fail less, and when it fails, fail early, contained and explained. This plan
builds on the reliability work already in the project and is independent of the
[single database plan](SINGLE_DATABASE_PLAN.md) and the [performance plan](PERFORMANCE_PLAN.md).

Status: proposed. Nothing in this document has been built yet.

---

## 1. Where failures come from

Of the last 417 commits (60 days), 116 were fixes:

| Area | Fixes | Typical cause |
|---|---|---|
| Phone automation | 28 | a screen or pop-up the flow didn't expect, layout changes ("video-first layout", "a screen opening over the feed", "menu pop-ups") |
| Reels | 23 | pickers, timing, editor and caption layouts |
| Live | 9 | |
| Proxy | 7 | |
| Page | 7 | |
| Install | 5 | |
| Queue | 5 | |

About half are **Facebook UI drift**: Facebook showed something new and a flow broke on real
accounts before anyone knew. Queue and infrastructure fixes are few — the safety work below is
working. So this plan is mostly about **detecting and containing UI drift**, not about the core
state machine.

## 2. Already in place (keep, build on)

| What | Where |
|---|---|
| Publication outcome vocabulary and the sent-click rule (`uncertain`, `needs_review`, `failed_before/after_publish`, `skipped_*`) | `automation/engine/outcome.py` |
| Uncertain-publication handling, evidence, permalinks, fencing | `OPTIMIZATION_AND_SAFETY_PLAN.md`, `docs/PUBLICATION_RECOVERY.md` |
| Per-run telemetry: stages, steps with outcome, screens, OCR, locators | `automation/engine/telemetry.py` (`TelemetryRecorder`) |
| PC screen-state classification | `automation/engine/screen_state.py` |
| Phone shared pop-up handler (permission prompts, reels streak, contact sheet, Meta account sheet, "Not now") | `automation/phone/screen.py` `interruption()` |
| Offline replay of saved PC evidence against current detectors | `automation/replay_evidence_corpus.py`, `replay_recognition_failures.py`, `compare_evidence_baseline.py` |
| Recovery drills (crashes, corrupt queue, lost acks, expired leases, races), weekly in CI | `scripts/run_reliability_drills.sh`, `.github/workflows/reliability-drill.yml` |
| Pilot scorecard with gates | `GET /api/system/reliability`, `scripts/pilot_scorecard.py`, `docs/RELIABILITY_PILOT.md` |
| Structured request logs with correlation IDs | `backend/observability.py` |

---

## 3. Work items

### R1. Failure taxonomy: know *why*, not just how often

The scorecard counts outcomes; it doesn't say what broke. Every terminal run that isn't a success
gets a **failure record** derived from telemetry it already writes:

```json
{
  "execution_id": "…", "surface": "phone", "flow": "reel_post",
  "step": "open_composer", "last_screen": "feed", "cause": "unexpected_screen",
  "detail": "unrecognised sheet over feed", "evidence": ["frame_0042.png"],
  "app_version": "3.2.2", "at": "…"
}
```

Cause classes (closed list, extended deliberately):

| Cause | Meaning |
|---|---|
| `unexpected_screen` | the screen didn't match what the step expected and no interruption handler knew it |
| `element_not_found` | expected screen, but the button/field wasn't located |
| `timeout` | a wait ran out (upload, page load, picker) |
| `device` | ADB lost, phone offline, root on, user not running |
| `network` | proxy unreachable, VPN not up, page didn't load |
| `account` | logged out, checkpoint, restriction notice |
| `facebook_refused` | Facebook answered with an error or refusal |
| `internal` | an exception in our code |

- The runner sets `cause` where it knows it (device, network, account are already detected); a
  classifier fills the rest from the last step, last screen and exception.
- Records are kept with the execution (in the queue details today, in `queue_execution_logs` after
  the database plan's Phase 4).
- **Weekly report** (`scripts/failure_report.py` and a section on `/api/system/reliability`): top
  causes by flow × step, new causes since last week, and links to the evidence frames.
- **Exit:** every non-success terminal run in a week has a cause other than unknown in ≥ 90% of
  cases; the report names the top five failure points.

### R2. Circuit breaker per flow

One Facebook change can fail a whole batch and burn attempts across many accounts. A breaker stops
that:

- Key: `(surface, flow, step)`, for example `(phone, reel_post, open_composer)`.
- **Trip:** the same key fails with cause `unexpected_screen`, `element_not_found` or
  `facebook_refused` on **3 different accounts** within 30 minutes (tunable). Device, network and
  account causes don't count — they are per-account problems, not drift.
- **Effect:** new executions of that flow on that surface wait in the queue with the reason
  "Paused: phone Reel posting failed at Open composer on 3 accounts — check the latest evidence".
  Running executions finish normally. Other flows keep running.
- **Reset:** manual ("Resume" in the UI after a look at the evidence), or automatic after a canary
  run of that flow passes (R3).
- **Never** applies to a step after the publish click: those are already `uncertain` /
  `needs_review` and are never retried.
- The breaker's state lives where admission decisions already read state, so desktop and cloud work
  both respect it. Waiting executions follow the same rule as root-held phones: they wait, they
  don't fail.
- **Exit:** a drill injects three `element_not_found` failures for one flow and shows that flow
  paused, other flows running, and a clear reason in the UI.

### R3. Daily canary

Detect drift before real accounts do.

- One designated test account per surface (PC and phone), marked `canary` and excluded from normal
  batches.
- Each morning (and on demand, and after every app update), the canary runs every **non-publishing**
  path of the main flows — reach feed, open composer, attach media, reach the caption step, open the
  Page menu — and stops before any publish click. A publishing canary is a separate, manual opt-in,
  as `docs/RELIABILITY_PILOT.md` already requires for real publication.
- A failing canary trips the breaker (R2) for that flow before the day's batches start, with its
  evidence attached.
- **Exit:** canary runs daily for two weeks; every breaker trip it causes is matched to a real
  Facebook change or a real bug.

### R4. One interruption registry for both surfaces

Phone pop-ups go through `interruption()`; PC pop-ups are handled in separate modules
(`meta_feed_promotion`, `post_publish_prompt`, `leave_site_dialog`, …).

- Move both into one data-driven registry: each entry has a name, the surfaces it applies to, how
  it is recognised (OCR text and optional template), and how it is closed (tap a label, back,
  escape), answering permission prompts the privacy-preserving way as today.
- Every flow step calls the registry before deciding a screen is unexpected (R1's
  `unexpected_screen` then means "not a known interruption either").
- A new pop-up is fixed once, as a registry entry plus a fixture (R5), for every flow on its
  surface.
- **Exit:** all existing phone and PC interruption handlers are registry entries; their tests pass
  unchanged.

### R5. Real-screen fixtures from every failure

The PC side already replays saved evidence; `automation/tests/fixtures/` holds only two images.

- Every failure record (R1) with cause `unexpected_screen` or `element_not_found` offers its frames
  for the fixture library: one command copies a frame (screenshot plus the OCR lines read from it)
  into `automation/tests/fixtures/screens/<surface>/<flow>/` with the expected recognition.
- Frames are reviewed before they are added: no personal data, names or captions from real
  accounts; crop or redact as needed. Fixtures are test data, not evidence archives.
- Tests replay every fixture through the screen classifier, the interruption registry and the
  step locators. A fix is not done until its frame is a fixture that fails before the fix and
  passes after.
- Extend the existing replay tools to phone evidence, so a detector change can be checked against
  every saved phone frame as it is for PC.
- **Exit:** every UI-drift fix after this lands with at least one fixture; the phone replay runs in
  CI.

### R6. Preflight before each execution

Fail before starting, with a clear reason, instead of halfway through.

Checks, each cheap and already partly present (`account_health`, network recovery, root check,
container network preflight):

| Check | Surface |
|---|---|
| phone online, authorised, not rooted, user exists with the expected serial | phone |
| proxy reachable; phone VPN and kill switch up | both |
| container image present, enough free disk and memory | PC |
| account not on hold, not logged out, no open checkpoint | both |
| media file present and readable | both |
| flow not paused by a breaker (R2) | both |

- One `preflight(execution)` gate, run at admission. A failed check leaves the execution **waiting**
  with its reason when the cause is temporary (phone offline, root on, proxy down) and fails it
  before start when it isn't (media missing, account on hold).
- **Exit:** over two weeks, failures with cause `device` or `network` *during* a run drop by half;
  the queue shows waiting reasons instead.

### R7. Safer releases

Many fixes ship within days of each other. A short gate catches regressions before every account
sees them.

- A release candidate must pass the test suite, the recovery drill and the phone and PC replay
  (R5).
- After an update, the canary (R3) runs before batches start; a failure trips the breaker for the
  affected flows on that machine.
- Roll out to one machine first; others update after a day without new failure causes (R1).
- Keep the previous version installable for a one-step rollback (see `docs/APP_UPDATES_PLAN.md`).
- **Exit:** the release checklist in `docs/APP_RELEASES.md` includes these gates.

---

## 4. Covered by other plans

| Cause | Plan |
|---|---|
| Data drift between stores | single database plan |
| Whole-app freezes while batches are edited | performance plan P2 |
| Polling load | performance plan P3–P4 |

---

## 5. Non-goals

- Retrying publications automatically. A dropped connection, expired lease or tripped breaker is
  never permission to publish again.
- Bypassing Facebook checks, checkpoints or verifications; an `account` cause stops that account and
  shows the reason to the person.
- Raising concurrency limits.

---

## 6. Order

| Item | Size | Value | Depends on |
|---|---|---|---|
| R1 Failure taxonomy | S | tells you what to fix next | — |
| R2 Circuit breaker | M | stops one Facebook change failing a whole batch | R1 (causes) |
| R3 Daily canary | M | finds drift before real accounts do | R2 |
| R6 Preflight | S–M | fewer mid-run failures, clear waiting reasons | — |
| R4 Interruption registry | M | a new pop-up is fixed once for all flows | — |
| R5 Screen fixtures | M, ongoing | old breakages stay fixed | R1, R4 |
| R7 Safer releases | S | catches regressions before every machine updates | R3, R5 |

R1 first: within a week it shows whether the order above matches where failures really are.
Each item is its own change and leaves the app working. Unrelated working-tree edits are left
alone.
