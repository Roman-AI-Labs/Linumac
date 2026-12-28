<p align="center">
  <img src="web/icon.svg" width="88" height="88" alt="Linumac icon">
</p>

<h1 align="center">Linumac</h1>

<p align="center">
  <strong>Build and sign iPhone apps from Linux or Termux/PRoot — with a browser IDE that works on your phone.</strong>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue">
  <img alt="Runtime dependencies: none" src="https://img.shields.io/badge/runtime%20deps-stdlib%20only-brightgreen">
  <img alt="Platforms: Linux, Termux, proot" src="https://img.shields.io/badge/platform-Linux%20%7C%20Termux%20%7C%20proot-blueviolet">
  <img alt="Build backends: SSH Mac, GitHub Actions" src="https://img.shields.io/badge/backends-SSH%20Mac%20%7C%20GitHub%20Actions-orange">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green">
</p>

## What Is Linumac?

**Linumac** (*Linux + Mac*) is a portable workbench for building iPhone apps without running **Xcode** (Apple's IDE and build toolchain) on your local machine. It runs on Linux or inside **PRoot** (a rootless Linux userland on Android via Termux) and edits standard Xcode-compatible projects, including **SwiftUI** apps (Apple's declarative UI framework). The actual compile and signing step is delegated to a build backend: an **SSH build host** (a Mac you control), **GitHub Actions** (hosted macOS runners), or an experimental local **cross-compilation** backend that uses an iOS SDK you supply. A Python CLI, a local **daemon** (a background server that runs the build queue and web IDE), and a mobile-first **PWA** (an installable web app) tie editing, terminal, git, builds, logs, and devices together.

No Apple SDK bits are bundled or downloaded. Projects use standard Xcode layouts with XcodeGen `project.yml` as the source of truth, so the same repository builds on a Mac, in CI, or through Linumac.

## What You Get

- **Phone-friendly workbench.** Stdlib-only Python daemon and CLI plus a prebuilt static PWA; no Electron, Docker, systemd, or runtime bundler.
- **Split-plane builds.** Edit and orchestrate locally, then compile and sign on an SSH Mac, in GitHub Actions, or with the experimental local backend.
- **Live build feedback.** Streamed logs over WebSocket, parsed `file:line:col: error|warning` diagnostics, cancellation, and artifact history with SHA-256 and pruning.
- **Real device workflows.** USB install/launch/syslog via libimobiledevice on Linux, `devicectl` through a Mac, or tokenized LAN QR export for sideloading.
- **Tiered language intelligence.** Syntax highlighting always works offline, local `sourcekit-lsp` serves Swift packages, and remote iOS LSP is proxied over SSH from a Mac.
- **Honest capability reporting.** Every backend and device provider declares what it supports; `linumac doctor` and the web UI show what is actually available.
- **Secure by default.** Loopback-only daemon, per-run token, HttpOnly/SameSite=Strict cookie bootstrap, Origin checks, and a path-jailed file API.
- **Built for PRoot.** inotify with polling fallback, PTY with pipe fallback, wake-lock launcher, restart recovery, and automatic PWA reconnection.

## How It Works

```mermaid
flowchart LR
  subgraph Local["Authoring plane — Linux PC or Termux/PRoot phone"]
    PWA["Browser / installed PWA"] <-->|"HTTP + WS · 127.0.0.1:4310"| D["linumacd daemon<br/>files · terminal · build queue · LSP · devices"]
    CLI["linumac CLI"] --> D
  end

  subgraph Remote["Compile / sign plane"]
    MAC["SSH Mac<br/>xcodegen → xcodebuild"]
    CI["GitHub Actions<br/>workflow_dispatch"]
    LOCAL["Local cross-compile (experimental)<br/>your iOS SDK + zsign/ldid"]
  end

  D --> MAC
  D --> CI
  D --> LOCAL
  MAC --> IPA["Signed .ipa"]
  CI --> IPA
  LOCAL --> IPA
  IPA --> USB["USB device (Linux PC)<br/>libimobiledevice"]
  IPA --> QR["LAN QR → sideloading app"]
  IPA --> RMAC["Remote Mac device<br/>devicectl"]
```

The authoring plane never needs Apple SDKs. It edits files, runs a terminal and git, queues builds, and streams logs. A backend performs the compile/sign step and returns an `.ipa`; artifacts live under `.linumac/builds/<id>/` with SHA-256 and size recorded in `builds/index.json`, and old builds are pruned to `prune_keep` (default 10). The CLI uses a running daemon when `.linumac/daemon.json` exists and falls back to running the build locally.

## Quick Start

**Prerequisites:** **Python 3.10+** (3.12 tested); no pip dependencies are required at runtime. For an **SSH Mac** backend you need macOS with Xcode, SSH key authentication, and the Mac's host key in `known_hosts` (strict host key checking is on by default). For **GitHub Actions** you need a GitHub repo and either an authenticated `gh` CLI or a token.

```sh
# 1. Install a user-level launcher (no root needed)
./scripts/install.sh
export PATH="$HOME/.local/bin:$PATH"

# 2. Scaffold an Xcode-compatible SwiftUI project
linumac init ~/MyApp --template swiftui-app \
  --name MyApp --bundle-id com.example.myapp --team-id ABCDE12345

# 3. Configure a build backend (SSH Mac shown; github-actions also supported)
linumac -C ~/MyApp backend add mac --type ssh-mac \
  --host mac.local --user builder \
  --identity ~/.ssh/linumac_ed25519 \
  --remote-dir ~/linumac/MyApp --team-id ABCDE12345

# 4. Check what is available in your environment
linumac -C ~/MyApp doctor

# 5. Start the daemon + web IDE (prints tokenized URL and QR code)
linumac -C ~/MyApp serve --port 4310
```

Open the printed `http://127.0.0.1:4310/?token=...` URL in a browser. `localhost` is a secure context, so the PWA can be installed to the home screen; its cached app shell loads without internet access. `serve` runs in the foreground; run build/device commands from another terminal (they discover the daemon through `.linumac/daemon.json`):

```sh
linumac -C ~/MyApp build
linumac -C ~/MyApp devices
linumac -C ~/MyApp run --device <UDID>
linumac -C ~/MyApp export-ipa <build-id>
```

Other project templates: `uikit-app`, `swift-package`, and `empty` (also a directory path). To adopt an existing `.xcodeproj`, `project.yml`, or `Package.swift` project, run `linumac import <dir>`.

## Phone and Termux Setup

Inside **Termux** (not inside the proot distro), from a Linumac checkout:

```sh
./scripts/proot-bootstrap.sh
```

The bootstrap installs `proot-distro`, `termux-api`, `git`, `openssh`, `rsync`, and `curl` in Termux, installs an Ubuntu distro (override with `LINUMAC_DISTRO`), installs Python and SSH tools inside it, and writes a `~/bin/linumac` wake-lock launcher that runs `linumac serve` in the distro. Then clone Linumac inside the proot distro home (not Android shared storage) and install the launcher there:

```sh
proot-distro login ubuntu
git clone https://github.com/Roman-AI-Labs/Linumac.git ~/linumac
cd ~/linumac && ./scripts/install.sh
export PATH="$HOME/.local/bin:$PATH"
linumac -C ~/MyApp serve --port 4310
```

From an installed Linumac, `linumac proot init` prints the bootstrap script, `linumac proot init --execute` runs it only when Termux is detected, and `--write-launcher --distro ubuntu` writes a wake-lock launcher script to `~/.config/linumac/linumac-termux-launcher.sh`. See [docs/PROOT.md](docs/PROOT.md) for wake locks, storage, networking, and proot caveats.

## Common Workflows

**Build and run on a USB-connected iPhone from Linux**

```sh
sudo apt install usbmuxd libimobiledevice6 libimobiledevice-utils ideviceinstaller
./scripts/install.sh --udev          # installs udev rules; replug the iPhone
linumac -C ~/MyApp devices
linumac -C ~/MyApp run --device <UDID>
linumac -C ~/MyApp logs --device <UDID>
```

Trust the computer on the iPhone. On Termux/PRoot, USB devices are not visible; use a remote Mac or LAN export instead.

**Build without a Mac using GitHub Actions**

```sh
linumac -C ~/MyApp backend add gh --type github-actions \
  --repo owner/MyApp --workflow ios.yml
```

Generate the workflow from **Settings → Backends → Generate workflow** in the web IDE (or `POST /api/backends/gh/workflow`), then add the signing secrets expected by the generated workflow: `BUILD_CERTIFICATE_BASE64`, `P12_PASSWORD`, `PROVISIONING_PROFILE_BASE64`, `PROVISIONING_PROFILE_UUID`, `TEAM_ID`, and `KEYCHAIN_PASSWORD`. The backend triggers `workflow_dispatch`, polls the run, fetches logs and diagnostics, and downloads the `ios-ipa` artifact.

**Edit from the phone and sideload an IPA**

```sh
# Expose the daemon on the LAN so the iPhone can download the artifact
linumac -C ~/MyApp serve --port 4310 --host 0.0.0.0
linumac -C ~/MyApp export-ipa <build-id>
# Or serve one .ipa file from a temporary server on port 4311
linumac -C ~/MyApp export-ipa path/to/App.ipa
```

Open the printed tokenized URL on the phone to install the PWA (localhost is a secure context; plain LAN HTTP is not), then scan the export QR code on the iPhone to download the `.ipa` into your sideloading app (AltStore, SideStore, or similar; sideloading means installing an app outside the App Store). Plain LAN HTTP is not encrypted; use `--cert`/`--key` with `serve` for TLS if needed. With a loopback-only daemon, `export-ipa <build-id>` returns a `127.0.0.1` URL that another device cannot reach.

**Connect an editor over LSP**

```sh
linumac -C ~/MyApp lsp --remote --backend mac   # sourcekit-lsp over SSH to the Mac
linumac -C ~/MyApp lsp                          # local sourcekit-lsp, or remote fallback
```

## CLI Reference

Global option: `-C, --project DIR` selects the project directory (default: current directory). `--version` prints the version.

| Command | What it does |
| --- | --- |
| `linumac init <dir> [--template swiftui-app\|uikit-app\|swift-package\|empty]` | Scaffold a project; options: `--name`, `--bundle-id`, `--deployment-target` (default `16.0`), `--team-id`, `--force`. |
| `linumac import <dir> [--force]` | Add a minimal `Linumac.toml` to an existing `.xcodeproj`, `project.yml`, or `Package.swift` project. |
| `linumac serve [--port 4310] [--host 127.0.0.1] [--token TOKEN] [--cert CERT --key KEY]` | Start `linumacd`; prints tokenized IDE URL and QR. Also `--no-watcher`, `--watcher-mode auto\|poll\|inotify`, `--watcher-interval 2.0`, `--no-qr`. |
| `linumac doctor [--json] [--no-probe]` | Report OS/proot/Termux, tools, resources, backends, and device providers. |
| `linumac backend add\|list\|test\|remove` | Manage backends in `Linumac.toml`; `add` takes `--type` plus type-specific flags, `test` supports `--json`. |
| `linumac build [--backend ID] [--config Debug\|Release] [--scheme NAME] [--extra FLAG] [--timeout SECONDS]` | Build via a running daemon or locally; stream logs and store the artifact. Also `--daemon-url URL --token TOKEN`. |
| `linumac run [--device UDID] [--bundle-id ID]` | Build, install, and launch on a device (also accepts build flags). |
| `linumac devices [--watch] [--json]` | List connected devices and provider capabilities. |
| `linumac logs [--device UDID]` | Stream device syslog. |
| `linumac export-ipa <build-id\|file.ipa> [--port 4311]` | Print a LAN download URL + QR; uses the daemon or a temporary server (`--host`, `--base-host`, `--base-url`, `--json`, `--no-wait`). |
| `linumac proot init [--execute] [--write-launcher] [--distro ubuntu] [--json]` | Print or run Termux/proot bootstrap instructions and optionally write a wake-lock launcher. |
| `linumac lsp [--remote] [--backend ID]` | Run a stdio LSP session for Neovim, Helix, VS Code, or other editors. |

**Project model:** a Linumac project is a normal Xcode-compatible repository plus `Linumac.toml`:

```toml
[project]
name = "MyApp"
bundle_id = "com.example.myapp"
template = "swiftui-app"
deployment_target = "16.0"
scheme = "MyApp"

[build]
backend = "mac-mini"          # default backend id
configuration = "Debug"       # Debug | Release
prune_keep = 10               # keep last N finished builds

[backends.mac-mini]
type = "ssh-mac"
host = "mac.local"
user = "builder"
identity = "~/.ssh/linumac_ed25519"   # reference only; never copied
remote_dir = "~/linumac/MyApp"
team_id = "ABCDE12345"
export_method = "development"         # development | ad-hoc | app-store-connect

[backends.gh]
type = "github-actions"
repo = "owner/MyApp"
workflow = "ios.yml"
artifact_name = "ios-ipa"

[ui]
theme = "dark"
```

Config precedence: CLI flags > project `Linumac.toml` > user `~/.config/linumac/config.toml` > defaults. Environment variables include `LINUMAC_CONFIG_DIR`, `LINUMAC_STATE_DIR`, `LINUMAC_HOME`, and `LINUMAC_TOKEN` (for daemon build auth).

## Build Backends

| Backend | Type | Build / sign | LSP | Simulator | Device install |
| --- | --- | --- | --- | --- | --- |
| SSH Mac | `ssh-mac` | Xcode on Mac | proxy | screenshots | `devicectl` |
| GitHub Actions | `github-actions` | macOS runner | — | — | — |
| Local cross-compile | `local-cross` | experimental, user SDK/cert | — | — | — (sideload signed IPA) |
| macOS VM | `mac-vm` | reserved plugin point (not implemented) | — | — | — |

- **SSH Mac** syncs with `rsync` (tar fallback), runs XcodeGen when `project.yml` exists, archives and exports with `xcodebuild`, streams logs, parses diagnostics, and fetches the signed `.ipa`. Configure automatic or manual signing on the Mac; no Linumac software is installed there (XcodeGen is downloaded from its pinned release if missing). Optional keys: `port`, `xcodeproj`, `use_xcodegen` (default `true`), `strict_host_key` (default `true`), `known_hosts`, `ssh_timeout`, `keep_remote_build`.
- **GitHub Actions** triggers a `workflow_dispatch` macOS workflow via `gh` or the REST API, polls the run, downloads the `ios-ipa` artifact, and documents the required signing secrets. It has no LSP, simulator, or direct device install; queue and build time is typically 2–8 minutes. Tokens come from `GITHUB_TOKEN`/`GH_TOKEN` or `~/.config/linumac/secrets.json`.
- **Local cross-compile** is opt-in and experimental. It requires your own iOS SDK (`sdk_path`), `swiftc` or `clang`, and optionally `zsign` or `ldid` with a certificate and provisioning profile. It cannot compile asset catalogs or storyboards (`actool`/`ibtool` are unavailable), has no simulator, and needs separate LSP setup. See [docs/BACKENDS.md](docs/BACKENDS.md).

## Device Workflows

| Provider | Best for | Mechanism |
| --- | --- | --- |
| `libimobiledevice` | Linux PC with cabled iPhone | `usbmuxd`, `ideviceinstaller`, `idevicedebug`, `idevicesyslog`, crash reports |
| `remote-mac:<id>` | Phone/proot or wireless devices | `xcrun devicectl` over SSH to your Mac (install/launch; syslog limited) |
| `lan-sideload` | Phone/proot with no Mac nearby | Tokenized LAN `.ipa` download + QR for your sideloading app |
| `pymobiledevice3` | Experimental wireless support | Version-dependent; iOS 17+ tunnels may need root/utun |

On Linux, install udev rules once with `./scripts/install.sh --udev` and replug the iPhone. On Termux/proot, USB is not accessible inside Android PRoot; use `remote-mac` or LAN QR export. Linumac does not implement Apple ID authentication; signing and installation outside the Mac remain with Xcode/CI and your chosen sideloader. Details: [docs/DEVICES.md](docs/DEVICES.md).

## Web IDE and PWA

The `web/` directory is a static, dependency-free PWA served by the daemon:

- **Files** — tree with create/delete and project-wide search (rename is available through the API).
- **Editor** — tabs, dirty state, line numbers, lightweight syntax highlighting, save (`Ctrl/Cmd+S`), touch-key row on mobile, clickable diagnostics.
- **Build** — backend/config/scheme selection, start/cancel, live log stream, artifact card with download, QR export, install shortcut, and build history.
- **Devices** — provider status, device cards, install/launch/pair, syslog streaming, and crash reports.
- **Terminal** — PTY-backed shell over WebSocket with input and resize (pipe fallback when PTY allocation fails).
- **Git** — status, diff, commit, branch switch/create, pull, and push.
- **Settings** — project config, backend CRUD/test, workflow generation, and environment summary.
- **PWA** — `manifest.webmanifest` plus a service worker caching the app shell; mobile bottom navigation and desktop three-pane layout.

## Daemon API and Security

`linumac serve` binds `127.0.0.1:4310` by default. `--host 0.0.0.0` exposes it on the LAN with token authentication and warns when TLS is not configured; `--cert`/`--key` enables HTTPS/WSS and marks the session cookie `Secure`. PWA installation requires a secure context: `localhost`/`127.0.0.1` or HTTPS, not plain LAN HTTP.

- **Auth:** a random 256-bit per-run token (or `--token`) is generated at startup. Opening `/?token=...` sets an `HttpOnly; SameSite=Strict` session cookie containing an HMAC-derived value (not the raw token) and redirects to `/` to strip the token from the URL. API clients send `Authorization: Bearer <token>`; `/api/state` and WebSocket also accept `?token=`. State-changing requests with an `Origin` header must match the daemon host.
- **Filesystem jail:** file APIs resolve paths with `Path.resolve()` and reject traversal and symlink escapes; static files are confined to `web/`. Hidden/generated directories (`.git`, `.linumac`, `DerivedData`, `.build`, `node_modules`, etc.) are excluded from tree/search/watcher traversal.
- **Subprocesses:** argv lists locally (no `shell=True`); remote SSH commands quote arguments with `shlex.quote`; `ssh` runs with `BatchMode=yes` and strict host-key checking by default. Builds run in their own process group and cancellation sends `SIGTERM` then `SIGKILL`.
- **Secrets:** SSH keys are referenced by path, never copied into projects or synced; Apple signing assets stay on the Mac, in GitHub Actions secrets, or in user-supplied paths for experimental local signing; logs redact common token/password/private-key patterns (best effort, not a guarantee for custom tooling output).
- **Artifacts:** stored under `.linumac/builds/<id>/` (gitignored); served only through authenticated endpoints or per-artifact HMAC export links. `export-ipa` without a running daemon serves one artifact from a temporary HTTP server on `0.0.0.0:4311` by default; stop it when done and treat IPAs as sensitive.
- **Plugins:** trusted local plugins in `~/.config/linumac/plugins/*.py` run with your privileges and are not sandboxed. Do not load untrusted plugins. No telemetry or analytics. Full model: [docs/SECURITY.md](docs/SECURITY.md).

<details>
<summary><strong>Daemon API surface</strong></summary>

- **REST:** `/api/state`, `/api/files/*`, `/api/builds*`, `/api/backends*`, `/api/devices*`, `/api/export/<build-id>`, `/api/terminal/sessions`, `/api/lsp/sessions`, `/api/git/*`, `/api/config`.
- **Downloads:** `/export/<build-id>?token=...` (per-artifact token; served while the daemon runs).
- **WebSocket `/ws`:** JSON frames `{op, channel, ...}` for `build.log.<id>`, `build.status.<id>`, `build.diagnostics.<id>`, `builds`, `terminal.<id>`, `lsp.<id>`, `device.logs.<udid>`, and `fs.events`.
- **Static PWA:** `/` with the `/?token=...` cookie bootstrap.

</details>

## Known Limitations

- The web editor uses a lightweight built-in highlighter and terminal renderer rather than vendored CodeMirror 6 / xterm.js bundles, keeping the PWA fully offline with no runtime dependencies.
- Full iOS language intelligence requires a Mac `sourcekit-lsp` proxy or a local Swift toolchain with `sourcekit-lsp`; otherwise syntax highlighting and editing still work offline.
- `local-cross` is experimental and cannot compile asset catalogs or storyboards; it requires user-supplied SDK and signing assets.
- `pymobiledevice3` support is experimental and version-dependent; iOS 17+ tunnels may need root/utun.
- A macOS VM backend is out of scope and reserved as a plugin point.
- USB devices are not accessible inside Android PRoot; use a remote Mac or LAN export. GitHub Actions has no LSP, simulator, or device install.
- The SSH Mac backend requires Xcode, SSH key authentication, and a known host key; `strict_host_key = false` switches to `accept-new`, not off.
- No Apple SDKs are bundled or downloaded; Linumac does not perform Apple ID authentication or App Store submission.
- Python 3.10+ is required. There is no systemd integration; on Android, use the Termux wake-lock launcher and allow Termux to run in the background.

## Testing

```sh
PYTHONPATH=src:. python3 -m unittest discover -s tests -v
```

The stdlib `unittest` suite uses fake backends and devices — no Mac, CI, or iPhone is needed. It covers config precedence, project scaffolding, path jail, file watcher (poll/inotify), artifact storage and pruning, QR generation (optional OpenCV decode check), diagnostics parsing, REST auth/API, WebSocket build/terminal/device streaming, end-to-end flows, restart recovery, git endpoints, LSP framing/broker, proot detection, and CLI commands.

## Documentation

- [docs/BACKENDS.md](docs/BACKENDS.md) — SSH Mac setup, GitHub Actions secrets, workflow generation, experimental local cross-compile, plugins.
- [docs/DEVICES.md](docs/DEVICES.md) — USB/libimobiledevice, udev, remote Mac, LAN QR sideloading, troubleshooting.
- [docs/PROOT.md](docs/PROOT.md) — Termux/proot bootstrap, caveats, performance adaptations.
- [docs/SECURITY.md](docs/SECURITY.md) — auth, path jail, secrets, artifacts, plugins.
- [Linumac_Architecture.md](Linumac_Architecture.md) — full architecture and constraints.

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 Linumac contributors.
