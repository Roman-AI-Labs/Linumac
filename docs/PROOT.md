# Termux + proot on Android

Linumac runs inside a normal Linux userland or a proot-distro rootfs. The
design accounts for proot's constraints: no KVM, no systemd, no USB device
access, ptrace syscall overhead, and Android's background process killer.

## Bootstrap

Inside Termux (not inside the proot distro):

```sh
./scripts/proot-bootstrap.sh
# or preview/execute from Linumac:
linumac proot init
linumac proot init --execute   # only runs when Termux is detected
linumac proot init --write-launcher --distro ubuntu
```

The bootstrap:

1. Installs `proot-distro`, `termux-api`, `git`, `openssh`, `rsync`, `curl` in Termux.
2. Installs a distro (`ubuntu` by default; `--distro debian` works too).
3. Installs `python3`, `git`, `openssh-client`, `rsync`, `curl`,
   `ca-certificates` inside the distro, plus best-effort libimobiledevice tools.
4. Writes `~/bin/linumac` in Termux, which acquires `termux-wake-lock` before
   `linumac serve` and releases it on exit.

Then, inside the distro home (not Android shared storage):

```sh
proot-distro login ubuntu
cd ~ && git clone <linumac-repo> linumac && cd linumac
./scripts/install.sh
```

`scripts/install.sh` creates `~/.local/bin/linumac` (a thin launcher using the
repo's `src/`); no root and no pip network access are needed. Add
`~/.local/bin` to `PATH` inside the distro.

## Running

```sh
export LINUMAC_PROJECT=~/MyApp
~/bin/linumac serve --port 4310
```

Open the printed tokenized URL (`http://127.0.0.1:4310/?token=...`) in the
phone browser. `http://127.0.0.1` / `localhost` is a secure context, so the PWA
can be installed to the home screen and its service worker can cache the shell.
Plain LAN IP HTTP (`http://192.168.x.x`) is not a secure context; PWA install is
disabled there (use `--cert/--key` for TLS if needed).

## Performance adaptations

- Daemon, CLI, and tests are Python 3 stdlib only — no pip dependencies at
  runtime, no Electron, no Docker, no systemd.
- Web IDE is a prebuilt static bundle with no runtime bundler.
- File watcher uses Linux `inotify` when available and automatically falls back
  to polling (2 s default, configurable with `--watcher-interval`). Android
  shared storage (`fuse`/`sdcardfs`) triggers polling.
- Terminal uses a PTY (`pty.openpty`) and falls back to pipe-backed shell I/O if
  allocation fails.
- Builds happen remotely (SSH Mac or CI), keeping phone CPU/battery to editing
  and log streaming.
- Build artifacts live in `.linumac/builds/` with `prune_keep` (default 10).

## Known proot caveats

- **No USB access:** `usbmuxd` cannot see a cabled iPhone from inside proot
  without root. Use `remote-mac` or LAN sideload export.
- **No systemd:** start `linumac serve` manually, from a Termux:Boot script, or
  via the wake-lock launcher.
- **Background killing:** Android may kill Termux; the wake lock reduces this,
  builds run remotely and survive locally, the daemon persists state on disk,
  marks orphaned builds `interrupted` on restart, and the PWA reconnects its
  WebSocket with backoff.
- **inotify/PTY quirks:** some devices restrict inotify or PTY; Linumac falls
  back to polling and pipe-backed terminals and reports what it chose in
  `linumac doctor` and `/api/state`.
- **Storage:** keep projects in the proot home for inotify/performance; shared
  storage works but is slower and uses polling.
- **Networking:** the daemon binds `127.0.0.1` by default. For phone→PC or
  PC→phone LAN access use `--host 0.0.0.0` with the token (and optional TLS);
  the UI warns when plain HTTP is exposed on the LAN.
- **SSH:** install `openssh-client` inside the distro and copy/authorize your
  key; strict host-key checking is on by default, so add the Mac host key to
  `known_hosts` (or set `strict_host_key = false` for that backend).

## Troubleshooting

| Symptom | Check |
|---|---|
| `linumac: command not found` | Add `~/.local/bin` to `PATH`; rerun `scripts/install.sh`. |
| Daemon exits when screen locks | Use the Termux wake-lock launcher; allow Termux battery optimization exemption. |
| Changes not appearing in file tree | Watcher may be polling; wait 2 s or lower `--watcher-interval`; `linumac doctor` shows `Project filesystem` and watcher choice. |
| Terminal shows no output | Try a new terminal session; check `doctor` and daemon logs for PTY fallback messages. |
| PWA won't install | Must be served from `localhost`/`127.0.0.1` or HTTPS. |
| SSH build can't find `rsync` | Linumac automatically falls back to `tar` over SSH. |
