# memos/

Memos (notes.<domain>, RUNBOOK.md 7f). Two parts: our build of it, and its settings.

## The build: `build.sh` + `sso-admin.patch`

Upstream Memos lets admins sign in with a password even when password sign-in is off, lets the
first password sign-up become admin, and never makes an SSO user an admin. That would leave one
login on the internet without Authentik and its second step. `sso-admin.patch` changes that:

- password auth off → no password sign-in for anyone (admins too) and no first-user password sign-up;
- `MEMOS_SSO_ADMIN_GROUP` (compose: `authentik Admins`) → members of that group in the `groups`
  claim are ADMIN, everyone else USER, re-checked at every SSO sign-in; the last admin is never demoted
  (Memos' own guard since 26.x): out of the group, their sign-in is refused. Unset: upstream behaviour;
- web: a fresh instance with password auth off shows the identity provider's button instead of the
  "create admin account" password form; the first SSO sign-in ends the setup;
- tests for both (`server/api/test/sso_admin_group_test.go`).

`./memos/build.sh` clones upstream's tag `$MEMOS_TAG` (`v$MEMOS_TAG` for 0.x) to `~/src/memos`, applies the patch, runs
upstream's tests for the touched packages, builds the web frontend and the image with upstream's
own Dockerfile: `homelab-memos:<MEMOS_TAG>-sso` (compose never pulls it). To upgrade: set MEMOS_TAG
in `.env`, `./memos/build.sh`, `docker compose up -d memos`. If the patch no longer applies, the
build stops and the running image stays; refresh it in `~/src/memos` and save it with
`git add -N server/api/test/sso_admin_group_test.go && git diff -- . ':(exclude)server/frontend/dist' > ~/homelab/memos/sso-admin.patch`.

## Settings: the declarative configuration

Since 26.10, Memos applies a configuration directory (`/etc/memos/config`) at every start and locks what it
declares in its UI; the compose command writes `config.json.in` there with Authentik's URL filled in
(`MEMOS_AUTH`). The client secret and the button's name are `${env:MEMOS_OIDC_CLIENT_SECRET}` and
`${env:MEMOS_BRAND}` in the file, so no secret is in this folder or on a disk.

- identity provider `authentik` (the uid of the 0.x one, so existing sign-ins stay linked);
- `GENERAL`: no password sign-in or sign-up (Authentik only; SSO users are created on first sign-in),
  usernames fixed, weeks start on Monday;
- `ACCESS`: private instance, nothing visible without signing in;
- `AI`: no AI providers.

Changes need `docker compose up -d --force-recreate memos`.
