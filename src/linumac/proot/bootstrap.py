"""Termux/proot-distro bootstrap instructions and launcher generation."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from linumac.core.proc import run_command
from linumac.proot.detect import detect_environment
from linumac.util import user_config_dir


LAUNCHER_TEMPLATE = """#!/data/data/com.termux/files/usr/bin/bash
# Linumac launcher: holds a Termux wake lock while the daemon runs.
set -e
termux-wake-lock || true
trap 'termux-wake-unlock || true' EXIT INT TERM
exec proot-distro login {distro} -- bash -lc 'cd "${{LINUMAC_PROJECT:-$HOME}}" && linumac serve "$@"' -- "$@"
"""


def bootstrap_script(distro: str = "ubuntu") -> str:
    d = shlex.quote(distro)
    return f"""#!/data/data/com.termux/files/usr/bin/bash
# Linumac Termux + proot-distro bootstrap.
set -e
pkg update -y
pkg install -y proot-distro termux-api git openssh rsync curl
if ! proot-distro list --installed 2>/dev/null | grep -qx {d}; then
  proot-distro install {d}
fi
proot-distro login {d} -- bash -lc '
  set -e
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y --no-install-recommends python3 git openssh-client rsync curl ca-certificates
  # Optional device/signing tooling (best effort; not available in all distros):
  apt-get install -y --no-install-recommends libimobiledevice-utils ideviceinstaller 2>/dev/null || true
'
mkdir -p ~/bin
cat > ~/bin/linumac <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
set -e
termux-wake-lock || true
trap "termux-wake-unlock || true" EXIT INT TERM
exec proot-distro login {d} -- bash -lc "cd \\"${{LINUMAC_PROJECT:-$HOME}}\\" && linumac \\"$@\\"" -- "$@"
EOF
chmod +x ~/bin/linumac
echo "Bootstrap complete. Add the Linumac repo inside {d} and run: pip install -e . (or ./bin/linumac serve)"
"""


def write_termux_launcher(distro: str = "ubuntu", dest: Path | None = None) -> Path:
    target = dest or (user_config_dir() / "linumac-termux-launcher.sh")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(LAUNCHER_TEMPLATE.format(distro=shlex.quote(distro)), encoding="utf-8")
    try:
        os.chmod(target, 0o755)
    except OSError:
        pass
    return target


def proot_init(execute: bool = False, distro: str = "ubuntu") -> dict[str, Any]:
    env = detect_environment()
    script = bootstrap_script(distro)
    result: dict[str, Any] = {
        "environment": env.to_dict(),
        "distro": distro,
        "executed": False,
        "instructions": script,
    }
    if execute:
        if not env.is_termux:
            result["message"] = "Not running in Termux; refusing to execute pkg/proot-distro commands."
            return result
        res = run_command(["bash", "-lc", script], timeout=1800)
        result["executed"] = True
        result["returncode"] = res.returncode
        result["output"] = res.output[-4000:]
        result["message"] = "Bootstrap finished." if res.returncode == 0 else "Bootstrap failed; see output."
    else:
        result["message"] = (
            "Run the printed script inside Termux (or rerun with --execute on Termux)."
        )
    return result
