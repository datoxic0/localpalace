"""LocalPalace Diagnostic Doctor.

Verifies the full runtime environment for LocalPalace:
  - Python version & core packages (fastapi, uvicorn, pydantic, tkinter)
  - Node.js, npm, frontend/node_modules, and built static/ assets
  - Ollama reachability (http://127.0.0.1:11434/api/tags) and pulled models
  - Port 8000 availability (catches WinError 10048 before launch)
  - SQLite database path accessibility

Exit codes:
  0 = healthy (warnings may still be present)
  1 = critical component missing
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"
STATIC = ROOT / "static"


def _log(level: str, msg: str, hint: str = "") -> None:
    print(f"[{level}] {msg}")
    if hint:
        print(f"         -> {hint}")


def main() -> int:
    critical = 0
    warnings = 0

    # 1. Python version
    ver = sys.version_info
    if ver >= (3, 10):
        _log("OK", f"Python {ver.major}.{ver.minor}.{ver.micro} ({sys.executable})")
    else:
        _log("CRITICAL", f"Python {ver.major}.{ver.minor} is below 3.10", "Install Python 3.10+")
        critical += 1

    # 2. Python packages
    for pkg in ("fastapi", "uvicorn", "pydantic"):
        try:
            importlib.import_module(pkg)
            _log("OK", f"Python package '{pkg}' installed")
        except ImportError:
            _log("CRITICAL", f"Python package '{pkg}' missing", f"Run: pip install {pkg}")
            critical += 1

    try:
        importlib.import_module("tkinter")
        _log("OK", "Tkinter available (Desktop GUI ready)")
    except ImportError:
        _log("WARNING", "Tkinter unavailable (Desktop GUI will not launch)")
        warnings += 1

    # 3. Node / npm / frontend build
    node_bin = shutil.which("node")
    npm_bin = shutil.which("npm")
    if node_bin and npm_bin:
        _log("OK", f"Node.js & npm found ({node_bin})")
    else:
        _log("WARNING", "Node.js or npm not on PATH (needed only to rebuild frontend/)")
        warnings += 1

    if (FRONTEND / "package.json").exists():
        if (FRONTEND / "node_modules").exists():
            _log("OK", "frontend/node_modules present")
        else:
            _log("WARNING", "frontend/node_modules missing", f"Run: npm --prefix \"{FRONTEND}\" install")
            warnings += 1

    if (STATIC / "index.html").exists() and (STATIC / "assets").exists():
        _log("OK", "Built Web UI present in static/")
    else:
        _log("CRITICAL", "Built Web UI missing in static/", f"Run: npm --prefix \"{FRONTEND}\" run build")
        critical += 1

    # 4. Ollama (8s: the portable server can answer slowly when the system is
    # under memory pressure — a 3s probe reported "Offline" while it was up)
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=8) as resp:
            data = json.loads(resp.read())
        models = data.get("models", []) or []
        if models:
            names = ", ".join(m.get("name", "") for m in models[:4])
            _log("OK", f"Ollama online with {len(models)} model(s): {names}")
        else:
            _log("WARNING", "Ollama online, but no models are pulled", "Run: ollama pull <model>")
            warnings += 1
    except (urllib.error.URLError, OSError):
        _log("WARNING", "Ollama not reachable at http://127.0.0.1:11434", "Start Ollama before chatting")
        warnings += 1

    # 5. Port 8000 check
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        in_use = sock.connect_ex(("127.0.0.1", 8000)) == 0
    if in_use:
        _log("WARNING", "Port 8000 is already in use (another LocalPalace instance may be running)",
             "Use option 6 in SENTIENT_BOOT.bat to clear port 8000, or open http://127.0.0.1:8000")
        warnings += 1
    else:
        _log("OK", "Port 8000 is free")

    # 6. DB path
    db_path = Path(os.environ.get("LOCALPALACE_DB", "~/.localpalace/localpalace.db")).expanduser()
    _log("OK", f"Database path: {db_path} ({'exists' if db_path.exists() else 'will be created on first run'})")

    print("-" * 60)
    print(f"Summary: {critical} critical, {warnings} warning(s)")
    return 1 if critical > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
