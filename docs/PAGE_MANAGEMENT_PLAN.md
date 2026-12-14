# Page management plan

Status: Phases 1–4 are implemented (`backend/modules/page_manager/`, the Pages screen, the
working Page on the Accounts list, Page IDs read by PC warming visits, the PC browser identity,
Page health, and restoring an admin from a backup). Phases 5–6 are not started.

Today the app manages accounts. A Facebook Page is usually run by several
accounts (its admins), but the app has no record of the Page itself: each
account keeps its own copy of the Page's name and followers in
`facebook_page.json`, and nothing says that three accounts serve the same Page.

This plan adds Pages as their own records, links admins to them by Facebook UID,
and builds on that step by step: health, restore, and then posting to a Page
instead of to an account.

## What exists today

- **Accounts** (`profiles/<id>/`): one Facebook identity on one device (the PC
  or one Android user). Phone accounts store `account.facebook_uid`
  (`android_devices.set_facebook_uid`); PC accounts do not read it yet.
- **Identities** (`backend/modules/phone_manager/library.py`, table
  `identities`): one Facebook person per UID, with credentials. Backups point to
  an identity through `backups.identity_uid`.
- **Page readings** (`backend/services/facebook_page.py`): a warming visit
  records the name and follower count of the Page the account is switched into.
  There is no Page ID, so readings from two admins of one Page cannot be matched.
- **Page vs personal** (`automation/skills/session.py: facebook_identity`):
  tasks already check that Facebook shows the Page and refuse to post as the
  personal profile. Accounts work in the new Pages experience: the admin's
  profile is switched into the Page.

## Model

```
pages            page_id TEXT PK (numeric Facebook Page ID), name, username,
                 category, picture_path, followers, followers_seen_at,
                 group_name, tags_json, notes, status (active / archived),
                 created, updated

page_admins      page_id → pages, uid → identity UID,
                 role (admin / editor / moderator / unknown),
                 source (manual / seen / scanned),
                 first_seen, last_seen, removed_at,
                 PRIMARY KEY (page_id, uid)

page_followers   page_id, at, followers        (one row per reading, for trends)
```

- Admins link to the **UID**, not the account. Each admin's place is derived
  when the Page is read, never stored twice:
  - **Live**: an active account has the UID (PC, or phone X / user Y), and it
    is not on hold;
  - **On hold / unhealthy**: the account exists but is held, checkpointed or
    logged out (from `account_hold` and `account_health`);
  - **Backup only**: no active account, but a backup has the UID;
  - **Missing**: none of these, so only the credentials are left, if any.
- One UID can admin several Pages. An account also has a **working Page**: the
  Page it is switched into, which is what it posts as. This is stored on the
  account (`account.page_id`) and checked by every visit.
- Storage: a new module `backend/modules/page_manager/` with its own SQLite
  library and `PRAGMA user_version` migrations, the same way
  `phone_manager/library.py` works.

## Phase 1: Pages and admins, entered by hand

Goal: group accounts and backups under their Pages.

- Backend: `page_manager/library.py` (tables above), `router.py` and
  `module.py` registered in `module_registry` (desktop only).
  - API: list and create Pages, edit them, archive them, add or remove an admin
    UID, and set an account's working Page.
  - The Page list returns each admin with its derived place (live, held,
    backup only, missing) and counts: admins, live admins.
- Migration: create a Page for each distinct name in existing
  `facebook_page.json` files only when the person confirms it. Names are not IDs,
  so the app suggests matches but never merges them on its own.
- UI: `manager-app/src/modules/page-manager/PagesPage.tsx` and a nav entry.
  - Page list: name, picture, followers, group, live admins out of all admins,
    with a warning colour below 2 live.
  - Page detail: an admins table (name, UID, where, state, last seen), with
    actions such as open the account, or show backups for a backup-only admin.
  - Use the shared `Select` and `Checkbox` components.
- Accounts page: show the working Page's name on each account, and filter by
  Page.
- Tests: library migrations, derived admin states (live, held, backup-only,
  missing), and the rule that an admin UID can appear only once per Page.

## Phase 2: read Page IDs and UIDs automatically

Goal: no manual linking for accounts that already run.

- Automation: the warming visit's `account_snapshot` also reads the **Page ID**
  of the Page it is switched into, and the logged-in **UID** on the PC (the
  `c_user` cookie, read in the browser container and never uploaded).
- `facebook_page.record` passes the reading to page_manager:
  - when the Page ID is unknown, create the Page with source `seen`;
  - when the account's UID is not yet an admin, add it (`seen`, role unknown);
  - set `last_seen` on the admin, and write the account's working Page;
  - write name, followers and a `page_followers` row on the Page.
- If an account shows a different Page than its working Page, warn about it
  and keep the account's settings as they are, the same way a UID mismatch is
  handled.
- Keep `facebook_page.json` for one release as a fallback, then read from the
  Page record.
- Tests: snapshot parsing, the Page and admin upsert being idempotent, and
  mismatch handling.

### As built

- PC visits copy the address of the account's own profile (clipboard, exact) once the header was
  read: `profile.php?id=N`, `/people/Name/N` and `/N` give the Page ID; `/username` is matched to
  the one known Page with that username, and otherwise nothing is created.
- Phone visits do not read the Page ID yet: the app shows no address. Phone accounts are linked
  through suggestions or by hand, and their UID comes from Phone Manager.
- The PC UID (`c_user`) is not read yet. The cookie is encrypted in the profile's cookie store and
  the desktop runtime has no decryption library; Phase 3 can add it. PC accounts without a UID are
  still listed under their working Page ("UID not known yet").
- A Page found by a visit has source `seen` and a placeholder name until a name is read; a name the
  person gave is never replaced. Follower readings go to `page_followers`; the screen shows the
  change over the last 30 days.
- An account that shows another Page keeps its working Page; the Pages screen points it out.
- Admins show when a visit last saw them; more than 7 days is marked.

## Phase 3: Page health

Goal: see a risky Page before it is lost.

- **Redundancy**: warn when a Page has fewer than 2 live admins, and alert
  strongly at 0.
- **Spread**: warn when all live admins share one proxy, one phone or one
  proxy country, so one failure would take every admin down.
- **Removed admin**: an admin not seen on the Page for N days while its account
  is healthy is marked "not seen recently" (likely removed from the Page).
- **Trends**: a followers chart from `page_followers`.
- These show on the Pages list as a health column and filter, and in the
  existing notification area.

### As built

- `backend/services/browser_identity.py` reads `c_user` (UID) and `i_user` (the Page the identity
  is switched into) from the PC browser profile's cookie store on this machine. Only those two
  cookies are read; nothing is uploaded. It runs after each PC warming visit, and the Pages
  screen's "Read PC identities" reads every PC account at once. UID rules match Phone Manager:
  recorded once; a duplicate or changed identity puts the account on hold.
- Health per Page: no live admin (danger), fewer than 2 live, every live admin behind one proxy
  or on one phone, a live admin not seen for 7 days. Shown as an icon on the list, a filter, and
  the problems in the Page detail. "Same country" was left out: Pages usually serve one country
  on purpose, so it would always warn.
- A followers chart (with a table view) from `page_followers`.
- There is no notification area in the app yet, so health stays on the Pages screen.

## Phase 4: restore an admin from the Page

- On a backup-only admin, **Restore admin** picks the latest backup for that
  UID and offers phones with a free Android user. It then queues the existing
  restore job. The ADB root rule and phone reservations apply unchanged.
- After the restore's identity check passes, the new account gets the Page as
  its working Page.

### As built

- `backend/modules/page_manager/restore.py`. An admin with a backup and no account gets
  **Restore**: pick one of its backups (Phone Manager or Hybrid, newest first) and a free Android
  user, and name the account to create.
- Only free users are offered: scanned, verified (user serial), not the phone owner, and linked to
  no account. A user linked to an account belongs to it: Phone Manager would unlink that account
  and put it on hold. The backup must be the admin's own UID.
- Phone Manager's restore job runs unchanged (reservation, ADB root rule, "Before restore"
  snapshot, identity check). Each restore is recorded in `page_restores`.
- When the job ends, and only if the phone shows the admin's UID on the user, the account is
  created for that user (`android_devices.import_user`) and set to work as the Page. Otherwise the
  reason is shown on the admin. Restores settle in the background every 15 s while one runs, and
  whenever the Pages are read.

## Phase 5: post to a Page (dropped)

Not planned: decided on 2026-12-14 that Page Manager does not post. Kept here
only as a record of what was considered.

Goal: posts, schedules and batches target a Page, and the app picks the admin.

- Each queue item gets an optional `page_id` next to `profile_id`. When it is
  set, `profile_id` is chosen at run time: the live, healthy admin whose
  working Page matches, with preference order set per Page (default: last
  successful).
- **Page publish lock**: one publication per Page at a time, whichever admin
  runs it. This is taken together with the existing account lock.
- **Uncertain publication moves up to the Page**: if admin A's post is
  uncertain, no other admin may publish that item, and the item is held for
  review exactly as it is now. Failover to another admin happens only when the
  item clearly did not publish (failed before submit).
- Posting plans and the batch creator can choose Pages instead of accounts.
- Tests: admin choice, failover only on a certain non-publication, and the Page
  lock across two admins.

## Phase 6 (optional): discovery scan

- A browser task that opens the account's Pages list and reads every Page it
  manages, with roles. This finds Pages the account is an admin of but not
  switched into, and fills in roles. Run it on demand or weekly with warming.

## Decisions taken in this plan (change them if they are wrong)

1. Pages use the new Pages experience: admins switch their profile into the
   Page. This matches what the automation checks today.
2. One UID can admin many Pages, but each account works as one Page at a time.
3. Pages are a local feature; the worker protocol is not changed.
4. Existing Page readings are never merged by name automatically.

5. A Page stays optional for an account.
6. Roles are admin / editor / moderator / unknown.
7. An admin not seen for more than 7 days is pointed out.
