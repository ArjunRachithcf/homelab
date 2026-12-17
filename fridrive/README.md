# FriDrive on this box (component `fridrive`, opt-in)

[FriDrive](https://github.com/ArjunRachithcf/fridrive) keeps one Library per person across their devices:
encrypted Copies in Stores, versions, duplicates removed. Here the box joins **the admin's own Library** as one
more Device and keeps a Store on the second disk. One Agent (`fridrive-agent`), ADMIN_USER's, as a systemd user
service; `fri` talks to it over its local socket. Other people's Libraries come later (FriDrive v1, sharing in 1.1).

FriDrive is pre-v1: its protocol and Catalog format still change. Until they settle, `FRIDRIVE_REF` stays pinned
and is moved on only on purpose, together with the other Devices' `fri`.

## Setup: `./fridrive-wizard.sh` (`--check` for the checks alone)

1. **build**: `fridrive/build.sh` builds `FRIDRIVE_REF` (a full commit SHA) in Rust's container, `cargo build
   --locked`, and installs `fri` and `fridrive-agent` side by side in `~/.local/bin`.
2. **host**: `ansible-playbook -K ansible/site.yml --tags fridrive` (`ansible/roles/fridrive`): ADMIN_USER lingers,
   so the Agent runs with nobody signed in; a drop-in sets `FRIDRIVE_LINKS=direct` (no relays, no address lookup:
   peers over NetBird only); `FRIDRIVE_STORE_DIR` is made, ADMIN_USER's, 0700.
3. **service**: `fri service install` writes and starts `~/.config/systemd/user/fridrive-agent.service`. The
   drop-in sits beside it in `fridrive-agent.service.d/homelab.conf`, so a reinstall by `fri` keeps it.
4. **join**: `fri invite` on your laptop, `fri join <ticket>` here, `fri approve <code>` on the laptop. In a
   terminal only: the ticket and code never go through the setup app or the MCP server. The box never runs
   `fri init`, so no recovery phrase is ever shown, typed or stored here.
5. **store**: `fri store add FRIDRIVE_STORE_DIR`. A second disk, so not `--same-disk`.
6. **netbird**: an Access Control policy between your devices and this box for the Agent's UDP port. The port is
   picked at the Agent's first start and kept in `~/.local/share/fridrive/port`; FriDrive can't fix it yet.
   Nothing public; the LAN zone doesn't let it in.

## Backups

- `backup.sh` leaves FriDrive alone: the Store's packs are already encrypted Copies, and other Devices and Stores
  hold the same Library.
- The Agent's own state (`~/.local/share/fridrive`) is not backed up either, until FriDrive says restoring it is
  safe. A lost box joins again from another Device (ADR 0010: a rolled-back Device stops and joins again).
- The recovery phrase never goes into `.env`, logs or backups.

## Not yet

- Health in the heartbeat and console: `fri status` has no machine-readable form yet.
- S3/NAS Stores, so devices outside the mesh can use this box; a self-hosted relay.
- Paperless as a FriDrive Source (roadmap 8): per-person API tokens; Paperless never counts as a Copy.
