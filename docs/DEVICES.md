# Devices, Install, and Sideloading

Linumac aggregates device providers and reports their capabilities honestly in
`linumac doctor`, `/api/state`, and the Devices panel. Nothing installs or
signs through Apple ID credentials; Linumac only invokes existing tools.

## Providers

| Provider | Where it works | Capabilities | Notes |
|---|---|---|---|
| `libimobiledevice` | Linux PC with `usbmuxd` | list, pair, install, launch (debug), syslog, crash reports | Requires USB access on the host; not usable inside Android proot. |
| `remote-mac:<backend>` | Anywhere via an `ssh-mac` backend | list, install, launch via `xcrun devicectl` | Works for USB or network-paired devices on the Mac; syslog streaming is limited. |
| `lan-sideload` | Phone or PC | export `.ipa` via tokenized LAN URL + QR | User completes install in their own sideloading app (AltStore/SideStore/etc.). |
| `pymobiledevice3` | Linux / proot (experimental) | list, install, syslog | Opt-in, version-dependent; iOS 17+ tunnels may need root/utun. |

## Linux PC over USB

1. Install `usbmuxd` and libimobiledevice tools:
   ```sh
   sudo apt install usbmuxd libimobiledevice6 libimobiledevice-utils ideviceinstaller
   ```
2. Install udev rules and replug the iPhone:
   ```sh
   ./scripts/install.sh --udev
   ```
3. Verify visibility:
   ```sh
   linumac devices
   linumac -C MyApp doctor
   ```
4. Trust the computer on the iPhone; pair if needed:
   ```sh
   linumac -C MyApp devices
   ```
   Pairing is also exposed via `POST /api/devices/<udid>/pair` (uses
   `idevicepair`).

Install, launch, and logs:

```sh
linumac -C MyApp run --device <UDID>
linumac -C MyApp logs --device <UDID>
```

The daemon uses `ideviceinstaller -i <ipa>`, `idevicedebug run <bundle-id>`,
`idevicesyslog -u <udid>`, and `idevicecrashreport`.

## Phone / proot (no USB)

Termux/proot cannot see cabled iPhones without root. Use one of:

- **Remote Mac:** configure an `ssh-mac` backend; its devices appear as
  `remote-mac:<id>` and can be installed/launched with `xcrun devicectl`.
- **LAN sideload:** after a successful build, open **Export QR** in the web IDE
  (or run `linumac export-ipa <build-id>` / `linumac export-ipa path/to/App.ipa`).
  The iPhone scans the QR, downloads the `.ipa` over your LAN using a
  short-lived tokenized URL, and opens it in your sideloading app.
- **Experimental wireless:** install `pymobiledevice3`; the provider will appear
  in `doctor` when available.

Linumac intentionally does not implement Apple ID auth or anisette; signing and
installation outside the Mac remain with Xcode/CI and your chosen sideloader.

## LAN export security

- The QR URL includes a per-artifact export token derived from the daemon
  session token (`HMAC(token, "export:<build_id>")`); it is valid only for that
  artifact while the daemon runs.
- Export URLs are served by the daemon even in loopback mode if you provide a
  `base` URL; for phone downloads start `linumac serve --host 0.0.0.0` (LAN mode)
  or use `linumac export-ipa`, which runs a temporary single-artifact HTTP
  server on port 4311.
- Plain HTTP on a LAN is not encrypted. Use `--cert/--key` with `linumac serve`
  if you need TLS; the web IDE PWA install is only available on localhost (or
  HTTPS), not plain LAN HTTP.
- Treat the IPA as sensitive: it may contain provisioning profiles and app data.

## Crash reports and logs

- `GET /api/devices/<udid>/crashes` or the Devices panel **Crashes** button
  returns paths fetched by `idevicecrashreport`.
- Streaming syslog subscribes to WebSocket channel `device.logs.<udid>`; the
  server starts the provider stream on subscribe and stops it when the last
  subscriber leaves.

## Troubleshooting

- **`idevice_id -l` prints nothing:** check cable (data-capable), unlock and
  trust the phone, ensure `usbmuxd` is running (`systemctl status usbmuxd`), and
  verify udev rules/permissions. In proot, the host kernel's usbmuxd socket is
  usually unreachable.
- **Install fails with signing errors:** the IPA must be signed for the device
  UDID (development/ad-hoc profile) or use a sideloading app's own re-signing.
- **Device appears on Mac but not in Linumac:** run
  `linumac -C MyApp backend test <mac-id>` to verify SSH/Xcode access; check
  `xcrun devicectl list devices` on the Mac.
