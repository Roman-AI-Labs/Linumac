<p align="center">
  <img src="web/icon.svg" width="88" height="88" alt="Linumac icon">
</p>

<h1 align="center">Linumac</h1>

<p align="center">
  <strong>Build, sign, and ship iPhone apps from Linux or Termux/proot.</strong><br>
  A portable iOS development workbench — CLI, local daemon, and mobile-first web IDE/PWA.
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue">
  <img alt="Runtime dependencies: none" src="https://img.shields.io/badge/runtime%20deps-stdlib%20only-brightgreen">
  <img alt="Tests: 50 passing" src="https://img.shields.io/badge/tests-50%20passing-brightgreen">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="Platforms: Linux, Termux, proot" src="https://img.shields.io/badge/platform-Linux%20%7C%20Termux%20%7C%20proot-blueviolet">
</p>

---

**Linumac** (*Linux + Mac*) lets you author, build, install, and inspect real
Xcode-compatible iOS apps without running Xcode locally. The authoring plane
(editing, terminal, git, build orchestration) runs entirely inside a normal
Linux userland or a Termux/proot rootfs on Android. The compile/sign plane is
delegated to pluggable backends: an SSH Mac, GitHub Actions, or an experimental
user-supplied local SDK.

No Apple SDK bits are bundled or downloaded. Projects use standard Xcode layouts
with XcodeGen `project.yml` as the source of truth, so the same repository builds
unchanged on a Mac, in CI, or through Linumac.

> **Full design and constraints:** [Linumac_Architecture.md](Linumac_Architecture.md)

## Highlights

- **Phone-friendly workbench** — stdlib-only Python daemon/CLI and a prebuilt
  static PWA with no runtime bundler, Electron, Docker, or systemd.
- **Split-plane builds** — sync and trigger `xcodebuild` on an SSH Mac, dispatch
  a GitHub Actions workflow, or experiment with local cross-compilation.
- **Honest capability reporting** — every backend and device provider declares
  what it can do; `linumac doctor` and the UI show what is actually available.
- **Live build feedback** — streamed logs over WebSocket, parsed
  `file:line:col: error|warning` diagnostics, cancel support, artifact history
  with sha256 and pruning.
- **Real device workflows** — USB install/launch/syslog via libimobiledevice on
  Linux, `devicectl` through a Mac, or tokenized LAN QR export to a sideloader.
- **Tiered language intelligence** — always-on syntax highlighting, local
  `sourcekit-lsp` for Swift packages, and remote iOS LSP proxied over SSH.
- **Secure by default** — loopback-only daemon, per-run 256-bit token,
  HttpOnly/SameSite=Strict cookie bootstrap, Origin checks, path-jailed file API.
- **Built for proot** — inotify with polling fallback, PTY with pipe fallback,
  wake-lock launcher, restart recovery, and automatic PWA reconnection.

## Architecture at a glance

```mermaid
flowchart LR
  subgraph Authoring["Authoring plane — Linux PC or Termux/proot phone"]
    PWA["Browser / installed PWA<br/>Files · Editor · Build · Devices · Terminal"]
    CLI["linumac CLI"]
    D["linumacd<br/>REST + WebSocket · File API · Build queue<br/>LSP broker · PTY terminal · Device manager"]
    PWA <-->|"HTTP + WS · 127.0.0.1:4310"| D
    CLI <-->|"local API or direct core"| D
  end

  subgraph Build["Compile / sign plane"]
    MAC["SSH Mac backend<br/>rsync/tar → xcodegen → xcodebuild"]
    CI["GitHub Actions backend<br/>workflow_dispatch → artifact"]
    LOCAL["Local cross-compile (experimental)<br/>user-supplied iOS SDK + zsign/ldid"]
  end

  subgraph Target["Artifacts & devices"]
    IPA["Signed .ipa / .app"]
    USB["USB device (Linux PC)<br/>libimobiledevice"]
    LAN["LAN QR → sideloader"]
    RMAC["Remote Mac device<br/>devicectl"]
  end

  D --> MAC
  D --> CI
  D --> LOCAL
  MAC --> IPA
  CI --> IPA
  LOCAL --> IPA
  IPA --> USB
  IPA --> LAN
  IPA --> RMAC
```

| Concern | Authoring plane (local) | Compile/sign plane (remote/supplied) |
|---|---|---|
| Project scaffold, edit, search, git | ✅ | — |
| Syntax highlighting, local Swift LSP | ✅ | — |
| Full iOS LSP (SwiftUI/UIKit) | proxy only | ✅ SSH Mac |
| Build, signing, IPA export | orchestration only | ✅ Mac / CI / experimental SDK |
| Simulator preview | screenshot viewer | ✅ Mac Simulator |
| Device logs / install | USB on Linux PC; export/QR elsewhere | ✅ Mac `devicectl` |

## Quick start

Requirements: **Python 3.10+** (3.12 tested). No pip dependencies are required at
runtime.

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

# 6. Build, inspect devices, install/launch, or export for sideloading
linumac -C ~/MyApp build
linumac -C ~/MyApp devices
linumac -C ~/MyApp run --device <UDID>
linumac -C ~/MyApp export-ipa <build-id>
```

Open the printed `http://127.0.0.1:4310/?token=...` URL in a browser. On the
same device, `localhost` is a secure context, so the PWA can be installed to
the home screen and work offline for editing.

### Phone / Termux setup

```sh
# Inside Termux (not inside the proot distro)
./scripts/proot-bootstrap.sh
# or preview / generate helpers from Linumac:
linumac proot init
linumac proot init --write-launcher --distro ubuntu
```

See [docs/PROOT.md](docs/PROOT.md) for wake locks, storage recommendations,
networking, and proot caveats.

## CLI reference

| Command | What it does |
|---|---|
| `linumac init <dir> --template <t>` | Scaffold `swiftui-app`, `uikit-app`, `swift-package`, or `empty`. |
| `linumac import <dir>` | Add a minimal `Linumac.toml` to an existing `.xcodeproj`, `project.yml`, or `Package.swift` project. |
| `linumac serve [--port 4310] [--host 127.0.0.1] [--cert --key]` | Start `linumacd`; print tokenized IDE URL and QR. |
| `linumac doctor [--json] [--no-probe]` | Report OS/proot/Termux, tools, resources, backends, device providers. |
| `linumac backend add\|list\|test\|remove` | Manage backend definitions in `Linumac.toml`. |
| `linumac build [--backend ID] [--config Debug\|Release]` | Build via a running daemon or locally; stream logs and store the artifact. |
| `linumac run [--device UDID]` | Build, install, and launch on a device. |
| `linumac devices [--watch] [--json]` | List connected devices and provider capabilities. |
| `linumac logs [--device UDID]` | Stream device syslog. |
| `linumac export-ipa <build-id\|file.ipa>` | Print a LAN download URL + QR (uses the daemon or a temporary server). |
| `linumac proot init [--execute] [--write-launcher]` | Print or run Termux/proot bootstrap instructions. |
| `linumac lsp [--remote] [--backend ID]` | Run a stdio LSP session for Neovim, Helix, VS Code, or other editors. |

## Web IDE / PWA

The `web/` directory is a static, dependency-free PWA served by the daemon:

- **Files** — tree with create/rename/delete, project-wide search.
- **Editor** — tabs, dirty state, line numbers, lightweight syntax highlighting,
  save (`Ctrl/Cmd+S`), touch-key row on mobile, clickable diagnostics.
- **Build** — backend/config/scheme selection, start/cancel, live log stream,
  artifact card with download, QR export, and install shortcut, build history.
- **Devices** — provider status, device cards, install/launch/pair, syslog
  streaming, crash reports.
- **Terminal** — PTY-backed shell over WebSocket with input/resize.
- **Git** — status, diff, commit, branch switch/create, pull/push.
- **Settings** — project config, backend CRUD/test, workflow generation,
  environment summary.
- **PWA** — `manifest.webmanifest` + service worker caching the app shell;
  mobile bottom navigation and desktop three-pane layout.

## Build backends

| Backend | Type | Build / sign | LSP | Simulator | Device install |
|---|---|---|---|---|---|
| SSH Mac | `ssh-mac` | ✅ Xcode on Mac | ✅ proxy | ✅ screenshots | ✅ `devicectl` |
| GitHub Actions | `github-actions` | ✅ macOS runner | ❌ | ❌ | ❌ |
| Local cross-compile | `local-cross` | ⚠️ experimental, user SDK/cert | ❌ | ❌ | ⚠️ if signed |
| macOS VM | `mac-vm` | reserved plugin point | — | — | — |

**SSH Mac** syncs with `rsync` (tar fallback), runs XcodeGen when `project.yml`
exists, archives/exports with `xcodebuild`, streams logs, parses diagnostics, and
fetches the signed `.ipa`. Configure automatic or manual signing on the Mac; no
Linumac software is installed there.

**GitHub Actions** generates a `workflow_dispatch` macOS workflow, triggers it
with `gh` or the REST API, polls the run, downloads the artifact, and documents
the required signing secrets. See [docs/BACKENDS.md](docs/BACKENDS.md).

**Local cross-compile** is opt-in and uses your own iOS SDK, Swift/clang
toolchain, and `zsign`/`ldid`. It cannot compile asset catalogs or storyboards
(`actool`/`ibtool` are unavailable).

## Device workflows

| Provider | Best for | Mechanism |
|---|---|---|
| `libimobiledevice` | Linux PC with cabled iPhone | `usbmuxd`, `ideviceinstaller`, `idevicedebug`, `idevicesyslog` |
| `remote-mac:<id>` | Phone/proot or wireless devices | `xcrun devicectl` over SSH to your Mac |
| `lan-sideload` | Phone/proot with no Mac nearby | Tokenized LAN `.ipa` download + QR |
| `pymobiledevice3` | Experimental wireless support | Version-dependent; best effort |

On Linux, install USB rules once with `./scripts/install.sh --udev`. On
Termux/proot, use `remote-mac` or LAN QR export; USB is not accessible inside
Android proot. Details and troubleshooting: [docs/DEVICES.md](docs/DEVICES.md).

## Project model

A Linumac project is a normal Xcode-compatible repository plus one config file:

```text
MyApp/
├── Linumac.toml              # project + backends + device settings
├── project.yml               # XcodeGen source of truth
├── Package.swift             # optional SwiftPM manifest
├── Sources/
│   ├── MyAppApp.swift
│   ├── ContentView.swift
│   └── Assets.xcassets/
├── Tests/
├── ExportOptions.plist
├── .gitignore
└── .linumac/                 # local state, logs, artifacts (gitignored)
```

```toml
[project]
name = "MyApp"
bundle_id = "com.example.myapp"
template = "swiftui-app"
deployment_target = "16.0"
scheme = "MyApp"

[build]
backend = "mac-mini"
configuration = "Debug"
prune_keep = 10

[backends.mac-mini]
type = "ssh-mac"
host = "mac.local"
user = "builder"
identity = "~/.ssh/linumac_ed25519"   # reference only
remote_dir = "~/linumac/MyApp"
team_id = "ABCDE12345"
export_method = "development"          # development | ad-hoc | app-store-connect

[backends.gh]
type = "github-actions"
repo = "owner/MyApp"
workflow = "ios.yml"
artifact_name = "ios-ipa"

[devices]
installer = "auto"

[ui]
theme = "dark"
```

Config precedence: CLI flags > project `Linumac.toml` > user
`~/.config/linumac/config.toml` > defaults.

## Daemon API

All API calls require `Authorization: Bearer <token>` or the session cookie set
by the tokenized URL.

- **REST:** `/api/state`, `/api/files/*`, `/api/builds*`, `/api/backends*`,
  `/api/devices*`, `/api/export/<build-id>`, `/api/terminal/sessions`,
  `/api/lsp/sessions`, `/api/git/*`, `/api/config`.
- **WebSocket `/ws`:** JSON frames `{op, channel, ...}` for
  `build.log.<id>`, `build.status.<id>`, `build.diagnostics.<id>`, `builds`,
  `terminal.<id>`, `lsp.<id>`, `device.logs.<udid>`, and `fs.events`.
- **Static PWA:** `/` (with `/?token=...` bootstrap that sets the cookie and
  redirects to strip the token).

## Security snapshot

- Loopback-only by default; LAN exposure requires explicit `--host` and warns
  when TLS is not configured.
- Per-run 256-bit token; cookie contains an HMAC-derived session value, not the
  raw token.
- Filesystem jail rejects traversal and symlink escapes; subprocesses use argv
  lists (no local `shell=True`); SSH uses `BatchMode=yes` and strict host keys.
- Secrets are referenced by path/env; logs redact common token/password/key
  patterns; export links use per-artifact derived tokens.
- No telemetry. See [docs/SECURITY.md](docs/SECURITY.md) for the full model.

## Repository layout

```text
Linumac/
├── Linumac_Architecture.md   # design specification
├── README.md
├── LICENSE
├── pyproject.toml
├── bin/linumac               # thin launcher
├── src/linumac/
│   ├── cli.py  config.py  doctor.py  util.py
│   ├── core/                 # project, fs/watcher, proc/PTY, artifacts, QR
│   ├── daemon/               # server, auth, ws, hub, api, builds, terminal, lsp
│   ├── backends/             # ssh-mac, github-actions, local-cross, parsers
│   ├── devices/              # libimobiledevice, remote-mac, lan-sideload, pymobiledevice3
│   ├── lsp/                  # JSON-RPC broker, local sourcekit-lsp, SSH proxy
│   └── proot/                # Termux/proot detection and bootstrap
├── web/                      # static PWA (HTML, CSS, vanilla ES modules, SW, manifest)
├── templates/                # swiftui-app, uikit-app, swift-package, empty
├── scripts/                  # install.sh, proot-bootstrap.sh, udev rules
├── docs/                     # BACKENDS, DEVICES, PROOT, SECURITY
└── tests/                    # stdlib unittest suite + fake backend/device
```

## Testing

```sh
PYTHONPATH=src:. python3 -m unittest discover -s tests -v
```

The suite uses only the standard library and fake backends/devices — no Mac,
CI, or iPhone is needed. It covers config precedence, project scaffolding, path
jail, file watcher (poll/inotify), artifact storage/pruning, QR generation
(optional OpenCV decode check), diagnostics parsing, REST auth/API, WebSocket
build/terminal/device streaming, end-to-end flows, restart recovery, git
endpoints, LSP framing/broker, proot detection, and CLI commands.

## Documentation

- [docs/BACKENDS.md](docs/BACKENDS.md) — SSH Mac setup, GitHub Actions secrets,
  workflow generation, experimental local cross-compile, plugins.
- [docs/DEVICES.md](docs/DEVICES.md) — USB/libimobiledevice, udev, remote Mac,
  LAN QR sideloading, troubleshooting.
- [docs/PROOT.md](docs/PROOT.md) — Termux/proot bootstrap, caveats, performance
  adaptations.
- [docs/SECURITY.md](docs/SECURITY.md) — auth, path jail, secrets, artifacts,
  plugins.
- [Linumac_Architecture.md](Linumac_Architecture.md) — full architecture and
  constraints.

## Known limitations

- The web editor uses a lightweight built-in highlighter and terminal renderer
  rather than vendored CodeMirror 6 / xterm.js bundles, keeping the PWA fully
  offline with zero runtime dependencies.
- Full iOS language intelligence requires a Mac `sourcekit-lsp` proxy or a
  local Swift toolchain with `sourcekit-lsp`; otherwise syntax highlighting and
  editing work offline.
- `local-cross` is experimental and cannot compile asset catalogs or storyboards.
- `pymobiledevice3` support is experimental and version-dependent.
- A macOS VM backend is out of scope and reserved as a plugin point.

## License

MIT — see [LICENSE](LICENSE).
