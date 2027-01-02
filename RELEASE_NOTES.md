# Version 4.5.6

- **Page Manager in Web access.** The Pages list can now be opened from
  another device through Web access, like Phone Manager.
- **Export Pages from a browser.** In Web access, Export downloads the CSV
  file directly. The desktop app still saves it into a folder you choose.

Includes everything in 4.5.5. This is a code-only update: it starts without
Setup and repair.

# Version 4.5.5

- **Restoring into a cleaned phone user works.** A cleaned or freshly
  reinstalled user has Facebook's folders but no data in them, and its restore
  failed with "The backup has no app files." before writing anything. It now
  skips the empty "Before restore" backup and restores.
- **Restore pickers start with identities ready to use.** Restoring into
  several users fills in only identities that are unused, admin no Page and
  need no attention. Restoring into one user opens on "Ready to use", and
  identities that need attention are marked.
- **Sort Pages by followers.** The Pages list can be sorted by name or by
  follower count, most followers first, in the app and in Web access.
- **Check followers** and other phone fixes: gallery markers, waiting for the
  phone to start, and more dependable phone flows.

Includes everything in 4.5.4. This is a code-only update: it starts without
Setup and repair.

# Version 4.5.4

- **Phone photo posts on a Page find their caption box again.** On some
  phones Facebook's "New post" screen was not recognised, so the post skipped
  past the caption to Post settings and failed before publishing. The caption
  box is now found, and the post never moves past it before the caption is in.

Includes everything in 4.5.3. This is a code-only update: it starts without
Setup and repair.

# Version 4.5.3

- **Fewer Setup and repair runs after an update.** An update that only changes
  the app's code now starts straight away. Setup and repair is asked for only
  when the setup itself changed (system packages, the Python environment, OCR
  models or the browser image).
- **A frozen reel "Processing" dialog is recovered.** When Facebook's
  Processing dialog after the reel editor never closes, Facebook is restarted
  and the reel is made once more. Nothing was posted before it, so this cannot
  post twice.
- **"I fixed it on the phone".** A phone account flagged by a Facebook check
  can be cleared once the check is done on the phone, and a held phone account
  can be released, without a visit. A later block flags it again.
- **A post that may have been sent is never retried as unsent.** A task that
  reached any publishing step ends as uncertain instead of failed before
  publish.
- **Comment Retry looks for the post since it was published,** not a post of
  any age.

Includes everything in 4.5.2.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** if prompted. This is the last update that asks for it every
time; later code-only updates skip it.

# Version 4.5.2

- **Batches of 100+ videos are easier to set up.** One caption and first
  comment now apply to every item that has none of its own; `{name}` in the
  caption becomes each file's name. An item's own caption still wins.
- **A compact item list.** Each item is one row with its thumbnail, caption
  source, accounts and status, and opens into the full editor. Only the list
  scrolls, so the settings stay in view.
- **Bulk changes.** Select items (Shift+click for a range) to set their type,
  switch them to the shared caption or comment, or remove them.
- **Captions from a file.** A .txt with one caption per line (or captions
  between `---` lines), or a CSV with file, caption and comment columns.
- **Filter the list** by items that need attention, have their own caption, or
  aren't used in this batch.

Includes everything in 4.5.1.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 4.5.1

- **One item per account.** A batch can now give each selected account one of
  its items instead of every item to every account. Items are shared out
  evenly, and accounts on the same network get different items where possible.
- **A folder of videos as a batch.** Pick a folder and each video directly
  inside it, in name order, becomes an item.
- **Page intros are skipped.** Facebook's step-by-step Page intro ("Choose Who
  You Keep Up With") is left with its Skip; Back only went round its steps.
- **"Menu isn't available" is refreshed.** Page create taps Facebook's Refresh
  up to three times before it gives up.
- **A Page made on a stopped try counts.** A retry that finds the account
  already working as the Page it was asked to make treats it as made.
- **Email update recovers from a location prompt** that leaves Facebook on the
  feed.
- **Phone checks are faster**, and a phone's root state is read again on every
  scan.
- **Reel creator:** dragging a panning photo now matches the rendered video.

Includes everything in 4.5.0.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 4.5.0

- **Phone accounts open again while the companion app updates.** Opening an
  account crashed with "name 'normalize_stored_log' is not defined" whenever
  the companion app on the phone was updated, failed to update or had to wait.
  Posts, first comments, warming and rechecks all stopped before posting.
- **Long captions no longer hide Share now.** Some phone keyboards stay open
  after the caption is pasted, and a long caption then pushed Share now out of
  sight, so the reel stopped before posting. The keyboard is now closed first.
- **First comments find tall reels.** On a Page, a tall reel's comment button
  can sit below the screen while its time label slides under the tab bar. The
  reel was live, but the comment was skipped as "the post did not show on the
  profile". The comment now goes on the right reel.
- **Stalled reel uploads restart Facebook once.** A reel stuck at 0 % for 240 s
  restarts Facebook in that account, which sends it. A reel that still ends
  unconfirmed is looked for again later, without posting anything.
- **Page posts are found on 1440-wide phones**, such as the Galaxy S10 5G.
- **Desktop windows reload** when their page process dies, instead of going
  blank.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.9

- **Reels wait for Reel settings to load.** On some accounts, Facebook opens
  Reel settings with a spinner and a grey Share now before its caption field
  appears. That was taken for a layout change and the reel stopped. It now
  waits for the caption field, up to a minute, and taps nothing meanwhile.
  Includes everything in 3.4.8.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.8

- **Logged-out phone accounts say so.** Facebook's newer logged-out screen
  ("Join Facebook", "I already have a profile") was taken for an unknown
  screen, so Back closed Facebook and the post failed with "could not reach
  the feed", again and again. The post now stops with Facebook's own words,
  and the account goes on hold until it is logged in again.
- **"Confirm identity" is an error, not a guess.** When Facebook asks an
  account to confirm its identity, the post stops with a clear message,
  shows under Attention, and the account goes on hold. If it came up after
  Share now, check the Page before posting again; the queue never posts it
  again by itself.
- **Facebook opens again from the home screen.** The phone's weather widget
  ("turn on location") was taken for a pop-up, so Facebook was never
  reopened. If its icon still can't reach the feed, Facebook is started once
  the way its icon would start it.
- **A proxy whose IP changed is no longer called a leak.** The PC looks the
  proxy up again, and the same IP passes. If it moved to another time zone,
  the accounts on it rest as after a proxy change, and their posts wait.
- **Posts skip personal profiles.** A phone account on its personal profile
  instead of a Page skips the post.
- **Faster proxy check on phones.** The companion app 0.3.3 checks a phone's
  proxy in about 6 seconds instead of 17, and phones update to it on their
  own at the next account opening. Includes everything in 3.4.7.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.7

- **Phone accounts can use Decodo proxies.** Moving a phone account to a
  Decodo proxy (isp.decodo.com) failed with "host must be an IP address",
  because the phone only takes a proxy by its IP. The PC now looks the name
  up and gives the phone the IP, and the phone's tunnel check counts it as
  the account's Decodo proxy.
- **Long reel captions no longer time out.** Typing a long caption used up
  the time allowed for Facebook to get ready, so the reel failed just as
  Post became ready and showed "Waiting for network".
- **Reels from some editors open in Facebook again.** Some MP4 files showed
  as 00:00 long in the phone gallery, so Facebook's reel editor never opened.
  They are now converted to a normal MP4 before going to the phone; your
  uploaded file is not changed. Includes everything in 3.4.6.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.6

- **Pause batch works while jobs are running.** Pausing a busy batch could
  silently undo itself a moment later, because a running job saved an older
  copy of the queue over it, so new posts kept starting. A pause, an edit or
  a retry now stays put. Includes everything in 3.4.5.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.5

- **Phone queues no longer stall between posts.** With many phones connected,
  the queue spent minutes checking each phone before starting the next post,
  so phones sat idle and nothing showed as running. Those checks now take a
  fraction of a second, and a phone that finishes gets its next post right
  away.
- **A disconnected phone no longer posts at the wrong time.** If a phone drops
  off during a batch (a flat battery, a loose cable), its posts wait while the
  rest of the batch runs. Once everything else is done and the phone has been
  away for 10 minutes, its posts are marked **Skipped – phone not connected**,
  so plugging it back in the next morning starts nothing. **Re-run** still
  posts any of them.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.4

- **Same app as 3.4.3, now built.** The 3.4.3 build stopped on a test that
  assumed a PC with many CPU threads; the test is fixed and nothing else
  changed. See 3.4.3 below for what is new.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.3

- **Fix gallery on Pixels.** On a phone with many Android users, new photos,
  videos and screenshots could fail for the newest users. Phone Manager →
  Pixel boot images now shows whether the gallery fix is in place and offers
  **Fix gallery**: through su when the phone has it, otherwise by rooting with
  the matching image pair, changing the one setting and flashing the original
  back. The phone ends unrooted and keeps its data and accounts.
- **Fewer phone posts fail on unfamiliar Facebook screens.** Posting now
  copes with a feed box half-hidden by a floating button, a Page's small
  "Reel" button in place of "Create reel", and a long "Processing" step after
  the reel editor. Switch to Page handles the "Introducing Feed" screen and
  the menu layout with a "Menu" title.
- **The main window no longer floods a slow backend with reloads** while the
  live update stream is unavailable.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.2

- **The queue page keeps updating while many phones post.** Phone and PC
  jobs now run below the app's own priority, so the app still answers its
  pages when every phone is busy. If a refresh does fail, the queue says
  "Not updated since ..." instead of quietly showing an old list.
- **No more jobs at once than the CPU can carry.** PC and phone jobs
  together are capped at (CPU threads - 2) / 2, 7 on a 16-thread PC, so
  every job's text reading keeps 2 threads and the app keeps 2 for itself.
- **A running phone post is no longer marked uncertain** by a late lease
  check; its confirmed result now lands as published.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.1

- **Switch to Page is accurate.** It switches into a Page that Facebook's
  profile switcher lists without a "Page" label, instead of skipping the
  account as having no Page. A Page whose menu lists Marketplace is no
  longer taken for the person, so a finished switch is no longer reported
  as failed.
- **Reels are confirmed more often.** A reel keeps being watched while
  Facebook retries its upload, a stopped upload is retried once with
  Facebook's own Try again (the same reel, never a new post), and a reel
  marked "AI content" is recognised on the profile. An older reel stuck in
  Facebook's upload queue is discarded before posting and is never taken
  for this job's reel.
- **Photos count as posted** once their "Posting..." bar has finished,
  instead of waiting 3 minutes and ending as uncertain.
- **Posts without a caption** now post on the phone instead of failing.
- **The first comment runs in the post's own phone job**, so an account
  finishes its whole task before the phone moves on. A comment whose send
  was tapped is never sent twice.
- **Phone jobs no longer take PC slots**, so PC browsers and phones work
  through their own lines at the same time.
- **An unplugged phone's jobs wait** (shown as "phone offline") instead of
  failing.
- **An unfinished proxy change holds only its own account**, not the whole
  phone.
- **The phone screen times out again** instead of staying on while plugged
  in. A person watching the phone live still keeps it awake.
- **Fewer stalls with many phones.** Each phone is read once after it
  connects instead of every 20 seconds, phone jobs stream at 10 fps, and
  Page Manager reads every account's Create Page state in one request.
- A "New reel" screen that is still loading is waited for, and an ignored
  Create reel tap is tried once more.
- **Proxies:** Decodo ISP sources, filled by port range.
- In the queue, shift-click selects the rows shown between the two clicks.
- **Web access shows the app's version** under Settings → Updates, the same
  as the desktop app, and warns when the page is from another version (for
  example an old page still open after an update).

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.4.0

- **The queue says what a due post is waiting for.** Instead of "Starting
  soon" for every due post, a post waiting for a busy phone or a full PC
  shows its place in line and an estimated start, for example "waiting for
  the phone, 4 jobs ahead" or "waiting for a PC slot, 3 jobs ahead". A phone
  runs one job at a time across its accounts; the PC follows the post limit.
- **Switch to Page is reliable on real phones.** It waits for the profile
  switcher to load, never mistakes the person's profile for a Page, and gives
  Facebook time to open before trying again.
- **Create Page refused by Facebook** ("You can't create new pages at this
  time") is now skipped as denied instead of left unconfirmed, since nothing
  was made.
- **Lighter phone jobs.** Each phone job uses the OCR thread count the app
  works out for your CPU instead of always 4, so many phones at once no
  longer overload the processor, and a still screen is not read again.
- The V6 OCR engine now recognises Facebook's feed bar when it reads the menu
  icon into the logo's line. V5 stays the default.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.3.5

- **Switch to Page on the phone.** Tick phone accounts and run **Switch to
  Page**: each account switches from the person's profile into its first Page.
  An account already on its Page finishes without a tap, and one with no Page
  is skipped. Page Manager links the Page afterwards, and running it again is
  safe.
- **Proxy bandwidth.** The Proxies page shows each Webshare source's usage
  this billing period against its plan (green, amber, red), and how much each
  proxy IP used, kept for 90 days.
- **Sortable Phone Manager tables.** Click a column to sort; names sort in
  number order ("User 2" before "User 10") and empty cells stay at the bottom.
- **Facebook checkpoints on the phone** ("confirm you're human") now mark the
  account as needing login instead of a failed run, including runs that
  already failed this way.
- **Restoring into a phone user** shows every verified user with its account,
  asks before restoring over an existing account, and says why when no proxy
  has room.
- **Live window** shows the real error when an account fails to load, and
  Retry recovers it without losing the account.
- Queue: removing unconfirmed posts also clears them from the database.
  Fixes to phone setup on LineageOS, the Pages list, and Android jobs.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.3.0

- **Your data now lives in one database.** Settings, accounts, phones,
  proxies, the posting queue and the Phone Manager and Page Manager libraries
  move into `data/app.sqlite3` on first start. Nothing is lost: the move was
  rehearsed on a real setup (106 accounts, 8,843 queue items, 90 proxies,
  phones, backups and Pages) and reads back the same data. Settings files stay
  readable by older versions, so going back keeps the same PC identity.
- **Much faster while posting and setting up.** The app no longer re-reads
  the whole posting history every few seconds. Opening pages, switching tabs
  and clicking stay responsive while posts and phone setups run; the
  backend's idle CPU drops from about one full core to about a quarter.
- **Screens update by themselves.** Queue, accounts, mini status, Phone
  Manager and Pages refresh when something changes instead of polling, and
  polls pause while the window is hidden.
- **Phone Manager library:** a folder sidebar, library slots, ZIP export of
  selected accounts, and a row number (1, 2, 3, …) on each account.
- **Page info** finishes at once when every field is already filled, without
  opening the phone, and handles Facebook's new Page edit screens.
- **Replace with Available** moves the accounts on the selected proxies to
  other pool proxies with room, from any source. The old proxies stay in the
  pool, empty.
- **Phone Create Page and the feed** work with Facebook's video-first layout,
  the new Page creation screens (always a Creator Page, never professional
  mode), a tab bar under the logo, and pop-ups that open over the feed. An
  account already acting as a Page is skipped, not failed.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.2.2

- **Devices shows each phone user's real proxy.** After setup or **Verify
  now**, the row shows the proxy the phone holds instead of an old "no proxy"
  read before the proxy was sent. When the phone shows none, the row says
  **Direct · phone's internet** for a Direct account, or the account's proxy
  with "not seen on phone" (amber) so it never looks like Direct by mistake.
- **Central server proxies are never picked automatically.** New accounts
  given a proxy automatically, and the proxy the PC and phone account forms
  choose for you, skip proxies leased from the central server. You can still
  choose one by hand, and the Gemini link is unchanged.
- **Phone Manager backups show the Pages their identity admins.** Such an
  identity is no longer "unused": it leaves **Ready to restore** and the Unused
  filter, isn't filled into new users by itself, and each backup and restore
  picker says "Admin of …".

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.2.1

- **Restores no longer fail when Facebook starts on the phone.** A restore now
  unpacks and checks the backup in a staging folder, then swaps it in with
  Facebook stopped. Errors like "A restored file did not match the backup:
  shared_prefs/lacrima.xml" or "sha256sum: ... No such file or directory" are
  gone, and a bad copy now fails before the user's data is touched.
- **Backups and the "Before restore" snapshot** no longer fail when Facebook
  deletes a file while it is being copied (it is stopped in the same step and
  the copy is tried again).
- **Restoring another identity removes the replaced account** instead of
  putting it on hold. Its proxy is freed and its Facebook login stays in the
  "Before restore" backup, so you can restore it later as a new account.
- **Phone setups queue up**: several setups on one phone run one after
  another, and wait (instead of failing) while a job, a user switch or ADB
  root holds the phone. The setup card shows why it is queued.
- **Pages**: a phone user whose Facebook works as a Page now gets that Page
  suggested, with a warning to check it on the phone first.
- **Faster dialogs**: Restore selected and other dialogs with many dropdowns
  stay responsive, and the restore dialog no longer loses your picks while the
  page refreshes.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.2.0

- **Update an account's email on the phone**: on Devices, tick phone accounts
  and choose **Update email**. The code Facebook sends is read from the
  mailboxes you add in **Settings → Mailboxes**.
- **Create a Page on a phone account** from the Pages page or from Devices.
- **Identity notes** in Phone Manager: keep a note on each recorded identity.
- **Backup folders**: file Phone Manager backups into named folders (create,
  rename, delete, move).
- **Set up existing phone users** from their recorded identity or companion
  label, then run normal setup. **Clean** selected phone accounts and remove
  them from this PC in one flow.
- **Update notice**: when a newer app version is out, Settings shows a dot and
  a version pill that opens App updates. Nothing downloads or installs on its
  own.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.1.0

- **Restore ticked users**: on Phone Manager's Android users tab, tick users
  and choose **Restore selected**. Each user gets an identity (unused ones
  first, never one already on another user of the phone) and they are
  restored one after another.
- **Long lists stay fast**: the Identities and Backups tabs show the first
  100 rows by default (First 100 / 250 / 500 / Show all) and draw only the
  rows on screen. In Backups, **Select all N matching** reaches the rows
  past the limit.
- **Shift+click** selects a range of rows on Accounts, the account picker,
  Proxies, the posting queue, Devices and Phone Manager.
- **Phone pickers** show each phone's serial, whether it is offline, and
  whether it is rooted or has ADB root on, so look-alike phones are told
  apart.
- **Phone Manager works through web access**; reservations, the root check
  and phone locks still apply.
- **Pixel images**: a saved image pair matches a phone of the same model
  whose build is in the same family, and Root installs the Magisk app
  (from the library) when the phone has none.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.0.2

- **Remove several accounts at once**: on the Devices page, tick linked
  accounts in a phone's user table and choose **Remove from this PC**. The
  accounts are deleted on this PC and their proxies freed; the phone keeps
  Facebook and every app's data on those users.
- The Devices list hides offline phones that have no accounts, puts online
  phones first in name order (Pixel 7 before Pixel 10), and shows how many
  phones are online.
- **Identity import** reads `accounts.json` from an export ZIP when it is
  there (otherwise the name|UID|password|2FA TXT). The name may be empty,
  and a bad TXT line says which rule it breaks.
- **Pixel flashing**: fastboot no longer loads the app's bundled libraries,
  and a phone that reconnects into the bootloader is found even when the
  device list misses it.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.0.1

- Includes the Phone Manager and Page Manager changes described below.
- **Copy from phone**: a button on the phone screen copies the phone's
  clipboard to this PC. Ctrl+C on the phone screen copies what is selected
  on the phone (in view only, it takes the phone's clipboard as it is), and
  text copied on the phone comes over by itself while the screen is open.
- Fixes the phone-viewer test harness so the signed release build can complete.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 3.0.0

- **Phone Manager**: a new page for phones, their Android users and
  backups. It shows each phone's connection and who holds it, the
  Facebook identity on every Android user, and both its own backup library
  and Hybrid's (read only, logins never shown).
- **Back up and restore** an Android user's Facebook data as a durable
  job. A restore checks the archive first, saves the user's current data
  as a "Before restore" backup, verifies every file, and rolls back on
  failure. Back up all, Clean all and Restore many work across users.
- **Read** who is logged in on a user (or on every user of a phone with
  Read all). An account gets its Facebook UID once; the same identity on
  two accounts, or another identity on the phone, puts the account on
  hold. A new Identities tab lists them.
- **Set up account**: a user holding a restored or read login gets its
  account from that login (name, UID, a free proxy, its Page) with no new
  sign-in. Cleaning a user now deletes its account and frees its proxy.
- **Page Manager**: keeps Pages and their admins, and each account's
  working Page. PC warming visits and "Read PC identities" link accounts
  to their Page. Each Page shows a health level and a followers chart. An
  admin that exists only in a backup can be restored onto a free Android
  user. Add Page asks only for the link and name; Add admin is a search
  box over every identity.
- **ADB root**: no Android user is opened, switched, controlled or given
  a queued job while its phone's ADB runs as root. Queued jobs wait
  instead of failing, and the device pages show an "ADB root · accounts
  paused" badge.
- Phone holds survive a backend restart, and a manual switch in progress
  defers a job instead of failing it.
- Fix: phone commands sent through `adb shell` were cut short, so Read
  found no account and Backup found no app data.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.8

- **Fill Page info**: fill a Facebook Page's bio, email, phone, profile
  picture and cover from saved settings, for one or many accounts. It works
  on phone accounts and PC accounts and goes through the queue like any
  other job. On PC, website and address are only checked for now.
- The Fill Page info dialog shows what each account's last run filled, what
  was already set and what is still missing, and why. Fields that are
  already done are skipped. A Page with every chosen field done is not
  queued again.
- New **Overwrite** setting for Page info, off by default. When it's on, PC
  accounts replace the chosen fields (and upload the pictures again) instead
  of filling only empty ones. Phones still fill only empty fields.
- **Central server**: in Settings → Central server, connect this PC with an
  enrollment code. You can then lease proxies by city or by name (for
  example NY-2). The account forms offer "New NY proxy from the server"
  directly. Central proxies are shown by name instead of the shared relay
  address.
- This PC reports its phones, accounts and their health to the central
  server every 5 minutes, and again a few seconds after a proxy change.
  **Send report now** is in Settings → Central server.
- Devices: new Android users are no longer refused at the phone's switcher
  limit. The phone itself says when it can't make one.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.7

- Queue: each row now shows whether the account is on a **Phone** or the
  **PC**.
- Phone reels: Facebook's **New reel** screen, which can open after Next or
  straight from the video picker, is now shared from with its Share now.
  Before, the job stopped with "settings" and nothing was posted.
- Phone reels: once Facebook's upload bar has come and gone, the reel counts
  as published right away. The profile is checked only when the bar never
  showed. An **Upload error** bar now marks the reel for review, as Facebook
  may retry it on its own, and a long upload no longer looks stuck.
- PC reels: the Reel click waits for the profile to finish loading, and the
  profile is reloaded once when the Reel button does not show.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.6

- Phone accounts can be created with **No proxy**: the account uses the
  phone's own internet and IP, with no kill switch. Setup checks that the
  phone reaches the internet, and posts and warm-ups run as usual. Other
  accounts on the same phone without a proxy share its IP.
- Such an account can get a proxy later: **Use a proxy** on its page, or
  **Change proxy…** in its menu. Setup runs again to send the proxy and turn
  the kill switch on; Facebook stays logged in. From then on the account
  never uses the phone's own internet.
- Fixed: the phone setup card could keep loading forever, for every account,
  after setup was started again while it was already running. Restarting the
  app was the only way out.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.5

- Queue → Needs you: tick items or use **Select all**, then **Delete** to
  remove them together. Posts marked "Was it posted?" can be removed too,
  after a warning that they may already be on Facebook; removing the record
  doesn't delete the post there. Running jobs are kept.
- Stop a warm-up in progress: a **Stop** button on the queue row (also in the
  right-click menu and the details panel) for a warm-up job, or a post still
  warming up before it posts. Only that job is cancelled.
- Devices: **Make this PC primary** now works on several phones at the same
  time; one phone no longer waits for another to finish. With **Forgot PIN**,
  two phones can no longer end up giving one proxy to two accounts.
- The account menu is shorter: Show in queue, Edit settings and Go to … on
  Devices are gone.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.4

- Fixed: creating a batch failed with an internal error when it was made after
  its end time on the last day of a month.
- Fixed: on some PCs the phone screen showed "This app's web view can't decode
  the phone's video". The app and the installer now include the H.264 video
  decoder it needs. If you still see the message, run
  `sudo apt install gstreamer1.0-libav` and restart the app.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.3

- Send files to a PC account's browser: copy any file from this computer
  (photos, videos, documents…) into the browser's Downloads folder, where its
  file picker opens, for a profile picture, an upload and so on. Use the
  **Send files** button on the browser screen, drop files on the screen, or
  choose **Send files to browser…** in the account menu. The browser must be
  running; files stay until you remove them or the browser is stopped and
  started again.
- Settings → AI models has an optional gateway address. When set, every Gemini
  call (Reel Studio, caption hooks, Read more captions, summaries, voiceover)
  goes through that Gemini-compatible gateway instead of straight to Google.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.2

- Create reel from an article link now brings in the article's own photo and
  uses it when you have not chosen one.
- Article text from links is cleaner: the opening paragraph is kept,
  sentences split around ads are joined back, and teaser headings and repeated
  lines are removed.
- A new reel is one card: a single headline that tells the whole story.
- New reels are 2:3 by default and last 10 to 15 seconds. Scenes you time
  yourself keep their length.
- Politics, Editorial and Breaking card give the photo 55% of the frame, with
  the headline sized to fit the rest; Photo size in Style still changes it.
- Lighter shading over photos on Breaking card and Politics.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.1

- New Poster reel look: two photos of the same height with the headline
  between them, a moving background and sound. Move the text up or down and
  change its size; AI writes copy shaped to fit it.
- Make a reel from your own finished images, without AI. Each image is shown
  whole and fills the frame.
- Editorial, Politics and Breaking card show only the headline, with the same
  BREAKING NEWS tag, using the full width.
- Paste a photo with Ctrl+V to replace the selected scene's photo, the inset
  photo or the Poster's second photo.
- Read more can summarize the article with AI before publishing. When the
  Gemini API is busy, captions and summaries can be written in any AI chat and
  pasted back.
- A small always-on-top status window keeps posting going while the main
  window is closed. Browser and phone screens can pop out into their own
  windows.
- Fix Get Facebook ready failing at the photo picker.
- Unused reel settings removed.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.5.0

- Export a PC account to a file and import it on another PC, with its login,
  fingerprint and proxy; export several accounts at once.
- Gemini is now the only AI provider. Add several Gemini keys: they take turns,
  and a request moves to the next key when one hits a rate limit or its quota.
- Phone warming visits read the Page name and follower count.
- Better phone warming and AI Reel framing controls.
- Turn on web access sets Tailscale up by itself on a new PC: it installs
  Tailscale if needed, asks for the PC's password once, and opens the pages to
  sign in, turn on MagicDNS/HTTPS and allow sharing.
- Fix web access saying port 5176 is already in use after Tailscale timed out.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.4.2

- Replace a Webshare proxy and reassign its accounts to the replacement IP.
- Offer to move matching proxies from a pasted source into a Webshare source.
- Show Facebook readiness for each phone user and add a full-screen phone view.
- Stop the Android user left behind when switching phone accounts.
- Move multiple accounts to a folder in one request.
- Clear identity-verification attention after a successful account check.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.4.1

- Open Facebook from the home-screen icon added during phone setup, and
  recover from Android's contact-sharing sheet.
- Improve phone Reel posting through duplicate ADB connections, slow media
  pickers, camera-roll permission prompts and selected-media layouts.
- Focus the caption field before pasting and find the feed's Create button
  more reliably.
- Stop gallery uploads when the phone refuses a file and identify a full
  marker folder in the error.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.4.0

- New AI Reel Studio page: an AI director plans each Reel scene by scene using
  Gemini, Claude or any OpenAI-compatible model, with recipes, text motion,
  camera moves, transitions and layouts.
- Add voiceover with word-by-word captions, AI voice scripts, music and
  multi-track import, plus output options for each Reel.
- Check with AI looks at every scene and fixes how it looks, quality rules keep
  every composition readable, and a before-you-post coach reviews the Reel.
- Turn on private web access from Settings to open the app and its live screens
  from another device over an authenticated connection.
- Add proxy sources, each with its own API key, protocol, limit and devices,
  and sync Webshare proxies into a source that has an API key.
- Clean a phone account back to an empty Android user.
- Watch the phone screen view-only while queued jobs run, filter accounts by
  device, and scroll the phone screen with the mouse wheel as finger swipes.
- Keep the phone and remote screens sharp and smoothly scaled in the desktop app.
- Load recent queue history by default, pause background polling while the
  page is hidden, and keep the backend responsive under a busy queue.
- Reel now falls back to Reels tab → Create reel and never posts on personal
  profiles; a cleanly closed Reel composer counts as published.
- Never skip a first comment because the profile tap missed, and find a new
  post's header before it slips under the profile tab bar.
- Retry a phone gallery save once and report the phone's own reason on failure.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.3.3

- Handle Facebook's “Hosting an event?” prompt after Reel Post by choosing
  Publish Original Post to finish the existing publication attempt.
- Report an uncertain result if the prompt remains open after three attempts.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.3.2

- Send photos and videos to a phone account's gallery from the account menu,
  for example to use as a profile picture or cover photo. Drop or pick files,
  then click Send; copied files are listed and stay until you remove them.
- Switch a phone to another user from the Devices page without opening its
  screen, and open the live view of the on-screen user straight away.
- Scan phones quickly by reading only running users; a separate Full scan
  reads every user safely.
- Turn Auto warming on or off for This PC and for each phone separately.
- Filter the Accounts list by clicking an account's proxy share badge.
- Give phone accounts a 5-minute screen timeout and keep long jobs watching
  the screen when it turns off.
- Find the photo icon in Facebook's new centred composer icon bar.
- Wait for a loading profile before searching for the Reel button, and stop
  misreading a loading profile as an open Reel composer.
- Count a Live comment still showing Posting after 90 seconds as posted when
  its text was saved.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.3.1

- Give a slow Reel Studio up to 90 seconds to finish opening after it responds
  to the entry click.
- Save the frame automation used to make a failure decision, with a separate
  later frame when the screen changes.
- Keep phone text, icon and button checks on the same frame so evidence matches
  the decision.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.3.0

- Improve PC caption, comment and Live text entry by normalizing whitespace,
  tolerating invisible readback differences, and recovering from lost focus
  or incomplete entry.
- Confirm phone captions by checking that the empty field hint disappears,
  avoiding false failures from OCR misreading the pasted text.
- Shorten device and network labels on the Accounts page.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.12

- Find the phone Reel editor's Next action by its blue button, avoiding other
  Next text on the screen.
- Recognize the Reel editor toolbar before advancing when the button has no
  readable label.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.11

- Check for updates or install a named earlier release from the setup screen,
  including when application services cannot start.
- Handle the updated phone Reel picker and recover when Share now is covered
  or unavailable.
- Find the published phone post by its time label when adding the first
  comment, and begin the comment as soon as publication is confirmed.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.10

- Skip system package downloads during setup and repair when all required
  packages are already installed. A broken package mirror no longer blocks
  repair in that case.
- Install only the missing system packages when additional dependencies are
  needed.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.9

- Show progress through each step when the phone viewer opens an account.
- Retry the Reel editor's Next button when the first tap is ignored.
- Read profile and Page information when Chrome's loading indicator stays
  stuck, including Page names and follower counts.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.8

- Update Page names and follower counts during warming visits, including split
  names and profile headers that require scrolling. Keep a readable follower
  count when the Page name cannot be read.
- Choose how long an account rests between posts from a dropdown, with a
  30-second default.
- Choose **All at once** when scheduling a batch to let accounts start as job
  slots become available.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.7

- Let reel renders run while automation jobs, Auto warming or Live are running.
  Renders still wait during app maintenance or sustained high CPU, and a post
  that starts mid-render no longer restarts the render.
- Fade the Hot News headline and detail box in place instead of sliding them up.
  An Entrance chosen in Advanced mode still overrides this.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.6

- Clear checked accounts and proxies once Start, Stop, Move to folder or Delete
  finishes, so you no longer have to untick them. Cancelling keeps them checked.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.5

- Filter the posting queue by date: Today, Last 3 days or Last 7 days.
- Clear the "Restart needed" badge once warming or posting starts the account's
  browser with the new proxy or settings. Before, only a manual Start cleared it.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.4

- Let video creation and preview renders proceed without waiting for free RAM.
  The app still limits when renders start based on CPU load and start spacing.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.3

- Keep the app responsive during scheduled posts by batching Docker status checks
  and reducing queue reads and writes.
- Load finished job logs on demand from the job details drawer. The queue keeps
  its summaries while storing full logs and telemetry separately.
- Share job slots between preparation and posting, and give prepared accounts
  priority when they are ready to post.
- Prevent Auto warming from overwriting queue changes made by posting or recovery.
- Count proxy upload speed only when the test server confirms receipt of the full
  payload. Exclude timed-out, unreachable, and replaced proxies from new assignments.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted.

# Version 2.2.0

- Rename an account directly from its account menu.
- Collapse the Needs you and Up next sections in the posting queue.
- Ask for confirmation before Stop ends an account's running job.
- Keep screenshots from every Live step together in one folder per job.
- Give phone Reels longer to appear before adding the comment, and keep phone
  screenshots with their job.
- Show the failed phone command and exit code when ADB reports an error.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions, and settings remain
in persistent app storage.

# Version 2.1.0

- Plan posting times, see estimated job start times, and edit or pause batches
  from the posting queue.
- Replace proxy IPs through Webshare or manually change an account's proxy.
  If Webshare already replaced an IP, sync its current replacement without
  requesting another swap.
- Sort account and proxy lists, reject duplicate account names, and open accounts
  directly to Screen.
- Count rest after a proxy change from the account's last Facebook activity.
- Continue account checks and warming when Facebook shows the personal profile.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions, and settings remain
in persistent app storage.

# Version 2.0.5

- Wait for the selected Android user's VPN to become ready before checking a new
  proxy, improving proxy changes on phone accounts.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions, and settings remain
in persistent app storage.

# Version 2.0.4

- Check several proxies at once with timed speed samples, filter by state and
  city, and export selected proxy IPs to a text file.
- Configure how many accounts may share one proxy. Keep accounts on their
  proxy's local time and apply a distance-based rest after a proxy change.
- Apply phone location, mobile-data, and Facebook-language checks when opening
  an account, and improve profile navigation past promotional cards.
- Always paste captions instead of typing them.
- Simplify Read more, separate unique caption generation from website publishing,
  link reels to their website articles, and use the original photo as article cover.
- Keep article text when pasting web content into Reel Studio and reduce Gemini
  token usage in Reel Studio and Read more.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions, and settings remain
in persistent app storage.

# Version 2.0.2

- Fix phone posting jobs failing to find the automation runner in the installed
  Linux app.
- Fix false “text too long” errors in Reel Creator’s Hot look when a high-positioned
  subject leaves too little space for the headline. The layout falls back to the
  full available height while retaining the tag and detail spacing.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions, and settings remain
in persistent app storage.

# Version 2.0.1

- Start Live broadcasts on PC accounts with default server and Producer URLs;
  the current stream key is copied from Live Producer before each broadcast.
- Always paste Live titles and captions so text entry stays within the
  preparation budget.
- Give post-broadcast comments their full completion budget after End begins.
  Confirm submission when the input clears or the text appears and delivery
  notices have cleared, including when Facebook shortens displayed links.
- Clarify Live account selection and settings: Live runs on PC accounts only.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions, and settings remain
in persistent app storage.

# Version 2.0.0

- Manage Android phones alongside PC browser accounts. Create isolated phone
  accounts, set up the companion app, and view and control the selected phone.
- Assign each account its own proxy, verify phone connections, and keep phone
  setup, account switching, and time-zone checks visible in Devices.
- Publish photos and Reels from phone accounts through the posting queue, with
  caption entry, optional first comments, feed warming, and publication checks.
- Improve phone video decoding, composer recovery, account switching, and support
  for Reels in different aspect ratios. Unconfirmed publication remains held for
  review rather than automatically publishing again.
- Add website connections and a Read more workflow in Studio: prepare and review
  article publishing, captions, and saved website destinations before posting.
- Improve Android publication recovery, evidence persistence, and detection of
  accounts sharing Facebook Live stream keys.

**Linux only.** Android phones connect to the Linux manager through ADB and the
bundled companion app. After installing, run **Settings → Setup and repair →
Install / update runtime** when prompted. Existing profiles, sessions, and settings
remain in persistent app storage.

# Version 1.2.3

- Support both centered and left-editor image-post composer layouts, with
  caption readback and the existing publication checks.
- Improve Live preparation, automatic copying of the current broadcast key,
  startup/ending checks, and cleanup. Broadcast senders now have a hard
  120-second limit, with ending started at 100 seconds.
- When a Live comment is supplied, confirm Live, end the broadcast, then post
  and verify the comment. A recent-profile-post fallback handles ended pages
  without a comment input. Unconfirmed comments remain for review.
- Retain fuller Live screenshots and diagnostic evidence for successful
  comments and failed checks. Review screenshots before sharing: they may show
  stream credentials and account content.
- Add Auto, Extreme and Custom resource modes, including separate post and Live
  concurrency limits within a shared account limit. Existing Low/Medium/High
  settings migrate to equivalent Custom limits.
- Improve account-health warnings, OCR recovery, queue controls and handling of
  Facebook feed notices.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions and settings remain
in persistent app storage.

# Version 1.2.2

- Fix proxy download/upload speed checks failing in the packaged Linux app when
  its bundled OpenSSL conflicts with the system curl libraries. Facebook
  connection and proxy location checks use the same corrected environment.
- Proxy timeouts and provider failures can still occur; this update fixes the
  library conflict that prevented the checks from running.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions and settings remain
in persistent app storage.

# Version 1.2.1

- Export a complete batch support ZIP from Posting Queue → Batch → Export batch
  report ZIP. Includes all outcomes, including successful posts, errors, skipped
  items, and items needing review, with per-item logs, stage history and telemetry.
- Optionally include post content and available evidence screenshots. The report
  includes a readable summary, structured JSON and interpretation instructions
  for support. Browser profiles and session directories are excluded; diagnostic
  credentials and stream keys are redacted.
- Live setup warnings identify the account names and IDs sharing a Facebook
  stream key, making duplicate destinations easier to correct.
- Keep local Android signing credentials and device identity files out of Git.

**Linux only.** After installing, run **Settings → Setup and repair → Install /
update runtime** when prompted. Existing profiles, sessions and settings remain
in persistent app storage.

# Version 1.2.0

**Linux only.** Windows and WSL are no longer supported: there is no Windows
installer, and Windows installs will not receive this update.

Accounts and automation
- Auto warming: one switch in Settings → Resources keeps every account active
  with short read-only visits (feed, the Page, Reels, notifications). It uses
  spare capacity only, skips accounts that need attention, and always gives way
  to posts.
- Account health stages shown as icons and as locked system folders: New,
  Warming up, Ready, Resting, Needs attention and On hold. The post creator
  suggests which accounts to post with; only On hold is a hard block.
- On hold: put an account on hold before changing its proxy. Nothing automatic
  runs on it. After a proxy change the account restarts gently for 24 hours,
  and its posts wait for one warming visit from the new IP.
- Needs attention lists its evidence; each item opens the queue item and its
  screenshots. After fixing an account, Check now runs one read-only visit and
  moves it out of Needs attention when Facebook shows the Page again.
- The personal profile showing instead of the Page is detected; posting is
  skipped and the account goes to Needs attention.
- Natural session is on for every account, and the Meta account notice is
  dismissed safely.
- Reel uploads on slow proxies keep waiting while the upload is still moving
  (up to 4 minutes) instead of timing out early.
- Warm-up is a simple secondary option: what to do and how long.
- Cancelled and stopped items can be retried. A warming visit interrupted by
  an app restart is no longer reported as an unconfirmed post.

Storage
- Daily housekeeping keeps the data folder from growing: evidence is kept by
  what it proves (never for unconfirmed posts or open problems), screenshots
  are shrunk, browser caches are trimmed, old runtime backups and finished
  batches are cleaned up. Settings → Storage shows usage, progress, Preview and
  Clean now. Below 3 GB free, new queue browsers wait.

Setup
- The Linux installer stops in the first minute with a clear reason on an
  unsuitable PC (processor type, proxy tunnel device, internet, 25 GB free
  disk), accepts Ubuntu-based systems, asks for administrator approval once,
  and ends by saying whether OCR uses the GPU or the CPU.
- Setup and repair asks for confirmation before it opens.
- Saving a support ZIP now works on Linux.

After installing, run **Settings → Setup and repair → Install / update runtime**.

# Version 1.1.5

- Fix Linux setup on computers whose system Python is 3.14. The OCR runtime now
  uses the tested Python 3.12 interpreter instead of the system default.
- Reuse a compatible local Python or download a private interpreter when needed.
  Existing incompatible virtual environments are backed up; system Python,
  profiles, sessions, models, and settings are preserved.
- Show the underlying setup error alongside its exit code. Setup completion is
  checked against the current run rather than an older installation log.

After installing, run **Settings → Setup and repair → Install / update runtime**.
Preparing a private Python runtime requires internet access when Python 3.12 is
not already available. This local build does not publish an app update.

# Version 1.1.4

- Choose the primary OCR engine beside the manager's global resource controls: V5 + Tesseract (default), V6 + Tesseract (speed), or EasyOCR + Tesseract (legacy/generic).
- Save the OCR choice across launches. Restart the app/backend to apply a change; active jobs keep their startup engine.
- Use the selected engine consistently in the shared worker and local fallback, with separate model caches and engine provenance in telemetry.
- Install verified, pinned PaddleOCR models during setup and use local assets during recognition. Runtime repair is required after upgrading to install the new dependencies.
- Recognize `about a minute ago` as a one-minute timestamp, including attributed post headers. Old and conflicting timestamps remain rejected.
- Include the existing reliability improvements and signed Settings > App updates flow from the 1.1.3 source build.

Linux validation: 918 Python/evaluation tests passed (7 skipped), 68 frontend tests passed, 8 desktop tests passed, and the production frontend/desktop build succeeded. The installed Linux app passed selection persistence checks and CPU smoke checks for all three OCR engines. The timestamp suite passed in the installed runtime. These checks do not establish full publication-workflow success or manual Windows/WSL installer validation.

After installing, use Settings > Setup and repair to update the runtime when prompted. Existing profiles, media, queues, and Brain selections remain in persistent app storage.
