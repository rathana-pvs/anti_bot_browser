# Phone Manager Library plan

Merge the **Identities** and **Backups** tabs into one **Library** tab: one row per Facebook
identity, with automatic location folders, hand-made folders, an attention flag, at most one
visible backup, and import/export that round-trips.

Status: design agreed 2026-12-21, not built.

## 1. The row: one per Facebook UID

The UID is the primary key. A row holds:

- name, notes, password / 2FA / email (secrets only through the existing reveal action)
- **location** (worked out, never stored): the PC account, phone + Android user, or nothing
- **folder** (hand-made, optional)
- **attention** (manual flag and/or system flags, each with a reason)
- **backup**: the one backup in use (see section 4), its age and state

PC accounts are rows too: an identity whose account is on the PC counts as **On device**.

### Unidentified

Backups with no known UID (a logged-out phone, or a ZIP file name that matched no UID) go in a
separate **Unidentified** holding area outside the two roots. Something can leave it in one of
three ways:

- **Read or restore it.** Once the UID is known, it joins that identity's row (section 4 decides
  which slot it takes), or a new row is made.
- **Assign a UID by hand.** This needs a check: the next read must confirm it, or the row is
  flagged.
- **Delete it.**

## 2. Folders

```
On device                     Unused                       Unidentified
 ├─ Attention (n)              ├─ Attention (n)
 ├─ <user folders…>            ├─ <user folders…>
 └─ Other (n)                  └─ Other (n)
```

- **On device**: the identity is an account on the PC, an account on a phone, a phone user seen
  logged in with no account, or an admin of a Page in Page Manager.
- **Unused**: none of those.
- On device and Unused are worked out on every load. Nothing can be dragged into them.
- **User folders are shared by both roots.** The folder is part of the identity, not of where it
  is. A folder shows under each root with that root's members and count. Restoring an Unused
  identity onto a phone keeps its folder: it simply appears under On device.
- **Other**: identities in no user folder.
- **Attention** is a flag, not a location. The Attention view lists flagged identities from every
  folder of that root. A flagged identity also still appears in its own folder (or in Other).
- Folders are one level deep. Deleting a folder moves its identities to Other. This reuses
  today's backup folders (`backup_folders`), which move from the backup to the identity.

## 3. Attention

| Kind | Set by | Cleared by |
|---|---|---|
| Manual | The user, with an optional reason | The user only |
| System | What the account's own work found: warming, queued posting, Check now, other automation | Automatically, the way that source clears it |

**System attention comes from the work the account runs, not from Phone Manager.** The app already
works this out: `backend/services/account_health.py` gives each account the stage `attention`
from its activity history (warming visits, queued posts, Check now). Its causes today:

- `account_checkpoint`: Facebook asked to log in or verify (a run ended `skipped_auth_required`)
- `account_locked`: Facebook locked the account
- `identity_verification_required`: Facebook needs identity verification before a Page can publish

Its clearing rules stay as they are: a later success, a publication, or a passed Check now. The
Library reads this stage. It adds no detector of its own, so there is one source of truth, and a
cause added to account health later shows up in the Library automatically.

- **Mapping:** account health is kept per account (`profile_id`). The Library shows it on the row
  whose UID that account is.
- **Unused identities** have no account, so they have no live health. When an account is removed
  or detached while it is in attention, the Library keeps that last reason on the identity
  (`attention_last`, with its date), so restoring it later warns "this login was locked when it
  was last used". The reason clears when a new account for the UID passes its first check, or
  when the user clears it.
- **Phone Manager's own problems are not attention.** A mismatch, a duplicate UID on one phone, a
  phone user with no account, or a broken Latest backup stay where they are shown today (the
  Android users table, the restore dialog, the backup state on the row, and "Use original").

An identity can carry several codes. The row shows the first one, plus a count.

## 4. Backups: Original and Latest

Each UID has two **slots**. Only one backup is ever shown.

| Slot | What it is | Shown | Changes when |
|---|---|---|---|
| **Original** | The imported copy, or the first backup for an identity that was never imported | Hidden | Never, unless the user chooses to replace it |
| **Latest** | The newest good backup | Yes | Each new verified backup replaces it |

Rules:

- **A new capture is checked before it takes the slot.** It must hold the same UID, logged in.
  The order is: write the new file, check it, point Latest at it, then hide the old Latest.
  A capture that fails the check is not kept as Latest. The current Latest stays, the job result
  says why, and the identity is not flagged.
- **Nothing is deleted on replacement.** A replaced Latest, and any backups in between, are kept
  on disk as **hidden copies**. They are never listed and never chosen automatically. They are
  freed only by a maintenance action ("Free space: delete hidden copies"), which shows the size
  and asks to confirm.
- **Content duplicates are not stored twice.** A file whose content hash is already in the
  library just points at the existing copy.
- **First backup:** with no slots filled yet, the backup fills Original, and Latest shows the same
  file.
- **Re-import of a known UID:** the ZIP's backup becomes Latest (after the same check). Original
  stays as it is.
- **"Before restore" copy of a different UID:** it becomes that identity's Latest, or its
  Original if the identity had no backup yet.
- **A backup is marked broken** only when the backup itself is at fault: at restore time its
  file can't be read or no longer matches its checksum, or the restore worker finds it is not a
  valid backup (`ArchiveInvalid`, before the phone is touched). A restore that fails because of
  the phone (locked user, ADB, swap or rollback trouble) marks nothing.
- **"Use original"** is offered only when Latest is broken and Original is not. It makes Original
  the backup in use; the broken Latest becomes a hidden copy (kept, not deleted). It does not touch
  the phone. The dialog then offers **Restore now** as the next step. A later good backup becomes
  Latest again; a broken Latest is replaced by any backup of the identity, even an older one.
- **On device rows show the backup's age** ("1 month ago"), because the live data moves ahead of
  the backup. Past the chosen age (14, 30, 60 or 90 days; 30 by default) it turns amber, and an On
  device account with no backup shows "No backup". The sidebar's **Old backup** status lists them
  (matched like the other statuses: any ticked one). Unused accounts never count: they don't change.
- **Back up** in the selection bar backs up the selected accounts' phone users through the existing
  per-phone run (`POST /phones/{serial}/backup-all` with `user_ids`): one run per phone, with its
  reservation and root checks. Accounts on the PC, or with no phone user, are left out and counted.
  Each new backup becomes Latest by the slot rules above.
- Hybrid's backups are never moved, hidden or deleted by any of this.

### Migration of existing data

1. Group the existing backups by `identity_uid`.
2. **Original** = the oldest imported backup. If there is none, the oldest backup.
3. **Latest** = the newest backup of the UID. A backup's UID was read from its own files (a
   logged-in session) at capture, or taken from the ZIP's file name at import; the archives are not
   opened again here. A bad one is marked broken the first time a restore finds it unusable.
4. Every other backup becomes a hidden copy. Nothing is deleted.
5. Backups with no UID go to Unidentified.
6. Move `folder_id` from backups to identities. Each identity takes its Latest backup's folder.
   If its backups sit in different folders, the newest wins and the others are listed in the
   migration report.

Run it once, as a job, with a report (counts per step). Hold it while any restore is running.

## 5. Import (ZIP)

This is the same format as today (`identity_import.py`): `accounts.json`, or one
`name|UID|password|2FA|…` TXT, plus `.gz`/`.tgz` backups matched by UID in the file name.
Additions:

- **Target folder** picker ("Put the accounts in"): every imported identity lands in it. The
  default, "As in the ZIP", uses each account's `folder` key and leaves the others where they are.
- **Library keys in `accounts.json`** (written by our own export): `folder` (made when missing),
  `notes`, `attention` (the person's mark and note) and `confirmed_email`. They fill only what is
  still empty: an existing note or mark is never replaced. They are not kept as extra fields.
  There is no separate manifest file, because the importer refuses files it does not know. Builds
  that don't know these keys keep them as extra fields, so the ZIP still imports there.
- **Known UID:** the login details are updated, and the backup becomes Latest (section 4).
- **UID that is On device:** the login details are imported. The backup is kept as Latest but is
  never restored automatically. Restores are always started by the user.
- A backup that matches no UID goes to Unidentified.

## 6. Export

Both formats share the same **scope**: the selected rows, or every account in the current view
(and search) when nothing is selected. Rows outside the view are never exported. Both warn that
passwords and 2FA secrets are in plain text. Secret values are never logged.

### Text (`|`-separated)

- Pick the columns and their order: name, UID, password, 2FA, extra saved fields, confirmed email,
  note, folder, location, attention, backup date.
- The default columns are `name|UID|password|2FA`, so the file imports again unchanged.
- No header line by default (an option adds one).
- A `|`, tab or line break inside a value becomes a space, and the result says how many values
  changed. The importer splits on `|` with no escaping, so quoting would break round-trips.
- UTF-8, one account per line. In the desktop app it is written into a folder the person picks;
  in a browser it downloads.

### ZIP (import format)

- `accounts.json` holds each account's name, uid, password, 2fa, saved extra fields as
  `extra_1..n`, and the Library keys above. Next to it, one `<UID>.tgz` per account taken from its
  **Latest** backup. Originals are not exported.
- It refuses what the importer would refuse: an account list over 2 MiB, more than 1,000 backups,
  or a backup over 128 MiB.
- It is written as `.part` and renamed when complete, with progress. Accounts whose backup file is
  missing go in without one and are listed. Desktop app only (a folder is picked).

## 7. Other behaviour

- **Delete identity:** only for Unused rows. It removes the login details and every backup slot
  and hidden copy, after a confirm that says this cannot be undone. On device rows can only
  "Delete backup", which clears Latest.
- **Filters** next to the folders: phone, backup age, has 2FA, email confirmed, Page admin,
  attention reason. Search covers name, UID and notes.
- **Phone safety:** back up, restore and read from the Library go through the existing job queue,
  reservations and `android_devices.ensure_not_rooted`. The Library never drives a phone directly.

## 8. Build order

1. Schema: identity-level `folder_id`, `attention`; backup `slot` (`original` / `latest` /
   `hidden`) and `broken`; Unidentified as backups with no UID. Write the migration job and its
   report.
2. Backend: slot rules on capture, restore and import. "Use original". Attention read from account health, plus the kept last reason for
   Unused identities.
3. The Library tab (one virtualised list, folder tree, Attention view), replacing Identities and
   Backups.
4. Import: target folder and the Library keys in `accounts.json`.
5. Export: text and ZIP.
6. Free-space maintenance for hidden copies: a "Free <size>" button in the Library header, shown
   only while hidden copies exist. It confirms first, works out again which backups are hidden at
   delete time (an Original or Latest is never deleted), and skips a copy a running restore uses.
   Unidentified backups and Hybrid's library are not touched.
