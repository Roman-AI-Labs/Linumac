# Build Backends

Linumac never bundles Apple SDK bits. Every build is delegated to a backend that
declares its capabilities via `probe()`. Configure backends in `Linumac.toml`
under `[backends.<id>]` or with `linumac backend add`.

## SSH Mac backend (`type = "ssh-mac"`) — primary

Builds, signs, and exports on a Mac you control over SSH using stock
`xcodebuild` / `xcrun`. Nothing needs to be installed on the Mac except Xcode,
command line tools, an SSH key, and optionally `xcodegen` (Linumac downloads a
pinned XcodeGen release into the remote work directory if it is missing and
`project.yml` exists).

### Mac prerequisites

- macOS with Xcode installed and selected: `xcode-select -p`
- `ssh` key authentication from Linux/Termux (`BatchMode=yes`)
- Host key present in `known_hosts` (strict host key checking is on by default;
  use `strict_host_key = false` only if you understand the trade-off)
- An Apple ID / signing team configured in Xcode (automatic signing) or a
  provisioning profile + certificate on the Mac (manual signing)

### Configure

```sh
linumac backend add mac-mini \
  --type ssh-mac \
  --host mac.local \
  --user builder \
  --identity ~/.ssh/linumac_ed25519 \
  --remote-dir ~/linumac/MyApp \
  --team-id ABCDE12345 \
  --export-method development
```

Optional keys: `port`, `xcodeproj`, `use_xcodegen` (default `true`),
`strict_host_key` (default `true`), `known_hosts`, `ssh_timeout`,
`keep_remote_build`.

### Build flow

1. **Probe** — `ssh host 'xcodebuild -version && xcode-select -p ...'` (cached 30 s).
2. **Sync** — `rsync -az --delete` with excludes (`.git`, `.linumac`,
   `DerivedData`, `.build`); falls back to `tar -czf - | ssh tar -xzf -` when
   `rsync` is missing (common in proot). Credentials are never synced.
3. **Generate** — if `project.yml` exists, runs `xcodegen generate` on the Mac.
4. **Archive** — `xcodebuild archive` for `generic/platform=iOS` into
   `<remote_dir>/build/<scheme>.xcarchive`.
5. **Export** — uploads a generated `ExportOptions.plist` and runs
   `xcodebuild -exportArchive` (`method` = `development`, `ad-hoc`, or
   `app-store-connect`).
6. **Fetch** — downloads the `.ipa` into the build directory and records its
   sha256/size.
7. **Logs/diagnostics** — remote stdout/stderr is streamed line by line;
   `file:line:col: error|warning:` lines are parsed into clickable diagnostics.
8. **Cancel** — kills the local SSH process group and best-effort `pkill`s the
   remote archive process.

Capabilities: build, signing, IPA, remote device install (`xcrun devicectl`),
remote LSP (`sourcekit-lsp` over SSH), simulator screenshot stream, remote USB
install when the iPhone is plugged into the Mac.

### LSP and simulator

`linumac lsp --remote` (or the web IDE when `project.yml`/`.xcodeproj` exists
and an SSH Mac backend is configured) runs `ssh host sourcekit-lsp` and tunnels
JSON-RPC over stdio/WebSocket. Simulator controls are available through
`xcrun simctl` on the Mac (`list_devices`, `screenshot`, `install`, `launch`).

## GitHub Actions backend (`type = "github-actions"`)

For users without a Mac. Requires a GitHub repo and either the `gh` CLI
authenticated (`gh auth login`) or `GITHUB_TOKEN` / `GH_TOKEN` (or
`~/.config/linumac/secrets.json` with `{"github_token": "..."}`).

```sh
linumac backend add gh --type github-actions --repo owner/MyApp --workflow ios.yml
linumac -C MyApp backend add gh --type github-actions --repo owner/MyApp
# generate .github/workflows/ios.yml from the web IDE or:
curl -X POST -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:4310/api/backends/gh/workflow
```

Workflow shape (macOS runner, `workflow_dispatch` only): checkout → install/run
XcodeGen → import certificate into a temporary keychain → install provisioning
profile → `xcodebuild archive` + `-exportArchive` → `actions/upload-artifact`
named `ios-ipa`.

Repository secrets expected:

| Secret | Purpose |
|---|---|
| `BUILD_CERTIFICATE_BASE64` | base64 of your distribution/development `.p12` |
| `P12_PASSWORD` | password for the `.p12` |
| `PROVISIONING_PROFILE_BASE64` | base64 of the `.mobileprovision` |
| `PROVISIONING_PROFILE_UUID` | UUID of the provisioning profile |
| `TEAM_ID` | Apple Developer team ID |
| `KEYCHAIN_PASSWORD` | arbitrary temporary keychain password |

The backend triggers via `gh workflow run` (or REST `dispatches`), polls the run
status, fetches logs/diagnostics, downloads the artifact (`gh run download` or
REST zip), and stores the `.ipa` like any other build. Latency is typically
2–8 minutes including queue time; capabilities exclude LSP, simulator, and
direct device install.

## Local cross-compile backend (`type = "local-cross"`) — experimental

Opt-in path for jailbroken devices or local signing experiments with no Mac.
It requires **user-supplied** components (Linumac never downloads Apple SDKs):

- iOS SDK sysroot extracted from your own Xcode (`sdk_path`)
- Swift-for-Linux / cross toolchain (`swiftc`) or `clang` targeting
  `arm64-apple-ios<deployment>`
- Optional signer: `zsign` with cert + provisioning profile, or `ldid` for
  pseudo-signing / jailbreak

```toml
[backends.local]
type = "local-cross"
sdk_path = "~/ios-sdk"
signer = "zsign"
cert = "~/.config/linumac/certs/dev.p12"
profile = "~/.config/linumac/certs/dev.mobileprovision"
```

Limitations: no `actool` (asset catalogs are skipped), no `ibtool`
(storyboards/nibs unsupported — use programmatic SwiftUI/UIKit), no simulator,
no LSP unless you configure `sourcekit-lsp` with the SDK yourself. It is
labeled experimental in `doctor`, CLI output, and the UI.

## Future: macOS VM backend (`type = "mac-vm"`)

Out of scope for the core milestones (KVM Linux host only; Apple EULA caveats).
Reserved as a plugin extension point.

## Backend config reference

```toml
[build]
backend = "mac-mini"        # default backend id
configuration = "Debug"     # Debug | Release
prune_keep = 10             # keep last N finished builds

[backends.mac-mini]
type = "ssh-mac"
host = "mac.local"
user = "builder"
identity = "~/.ssh/linumac_ed25519"   # reference only
remote_dir = "~/linumac/MyApp"
team_id = "ABCDE12345"
export_method = "development"          # development | ad-hoc | app-store-connect
# use_xcodegen = true
```

## Plugins

Trusted local plugins in `~/.config/linumac/plugins/*.py` are loaded at CLI
startup and may expose `register(registry)` to call
`registry.register_backend_type("my-type", MyBackend)`. Plugins run with your
user privileges and are not sandboxed. Keep them out of untrusted project repos.
