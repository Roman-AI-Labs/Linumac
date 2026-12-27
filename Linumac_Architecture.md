# Linumac Architecture

**Linumac** (*Linux + Mac*) is a portable development environment for building iPhone (iOS) apps from Linux desktops and from Termux/proot on Android phones. It provides a local workbench (CLI + daemon + browser IDE) that runs entirely inside a normal Linux userland or a proot rootfs, and delegates the parts that genuinely require Apple's toolchain to pluggable build backends.

> Status: architecture specification. Core implementation is in this repository (see `README.md`).

---

## 1. Purpose and Scope

Linumac lets a developer on Linux or Android (Termux + proot-distro Ubuntu) do the full authoring loop for an iOS app:

- create and edit a real, Xcode-compatible Swift/SwiftUI/UIKit project,
- get editor intelligence (syntax, diagnostics, completion where available),
- trigger a build with one button and watch live logs,
- obtain a signed `.ipa` artifact,
- install, launch, and read logs from an iPhone (directly over USB where possible, or through the build host / a sideloading app),
- run all of this on a phone screen or a desktop browser, offline-capable, with minimal RAM and CPU.

**Non-goals:**

- Running Xcode, the iOS SDK, `codesign`, `actool`, or the iOS Simulator natively on Linux or in proot. This is not technically or legally possible; see §2.
- Circumventing Apple code signing, App Store review, or the Apple Developer Program terms.
- Running macOS in a VM inside proot (proot has no KVM, and macOS licensing restricts virtualization to Apple hardware). A KVM-capable Linux PC could in principle run a macOS VM backend, but that is explicitly out of the core scope and left as a future plugin.

---

## 2. Hard Constraints (Design Drivers)

These facts shape every decision in this document.

| # | Constraint | Consequence for Linumac |
|---|---|---|
| C1 | The iOS SDK, Xcode, `codesign`, asset-catalog compiler, and Simulator ship only with macOS/Xcode and are not redistributable. | Linumac never bundles or ships Apple SDK bits. The compile/sign step must run on a macOS host (owned, rented, or CI) or use a user-supplied SDK for experimental local cross-compilation. |
| C2 | Proot is a user-space chroot using `ptrace`. It shares the host kernel and has no VM, no KVM, no systemd, and high syscall overhead. | The local stack must be lightweight, dependency-light, single-process where possible, and must not rely on systemd, Docker, or virtualization. |
| C3 | On Android, Termux/proot has no access to USB devices without root; `usbmuxd` cannot see a cabled iPhone from inside proot. | On-phone installs go through the build host, a LAN artifact download into an existing sideloading app, or (experimentally) wireless device services. USB install works only on a Linux PC with `usbmuxd`. |
| C4 | Android aggressively kills background processes; Termux has wake locks but no service manager. | The daemon must be stateless-restartable, persist state on disk, and the PWA must reconnect transparently. |
| C5 | Phone screens are small, touch-only, and battery constrained. | The web IDE is mobile-first responsive, installable as a PWA on `localhost`, and serves prebuilt static assets with no runtime bundler. |
| C6 | Without the iOS SDK, local Swift tooling cannot type-check `import SwiftUI` / `import UIKit`. | Language intelligence is tiered: syntax highlighting always; local `sourcekit-lsp` for pure Swift packages; remote LSP proxied over SSH to the Mac for full iOS diagnostics/completion. |
| C7 | Xcode projects (`.xcodeproj`) are fragile to generate from scratch on Linux. | The source of truth is `project.yml` (XcodeGen) plus SwiftPM `Package.swift` where applicable. The Mac/CI backend generates or refreshes the Xcode project on the build host. |

---

## 3. Design Principles

1. **Split-plane architecture.** *Authoring plane* (local, Linux/proot) and *compile/sign plane* (remote Mac, CI, or experimental local toolchain) are separate processes connected by a narrow backend interface. Nothing in the authoring plane assumes Apple tools exist locally.
2. **The artifact is the contract.** Backends return a `BuildResult` containing a local path to a `.app`/`.ipa`, logs, and metadata. Everything downstream (device install, QR download, history) consumes artifacts only.
3. **Honest capability reporting.** Every backend, device provider, and language service declares what it can do (`probe()` / `capabilities()`). The UI hides or marks unavailable actions instead of failing at click time.
4. **Stdlib-first, phone-friendly.** Core daemon and CLI in Python 3 using the standard library only (no pip dependencies at runtime). Frontend is a prebuilt static PWA bundle checked into the repo. No Electron, no Docker, no systemd.
5. **Localhost by default, secure by default.** Daemon binds `127.0.0.1`; all API/WS calls require a per-run session token; LAN exposure is explicit opt-in and authenticated.
6. **Xcode-compatible output.** Projects use standard layouts and `project.yml` so the same repo builds unchanged on a Mac, in CI, or via Linumac.
7. **Secrets stay out of projects.** SSH keys live in `~/.ssh`; Apple credentials live on the Mac/CI secret store; Linumac config contains only references.
8. **Graceful degradation.** Linux PC > Termux proot phone; SSH Mac > CI > local cross-compile; full LSP > syntax only; USB install > remote install > IPA export. Every feature degrades along a defined ladder.

---

## 4. System Overview

```
┌──────────────────────────── AUTHORING PLANE (Linux PC or Termux/proot phone) ───────────────────────────┐
│                                                                                                         │
│   Browser / installed PWA (phone or desktop)          Terminal user                                             │
│   ┌──────────────────────────────────────┐                 │                                            │
│   │ File tree · CodeMirror 6 editor      │                 │                                            │
│   │ Build panel · Device panel · xterm.js│                 │                                            │
│   └───────────────┬──────────────────────┘                 │                                            │
│                   │ HTTP + WebSocket (127.0.0.1:4310)       │                                            │
│                   ▼                                          ▼                                            │
│   ┌───────────────────────────────────────────────────────────────────────────────────────────────────┐   │
│   │  linumacd  (Python 3 stdlib daemon)                                                               │   │
│   │  ┌─────────────┐ ┌──────────────┐ ┌───────────────┐ ┌──────────────┐ ┌──────────────────────────┐  │   │
│   │  │ REST + WS   │ │ Project/Files│ │ Build Manager │ │ LSP Broker   │ │ PTY Terminal (xterm.js)  │  │   │
│   │  │ API + auth  │ │ watcher/fs   │ │ queue/history │ │ local/remote │ │ pty or pipe fallback     │  │   │
│   │  └─────────────┘ └──────────────┘ └───────┬───────┘ └──────┬───────┘ └──────────────────────────┘  │   │
│   │                                            │                │                                     │   │
│   │  ┌─────────────────────────────────────────┴────────────────┴──────────────────────────────────┐   │   │
│   │  │  Extension points: Backend registry  ·  Device providers  ·  LSP providers  ·  Plugins     │   │   │
│   │  └────────────────────────────────────────────────────────────────────────────────────────────┘   │   │
│   └───────────────┬───────────────────────────────┬──────────────────────────────┬──────────────────┘   │
│                   │                               │                              │                      │
└───────────────────┼───────────────────────────────┼──────────────────────────────┼──────────────────────┘
                    │                               │                              │
                    ▼                               ▼                              ▼
      ┌──────────────────────────┐   ┌───────────────────────────┐   ┌──────────────────────────────────┐
      │ SSH Mac Backend          │   │ GitHub Actions Backend    │   │ Local USB device (Linux PC only) │
      │ rsync → xcodebuild       │   │ workflow_dispatch →       │   │ libimobiledevice / idevice-      │
      │ archive/export → .ipa    │   │ macos runner → artifact   │   │ installer / idevicesyslog        │
      │ optional remote LSP &    │   │ download via gh/API       │   │ (usbmuxd over USB)               │
      │ simulator screenshots    │   │                           │   │                                  │
      └──────────────────────────┘   └───────────────────────────┘   └──────────────────────────────────┘
                    │                               │                              │
                    └───────────────────────────────┴──────────────────────────────┘
                                                    ▼
                                    Signed .ipa / .app artifact
                          → install on iPhone, or LAN download to sideloader
```

### 4.1 Plane responsibilities

| Concern | Authoring plane (local) | Compile/sign plane (remote/supplied) |
|---|---|---|
| Project scaffold, edit, search, git | ✅ | — |
| Syntax highlighting, local Swift LSP | ✅ | — |
| Full iOS LSP (SwiftUI/UIKit), diagnostics | proxy only | ✅ (SSH Mac) |
| Build (`xcodebuild`), signing, IPA export | orchestration only | ✅ (Mac / CI / experimental local SDK) |
| UI preview / Simulator | screenshot stream viewer | ✅ (Mac Simulator) |
| Device logs / install | USB on Linux PC; orchestration elsewhere | Mac can install to network-connected devices |

---

## 5. Components

### 5.1 CLI — `linumac`

Single entry point (`bin/linumac` → Python module) with subcommands:

| Command | Purpose |
|---|---|
| `linumac init <dir> --template swiftui-app` | Scaffold a new project from a template. |
| `linumac serve [--port 4310] [--host 127.0.0.1]` | Start `linumacd` and print the tokenized IDE URL (and QR code in terminal if `qrencode` or pure-Python QR is available). |
| `linumac doctor` | Environment report: proot/Termux detection, arch, Python version, available tools (`ssh`, `rsync`, `git`, `gh`, `libimobiledevice`, `zsign`), backend reachability, disk/RAM. |
| `linumac backend add|list|test|remove` | Manage backend definitions in project config. |
| `linumac build [--backend ID] [--config Debug|Release] [--watch]` | Run a build, stream logs, store artifact, print path/URL. |
| `linumac run [--device UDID]` | Build (if needed) + install + launch. |
| `linumac devices [--watch]` | List connected devices and their capabilities. |
| `linumac logs [--device UDID]` | Stream device syslog/crash reports. |
| `linumac export-ipa <artifact>` | Copy/emit IPA and LAN download URL/QR. |
| `linumac proot init` | Print/execute the proot-distro bootstrap instructions for the current device. |
| `linumac lsp` | Run a stdio LSP session (local or proxied) for external editors (Neovim/Helix). |

The CLI and daemon share the same Python package (`linumac.core`, `linumac.backends`, ...). The CLI may talk to a running daemon over its local API or invoke core modules directly.

### 5.2 Daemon — `linumacd`

- **Runtime:** Python 3.10+ (3.12 targeted), standard library only.
- **HTTP:** `http.server.ThreadingHTTPServer` or `asyncio` + minimal hand-rolled router (no framework dependency). Static file serving for the prebuilt web bundle; REST endpoints for project/files/builds/devices/backends/terminal; WebSocket upgrade implemented over stdlib socket framing (small, well-tested module) for logs, LSP, terminal I/O, and device syslog.
- **Bind & auth:** `127.0.0.1:4310` by default. On start, generate a random 256-bit token, print `http://127.0.0.1:4310/?token=...`. Browser exchanges token for an `HttpOnly`, `SameSite=Strict` cookie; API and WS require it; `Origin` checked. `--host 0.0.0.0` (LAN mode) requires explicit flag + token; TLS optional via `--cert/--key`.
- **State:** project-local `.linumac/` (build history index, artifact dir, cache) and user-global `~/.config/linumac/` (settings, known backends). JSON files; no DB dependency.
- **Process supervision:** builds are subprocesses with captured logs streamed to subscribers and persisted to `.linumac/builds/<id>/build.log`; cancellation via process-group signal; timeouts configurable. On startup, orphaned "running" builds are marked `interrupted`.
- **File watcher:** `inotify` when available (Linux, some proot setups), debounced; automatic polling fallback (2 s default) for Android shared storage / filesystems where inotify is unreliable. File API confines all paths to the active project root (path traversal check after `realpath`).
- **Terminal:** PTY via `pty`/`os.forkpty` (works in proot); fallback to pipe-backed shell if PTY allocation fails. WebSocket carries stdin/stdout/resize (xterm.js).
- **Restart resilience:** daemon holds no unrecoverable state; the PWA reconnects WS with backoff and re-fetches state.

### 5.3 Web IDE / PWA (`web/`)

- **Stack:** Vanilla ES modules + vendored CodeMirror 6 bundle (Swift, JSON, TOML, Markdown, shell grammars) + vendored xterm.js. No runtime npm/build step; `node` is only needed if we choose to rebuild vendored assets during development.
- **Mobile-first layout:**
  - Phone: bottom tab bar (`Files`, `Editor`, `Build`, `Devices`, `Terminal`), swipe between open tabs, an extra touch-key row (tab, quotes, braces, arrows, `@`, `#`).
  - Desktop: three-pane layout (explorer · editor · output/build panel).
- **Installable PWA:** `manifest.webmanifest` + service worker caching the app shell. Service workers require a secure context; `http://localhost` / `127.0.0.1` qualifies on the same device, so the phone running the daemon can install it. LAN IP access (`http://192.168.x.x`) is not a secure context — PWA install is disabled there (optional self-signed TLS for LAN mode; UI warns).
- **Features:**
  - File explorer (create/rename/delete/drag upload), quick-open, project-wide search (daemon-side `grep`-like walk with ignore rules).
  - Editor tabs with dirty state, autosave option, diagnostics gutter, go-to-line, find/replace, per-language formatting via external tools if present (`swift-format`).
  - Build panel: backend selector, configuration, Start/Cancel, live log stream (ANSI rendered), diagnostics parsed from `xcodebuild` output into clickable file:line entries, artifact card with size/sha256/download.
  - Device panel: list devices (from all active device providers), install artifact, launch app, stream syslog, fetch crash reports, "Download IPA / Show QR" for sideloading.
  - Terminal panel (xterm.js + WS PTY).
  - Git panel (status, diff, commit, branch switch, push/pull via `git` CLI; optional).
  - Settings: backend CRUD, project metadata, theme.
- **No local SwiftUI preview:** preview panel is a remote Simulator screenshot stream when the SSH Mac backend is active (see §5.8); otherwise hidden.

### 5.4 Project Model & Templates

A Linumac project is a normal Xcode-compatible repo plus one config file:

```
MyApp/
├── Linumac.toml              # project + backends + device settings
├── project.yml               # XcodeGen source of truth for the Xcode project
├── Package.swift             # optional (for Swift packages / local deps)
├── Sources/
│   ├── MyAppApp.swift
│   ├── ContentView.swift
│   └── Assets.xcassets/      # standard asset catalog (compiled on Mac)
├── Tests/
├── ExportOptions.plist       # template for xcodebuild -exportArchive (manual signing)
├── .gitignore
└── .linumac/                 # local state, build artifacts, logs (gitignored)
```

Templates shipped in `templates/` (plain directories with placeholder substitution for app name, bundle id, team id):

| Template | Contents | Notes |
|---|---|---|
| `swiftui-app` | SwiftUI `@main` App + `ContentView`, `project.yml`, assets, tests target | Default. No storyboards/nibs → easiest cross-compile story too. |
| `uikit-app` | UIKit AppDelegate/SceneDelegate, storyboard-free programmatic UI | Avoids `ibtool` dependency. |
| `swift-package` | Pure SwiftPM library/executable | Builds and LSP works fully locally on Linux. |
| `empty` | Minimal scaffold | For bringing an existing project. |

**Xcode project generation:** `project.yml` is the single source of truth. The SSH Mac and CI backends ensure `xcodegen` is available on the build host (preinstalled, Homebrew, or a pinned release binary downloaded into the workdir) and run it before `xcodebuild`. Optionally, an existing checked-in `.xcodeproj` is respected if the project has no `project.yml`.

**Bring-your-own-project:** `linumac import <path>` detects `.xcodeproj`, `project.yml`, or `Package.swift`, and writes a minimal `Linumac.toml`.

### 5.5 Build Backends

**Common interface** (`linumac/backends/base.py`):

```python
class BuildBackend(Protocol):
    id: str
    def probe(self) -> Capabilities: ...          # reachable, tools, supports_simulator, supports_lsp, ...
    def build(self, req: BuildRequest,
              on_log: Callable[[str], None],
              cancel: threading.Event) -> BuildResult: ...
    def install(self, artifact: Artifact, device: DeviceRef,
                on_log: Callable[[str], None]) -> None: ...   # optional
    def lsp(self) -> LspEndpoint | None: ...                 # optional stdio tunnel factory
    def simulator(self) -> SimulatorControl | None: ...      # optional screenshot stream
```

`BuildRequest`: project path, scheme/target, configuration, signing settings (team id, export method), extra xcodebuild flags.
`BuildResult`: `status` (`success`/`failed`/`cancelled`), `artifact_path` (`.ipa`/`.app`), `bundle_id`, `logs_path`, `duration_ms`, `diagnostics[]`, `backend_metadata`.

#### 5.5.1 SSH Mac Backend (`type = "ssh-mac"`) — primary

Prerequisites on the Mac: macOS + Xcode + command line tools, SSH key auth, `rsync` (or tar fallback), optional `xcodegen`. No Linumac software is installed on the Mac — the backend runs stock `xcodebuild`/`xcrun`.

Build flow:
1. **Probe:** `ssh <host> 'xcodebuild -version && xcode-select -p'` (cached with TTL).
2. **Sync:** `rsync -az --delete` (via `ssh -o BatchMode=yes`) from project root to `remote_dir`, excluding `.git`, `.linumac`, `DerivedData`; fallback to `tar -czf - | ssh ... tar -xzf -` when `rsync` is missing (common in proot). Project source is synced; credentials are never synced.
3. **Generate project:** if `project.yml` exists, run `xcodegen generate` on the Mac (preinstalled or fetched).
4. **Archive:**
   ```
   xcodebuild archive \
     -project MyApp.xcodeproj -scheme MyApp -configuration Release \
     -destination 'generic/platform=iOS' \
     -archivePath <remote>/build/MyApp.xcarchive \
     -derivedDataPath <remote>/build/DerivedData \
     DEVELOPMENT_TEAM=<team_id> \
     -allowProvisioningUpdates
   ```
5. **Export IPA:**
   ```
   xcodebuild -exportArchive \
     -archivePath <remote>/build/MyApp.xcarchive \
     -exportPath <remote>/build/export \
     -exportOptionsPlist <remote>/ExportOptions.plist \
     -allowProvisioningUpdates
   ```
   (For automatic signing, `ExportOptions.plist` is generated with `method=development|ad-hoc|app-store-connect` and team id; for manual signing, the user's plist and profile UUIDs are used.)
6. **Fetch artifact:** `rsync`/`scp` the exported `.ipa` (or `.app` for simulator/debug flows) back into `.linumac/builds/<id>/`.
7. **Logs & diagnostics:** stream remote stdout/stderr line-by-line over SSH; parse `file:line:col: error|warning:` patterns into structured diagnostics; persist full log.
8. **Cancel:** kill local SSH process group and run a best-effort remote cleanup of the xcodebuild process.

Capabilities: build ✅, signing ✅ (delegated to Xcode on Mac), IPA ✅, remote device install ✅ (optional, via `xcrun devicectl` on the Mac for network-paired devices), remote LSP ✅, simulator screenshots ✅, remote USB install (if iPhone is plugged into the Mac) ✅.

#### 5.5.2 GitHub Actions Backend (`type = "github-actions"`)

For users without a Mac. Works with a GitHub repo and `gh` CLI (or `GITHUB_TOKEN` + REST via `urllib`).

- `linumac backend add gh --type github-actions --repo owner/name --workflow ios.yml` writes config and can generate `.github/workflows/ios.yml` (via `linumac init-ci`).
- Generated workflow (macOS runner, e.g. `macos-15`): checkout → install/run XcodeGen → import signing certificate into temporary keychain from repository secrets → install provisioning profile from secrets → `xcodebuild archive` + `-exportArchive` → `actions/upload-artifact` with the `.ipa`. Secrets expected: `BUILD_CERTIFICATE_BASE64`, `P12_PASSWORD`, `PROVISIONING_PROFILE_BASE64`, `PROVISIONING_PROFILE_UUID`, `TEAM_ID`, `KEYCHAIN_PASSWORD` (documented in `docs/BACKENDS.md`).
- Trigger: `gh workflow run ios.yml -f ref=<branch>` (or push to a branch), then poll `gh run view`/`gh run watch`, stream logs via `gh run view --log-failed` / job logs, and download artifact via `gh run download -n ios-ipa -D <dir>`. Plain-REST fallback uses `urllib` with token from env or `~/.config/linumac/secrets`.
- Capabilities: build ✅, signing ✅ (CI secrets), IPA ✅, local LSP ❌, simulator ❌, device install ❌ (artifact goes to local install/export paths). Adds ~2–8 min queue/build latency; shown in UI.

#### 5.5.3 Local Cross-Compile Backend (`type = "local-cross"`) — experimental, opt-in

For jailbroken devices or local signing experiments with no Mac at all.

- Requires **user-supplied** iOS SDK sysroot (extracted from the user's own Xcode; Linumac never downloads Apple SDKs), Swift cross-compilation toolchain or Swift-for-Linux with the SDK, LLVM `clang` targeting `arm64-apple-ios`, `cctools-port` (`ld64`, `lipo`), and a signer (`zsign` for ad-hoc/development certs, `ldid` for pseudo-signing).
- Build: compile Swift/ObjC sources with the iOS triple, link against the SDK sysroot and Swift runtime libraries from the SDK/toolchain, assemble `MyApp.app` with `Info.plist` + resources, compile asset catalogs **not possible** (`actool` unavailable → templates use loose bundle resources or precompiled `Assets.car` supplied by the user), no storyboards/nibs (`ibtool` unavailable → programmatic SwiftUI/UIKit only).
- Sign: `zsign -k cert.p12 -p pass -m profile.mobileprovision -o MyApp.ipa MyApp.app` or `ldid -S` for jailbreak.
- Capabilities: build ✅ (code-centric apps), signing ⚠️ (requires user cert/profile; free-account sideload limited), simulator ❌, LSP ❌ (no SDK → syntax only unless user configures sourcekit-lsp with the SDK), asset catalogs ⚠️, storyboards ❌.
- Clearly labeled **Experimental** in `doctor`, CLI output, and UI.

#### 5.5.4 Future: macOS VM Backend — out of scope

Only viable on a Linux PC with KVM (not proot, not Android) and carries Apple EULA/legal caveats. Left as a plugin point (`type = "mac-vm"`); not implemented in milestones.

### 5.6 Signing & Packaging

| Path | Where signing happens | Credentials live | Supported install targets |
|---|---|---|---|
| SSH Mac (automatic signing) | Xcode on the Mac | Mac keychain / Apple ID logged into Xcode | Any device (via Mac USB/network, or IPA → sideloader) |
| SSH Mac (manual signing) | Xcode on the Mac | `.p12` + `.mobileprovision` on Mac or supplied per build | Devices in the profile's UDID list |
| GitHub Actions | CI keychain from repo secrets | GitHub Actions secrets | Devices in profile; IPA downloaded locally |
| Local cross-compile | `zsign`/`ldid` locally | User-provided cert/profile (stored outside project, referenced in config; file mode 0600) | Sideloaded / jailbroken / registered devices |

**Artifact pipeline:**
1. Backend produces `.ipa` (zip containing `Payload/MyApp.app`).
2. Daemon copies it into `.linumac/builds/<id>/MyApp.ipa`, computes `sha256`, records metadata in `builds/index.json`.
3. Download/install/export actions consume that artifact:
   - **USB install (Linux PC):** `ideviceinstaller -i MyApp.ipa` (requires `usbmuxd` + paired device).
   - **Remote install:** ask the SSH Mac backend to install to a network-paired device (`xcrun devicectl device install app`), or plug device into the Mac.
   - **LAN export:** daemon serves the IPA at a tokenized URL; UI shows a QR code; phone browser downloads the IPA and opens it in a user-installed sideloading app (AltStore/SideStore/etc.). Linumac does not implement Apple ID auth or anisette; that stays with the user's sideloader.
   - **App Store Connect upload:** future milestone via SSH Mac (`xcrun altool`/`xcrun notarytool`/Transporter) or CI; credentials referenced, never stored in project.
4. `.app` directories are zipped on demand for simulator/debug artifacts.

No Apple signing logic is reimplemented in Linumac beyond invoking existing tools (`xcodebuild`, `zsign`, `ldid`).

### 5.7 Device Layer

**Interface** (`linumac/devices/base.py`): `list_devices()`, `pair()`, `install(artifact, device)`, `launch(bundle_id, device)`, `stream_logs(device)`, `crash_reports(device)`, `capabilities()`.

Providers:

| Provider | Platform | Mechanism | Capabilities | Notes |
|---|---|---|---|---|
| `libimobiledevice` | Linux PC (host kernel; accessible inside proot if `usbmuxd` socket is reachable) | `idevice_id -l`, `idevicepair`, `ideviceinfo`, `ideviceinstaller`, `idevicedebug`, `idevicesyslog`, `idevicecrashreport` | list, pair, install, launch (debug), syslog, crashes | Requires `usbmuxd` + udev rules on host; ship `scripts/udev/39-linumac-iphone.rules`. |
| `remote-mac` | Anywhere (through SSH Mac backend) | delegate to `xcrun devicectl` on Mac (USB or network-paired) | list, install, launch, logs (limited) | Phone/proot-friendly path. |
| `lan-sideload` | Phone or PC | tokenized HTTP download of `.ipa` + QR code | export only | User completes install in sideloading app. |
| `pymobiledevice3` (experimental) | Linux / proot | Python `pymobiledevice3` wireless lockdown/RemoteXPC; userspace tunnel where supported | list, install, syslog (varies by iOS version) | Opt-in; iOS 17+ tunnel support is version-dependent and may need root/utun; treated as best-effort. |

`linumac doctor` reports which providers are usable. On Termux/proot, the device panel advertises `remote-mac` and `lan-sideload`; on Linux PC, `libimobiledevice` appears when `usbmuxd` sees a device.

### 5.8 Language Intelligence (LSP)

Tiered strategy:

1. **Tier 0 (always):** CodeMirror 6 Swift/TOML/JSON/Shell grammars, bracket matching, indentation, basic snippets. Works offline on any device.
2. **Tier 1 (local):** `sourcekit-lsp` from a Swift-for-Linux toolchain, if installed, for pure Swift packages (`swift-package` template) and non-Apple-API files. Daemon spawns it and bridges stdio ↔ WebSocket LSP framing; document sync mirrors editor buffers (including unsaved edits) via in-memory overlay.
3. **Tier 2 (remote):** `linumac/lsp/proxy.py` opens `ssh <host> sourcekit-lsp` (or a helper script setting `SDKROOT`/toolchain on the Mac) and tunnels JSON-RPC over SSH stdio to the browser. Gives real iOS completions/diagnostics when the SSH Mac backend is configured. If the Mac is unreachable, UI shows "LSP offline — syntax only".

LSP features surfaced: diagnostics, completion, hover, go-to-definition (where provided), document symbols. External editors can run `linumac lsp` as a stdio server (spawns local or proxies remote).

### 5.9 Proot / Linux Runtime Adapter

- **Detection (`linumac/proot/detect.py`):** flags for Termux (`PREFIX` containing `com.termux`, `/data/data/com.termux`), proot (presence of `/proc/self/status` peculiarities, `PROOT_*` env, `proot` binary, distro id), architecture (`uname -m`), filesystem type of project dir (for watcher choice).
- **Bootstrap (`scripts/proot-bootstrap.sh` + `linumac proot init`):**
  - On Termux: install `proot-distro` if needed, `proot-distro install ubuntu` (or `debian`), log into it, then install: `python3`, `git`, `openssh-client`, `rsync`, `curl`, optional `libimobiledevice` tools (`ideviceinstaller`, `libimobiledevice-utils`), optional `zsign`/`ldid`, optional Swift toolchain (documented size warning; optional for local LSP).
  - Writes a `linumac` launcher inside the proot distro and a Termux-side helper that runs `termux-wake-lock` before `linumac serve` and releases it on exit.
  - Linux desktop bootstrap is a plain `install.sh` or `pipx`-style install of the repo (no root needed for user install; udev rules need root once for USB).
- **Performance adaptations:**
  - No large dependency trees; static web bundle; Python stdlib.
  - Polling watcher fallback; debounce edits.
  - Build work happens remotely (SSH/CI), keeping phone CPU/battery usage to editing + logs.
  - Artifact storage in project `.linumac/` with pruning policy (keep last N builds; configurable).
- **Networking:** daemon shares the phone's network namespace; `127.0.0.1` reachable from the phone browser. For PC→phone or phone→PC LAN mode, explicit `--host` + token (+ optional TLS).
- **Storage paths:** Linux uses XDG (`~/.config/linumac`, `~/.local/state/linumac`); Termux/proot uses the proot home; projects on Android shared storage work but trigger polling watcher and slower builds; docs recommend Termux home with git remotes.
- **Known proot caveats documented in `docs/PROOT.md`:** no USB device access from Android, no systemd services (daemon launched manually / via Termux:Boot script if desired), occasional `inotify`/PTY quirks with fallbacks, Android process killing (wake lock + auto-reconnect + state on disk).

---

## 6. Interfaces

### 6.1 Configuration — `Linumac.toml`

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
# use_xcodegen = true

[backends.gh]
type = "github-actions"
repo = "owner/MyApp"
workflow = "ios.yml"
artifact_name = "ios-ipa"

[backends.local]
type = "local-cross"
sdk_path = "~/ios-sdk"
signer = "zsign"                       # zsign | ldid
cert = "~/.config/linumac/certs/dev.p12"
profile = "~/.config/linumac/certs/dev.mobileprovision"

[devices]
installer = "auto"                     # auto | libimobiledevice | remote-mac | lan-sideload

[ui]
theme = "dark"
```

Config precedence: CLI flags > project `Linumac.toml` > user `~/.config/linumac/config.toml` > defaults.

### 6.2 Daemon API (localhost, token-authenticated)

REST (JSON):
- `GET /api/state` — daemon info, project info, active backends/capabilities, devices, recent builds.
- `GET /api/files/tree?path=` · `GET /api/files/read?path=` · `PUT /api/files/write` · `POST /api/files/create|rename|delete` · `POST /api/files/search` — workspace-jailed file operations.
- `POST /api/builds` `{backend?, configuration?, scheme?}` → `{build_id}`; `POST /api/builds/<id>/cancel`; `GET /api/builds` · `GET /api/builds/<id>` · `GET /api/builds/<id>/artifact` (download).
- `GET/POST/PUT/DELETE /api/backends[/<id>]`; `POST /api/backends/<id>/test`.
- `GET /api/devices`; `POST /api/devices/<id>/install` `{artifact_id}`; `POST /api/devices/<id>/launch` `{bundle_id}`; `POST /api/devices/<id>/pair`; `GET /api/devices/<id>/crashes`.
- `GET /api/export/<artifact_id>` → LAN download URL + QR payload.

WebSocket (`/ws?token=...`), multiplexed JSON frames `{channel, ...}`:
- `build.log` / `build.status` / `build.diagnostics` streams per build.
- `lsp.<session>` JSON-RPC passthrough.
- `terminal.<session>` binary/text stdin/stdout/resize/exit.
- `device.logs.<device>` syslog lines.
- `fs.events` file changes; `sim.screenshot` base64 JPEG frames (remote Mac).

### 6.3 Extension points

- **Backends/devices/LSP providers:** Python classes registered in `linumac/backends/registry.py` / `linumac/devices/registry.py`; optional third-party plugins discovered from `~/.config/linumac/plugins/*.py` exposing `register(registry)`. Plugin API is versioned and loaded with the user's trust (no sandboxing; documented).
- **Templates:** directory + `template.toml` metadata; `linumac init --template <dir>` supports local template paths.

---

## 7. Key Flows

### 7.1 Phone (Termux/proot) + SSH Mac — full loop

```
Phone browser (PWA)         linumacd (proot)              Mac (SSH)                    iPhone
      │  edit file                │                          │                            │
      ├─────── PUT /api/files ───►│                          │                            │
      │                           │                          │                            │
      │  click Build              │                          │                            │
      ├─────── POST /api/builds ─►│                          │                            │
      │                           ├── rsync/tar over ssh ──►│                            │
      │                           │                          ├─ xcodegen + xcodebuild ────┤
      │◄── WS build.log ──────────┤◄── stream stdout ────────┤   archive/export           │
      │◄── WS build.status ───────┤                          │                            │
      │                           │◄── fetch .ipa ───────────┤                            │
      │                           │                          │                            │
      │  tap Install              │                          │                            │
      ├─────── POST install ─────►├── devicectl install ────►├───────────────────────────►│
      │                           │                          │                            │
      │  tap Logs                 │                          │                            │
      │◄── WS device.logs ────────┤◄── (remote or local) ────┤                            │
```

### 7.2 Linux PC + USB device — no Mac needed at runtime

```
linumacd (Linux) ──build──► backend (SSH Mac or CI) ──.ipa──► .linumac/builds/<id>/
      │
      ├─ ideviceinstaller -i MyApp.ipa ──► usbmuxd ──USB──► iPhone
      ├─ idevicedebug run com.example.myapp ──────────────► iPhone
      └─ idevicesyslog ───────────────────────────────────► streamed to PWA/CLI
```

### 7.3 GitHub Actions flow (no Mac owned)

```
linumacd ── gh workflow run ios.yml ──► GitHub Actions (macos runner)
   │                                          │ xcodegen, keychain, xcodebuild archive/export
   │◄── poll run status + logs ───────────────┤ upload-artifact (ipa)
   │◄── gh run download ──────────────────────┘
   └─ artifact stored locally → install/export/QR as in §5.6
```

---

## 8. Repository Layout

```
Linumac/
├── Linumac_Architecture.md        # this document
├── README.md
├── pyproject.toml                 # package metadata + console script `linumac`
├── bin/
│   └── linumac                    # thin launcher (python -m linumac.cli)
├── src/linumac/
│   ├── __init__.py
│   ├── cli.py
│   ├── config.py                  # Linumac.toml + user config load/validate (tomllib)
│   ├── doctor.py
│   ├── core/
│   │   ├── project.py             # init/import/templates, path jail
│   │   ├── fs.py                  # file ops, search, watcher (inotify/poll)
│   │   ├── proc.py                # subprocess/PTY helpers, cancellation
│   │   ├── artifacts.py           # build history, sha256, prune
│   │   └── qr.py                  # pure-Python QR (or optional qrencode)
│   ├── daemon/
│   │   ├── server.py              # HTTP server, routing, static serving
│   │   ├── auth.py                # token/cookie/origin checks
│   │   ├── ws.py                  # minimal WebSocket implementation
│   │   └── api.py                 # REST handlers
│   ├── backends/
│   │   ├── base.py                # BuildBackend protocol, BuildRequest/Result
│   │   ├── registry.py
│   │   ├── ssh_mac.py
│   │   ├── github_actions.py
│   │   ├── local_cross.py         # experimental
│   │   └── parsers.py             # xcodebuild diagnostics parser
│   ├── devices/
│   │   ├── base.py
│   │   ├── registry.py
│   │   ├── libimobiledevice.py
│   │   ├── remote_mac.py
│   │   ├── lan_sideload.py
│   │   └── pymobiledevice3.py     # experimental
│   ├── lsp/
│   │   ├── broker.py              # WS <-> stdio JSON-RPC bridge
│   │   ├── local_sourcekit.py
│   │   └── remote_proxy.py
│   └── proot/
│       ├── detect.py
│       └── bootstrap.py
├── web/                           # prebuilt static PWA (no runtime build)
│   ├── index.html
│   ├── app.js  /  modules/
│   ├── style.css
│   ├── manifest.webmanifest
│   ├── sw.js
│   └── vendor/                    # CodeMirror 6, xterm.js bundles (+ licenses)
├── templates/
│   ├── swiftui-app/
│   ├── uikit-app/
│   ├── swift-package/
│   └── empty/
├── scripts/
│   ├── proot-bootstrap.sh
│   ├── install.sh
│   └── udev/39-linumac-iphone.rules
├── docs/
│   ├── BACKENDS.md                # SSH Mac setup, CI secrets, local-cross prerequisites
│   ├── DEVICES.md                 # pairing, sideloading, USB udev, wireless caveats
│   ├── PROOT.md                   # Termux/proot bootstrap and caveats
│   └── SECURITY.md
└── tests/
    ├── test_config.py  test_fs.py  test_api.py  test_ws.py
    ├── fake_backend.py  fake_device.py
    └── test_flows.py              # end-to-end with fakes (no Mac/device required)
```

---

## 9. Security Model

- **Network exposure:** loopback-only by default. LAN mode is explicit (`--host`), still token-authenticated; optional TLS (`--cert/--key`); UI warns that plain HTTP on LAN is not encrypted.
- **Auth:** per-run 256-bit token; `HttpOnly` + `SameSite=Strict` cookie for browser; `Authorization: Bearer` for CLI/API; WS validates token + `Origin`. No token in logs; URL token stripped from history via redirect to cookie session.
- **Filesystem jail:** every file API path resolved with `Path.resolve()` and verified to be inside the active project root (or explicitly allowed roots); symlink escapes rejected; upload size limits; no serving arbitrary files.
- **Command execution:** subprocesses use argv lists (never `shell=True` with user input); SSH uses `BatchMode=yes`, strict host-key checking, configurable known_hosts; no password prompting in daemon; rsync remote paths shell-quoted/validated.
- **Secrets:** SSH keys referenced from `~/.ssh` (never copied into project or synced); Apple credentials live on the Mac/CI secret store; local cert/profile files referenced by path and expected mode `0600`; no secrets in `.linumac/` artifacts or logs (log redaction for env values).
- **Artifacts:** stored under `.linumac/builds/<id>/`; served only via authenticated endpoints; sha256 recorded; downloaded CI artifacts verified against checksum where available.
- **Plugins:** local code with user privileges; loading requires explicit opt-in; documented as trusted code.
- **Privacy:** no telemetry; no external network calls except to configured backends and (if used) GitHub API.

---

## 10. Platform Capability Matrix

| Capability | Linux PC | Termux + proot (phone) | SSH Mac backend | GitHub Actions backend | Local cross (exp.) |
|---|---|---|---|---|---|
| Edit / scaffold / git | ✅ | ✅ | — | — | — |
| Syntax highlighting | ✅ | ✅ | — | — | — |
| Local Swift LSP | ✅ (if Swift installed) | ⚠️ (large toolchain; optional) | — | — | — |
| Full iOS LSP | via proxy | via proxy | ✅ | ❌ | ❌ |
| Build + sign + IPA | via backend | via backend | ✅ | ✅ | ⚠️ user SDK/cert |
| Simulator preview stream | via proxy | via proxy | ✅ | ❌ | ❌ |
| USB device install | ✅ (`usbmuxd`) | ❌ (no USB in proot) | ✅ (device on Mac) | ❌ | ✅ (if signed) |
| Network/remote install | via backend | via backend | ✅ (`devicectl`) | ❌ | ❌ |
| IPA export / QR → sideloader | ✅ | ✅ | ✅ | ✅ | ✅ |
| Device syslog | ✅ USB | remote / exp. wireless | ⚠️ limited | ❌ | ⚠️ |
| Runs offline (editing) | ✅ | ✅ | — | — | ✅ |

---

## 11. Milestones

| Milestone | Deliverable | Exit criteria |
|---|---|---|
| **M0 — Skeleton** | Package layout, CLI (`init`, `serve`, `doctor`), `Linumac.toml`, templates (`swiftui-app`, `swift-package`, `empty`), daemon with auth + file API + static PWA, CodeMirror editor, file tree, terminal, gitignore/README. | `linumac init && linumac serve` opens IDE in browser; create/edit/save files on Linux and in proot; `doctor` reports environment. |
| **M1 — SSH Mac build** | `ssh-mac` backend: probe, sync (rsync + tar fallback), xcodegen, archive/export, artifact fetch, live logs, diagnostics parsing, cancel, build history. | A template app builds to a signed `.ipa` from Linux and from Termux/proot against a real Mac; logs stream live; failures show clickable diagnostics. |
| **M2 — Devices & install** | `libimobiledevice` provider (list/pair/install/launch/syslog), `remote-mac` install, `lan-sideload` export + QR, artifact download UI, device panel. | On Linux PC: install + launch on a cabled iPhone and stream syslog. On phone: IPA downloads via LAN QR and installs via user's sideloader; remote-mac install works for network-paired device. |
| **M3 — CI backend** | `github-actions` backend, workflow generator, secret documentation, `gh` + REST fallback, artifact download, UI status/logs. | Project builds and returns a signed IPA via GitHub Actions without owning a Mac. |
| **M4 — LSP & mobile polish** | LSP broker (local `sourcekit-lsp` + remote SSH proxy), CodeMirror diagnostics/completion UI, mobile touch key row, PWA manifest/service worker, wake-lock launcher, polling watcher, reconnect logic, `proot-bootstrap.sh`. | Full edit → diagnostics → build loop on phone in proot; PWA installs on localhost; remote LSP shows iOS completions when Mac configured. |
| **M5 — Hardening** | Security review checklist, path-jail tests, fake-backend/device e2e tests, artifact pruning, docs (`BACKENDS`, `DEVICES`, `PROOT`, `SECURITY`), error/UX polish. | Test suite green on Linux; manual smoke test on Termux/proot; documented known limitations. |
| **M6 — Optional / experimental** | Simulator screenshot stream from SSH Mac, `pymobiledevice3` wireless provider, `local-cross` backend, App Store Connect upload via backend, plugin loader. | Each feature marked experimental with capability flags and docs. |

---

## 12. Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| User has no Mac and no CI signing secrets | Cannot produce installable IPA | Document CI setup thoroughly; offer local-cross experimental path; export unsigned artifacts where possible. |
| GitHub Actions macOS minutes/cost | Slow or costly builds | Manual `workflow_dispatch` only; cache DerivedData; clear latency indicators; SSH Mac preferred when available. |
| Proot overhead / low phone RAM | Sluggish UI, killed daemon | Stdlib-only daemon, prebuilt static assets, no heavy deps, polling watcher, remote builds, state persisted on disk, PWA auto-reconnect. |
| Android kills Termux background process | Daemon stops mid-build | `termux-wake-lock` helper, builds executed on remote backend survive; daemon marks interrupted builds on restart; foreground notification guidance. |
| Xcode project generation drift | Build failures on Mac/CI | XcodeGen `project.yml` as source of truth; optional checked-in `.xcodeproj`; `doctor` validates backend tool availability. |
| LSP unavailable without SDK | Poor editing on CI-only/phone setups | Tiered LSP (syntax → local SwiftPM → remote proxy); clear UI status; external editor support via `linumac lsp`. |
| Secret leakage via config/logs | Credential exposure | References only in config; redaction in logs; secrets stay on Mac/CI; file permission checks. |
| Apple policy / signing changes | Sideload or CI flows break | Keep signing delegated to Xcode/standard tools; isolate sideloading to export + user's own sideloader; document policy caveats. |
| Proot quirks (PTY, inotify, sockets) | Feature failures on some devices | Runtime fallbacks (pipe terminal, polling watcher), `doctor` diagnostics, `docs/PROOT.md` troubleshooting. |
| `.ipa` size over LAN/CI | Slow transfers, storage bloat | Build pruning (`prune_keep`), gzip where applicable, artifact size shown, streaming downloads. |

---

## 13. Open Questions for Review

1. **UI scope for v0:** confirm the local web IDE + CLI daemon approach (vs. CLI-first only). The doc assumes web IDE + CLI together from M0.
2. **Primary build path:** SSH Mac or GitHub Actions first? Doc orders SSH Mac first (better DX, LSP, simulator) with CI in M3; swap if no Mac is available.
3. **Phone UX priority:** should the PWA be optimized for one-handed phone use (bottom tabs, touch keys) from M0, or desktop-first and mobile-polished in M4?
4. **Signing/sideload stance:** confirm that Linumac should only export `.ipa` for the user's own sideloader and never handle Apple ID/anisette itself. (Doc assumes yes.)
5. **Local cross-compile:** keep as experimental M6, or drop entirely to reduce scope?
6. **Naming/config:** `Linumac.toml`, port `4310`, package name `linumac` — any preferences?
7. **Plugin API:** needed in v1, or keep extension points internal until the core loop is stable?

---

*End of architecture document. Awaiting review before implementation.*
