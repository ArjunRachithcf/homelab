# Philobiblos (component philobiblos)

[Philobiblos](https://github.com/ArjunRachithcf/philobiblos) is the family's reading plan at `philobiblos.<domain>`:
what to read next, and the month's book order within the family's budget. This homelab runs its published image,
pinned by digest (`ghcr.io/arjunrachithcf/philobiblos:0.1.0@sha256:ba18db3b…`, amd64 and arm64, with GitHub's build
attestation); nothing is built here. It is opt-in (only when `COMPONENTS` lists it) and **NetBird only** for now: no
`:8444` site, no NetBird reverse-proxy service.

## How it runs

- **HomersLab mode, Caddy as its edge**, as for Keepsake (`caddy/components/philobiblos/sites.caddy`). Philobiblos
  believes `X-HomersLab-Person`, `-Name` and `-Role` only from Caddy's fixed address
  (`PHILOBIBLOS_TRUSTED_PROXY=172.21.1.11`), and only because Caddy keeps the promise
  `PHILOBIBLOS_EDGE_IDENTITY=homerslab-v1` names:
  - every `X-HomersLab-*` header a client sends is deleted first, on every path; there is no path without Authentik;
  - forward-auth through the embedded outpost (`authentik/philobiblos.yaml`: family and authentik Admins, never kids: Philobiblos is for adults);
  - then Caddy sets the person (Authentik's stable uid, never the username), the name and the role (`admin` for
    `authentik Admins`, `kid` for `kids`, else `adult`; whole group names only).
- **The name** is percent-encoded UTF-8, as Philobiblos reads it (a raw byte above 127 would make the person
  "Someone"). Caddy can't encode a header, so the provider has one more scope mapping ("Philobiblos: the name,
  percent-encoded") that has the outpost send `X-Authentik-Name-Encoded`; Caddy copies that into `X-HomersLab-Name`.
  A name change shows after the person's next sign-in to Philobiblos's outpost session.
- **The first admin** is whoever Authentik calls admin: no setup link in HomersLab mode.
- **The runtime**, as Philobiblos's own compose: your user, read-only root, `/tmp` on tmpfs, no capabilities, no new
  privileges, 512 MB and half a CPU (the manifest's). No published port. Egress on (Open Library, covers, an enabled
  bookshop's prices, Web Push); AI on the stack's Ollama (`OLLAMA_URL`, component local-ai), no Anthropic key.
- **The media worker** (`philobiblos-worker`, Philobiblos's ADR 0009) decodes shared images, covers and invoice PDFs:
  the same image, no network at all, its own user (61000) in your group, the worker as PID 1, 768 MB, 64 processes.
  It shares only the volume `philobiblos-work` with the server: `in/` read-only, `out/` its own (the server makes them
  at its start, `in/` 0750 and `out/` 3770). `./philobiblos/setup.sh media` hands it a test image.
- **Mail**: none yet. No mailbox (IMAP) and no SMTP, so the bookshop's mails (orders, invoices) aren't read.

## Limits of Philobiblos 0.1.0 under this edge

- **Anyone but an admin waits.** In HomersLab mode a person the edge sends for the first time waits for an admin,
  and approving them needs a recent sign-in, which Philobiblos asks the edge for (`X-HomersLab-Auth-Time`,
  homeward#253) and 0.1.0 never reads: under HomersLab every such change is refused. So for now only `authentik
  Admins` use it; family members see "waiting". Kids aren't let in at all (Authentik refuses them; Philobiblos would only say "not allowed").
  The same rule refuses, under HomersLab: enabling a bookshop connector, a new notification key, the mail-domain rule.
- **No verified address** (`homerslab-v2`'s `X-HomersLab-Email`): Authentik doesn't tell Caddy whether an address was
  verified, so Caddy promises v1 only and the mail-domain rule isn't offered.
- **No phone share**: an iOS Shortcut's share token (`Authorization: Bearer …`) goes through Authentik like everything
  else and is sent to its sign-in.

## The key: `setup.sh keys`

One key, a file in `philobiblos/keys/` (0700; the file 0600; not in git), mounted read-only at `/keys`:

| File | What | Lost |
|---|---|---|
| `sealing.key` | seals the delivery address, the bookshop's address and the push keys (32 random bytes, base64) | those can't be opened: enter the addresses again, every device subscribes again |

`./philobiblos/setup.sh keys` makes it once and never replaces it; `status` checks it without showing it.

**Never in the same backup as the data** (Philobiblos's docs/security.md). `backup.sh` takes Philobiblos's database,
covers and shares' files (volume `philobiblos-data`) and not `philobiblos/` (`tests/unit/test_philobiblos.py` holds it
to that); `.env` doesn't hold it either. Its copy lives in your password manager: once, from a terminal on the box,
`cat philobiblos/keys/sealing.key` into a secure note. To restore: put it back into `philobiblos/keys/` (0600, your
user), then `docker compose up -d philobiblos`.

## Upgrading

A new release: its image and digest in `docker-compose.yml` (both services), read its CHANGELOG and
`contracts/homerslab-app.yaml` (the edge's contract, the worker's), then `docker compose up -d philobiblos
philobiblos-worker`.

## Commands

    ./philobiblos/setup.sh keys      make the key (once)
    ./philobiblos/setup.sh status    the key there and well-formed ("ok" last)
    ./philobiblos/setup.sh media     the media worker takes a job and gives it back
