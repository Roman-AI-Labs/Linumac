#!/data/data/com.termux/files/usr/bin/bash
# Linumac Termux + proot-distro bootstrap.
# Run inside Termux (not inside the proot distro). Safe to re-run.
set -euo pipefail

DISTRO="${LINUMAC_DISTRO:-ubuntu}"
PROJECT_DIR="${LINUMAC_PROJECT:-$HOME/linumac-project}"

echo "==> Installing Termux packages"
pkg update -y
pkg install -y proot-distro termux-api git openssh rsync curl

if ! proot-distro list --installed 2>/dev/null | grep -qx "$DISTRO"; then
  echo "==> Installing proot distro: $DISTRO"
  proot-distro install "$DISTRO"
fi

echo "==> Installing packages inside $DISTRO"
proot-distro login "$DISTRO" -- bash -lc '
  set -e
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y --no-install-recommends python3 git openssh-client rsync curl ca-certificates
  # Optional USB/device tooling (usually cannot see USB from Android proot):
  apt-get install -y --no-install-recommends libimobiledevice-utils ideviceinstaller 2>/dev/null || true
'

mkdir -p "$HOME/bin"
cat > "$HOME/bin/linumac" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
# Linumac launcher: holds a Termux wake lock while the daemon runs.
set -e
termux-wake-lock || true
trap 'termux-wake-unlock || true' EXIT INT TERM
exec proot-distro login ${DISTRO} -- bash -lc 'cd "\${LINUMAC_PROJECT:-$PROJECT_DIR}" && linumac "\$@"' -- "\$@"
EOF
chmod +x "$HOME/bin/linumac"

cat <<EOF
Bootstrap complete.

1. Copy or clone the Linumac repository inside the $DISTRO proot home (not on shared storage):
   proot-distro login $DISTRO
   cd ~ && git clone <your-linumac-repo> linumac && cd linumac
2. Install the launcher inside the distro:
   ./scripts/install.sh
3. Start the workbench from Termux:
   export LINUMAC_PROJECT=~/MyApp
   ~/bin/linumac serve --port 4310
4. Open the printed tokenized URL in your phone browser (localhost is a secure context, so the PWA can be installed).
EOF
