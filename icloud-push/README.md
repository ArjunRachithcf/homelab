# icloud-push: Immich → iCloud Photos, from an always-on Mac

Your phones already back up to Immich. **icloud-push covers the other direction.** It copies every photo in one Immich account that iCloud Photos doesn't have into iCloud, into the **iCloud Shared Library** if you use one. It also mirrors deletions: delete a photo in Immich, and it goes from iCloud too.

Apple has no API for iCloud Photos, so the bridge is a Mac that stays on and keeps Photos.app open. A Mac mini is enough. icloud-push runs on it every 15 minutes, as a satellite of the homelab, not as a homelab host.

> **Status: Phase 1 (read-only logic, tested).** The parts that touch Photos (import, Move to Shared Library, deletion, and the dialog that confirms it) are written but **untested on a real Mac**. They wait for [Phase 0](#phase-0-on-the-real-mac). Until then, run `icloud-push run --dry-run` only.

## What a run does

1. **Checks before touching anything.**
   - Immich must answer for the right account, and the Photos library must be readable.
   - **Neither listing may be empty or shrink below 90% of the last run's.** If one does, the run stops: a broken API must never look like "everything was deleted".
2. **Lists Immich:** the account's own photos and videos on the timeline and in the archive. A Live Photo's motion part goes along with its still. The Locked Folder is never included.
3. **Indexes Photos:** the SHA-1 of every original on this Mac, cached. An item whose original hasn't downloaded yet is *unknown*, never *missing*.
4. **Matches:**
   - **Same SHA-1 as a Photos original:** linked. Your iPhone's photos match this way, because the Immich app uploads the original bytes.
   - **Same file name and capture time (±2 s), but different bytes** (often an edited iPhone photo): reported as *probable* and **left alone**. It is never imported, and never deleted.
   - **Linked once, then deleted in iCloud:** never imported again (no resurrection).
   - **Uploaded to Immich less than 48 h ago:** wait. iCloud may still be bringing that iPhone photo to this Mac, and importing it now would make a duplicate.
   - **Anything else:** imported.
5. **Imports**, at most 200 per run:
   - Downloads each original from Immich and checks it against Immich's SHA-1.
   - Imports it with `osxphotos import` into the album **"From Immich"**.
6. **Moves it to the Shared Library** (UI scripting: Image → Move to Shared Library), then reads every item's flag again to check. If anything didn't move, the run reports it.
7. **Mirrors deletions:**
   - **Which photos:** linked photos whose Immich asset has been in the trash, or gone, for **at least 24 h**. Restoring it in Immich within that time cancels the deletion.
   - **Limits:** at most 25 per run and 100 per day.
   - **How:** one PhotoKit batch. macOS asks for confirmation, and `ui/confirm_delete.js` clicks **Delete** only if the dialog names this batch's exact count.
   - **Safety net:** deleted items go to Recently Deleted, in iCloud too, for 30 days.
8. **Reports:**
   - `reports/last.md` for people, `reports/last.json` for tools.
   - Pings your health check (healthchecks.io): `<url>` when healthy, `<url>/fail` with the summary otherwise. The check also alerts when pings stop.

## Safety rules

`tests/unit/test_icloud_push.py` checks each of these.

1. **Never writes to Immich.** The API key has only `asset.read`, `asset.download` and `user.read`.
2. **No deletion without an exact link** (same SHA-1, or imported by this job) **and an Immich trash or removal at least `delete_grace_hours` old.**
3. **A bad listing deletes nothing:**
   - an empty or shrunken listing, or an Immich error, stops the run;
   - Photos items without a local original pause deletions.
4. **Deletions are limited per run and per 24 h.** The dialog is confirmed only when it shows the expected count.
5. **No resurrection.**
6. **Never the Locked Folder.**
7. **A dry run changes nothing.** Only the SHA-1 cache persists. `apply = false` is the default.

Every change goes through an **outbox**:
- It's marked *tried* before it happens.
- After a crash, the next run checks what actually happened instead of repeating it.
- Every import, move and deletion is kept in `events`, which is never pruned.

## Know these before you switch it on

- **Deleting a photo in Immich deletes it from iCloud, and so from every phone, after 24 h.** That includes photos that came from an iPhone, and photos in the Shared Library that someone else added. That's the mirror you chose. Recently Deleted keeps them 30 days after that.
- **Moving a photo to Immich's Locked Folder counts as deleting it.** An API key can't read Locked items, so the job can't tell them from deleted ones. It's removed from iCloud after the grace period, which also keeps it out of a shared library.
- **The first real run may import a lot:** everything in Immich that iCloud never had, including old uploads. Read the first dry-run report: its `import_candidates` list names every one.
- **Edited iPhone photos may show up as *probable*.** They are left alone in both directions.

## Setup (on the Mac)

1. **Apple ID and Photos:**
   - Sign in with the Apple ID whose iCloud Photos should get the photos.
   - Photos → Settings → iCloud: **iCloud Photos** on, **Download Originals to this Mac**.
   - Join the Shared Library.
   - Let it finish downloading; `doctor` shows progress.
2. **Storage:** room for the full library, both personal and shared. Move the Photos library to an external SSD if the internal disk is too small.
3. **Always on:**
   - Never sleep: `sudo pmset -a sleep 0 disksleep 0`.
   - Automatic login, and Photos in Login Items.
   - NetBird installed, so Immich is reachable.
   - FileVault and automatic login exclude each other: decide in Phase 0 (test 6).
4. **Install:** `./install.sh`. This makes the venv, copies the config, writes the LaunchAgent file without loading it, and runs `doctor`. Then grant the permissions it prints:
   - Full Disk Access
   - Photos
   - Accessibility
   - Automation (Photos, System Events)
5. **Immich API key:**
   - In Immich: Account Settings → API Keys → New, with permissions **asset.read, asset.download, user.read** only.
   - Store it: `security add-generic-password -s icloud-push -a immich -w`. Paste it at the prompt; it never goes in a file.
6. **Health check:** a new check (e.g. healthchecks.io, period 15 min, grace 1 h). Put its ping URL in `config.toml` → `[health] healthchecks_url`.
7. **Config:** `~/Library/Application Support/icloud-push/config.toml`. Set `[immich] url`; `config.example.toml` explains every setting.
8. **Run** `bin/icloud-push doctor` until every line shows ✓.

## Phase 0 (on the real Mac)

Run these before anything else, and **record each result here**, in the table below, in the same change that updates the code. If a test fails, the design changes before any real run.

| # | Test | How | Result (date, macOS, versions) |
|---|---|---|---|
| 1 | osxphotos reads the library on this macOS: originals' paths, `shared_library` | `bin/icloud-push doctor` (the Photos lines); note which binary macOS asked permissions for | |
| 2 | **Immich's SHA-1 equals the Photos original's** for the same iPhone photos (Live Photos and an edited one included) | `bin/icloud-push phase0-sha1 --sample 20` | |
| 3 | `osxphotos import` of one photo and one Live Photo pair: one item each? In which library? Does the toolbar's library choice apply? What does `--report` JSON contain? | by hand: `venv/bin/python3 -m osxphotos import --album Test --skip-dups --report r.json a.heic b.heic b.mov` | |
| 4 | Move to Shared Library by UI scripting works; flags read back true | `osascript -l JavaScript ui/move_to_shared.js Test 2`, then `doctor` | |
| 5 | PhotoKit deletion of one test photo: which process shows the dialog, its words and buttons; `confirm_delete.js` clicks it with the screen locked and no display | by hand, with a throwaway photo | |
| 6 | After a reboot, the job runs again on its own (automatic login, with or without FileVault) | reboot, wait 15 min, `bin/icloud-push status` | |
| 7 | Only if 5 fails: a web-API soft delete as the fallback (see "Skykeep" below) | not built yet | |

- **If test 2 mostly fails** (no SHA-1 matches, but name and time match): don't go on. Matching would fall back to *probable* for everything, and mirroring deletions of iPhone photos needs a new design.
- **If test 3 shows imports land in the Shared Library already:** set `shared_library = "direct"`.

## Daily use

- **What happened:** `bin/icloud-push status`, or read `~/Library/Application Support/icloud-push/reports/last.md`. The log is `~/Library/Logs/icloud-push.log`.
- **Switch it on:**
  1. Read a dry-run report.
  2. Set `apply = true` in `config.toml`.
  3. Start with `import_limit = 5` and `delete_per_day = 5` for a week, then raise them.
  4. `./install.sh --enable` loads the 15-minute schedule.
- **Pause:** `./install.sh --disable`, or `apply = false`, which makes every run a dry run again.
- **Undo a deletion:** Photos → Recently Deleted (30 days). `events` says what was deleted and why:

  ```bash
  sqlite3 ~/Library/Application\ Support/icloud-push/state.sqlite \
    "select at, detail from events where kind='deleted' order by at desc limit 20"
  ```

- **After a macOS update:** run `bin/icloud-push doctor` and one dry run. UI scripting is the part most likely to break, and a break shows up as a problem in the report and on the health check. It never makes the job act blindly.

## Skykeep (an idea kept for later)

[Skykeep](https://github.com/YashwanthKamireddi/Skykeep) reads and writes iCloud Photos through the web services icloud.com uses. It was checked on 2026-12-21. **It isn't used here:**
- it has no headless photo command line;
- no confirmed upload into the Shared Library;
- no Live Photo pairing on upload;
- no checksum in its listing, which is too weak for safe deletions;
- web sessions that need a phone-approved sign-in every few days;
- and GPL-3.0 code can't be copied into this Apache-2.0 repo.

What this tool takes from it is the **outbox** idea. If Phase 0 test 5 shows the deletion dialog can't be confirmed reliably, a clean-room `web_delete.py` (soft delete, `isDeleted=1` on the `CPLAsset` record) would be the fallback. It would be built only then, from Apple's behaviour and Skykeep's *documentation*, never its code.

## For agents working on this code

- **Layout:**
  - `icloud_push/sync.py`: the run and the safety rules, pure logic against two adapters.
  - `immich.py`: read-only client, standard library only.
  - `photos.py` with `delete_helper.py` and `ui/*.js`: the macOS side.
  - `state.py`: SQLite with append-only, numbered migrations. Never edit one that has run.
  - `report.py`, `config.py`, `cli.py`.
- **Tests:** `python3 -m unittest tests.unit.test_icloud_push` from the repo root (Python 3.11 or newer). They run anywhere, with a fake Immich, a fake Photos and a local HTTP server.
  - A change to a safety rule changes its test first.
  - `./homelab selftest` runs them with the rest.
- **Don't:**
  - add a write call to `immich.py`;
  - loosen a guard without a test and a reason in the README;
  - import or delete in a dry run;
  - put an instance's URL, names or keys in code (`config.toml` and the Keychain hold them; `tests/unit/test_public_tree.py` checks the tree).
- **Immich API:** 3.2+ (`POST /search/metadata` with `filter` and `cursor`; the older `page`, `visibility` and `withDeleted` are deprecated). Checked against Immich 3.4.2's `/api/spec.json`.
