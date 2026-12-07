"""run_python tool: execute short Python snippets in a restricted subprocess (timeout, output cap, audit-hook limits)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RUNNER = Path(__file__).resolve().parent / "sandbox_runner.py"
MAX_OUT = 10000


def run_python(code, timeout=10):
    if getattr(sys, "frozen", False):
        return {"ok": False, "error": "run_python needs a Python interpreter and is unavailable in the packaged .exe build."}
    if not isinstance(code, str) or not code.strip():
        return {"ok": False, "error": "No code provided."}
    timeout = max(1, min(int(timeout), 30))
    with tempfile.TemporaryDirectory(prefix="sbx_") as work:
        src = Path(work) / "main_snippet.py"
        src.write_text(code, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "LANG")}   # no API keys etc.
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            p = subprocess.run([sys.executable, "-I", str(RUNNER), str(src), work], capture_output=True, timeout=timeout,
                               cwd=work, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            return {"ok": False, "timed_out": True, "error": f"Timed out after {timeout}s.", "stdout": (exc.stdout or b"").decode("utf-8", "replace")[:MAX_OUT]}
    out, err = p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    return {"ok": p.returncode == 0, "exit_code": p.returncode, "stdout": out[:MAX_OUT], "stderr": err[-2000:],
            "truncated": len(out) > MAX_OUT}
