# Keepsake (component gifts)

[Keepsake](https://github.com/ArjunRachithcf/keepsake) is the family's gift app at `gifts.<domain>`: wishes,
celebrations and draws, and whoever a gift is for never learns of it (the server keeps the surprise). It replaced
Wishlist. It isn't on a registry yet, so it's built here from one pinned commit.

## How it runs

- **HomersLab mode, Caddy as its edge.** Keepsake believes `X-HomersLab-Person`, `-Name` and `-Role` only from
  Caddy's fixed address (`KEEPSAKE_TRUSTED_PROXY=172.21.1.11`), and only because Caddy keeps the promise
  `KEEPSAKE_EDGE_IDENTITY=homerslab-v1` names (`caddy/components/gifts/sites.caddy`):
  - every `X-HomersLab-*` header a client sends is deleted first, on every path;
  - only Keepsake's `guest_paths` (its `contracts/homerslab-app.yaml`) pass without Authentik; everything else goes
    through forward-auth (`authentik/gifts.yaml`: family, kids, extended-family);
  - then Caddy sets the person (Authentik's stable uid, never the username), the name and the role (`admin` for
    `authentik Admins`, `kid` for `kids`, else `adult`; whole group names only).
- **The welcome page.** Signed out, only the front door opened as a page (`GET /` with a browser's `Accept: text/html`
  or `Sec-Fetch-Mode: navigate`) goes to Keepsake's `/welcome` (302, `no-store`) instead of straight to Authentik:
  Keepsake's look, a word on what it is, a "Sign in" button and a "New in the family?" door. `/welcome` and
  `/api/welcome` (the page's public settings: the sign-in and join addresses and the brand's name, no household data)
  are guest paths. The button is `KEEPSAKE_SIGN_IN_URL`
  (`/outpost.goauthentik.io/start?rd=/`: the outpost's own start, on Keepsake's origin, back to its home after the
  sign-in); unset, the page shows no button. Every other path, the API and deep links (`/wishes/…`) included, still
  goes to Authentik and comes back to where it was.
- **The first admin** is whoever Authentik calls admin: no setup link in HomersLab mode.
- **Authentik's addresses** (read once `KEEPSAKE_REF` is a commit that has them; an older one ignores them):
  `KEEPSAKE_SIGN_OUT_URL` is the brand's invalidation flow (`/flows/-/default/invalidation/` on `auth.`), which ends
  the Authentik session and so every outpost session, Keepsake's too (`/outpost.goauthentik.io/sign_out` would end
  Keepsake's cookie only); `KEEPSAKE_INVITE_URL` is the admins' "Invite someone to Keepsake" (flow
  `extended-family-invite-create`).
  `KEEPSAKE_JOIN_URL` is the welcome page's "New in the family?" door: Sign in with Google
  (`/source/oauth/login/google/` on `auth.`, `authentik/gifts-google.yaml`), whose new account waits in
  `extended-family-pending` until someone in the family lets them in. The same address for everyone, built from the
  domain and the public port. Only with both `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` set, as for the Google
  source itself (otherwise there is no sign-up, invitations only): empty, the door says to ask for an invitation, with
  no button. Setting Google up later (`family-wizard.sh`, stage Google) recreates Keepsake so the door appears.
  Someone already let in who opens it is signed in but lands on Authentik's own page, not Keepsake: Authentik's source
  login (`/source/oauth/login/…`) ignores a `?next=`. Their door is "Sign in".
- **Where someone stands** is Keepsake's own page, not Authentik's: a new Google account (and one still waiting that
  signs in with Google again) is sent to `/welcome?s=waiting`, the end of an invitation to `/welcome?s=invited`, each
  with `&l=` for the reader's language (Keepsake takes it when the device chose none; the address carries no name).
  Once let in (the approval page or `setup-ssh.sh approve`), they get a mail, "You're in", in the language they asked
  in (kept on their account at sign-up, or when they sign in again while waiting) with a link to
  `/welcome?s=approved&l=…`; the approval page says whether it went. Someone denied is not told, and `setup-ssh.sh
  approve` refuses them as the page does (turn the account on in Authentik first).
  The few texts Authentik's pages show for Keepsake (the invitation's form, refusals, the admins' approval and
  invitation pages, the invitation message with its WhatsApp, SMS and mail links) are in English, French, German, Hindi
  and Malayalam (`authentik/texts/`), dates written out in the household's zone (`TIME_ZONE`); Authentik's own screens
  follow the browser (French and German from Authentik, else English). An invitation is made in a language (the
  admin's unless they choose another), and its link carries it (`?locale=`). Its people read "Keepsake" everywhere:
  the app's name, the tiles and the flow titles (the host `gifts.`, slugs, groups and settings keep "gifts").
- **The name people read** for what signs them in ("Home signs you in", "People and roles come from Home") is
  `KEEPSAKE_EDGE_NAME`, set to `BRAND` as on the sign-in pages (unset, Keepsake says Homeward; an older
  `KEEPSAKE_REF` ignores it). Only words change: the headers, `homerslab-v1` and the mode stay. Keepsake allows 1 to
  40 letters, digits, spaces and `. - '` and refuses to start on anything else, so a `BRAND` with `&`, `_`, `!`, `/`
  or the curly `’` needs changing first.
- **The runtime**, as the manifest asks: your user, read-only root, `/tmp` on tmpfs, no capabilities, no new
  privileges, 64 processes, 256 MB, a quarter of a CPU. No published port.
- **What leaves the box** (`KEEPSAKE_EGRESS=on`): Web Push to the browsers' push services, and "Add from a link" for
  any public shop (`KEEPSAKE_SHOP_HOSTS="*"`): the page behind a link a signed-in member pastes is read by Keepsake
  itself, https on port 443 to public addresses only, 2 MB, 10 s, 30 pages an hour each (Keepsake's ADR 0011). It
  comes from the home's address. A list of host names instead of `*` allows only those shops; `""` turns it off.
- **Guest links** (`KEEPSAKE_EDGE_GUESTS=homerslab-guests-v1`): someone outside the family opens a wish list from a
  link, from the internet too (`:8444`, NetBird's reverse proxy). Caddy keeps the promise that name stands for
  (Keepsake's `contracts/edge-paths-v1.md`): exactly the `guest_paths` pass without Authentik, every client-sent
  `X-HomersLab-*` is deleted there too, and Keepsake gets the real client address (PROXY protocol on `:8444`, no
  `trusted_proxies`, so a client's own `X-Forwarded-For` is replaced), which its limits count by. A link's token is
  256 bits and opens on two devices at most. Unset, Keepsake makes and opens no guest link (409) and the welcome page
  still works.
- **Calendar links** (`KEEPSAKE_EDGE_CALENDARS=homerslab-calendars-v1`): a member's calendar app follows
  `/api/calendar/<token>/keepsake.ics`, a guest path (exactly one segment; Caddy's matcher ignores case and repeated
  slashes, `tests/caddy/matrix.py` keeps both). The address is the key, so no log may keep it: the Caddyfile's global
  log filter writes such a request's whole uri as `-` (no site keeps an access log, but Caddy's error log writes the
  path whenever Keepsake is down): any uri that says "calendar" in any case or holds a %, since Caddy's matcher also
  decodes %-escapes and drops dot segments (`/api/%63alendar/<token>/...`); `tests/caddy/logleak.py` asks every
  spelling and reads the whole log. Unset, the path answers 404 and nothing changes at the edge.

## Building: `build.sh`

`KEEPSAKE_REF` in `.env` is a full commit SHA. `./keepsake/build.sh` fetches exactly that commit into a temporary
folder of its own (removed afterwards), checks the manifest's `guest_paths` against Caddy's list (if Keepsake changed them, it stops: change
`sites.caddy` first) and builds Keepsake's own Dockerfile as `homelab-keepsake:<KEEPSAKE_REF>`. Upgrading:
a new `KEEPSAKE_REF`, `./keepsake/build.sh`, `docker compose up -d keepsake`.

**When Keepsake's guest paths change** (the welcome page added `/welcome` and `/api/welcome`, calendar links
`/api/calendar/*/keepsake.ics`), the order matters: Keepsake first (new `KEEPSAKE_REF`, `./keepsake/build.sh`, which
passes against the pulled `sites.caddy`, `docker compose up -d keepsake`), then `./homelab configure` and Caddy. A
newer Keepsake behind the older Caddy behaves as before (its new paths stay behind Authentik); the newer Caddy in
front of an older Keepsake would open a path it doesn't serve as a guest path. To roll back: Caddy first, then
`KEEPSAKE_REF` and the container. A change to the `Caddyfile` itself (the calendar log filter) needs
`docker compose up -d --force-recreate --no-deps caddy`, not a reload: it is a single-file mount.

## Updating to guest links, calendar links and any shop

From a Keepsake before link ends (Keepsake #31): the new one changes the database when it starts (migration
`0014_link_ends`: share links end, open ones get 365 days) and has no way back, so keep a copy first.

1. Bring the checkout up to date the way your instance does (`docs/instance/README.md`; not a `git pull` on top of
   a held-back commit). If `.env` has a `KEEPSAKE_REF=` line, set it to the new pin: it wins over the default.
2. A backup, finished: `./homelab run backup && ./homelab logs backup -f` (the first returns as soon as it starts).
3. A plain copy for a fast way back (no private key needed; not encrypted, your user only; delete it once happy):

       docker compose stop keepsake
       (umask 077; docker run --rm --network none -v homelab_keepsake-data:/v:ro \
         docker.io/library/python:3.13.9-alpine3.22 tar -C /v -cf - . > backups/keepsake-before.tar)

4. `./homelab configure`, `./keepsake/build.sh` (it must say the guest paths are as Caddy has them),
   `docker compose up -d keepsake`, then `docker compose up -d --force-recreate --no-deps caddy`.
5. Check: `/welcome` signed out; a guest link on a phone on mobile data with NetBird off; a calendar link in a
   calendar app, with Caddy's log showing `/api/calendar/-/…` only; "Add from a link" with a shop abroad;
   `https://gifts.<domain>:9443/api/people` in a private window asks for a sign-in.

**Turning one off, nothing rolled back:** remove `KEEPSAKE_EDGE_GUESTS`, `KEEPSAKE_EDGE_CALENDARS` or
`KEEPSAKE_SHOP_HOSTS` from Keepsake's environment (or set the last to `""`) and `docker compose up -d keepsake`.
Guest links then answer 409, calendar links 404; Caddy needs no change.

**Rolling back:** the old Keepsake can't be trusted with the new database, so both go back.

1. Caddy first: the earlier homelab commit (reverted where your instance's checkout comes from, then updated as in
   step 1), `./homelab configure`, `docker compose up -d --force-recreate --no-deps caddy`.
2. `KEEPSAKE_REF` back to the old SHA in `.env` (its image is still local), `docker compose stop keepsake`.
3. The volume from the copy (whatever was added in Keepsake since the update is lost):

       tar -tf backups/keepsake-before.tar >/dev/null &&
       docker run --rm -i --network none -v homelab_keepsake-data:/v docker.io/library/python:3.13.9-alpine3.22 \
         sh -c 'cd /v && find . -mindepth 1 -delete && tar -xpf -' < backups/keepsake-before.tar

4. `./keepsake/build.sh`, `docker compose up -d keepsake`.

## Updating to the door for someone new (Keepsake #61)

From a Keepsake before #61 (`3cfd259` or older): the new one changes the database when it starts, in five migrations
with no way back (`0015_people_settings` to `0019_opened_week`: people's own settings, every amount stored with its
currency, the tables' checks rebuilt with every row copied, a kid's removed wishes kept, when people last came). Its
guest paths are the same, so Caddy needs nothing.

1. **The household's currency first.** If any wish has a price, or there is a group gift or a draw budget, the
   household needs a currency, a real ISO code such as CHF, EUR or USD (an admin: Household → Currency), before the
   update. Without one the new Keepsake refuses to start, says why in `docker compose logs keepsake` and changes
   nothing: set it in the old one, then start the new one again.
2. Steps 1 to 3 above: the checkout and `KEEPSAKE_REF`, a finished backup, the plain copy (Keepsake stopped).
3. `./keepsake/build.sh` (the guest paths as Caddy has them), `docker compose up -d keepsake`; once Keepsake opens, stop it
   again (`docker compose stop keepsake`) and take a second copy the same way, into `backups/keepsake-after.tar`. Best
   while nobody uses it: a write in between changes the counts.
4. **The counts**: every table, child tables included, has as many rows as before; only `__drizzle_migrations` has
   five more (the migrations add no table and remove none):

       counts='import sqlite3
       c = sqlite3.connect("/c/keepsake.sqlite")
       for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type = ? ORDER BY name", ("table",)):
           print(t, c.execute(f"SELECT count(*) FROM [{t}]").fetchone()[0])'
       for f in before after; do
         docker run --rm -i --network none docker.io/library/python:3.13.9-alpine3.22 \
           sh -c 'mkdir /c && tar -xf - -C /c && python3 -c "$0"' "$counts" \
           < backups/keepsake-$f.tar > backups/keepsake-$f.counts
       done
       diff backups/keepsake-before.counts backups/keepsake-after.counts

5. `docker compose up -d keepsake`. Check: `/welcome` signed out shows "New in the family?", with Sign in with
   Google when Google is set up, else the line about asking for an invitation.

Keep both copies until the next update is healthy. **Rolling back** is steps 2 to 4 of the rolling back above, with
`backups/keepsake-before.tar` (Caddy has nothing to roll back).

## The keys: `setup.sh keys`

Two keys, as files in `keepsake/keys/` (0700; each file 0600; not in git), mounted read-only at `/keys`:

| File | What | Lost |
|---|---|---|
| `sealing.key` | seals each draw's pairs (32 random bytes) | the draws made so far can't be opened: draw again |
| `vapid.key` | Web Push (a P-256 private key) | every device subscribes again |

`./keepsake/setup.sh keys` makes them once and never replaces one; `status` checks them without showing them.

**Never in the same backup as the data** (Keepsake's ADR 0004: a copy of both opens every draw). `backup.sh` takes
Keepsake's database (volume `keepsake-data`) and not `keepsake/` (`tests/unit/test_extended_family.py` holds it to
that); `.env` doesn't hold them either. Their copy lives in your password manager: once, from a terminal on the box,
`cat keepsake/keys/sealing.key` and `cat keepsake/keys/vapid.key` into two secure notes. To restore: put them back
into `keepsake/keys/` (0600, your user), then `docker compose up -d keepsake`.

## Commands

    ./keepsake/build.sh [--force]    the image
    ./keepsake/setup.sh keys         make the keys (once)
    ./keepsake/setup.sh status       the keys there and well-formed ("ok" last)
    ./keepsake/setup.sh admins       Keepsake's admins
