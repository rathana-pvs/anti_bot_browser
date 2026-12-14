# Local worker project instructions

## UI components

Use the shared `manager-app/src/components/ui/Select.tsx` and
`manager-app/src/components/ui/Checkbox.tsx` components for dropdowns and
checkboxes. Do not introduce native `<select>` or `<input type="checkbox">`
controls in application UI.

## Accounts, devices and proxies

- An account is one Facebook identity and lives on exactly one device: the PC
  (browser container) or one phone (Android user). Its surface is fixed at
  creation; moving to another device means a new account and a fresh login.
- A device is hardware: the PC, or one phone that holds many accounts (one per
  Android user). Keep account data and device data separate.
- An account uses one proxy at a time. A proxy serves at most "Accounts per
  proxy" accounts (a setting on the Proxies page, default 1, so by default every
  account has its own proxy). Each proxy keeps the list of accounts using it in
  `profile_ids`, and that limit applies to PC and phone accounts alike. Lowering
  the limit keeps the accounts already on a proxy but lets no new one join.
- No Android user may be used while its phone's ADB runs as root: no opening,
  switching, live control or queued job on that phone until root is off
  (`android_devices.ensure_not_rooted`). Queued jobs wait rather than fail.
  Maintenance that needs root (a backup) holds the phone's reservation, starts
  only the user it reads with Facebook stopped, and starts no other user while
  ADB is still root.

## Read cross-project context

This repository is the local execution half of a two-project system.
Before architecture, worker integration, queue/recovery, or protocol work, read:

- `../main-server/docs/PROJECT_CONTEXT.md` — shared ownership and integration rules.
- `../main-server/IMPLEMENTATION_PLAN.md` — proposed implementation phases.
- This project's `README.md` and relevant existing backend/automation code.

Resolve sibling paths relative to this repository root. If the cloud repository
is absent, report that limitation and use the available context; do not invent
its implementation. Read applicable instructions in the sibling repository
before editing it.

## Project ownership

- This project owns browser profiles, cookies, sessions, proxies, Docker browser
  lifecycle, automation, evidence generation, and local resource scheduling.
- The Python worker agent (`backend/worker/`) belongs here as a background service. It
  connects outward to the cloud and must operate independently of the desktop
  window.
- The sibling `main-server` project owns remote users, permissions, authoritative
  cloud jobs, worker assignments, leases, remote dashboard, and private file access.
- The local worker is implemented against protocol v1; the cloud gateway is
  available through its `/ws/workers` adapter. Read `docs/worker/README.md` and
  the canonical cloud contract
  before integration. Verify current code before claiming end-to-end availability.

## Integration constraints

- Worker coordination uses secure WebSocket (`wss://`): jobs, commands,
  heartbeats, progress, results, acknowledgements, and reconciliation.
- Media/evidence transfer uses HTTPS. Local execution APIs remain authenticated
  and loopback-only. Do not expose the existing desktop API publicly.
- Cloud and desktop-triggered work must use the same local account/profile lock
  and resource admission controls.
- Preserve uncertain-publication handling. A dropped connection or expired lease
  is not permission to publish again.
- Keep accepted attempts and unacknowledged events durable. Preserve attempt IDs,
  event sequence numbers, and fencing tokens across reconnects.
- Never upload browser sessions/profile directories to cloud storage as evidence.

## Coordinated changes

For protocol or shared state changes, inspect both projects and identify the
impact on each side. Follow the shared context's contract-change workflow.
Respect unrelated working-tree edits. Cross-project context is not permission
to deploy, publish, message another chat, or overwrite another project's work.
