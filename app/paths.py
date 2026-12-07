"""Single source of truth for where things live.
 * From source: ROOT is the project folder.
 * Frozen (PyInstaller exe): ROOT is the folder holding the exe when it is writable, otherwise %LOCALAPPDATA%\\Nova
   (e.g. installed under Program Files). Default config/plugins bundled inside the exe are copied there on first run,
   so a fresh copy of the exe just works and user edits are never overwritten."""
import os
import shutil
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
SOURCE_ROOT = Path(__file__).resolve().parent.parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", SOURCE_ROOT)) if FROZEN else SOURCE_ROOT
APP_NAME = "Nova"


def _writable(folder: Path) -> bool:
    try:
        probe = folder / ".write_test"; probe.write_text("x"); probe.unlink(); return True
    except OSError:
        return False


def _user_data_dir() -> Path:
    base = os.getenv("LOCALAPPDATA") or os.getenv("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


def _bootstrap(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    for name in ("config.json", "mcp_servers.json"):
        src, dst = RESOURCE_DIR / name, root / name
        if src.exists() and not dst.exists(): shutil.copy2(src, dst)
    for folder in ("plugins", "evals"):
        src, dst = RESOURCE_DIR / folder, root / folder
        if src.exists() and not dst.exists(): shutil.copytree(src, dst)
    (root / "data").mkdir(exist_ok=True)


if FROZEN:
    exe_dir = Path(sys.executable).resolve().parent
    ROOT = exe_dir if _writable(exe_dir) else _user_data_dir()
    _bootstrap(ROOT)
else:
    ROOT = SOURCE_ROOT
DATA_DIR = ROOT / "data"
