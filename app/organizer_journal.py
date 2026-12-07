"""Move journal so folder organization can be undone."""
import json
import shutil
import time
import uuid
from pathlib import Path

from paths import DATA_DIR
JOURNAL_PATH = DATA_DIR / "move_journal.jsonl"


def record(moves, folder, path=None):
    path = path or JOURNAL_PATH
    if not moves:
        return None
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"id": uuid.uuid4().hex[:8], "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "folder": str(folder),
             "moves": [{"from": m["from"], "to": m["to"]} for m in moves]}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry["id"]


def _entries(path):
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def undo_last(path=None):
    """Reverse the most recent journal entry; skips files that were changed or whose origin is now taken."""
    path = Path(path or JOURNAL_PATH)
    entries = _entries(path)
    if not entries:
        return {"ok": False, "error": "Nothing to undo."}
    last = entries[-1]
    restored, skipped = 0, []
    for mv in reversed(last["moves"]):
        src, dst = Path(mv["to"]), Path(mv["from"])
        if not src.exists():
            skipped.append({"file": str(src), "reason": "no longer exists"}); continue
        if dst.exists():
            skipped.append({"file": str(dst), "reason": "original location is occupied"}); continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst)); restored += 1
        try:
            src.parent.rmdir()          # removes the category folder only if now empty
        except OSError:
            pass
    path.write_text("".join(json.dumps(e) + "\n" for e in entries[:-1]), encoding="utf-8")
    return {"ok": not skipped, "restored": restored, "skipped": skipped[:30], "folder": last["folder"], "undone_id": last["id"]}
