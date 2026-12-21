# icloud-push: Immich → iCloud Photos, from an always-on Mac

Your phones already back up to Immich. **icloud-push covers the other direction**:

- **Brings back what iCloud lacks.** Photos that one or more Immich accounts have and iCloud Photos doesn't are imported into iCloud, then moved to the **iCloud Shared Library**. These are photos removed from iCloud earlier, web uploads, and saved WhatsApp images.
- **Stages Immich's deletions.** When a photo is gone from *every* configured Immich account, its iCloud item goes into an album. You delete that album's items on your iPhone, after seeing them.

Apple has no API for iCloud Photos, so the bridge is a Mac that stays on with Photos.app. icloud-push runs there every 15 minutes, as a satellite of the homelab rather than as a homelab host. **It never deletes or moves a photo itself.** Those two steps are yours, on your iPhone, from two albums the job keeps exact.

> **Status: version 0.2, logic tested, macOS parts untested.** The Photos side (reading the database, `osxphotos import`, the albums) waits for [Phase 0](#phase-0-on-the-real-mac). Until it passes, run `icloud-push run --dry-run` only.

## How it knows what iCloud has

**Every photo the Immich iPhone app uploads carries the photo's iCloud identity.** Immich stores it as asset metadata (`mobile-app` → `iCloudId`), in the form `<Photos cloud GUID>:<version>:<fingerprint>`. Photos on a Mac keeps the same two values for the same item, and osxphotos reads them from the Photos database (`cloud_guid`, `fingerprint`). **No original has to be on the Mac,** so Optimize Mac Storage is fine. Phase 0 test 2 proves the match on your library.

Each **content** is one SHA-1, the same file in one or both accounts, handled once, the way `backup-photos.sh` handles it for Proton. Matching tries these in order:

| | Match | Then |
|---|---|---|
| 1 | Already linked | Present: done. Deleted in iCloud: **never imported again.** Restored by you after the job staged it: **kept, never staged again.** |
| 2 | **Same iCloud GUID, or same fingerprint**, or the SHA-1 of a local original (for uploads without an iCloud identity) | Linked: both have it. Every exact twin is linked. |
| 3 | The same in Photos' **Recently Deleted** | Remembered as deleted in iCloud: never imported. Restore it in Photos if you want it back. |
| 4 | **Probable**: same name stem (`IMG_1234.HEIC` ~ `IMG_1234.jpeg`), same kind, taken within 2 s | Left alone, never imported, never deleted (usually an edited photo). |
| 5 | Nothing in Photos | Import, but only if all of these hold:<br>- on the **timeline** (the archive keeps an iCloud copy but never brings one);<br>- either in Immich **before the first real run** (the *backlog*, imported once you approve it), or with no iCloud identity at all (web uploads, WhatsApp). An iPhone upload after the first real run that isn't in Photos was deleted in iCloud, or is still syncing: **never imported**;<br>- uploaded at least 48 h ago, and Photos has caught up after any gap between runs (asleep, logged out). |

## What a run does

1. **Checks before touching anything.** Any one of these stops the run with nothing changed:
   - an Immich or Photos error;
   - an empty listing, or one below 90% of the last run's, for any account or for Photos;
   - an API key that now belongs to another Immich user (each account is pinned on first use);
   - two accounts that are the same user;
   - a clock more than 10 minutes off Immich's;
   - a state file from another Mac.

   If a smaller listing is real (Immich's trash emptied, many photos deleted on purpose), check, then run `icloud-push accept-listing`.
   
   A new macOS, osxphotos or icloud-push version makes the run a dry run until you `accept-env`.
2. **Lists each account:** its own assets on the timeline and in the archive. Partners' assets are dropped. The Locked Folder is never listed. A Live Photo's motion part travels with its still.
3. **Reads Photos:** items, Recently Deleted, cloud GUIDs, fingerprints, and the SHA-1 of local originals (cached). Shared albums and Shared with You items are skipped.
4. **Follows each Immich asset:**
   - **present**, or **unknown** (offline in Immich, or unreadable right now);
   - **trashed** (in Immich's trash);
   - **vanished**: no longer listed, and unreadable when asked one by one. That means deleted for good, moved to the Locked Folder, or a database restore.

   A content is **gone** only when every asset holding it, in every configured account, is trashed or vanished.
5. **Imports** (real runs only): downloads each content once and checks it against Immich's SHA-1. A Live Photo's motion part gets the still's file name stem. Each file is dated like the photo. Then `osxphotos import` puts it into the album **"From Immich"**. Limits: 200 per run, 1,000 per day; 3 failures and a content is set aside.
6. **Keeps the two albums exact:**
   - **"From Immich"**: the job's imports not yet in the Shared Library. You move them; moved ones leave the album. The job adds and removes only its own imports there.
   - **"Deleted in Immich"**: exactly the iCloud items whose content has been gone from Immich for **24 h**, counted from the later of the deletion and the link. Anything no longer due, or put there by hand, is taken out. Limits: 100 per day, 1,000 per 30 days.
7. **Reports and pings:**
   - `reports/last.md` for people, `reports/last.json` for tools. Each list says what it means; `deleting_soon` names tomorrow's deletions.
   - Pings the health check: `<url>` when healthy, `<url>/fail` with the summary otherwise. Problems include an album waiting more than 3 days.

## What you do

- **On your iPhone, when the report or the health check says so:**
  - Albums → **Deleted in Immich** → check the thumbnails → Select → Select All → Delete. The next run sees them gone and records it.
  - Albums → **From Immich** → Select All → ••• → **Move to Shared Library**.
- **To keep something the job staged:** restore it in Immich. The next run takes it out of the album. If you already deleted it, restore it from Recently Deleted: the job marks it *kept* and never stages it again.
- **If many photos vanish at once:** more than 20 Immich assets gone within 24 h puts deletions **on hold**. Nothing is staged, and anything already staged is taken out. Check Immich, then run `icloud-push ack-hold`. The next run asks Immich about each missing asset once; anything that vanished without the trash still needs `approve-vanished`.
- **Photos gone without passing through Immich's trash** are staged only after `icloud-push approve-vanished --all`, or with the contents the report lists.

## Safety rules

`tests/unit/test_icloud_push.py` tests each rule; `icloud_push/sync.py` states them in its docstring.

1. **Never writes to Immich, and never deletes or moves a photo itself.** Each API key has only `asset.read`, `asset.download` and `user.read`. Deletion and the move to the Shared Library are yours, from the albums.
2. **Staged for deletion only when all of these hold:**
   - an **exact link** (iCloud GUID, fingerprint or SHA-1, or imported by this job);
   - **no configured account** still has the content;
   - it went through the trash, or you approved it as vanished;
   - the grace period has passed;
   - no other content still in Immich is linked to the same iCloud item.
3. **A doubtful listing stops everything** (the checks above). Many disappearances hold deletions until you acknowledge them.
4. **Staging is limited** per 24 h and per 30 days, and the album only ever holds what is due.
5. **No resurrection.** What was deleted in iCloud stays deleted: linked once and then gone, or found in Recently Deleted. iPhone uploads after the first real run are never imported.
6. **Never the Locked Folder.** **The archive is not a deletion.**
7. **A dry run changes nothing** except caches (SHA-1s, iCloud identities), pins (accounts, this Mac, the macOS and osxphotos versions first seen) and the run clock (when it last ran, and the catch-up wait after a gap). `apply = false` is the default.

Every import and staging goes through an **outbox** first:
- After a crash, the next run checks what happened instead of repeating it.
- A new episode never inherits an old one's attempts.
- `events` records every change, with its reason, and is never pruned.

## Setup (on the Mac)

1. **Apple ID and Photos:** sign in with the Apple ID that is in the Shared Library, and turn iCloud Photos on. Optimize Mac Storage is fine. Let the library finish syncing.
2. **Always on, family Mac:**
   - Never sleep: `sudo pmset -a sleep 0 disksleep 0`.
   - NetBird installed, so Immich is reachable.
   - The job runs in **your own login session**. Fast user switching is fine: switched out, your session keeps running. Phase 0 test 5 confirms Photos keeps syncing then.
   - With FileVault, **after every reboot you must log in once**. The health check alerts when pings stop.
3. **Install:** `./install.sh`. It makes the venv, copies the config, writes the LaunchAgent file without loading it, and runs `doctor`. It then names the two permissions: **Full Disk Access**, and **Automation → Photos**. Grant them to the binary that `./install.sh --check` names.
4. **Immich keys,** one per account. In each account: Account Settings → API Keys → New, with **asset.read, asset.download, user.read** only. Store each key with `security add-generic-password -s icloud-push -a immich-<name> -w`, where `<name>` matches `[[accounts]] name`.
5. **Health check:** a new check (e.g. healthchecks.io, period 15 min, grace 1 h). Put its URL in `[health] healthchecks_url`.
6. **Config:** `~/Library/Application Support/icloud-push/config.toml`, with the URL and one `[[accounts]]` per account. `config.example.toml` explains every setting. Unknown keys and wrong types are refused.
7. **Check:** `./install.sh --check` runs `doctor` through launchd, which shows the permissions the scheduled job really has. Run it until every line shows ✓.

## Phase 0 (on the real Mac)

**Run every test through launchd** (`./install.sh --check`, or `./install.sh --enable` while `apply = false`). Permissions granted to a terminal prove nothing about the scheduled job. **Record each result in this table, in the same change that updates the code.** If a test fails, the design changes before any real run.

| # | Test | How | Result (date, macOS, versions) |
|---|---|---|---|
| 1 | Full Disk Access, Automation → Photos and the Keychain read all work **from launchd**; which binary macOS names | `./install.sh --check` | |
| 2 | **Immich's `iCloudId` resolves to the same Photos item.** Which column hits: the asset GUID (`_info["cloudAssetGUID"]`, osxphotos-private), the master GUID (public `cloud_guid`), or the fingerprint? Test 20 photos, plus videos, Live Photos and an edited photo, from both accounts. Also check that `shared_library` (an osxphotos guess) is right for a few known items | `bin/icloud-push phase0 --sample 20` | |
| 3 | A Shared Library photo another participant added resolves on this Mac; one in their personal library (if any) does not | `phase0`, with known photos | |
| 4 | While switched out, and with the screen locked: `osxphotos import`, and adding to and removing from an album; nothing hangs (the job stops album calls after 5 min). photoscript removes items by **recreating the album** under the same name: check that the iPhone shows one album, and that a stopped call leaves no temp-named album | `--enable` with a throwaway import | |
| 5 | Photos syncs both ways for a day while switched out | change something on the iPhone and watch `status` | |
| 6 | `osxphotos import` of one photo and one Live Photo pair: one item each? Which library? What does the `--report` JSON hold, for an import and for a duplicate? A PNG without EXIF gets its date from the file; WebP, AVIF, NEF import | by hand, then `osxphotos query` | |
| 7 | On the iPhone: "Move to Shared Library" from an album's Select All; deleting an album's items; restoring from Recently Deleted keeps the Photos uuid | by hand | |
| 8 | Deleting a Shared Library photo **someone else added**: whose Recently Deleted it goes to, whether they are told, and what osxphotos shows afterwards | by hand, with a throwaway photo, together | |
| 9 | Round trip: an import reaches both iPhones, and the Immich app does **not** upload it again as a new content (same SHA-1) | one import, then watch Immich | |
| 10 | How long Photos' database takes to show a deletion or a move made on the iPhone | timestamps | |
| 11 | After a reboot, logging in starts the job again | reboot, log in, `status` | |
| 12 | On a second Mac (before moving): the same items have the same `cloud_guid` | `phase0` there | |

- **If only the fingerprint hits in test 2,** items without a fingerprint (many videos) look missing and would come back as backlog duplicates. Check the backlog list before `approve-backlog`.
- **If test 2 mostly fails,** stop. Without the iCloud identity, matching falls back to SHA-1 of local originals, and the design has to change.
- **Before the first real run:** Photos must say "Updated just now" with every photo synced. A Mac still catching up makes everything it hasn't seen yet look missing.

## First runs

1. `bin/icloud-push run --dry-run`, then read `reports/last.md`:
   - `backlog`: what would come back. `backlog_<account>` gives the count per account.
   - `probable`, `in_recently_deleted`: left alone.
   - `deleting_soon`: what would be staged.
2. Set `apply = true`, with `import_limit = 5` and `delete_per_day = 5` for the first week. Run `./install.sh --enable`. **The first real run fixes the backlog line;** later iPhone uploads are never imported.
3. Read the report, then `bin/icloud-push approve-backlog`. Imports run at `import_limit` per run. Move each batch to the Shared Library on your iPhone, check it there, and raise the limits.

## Daily use

- **What happened:** `bin/icloud-push status`, or `reports/last.md`. The log is `~/Library/Logs/icloud-push.log`.
- **Pause:** `./install.sh --disable`, or `apply = false`.
- **After a macOS or osxphotos update:** every run is a dry run until you've run `doctor`, read a report, and run `bin/icloud-push accept-env`.
- **Everything deleted, and why:**

  ```bash
  sqlite3 ~/Library/Application\ Support/icloud-push/state.sqlite \
    "select at, kind, detail from events where kind in ('staged','deleted','unstaged') order by at desc limit 30"
  ```

## Moving to another Mac

Photos uuids differ per Mac; iCloud GUIDs don't.
1. On the old Mac, empty "Deleted in Immich" first (delete its items, or restore them in Immich), then `./install.sh --uninstall`.
2. Copy `~/Library/Application Support/icloud-push/` to the new Mac. Install there, and wait until Photos has synced.
3. Run `bin/icloud-push rebind`. It re-points every link by its GUID and makes this Mac the state's home. The job refuses to run on a Mac other than the state's home, so **never run two Macs at once**.

## Uninstall

`./install.sh --uninstall` removes the LaunchAgent and the venv. It then lists what only you can remove: the state folder, the Keychain items and the Immich keys (revoke those too), the permissions, and the two albums (deleting an album keeps its photos).

## For agents working on this code

- **Layout:**
  - `icloud_push/sync.py`: the run and the safety rules, pure logic against two adapters.
  - `immich.py`: read-only client, standard library only; redirects refused.
  - `photos.py`: the macOS side, reading the database and running import and the albums in child processes with timeouts.
  - `state.py`: SQLite with append-only, numbered migrations. Never edit one that has run.
  - `model.py`, `report.py`, `config.py` (strict), `cli.py`.
- **Tests:** `python3 -m unittest tests.unit.test_icloud_push` from the repo root (Python 3.11 or newer). They run anywhere, with a fake two-account Immich, a fake Photos with albums, and a local HTTP server. `./homelab selftest` runs them with the rest. A change to a safety rule changes its test first.
- **Don't:**
  - add a write call to `immich.py`, or a delete or move to `photos.py`;
  - loosen a guard without a test and a reason here;
  - change Photos in a dry run;
  - put an instance's URL, names or keys in code. `config.toml` and the Keychain hold them; `tests/unit/test_public_tree.py` checks the tree.
- **Immich API:** 3.2+. It uses `POST /search/metadata` with `filter` and `cursor`. The cursor is an offset: absence alone is never a deletion; each absent asset is asked for by id. `GET /assets/{id}/metadata/mobile-app` gives the iCloud identity. Checked against Immich 3.4.2's `/api/spec.json` and server code.
- **Later, only if Phase 0 proves them:** Shortcuts for the move and the deletion. Before writing one, check that its action exists and runs while you're switched out.
