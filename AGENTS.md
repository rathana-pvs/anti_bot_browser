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
- An account uses one proxy at a time. "Accounts per proxy" (default 1 on the
  Proxies page) limits new assignments for PC and phone accounts alike. Each proxy
  lists its assigned accounts in `profile_ids`. Lowering the limit keeps existing
  assignments. During a phone import, the person can confirm an assignment above
  the limit only to the existing owner's proxy, when the imported account and
  owner have the same verified Facebook UID and live on different devices.
- No Android user may be used while its phone's ADB runs as root: no opening,
  switching, live control or queued job on that phone until root is off
  (`android_devices.ensure_not_rooted`). Queued jobs wait rather than fail.
  Maintenance that needs root (a backup) holds the phone's reservation, starts
  only the user it reads with Facebook stopped, and starts no other user while
  ADB is still root.

## Project ownership

- This project owns browser profiles, cookies, sessions, proxies, Docker browser
  lifecycle, automation, evidence generation, and local resource scheduling.
- The Python worker agent (`backend/worker/`) belongs here as a background service. It
  connects outward to the cloud and must operate independently of the desktop
  window. It implements protocol v1; read `docs/worker/README.md` before worker
  work, and verify current code before claiming end-to-end availability.

## Worker constraints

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
- Respect unrelated working-tree edits.
