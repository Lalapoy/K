"""Keep K listening for "Hey K" in the background on macOS (a LaunchAgent).

``k agent install`` writes ``~/Library/LaunchAgents/<label>.plist`` that runs
K hands-free at login and restarts it if it stops, so you never have to open
Terminal. ``k agent uninstall`` removes it; ``k agent status`` reports it.
Output goes to ``~/Library/Logs/K.log``.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

LABEL = "ai.k.assistant"
WHATSAPP_LABEL = "ai.k.whatsapp"


def plist_path(home: Path | None = None, label: str = LABEL) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{label}.plist"


def log_path(home: Path | None = None, label: str = LABEL) -> Path:
    name = "K.log" if label == LABEL else "K-whatsapp.log"
    return (home or Path.home()) / "Library" / "Logs" / name


def build_plist(
    python: str | None = None,
    home: Path | None = None,
    extra_args: list[str] = (),
    label: str = LABEL,
) -> dict:
    """The LaunchAgent definition: run ``python -m openjarvis.k.cli`` forever."""
    home = home or Path.home()
    # launchd starts with a bare PATH; Homebrew tools (espeak-ng, ollama) live here.
    path = ":".join(
        ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin"]
    )
    env = {
        "PATH": path,
        "PYTHONUNBUFFERED": "1",
        "JARVIS_SKIP_MODEL_PICK": "1",
        # Voice turns are short; a 4k context keeps the local model ~1 GB
        # smaller, which matters on an 8 GB Mac.
        "JARVIS_NUM_CTX": os.environ.get("JARVIS_NUM_CTX", "4096"),
    }
    if os.environ.get("OPENJARVIS_HOME"):
        env["OPENJARVIS_HOME"] = os.environ["OPENJARVIS_HOME"]
    log = str(log_path(home, label))
    return {
        "Label": label,
        "ProgramArguments": [
            python or sys.executable,
            "-m",
            "openjarvis.k.cli",
            *extra_args,
        ],
        "WorkingDirectory": str(home),
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        "KeepAlive": True,
        # Don't spin if something is broken (e.g. Ollama not running yet).
        "ThrottleInterval": 15,
        "ProcessType": "Interactive",
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["launchctl", *args], capture_output=True, text=True, check=False
    )


def install(extra_args: list[str] = (), label: str = LABEL) -> Path:
    path = plist_path(label=label)
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path(label=label).parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    if path.exists():
        _launchctl("bootout", domain, str(path))
    with open(path, "wb") as fh:
        plistlib.dump(build_plist(extra_args=list(extra_args), label=label), fh)
    result = _launchctl("bootstrap", domain, str(path))
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "launchctl bootstrap failed")
    return path


def uninstall(label: str = LABEL) -> bool:
    path = plist_path(label=label)
    if not path.exists():
        return False
    _launchctl("bootout", f"gui/{os.getuid()}", str(path))
    path.unlink()
    return True


def status(label: str = LABEL) -> str:
    if not plist_path(label=label).exists():
        return "not installed"
    result = _launchctl("print", f"gui/{os.getuid()}/{label}")
    if result.returncode != 0:
        return "installed but not loaded"
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("state ="):
            return f"installed, {line}"
    return "installed"


def main(args: list[str]) -> int:
    if sys.platform != "darwin":
        print("The K login agent is macOS only.", file=sys.stderr)
        return 1
    action = args[0] if args else "status"
    if action == "install":
        path = install(args[1:])
        print(f"K will now listen for 'Hey K' whenever you're logged in ({path}).")
        print(f"Log: {log_path()}")
    elif action == "uninstall":
        print("Removed." if uninstall() else "Not installed.")
    elif action == "status":
        print(status())
    else:
        print("Usage: k agent [install|uninstall|status]", file=sys.stderr)
        return 2
    return 0


__all__ = ["LABEL", "WHATSAPP_LABEL", "build_plist", "install", "main", "status", "uninstall"]
