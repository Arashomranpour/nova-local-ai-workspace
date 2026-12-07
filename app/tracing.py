"""Lightweight span tracing (OpenTelemetry-shaped) with secret/PII redaction. JSONL storage."""
import json
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from paths import DATA_DIR
TRACE_PATH = DATA_DIR / "traces.jsonl"

_PATTERNS = [
    (re.compile(r"gsk_[A-Za-z0-9]{16,}"), "[REDACTED_KEY]"),
    (re.compile(r"sk-[A-Za-z0-9_\-]{16,}"), "[REDACTED_KEY]"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{25,}"), "[REDACTED_KEY]"),
    (re.compile(r"ya29\.[0-9A-Za-z_\-]+"), "[REDACTED_TOKEN]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+"), "[EMAIL]"),
]


def redact(value):
    """Recursively redact API keys, tokens and e-mail addresses from JSON-like data."""
    if isinstance(value, str):
        for pat, repl in _PATTERNS:
            value = pat.sub(repl, value)
        return value
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


class Tracer:
    def __init__(self, path=TRACE_PATH, enabled=True):
        self.path, self.enabled = Path(path), enabled
        self._local = threading.local()
        self._lock = threading.Lock()

    def _stack(self):
        if not hasattr(self._local, "stack"):
            self._local.stack = []
        return self._local.stack

    def current(self):
        """Context to hand to worker threads: {'trace_id','span_id'} or None."""
        st = self._stack()
        return {"trace_id": st[-1]["trace_id"], "span_id": st[-1]["span_id"]} if st else None

    @contextmanager
    def span(self, name, parent=None, **attrs):
        st = self._stack()
        ctx = parent or (st[-1] if st else None)
        s = {"trace_id": ctx["trace_id"] if ctx else uuid.uuid4().hex[:16], "span_id": uuid.uuid4().hex[:8],
             "parent_id": ctx["span_id"] if ctx else None, "name": name, "start": time.time(), "attrs": dict(attrs)}
        st.append(s)
        try:
            yield s["attrs"]
        except BaseException as exc:
            s["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            st.pop()
            s["duration_ms"] = int((time.time() - s["start"]) * 1000)
            self._write(s)

    def _write(self, span):
        if not self.enabled:
            return
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(redact(span), ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass


def load_traces(path=TRACE_PATH):
    """Return {trace_id: [spans sorted by start]}, oldest trace first."""
    out = {}
    p = Path(path)
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            s = json.loads(line)
        except json.JSONDecodeError:
            continue
        out.setdefault(s["trace_id"], []).append(s)
    for spans in out.values():
        spans.sort(key=lambda s: s["start"])
    return dict(sorted(out.items(), key=lambda kv: kv[1][0]["start"]))


def summarize(spans):
    root = next((s for s in spans if s["parent_id"] is None), spans[0])
    toks = sum(s["attrs"].get("prompt_tokens", 0) + s["attrs"].get("completion_tokens", 0) for s in spans if s["name"] == "model_call")
    return {"trace_id": root["trace_id"], "start": root["start"], "duration_ms": root.get("duration_ms", 0),
            "input": str(root["attrs"].get("input", ""))[:80], "route": root["attrs"].get("route", ""),
            "model_calls": sum(s["name"] == "model_call" for s in spans), "tool_calls": sum(s["name"] == "tool_call" for s in spans),
            "tokens": toks, "errors": sum("error" in s for s in spans)}
