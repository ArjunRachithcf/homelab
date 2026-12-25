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
  Keepsake's look, a word on what it is and a "Sign in" button. `/welcome` and `/api/welcome` (the page's public
  settings: the button's address only, no household data) are guest paths. The button is `KEEPSAKE_SIGN_IN_URL`
  (`/outpost.goauthentik.io/start?rd=/`: the outpost's own start, on Gifts' origin, back to Gifts' home after the
  sign-in); unset, the page shows no button. Every other path, the API and deep links (`/wishes/…`) included, still
  goes to Authentik and comes back to where it was.
- **The first admin** is whoever Authentik calls admin: no setup link in HomersLab mode.
- **Authentik's addresses** (read once `KEEPSAKE_REF` is a commit that has them; an older one ignores them):
  `KEEPSAKE_SIGN_OUT_URL` is the brand's invalidation flow (`/flows/-/default/invalidation/` on `auth.`), which ends
  the Authentik session and so every outpost session, Gifts' too (`/outpost.goauthentik.io/sign_out` would end Gifts'
  cookie only); `KEEPSAKE_INVITE_URL` is the admins' "Invite someone to Gifts" (flow `extended-family-invite-create`).
- **The name people read** for what signs them in ("Home signs you in", "People and roles come from Home") is
  `KEEPSAKE_EDGE_NAME`, set to `BRAND` as on the sign-in pages (unset, Keepsake says Homeward; an older
  `KEEPSAKE_REF` ignores it). Only words change: the headers, `homerslab-v1` and the mode stay. Keepsake allows 1 to
  40 letters, digits, spaces and `. - '` and refuses to start on anything else, so a `BRAND` with `&`, `_`, `!`, `/`
  or the curly `’` needs changing first.
- **The runtime**, as the manifest asks: your user, read-only root, `/tmp` on tmpfs, no capabilities, no new
  privileges, 64 processes, 256 MB, a quarter of a CPU. No published port. Web Push on, "Add from a link" off (no shop listed).

## Building: `build.sh`

`KEEPSAKE_REF` in `.env` is a full commit SHA. `./keepsake/build.sh` fetches exactly that commit into a temporary
folder of its own (removed afterwards), checks the manifest's `guest_paths` against Caddy's list (if Keepsake changed them, it stops: change
`sites.caddy` first) and builds Keepsake's own Dockerfile as `homelab-keepsake:<KEEPSAKE_REF>`. Upgrading:
a new `KEEPSAKE_REF`, `./keepsake/build.sh`, `docker compose up -d keepsake`.

**When Keepsake's guest paths change** (the welcome page added `/welcome` and `/api/welcome`), the order matters:
Keepsake first (new `KEEPSAKE_REF`, `./keepsake/build.sh`, which passes against the pulled `sites.caddy`,
`docker compose up -d keepsake`), then `./homelab configure` and Caddy's reload. A newer Keepsake behind the older
Caddy behaves as before (its new paths stay behind Authentik); the newer Caddy in front of an older Keepsake would
open a path it doesn't serve as a guest path. To roll back: Caddy first, then `KEEPSAKE_REF` and the container.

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
