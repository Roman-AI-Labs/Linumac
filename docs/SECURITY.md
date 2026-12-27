# Security Model

Linumac runs local tools and talks to build hosts you configure. The security
boundaries below are implemented in the codebase.

## Network exposure

- **Loopback by default:** `linumac serve` binds `127.0.0.1:4310`.
- **LAN mode is explicit:** `--host 0.0.0.0` (or a LAN IP) is required to expose
  the daemon. It is still token-authenticated. The CLI and UI warn that plain
  HTTP on a LAN is not encrypted.
- **TLS optional:** `--cert cert.pem --key key.pem` enables HTTPS/WSS and sets
  the session cookie `Secure`.
- **PWA note:** service workers require a secure context. Localhost qualifies;
  plain LAN HTTP does not (install is disabled there).

## Authentication and authorization

- A random 256-bit per-run token is generated on startup (`secrets.token_urlsafe`).
- Browser bootstrap: `GET /?token=<token>` sets an `HttpOnly; SameSite=Strict`
  session cookie containing an HMAC-derived value (not the raw token), then
  redirects to `/` so the token is stripped from the URL/history.
- CLI/API clients send `Authorization: Bearer <token>`.
- WebSocket clients authenticate with the session cookie or `?token=`; browser
  `Origin` is checked against the request `Host` (and localhost aliases).
- State-changing API requests with an `Origin` header are rejected unless the
  origin matches the daemon host.
- Tokens are redacted from access logs; logs also redact common secret patterns
  (Bearer tokens, GitHub tokens, private keys, `token=`, `password=`, etc.).
- LAN export links use a per-artifact derived token
  (`HMAC(token, "export:<build_id>")`) and only serve that artifact while the
  daemon is running.
- The daemon state file `.linumac/daemon.json` (port/token/pid) is written with
  mode `0600` and removed on clean shutdown.

## Filesystem jail

- Every file API path is resolved with `Path.resolve()` and must stay inside the
  active project root. `..` traversal and absolute paths outside the root are
  rejected (`403`).
- Symlink escapes are rejected for read/write operations. Delete/rename resolve
  the parent directory inside the jail without following a final symlink, so a
  symlink itself can be removed but its target cannot be touched.
- Static web files are confined to the `web/` directory.
- Upload/write size and read limits apply (JSON body capped at 64 MiB, file read
  capped at 8 MiB, search skips files larger than 1 MiB and binary files).
- Hidden/generated directories (`.git`, `.linumac`, `DerivedData`, `.build`,
  `node_modules`, etc.) are excluded from tree/search/watcher traversal.

## Command execution

- Subprocesses use argv lists; user input is never passed through `shell=True`
  locally.
- Remote SSH commands shell-quote paths and arguments with `shlex.quote`.
- `ssh` runs with `BatchMode=yes` (no password prompting in the daemon) and
  strict host-key checking by default (`StrictHostKeyChecking=yes`).
- Builds run in their own process group; cancellation sends `SIGTERM` then
  `SIGKILL` to the group.
- Git operations use argv lists (`git add -- <paths>`, etc.).

## Secrets

- SSH keys are referenced by path (`~/.ssh/...`), never copied into projects or
  synced to build hosts.
- Apple credentials/signing assets stay on the Mac keychain or in GitHub Actions
  secrets; Linumac config contains only references (team id, export method,
  profile/cert paths for experimental local signing).
- Optional local signing cert/profile paths are expected to be outside the
  project and mode `0600`.
- GitHub tokens come from `GITHUB_TOKEN`/`GH_TOKEN` or
  `~/.config/linumac/secrets.json` (user-only file).
- Log redaction covers common token/password/private-key patterns; do not rely
  on it as the only protection for secrets echoed by custom tooling.

## Artifacts

- Stored under `.linumac/builds/<id>/` (gitignored), with sha256 and size
  recorded in `builds/index.json`.
- Served only through authenticated endpoints (`/api/builds/<id>/artifact`) or
  a tokenized `/export/<id>?token=...` link.
- Build pruning removes old build directories and index entries.

## Plugins

Plugins in `~/.config/linumac/plugins/*.py` are trusted local code running with
your privileges. Loading is opt-in by placing files there; there is no sandbox.
Do not install plugins from untrusted sources.

## Privacy

- No telemetry and no analytics.
- Network calls happen only to configured backends (SSH Mac, GitHub API) and to
  XcodeGen's pinned release URL if a Mac backend lacks `xcodegen`.
- GitHub Actions workflows are dispatched only when you trigger a build.

## Reporting

Report suspected vulnerabilities privately to the project maintainers. Include
the Linumac version, platform (Linux/Termux/proot), reproduction steps, and
whether LAN mode or plugins were involved. Do not include real tokens or signing
credentials in reports.
