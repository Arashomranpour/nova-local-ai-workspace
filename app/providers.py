"""Model-provider abstraction: Ollama, Groq (OpenAI-compatible), and a fallback chain."""
import json
import time
from dataclasses import dataclass, field

import requests


class Cancelled(RuntimeError):
    pass


@dataclass
class Completion:
    message: dict
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    attempts: int = 1
    notes: list = field(default_factory=list)


def to_openai_messages(messages):
    out = []
    for i, m in enumerate(messages):
        role = m.get("role")
        if role == "tool":
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id") or f"call_{i}", "content": m.get("content", "")})
        elif role == "assistant" and m.get("tool_calls"):
            calls = []
            for j, c in enumerate(m["tool_calls"]):
                fn = c.get("function", {}); a = fn.get("arguments") or {}
                calls.append({"id": c.get("id") or f"call_{i}_{j}", "type": "function",
                              "function": {"name": fn.get("name"), "arguments": a if isinstance(a, str) else json.dumps(a)}})
            out.append({"role": "assistant", "content": m.get("content") or None, "tool_calls": calls})
        else:
            out.append({"role": role, "content": m.get("content", "")})
    return out


def parse_openai_sse(lines, cancel=None, on_token=None):
    """Parse OpenAI-style SSE lines -> (content, tool_calls, usage dict)."""
    parts, calls, usage = [], {}, {}
    for raw in lines:
        if cancel is not None and cancel.is_set():
            raise Cancelled("Generation cancelled.")
        if not raw:
            continue
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        u = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
        if u:
            usage = u
        choices = chunk.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        if delta.get("content"):
            parts.append(delta["content"])
            if on_token: on_token(delta["content"])
        for p in delta.get("tool_calls") or []:
            c = calls.setdefault(p.get("index", 0), {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
            if p.get("id"):
                c["id"] = p["id"]
            f = p.get("function") or {}
            c["function"]["name"] += f.get("name") or ""
            c["function"]["arguments"] += f.get("arguments") or ""
    tool_calls = [calls[i] for i in sorted(calls)]
    for i, c in enumerate(tool_calls):
        c["id"] = c["id"] or f"call_{i}"
    return "".join(parts), tool_calls, usage


def parse_ollama_ndjson(lines, cancel=None, on_token=None):
    parts, calls, usage = [], [], {}
    for raw in lines:
        if cancel is not None and cancel.is_set():
            raise Cancelled("Generation cancelled.")
        if not raw:
            continue
        try:
            chunk = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        msg = chunk.get("message") or {}
        if msg.get("content"):
            parts.append(msg["content"])
            if on_token: on_token(msg["content"])
        if msg.get("tool_calls"):
            calls = msg["tool_calls"]
        if chunk.get("done"):
            usage = {"prompt_tokens": chunk.get("prompt_eval_count", 0), "completion_tokens": chunk.get("eval_count", 0)}
            break
    return "".join(parts), calls, usage


RETRY_STATUS = {429, 500, 502, 503, 504}


class Provider:
    name = "base"
    model = ""

    def chat(self, messages, tools, cancel_event=None, holder=None, on_token=None) -> Completion:
        """on_token(delta) is called for each streamed text chunk; on_token(None) means 'discard what you showed' (fallback restart)."""
        raise NotImplementedError

    def _post_with_retry(self, url, cancel, holder, max_retries=2, **kw):
        """POST (streaming) with exponential backoff on 429/5xx/connection errors. Returns (response, attempts)."""
        delay = 1.0
        for attempt in range(1, max_retries + 2):
            if cancel is not None and cancel.is_set():
                raise Cancelled("Generation cancelled.")
            try:
                r = requests.post(url, stream=True, timeout=(10, 180), **kw)
                if holder is not None:
                    holder["response"] = r
                if r.status_code in RETRY_STATUS and attempt <= max_retries:
                    wait = float(r.headers.get("Retry-After", delay) or delay)
                    r.close()
                    if cancel is not None and cancel.wait(min(wait, 20)):
                        raise Cancelled("Generation cancelled.")
                    delay *= 2
                    continue
                r.raise_for_status()
                return r, attempt
            except (requests.ConnectionError, requests.Timeout):
                if attempt > max_retries:
                    raise
                if cancel is not None and cancel.wait(delay):
                    raise Cancelled("Generation cancelled.")
                delay *= 2


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(self, url, model):
        self.url, self.model = url.rstrip("/"), model

    def chat(self, messages, tools, cancel_event=None, holder=None, on_token=None):
        t0 = time.time()
        r, attempts = self._post_with_retry(f"{self.url}/api/chat", cancel_event, holder,
                                            json={"model": self.model, "messages": messages, "tools": tools, "stream": True})
        try:
            content, calls, usage = parse_ollama_ndjson(r.iter_lines(), cancel_event, on_token)
        finally:
            r.close()
        return Completion({"role": "assistant", "content": content, "tool_calls": calls}, self.name, self.model,
                          usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), int((time.time() - t0) * 1000), attempts)


class KeyHealth:
    """Process-wide cool-down book-keeping so every Groq provider instance (chat, Telegram, planner) shares what we learned about a key."""
    until, lock = {}, __import__("threading").Lock()

    @classmethod
    def cooling(cls, key):
        with cls.lock: return max(0.0, cls.until.get(key, 0) - time.time())

    @classmethod
    def mark(cls, key, seconds):
        with cls.lock: cls.until[key] = time.time() + seconds

    @classmethod
    def clear(cls, key=None):
        with cls.lock: cls.until.pop(key, None) if key else cls.until.clear()


def cooldown_for(status, headers, body=""):
    """How long to leave a key alone after an error: Retry-After for short limits, an hour for daily-quota / bad-key errors."""
    text = (body or "").lower()
    if status in (401, 402, 403): return 3600
    if any(w in text for w in ("per day", "tokens per day", "requests per day", "tpd", "rpd", "quota")): return 3600
    try: return max(5.0, min(float(headers.get("Retry-After", 60)), 3600))
    except (TypeError, ValueError): return 60


class GroqProvider(Provider):
    """Groq with key fail-over. `key_getter` returns one key or a list of keys in priority order (e.g. primary, backup).
    A key that hits a rate/daily limit (429) or is rejected (401/402/403) is cooled down and the next key is tried at once."""
    name = "groq"
    URL = "https://api.groq.com/openai/v1/chat/completions"
    FAILOVER_STATUS = {401, 402, 403, 429}

    def __init__(self, key_getter, model):
        self.key_getter, self.model = key_getter, model
        self.last_slot = ""

    def _keys(self):
        k = self.key_getter()
        return [x for x in ([k] if isinstance(k, str) else (k or [])) if x]

    def chat(self, messages, tools, cancel_event=None, holder=None, on_token=None):
        keys = self._keys()
        if not keys:
            raise RuntimeError("Groq is selected but no Groq API key is configured in Settings.")
        ready = [k for k in keys if not KeyHealth.cooling(k)]
        order = ready + sorted((k for k in keys if k not in ready), key=KeyHealth.cooling)     # all cooling: try the soonest-to-recover first
        notes, last = [], None
        for n, key in enumerate(order):
            slot = "primary" if key == keys[0] else f"backup {keys.index(key)}" if len(keys) > 2 else "backup"
            more = n < len(order) - 1
            t0 = time.time()
            try:
                r, attempts = self._post_with_retry(self.URL, cancel_event, holder, max_retries=0 if more else 2, headers={"Authorization": "Bearer " + key},
                                                    json={"model": self.model, "messages": to_openai_messages(messages), "tools": tools, "tool_choice": "auto", "stream": True})
            except requests.HTTPError as exc:
                resp = exc.response; status = getattr(resp, "status_code", 0)
                if status in self.FAILOVER_STATUS and more:
                    KeyHealth.mark(key, cooldown_for(status, resp.headers, getattr(resp, "text", "")))
                    notes.append(f"Groq {slot} key unavailable (HTTP {status}); switched to the next key"); last = exc; continue
                if status in self.FAILOVER_STATUS: KeyHealth.mark(key, cooldown_for(status, resp.headers, getattr(resp, "text", "")))
                raise
            try:
                content, calls, usage = parse_openai_sse(r.iter_lines(decode_unicode=True), cancel_event, on_token)
            finally:
                r.close()
            self.last_slot = slot
            return Completion({"role": "assistant", "content": content, "tool_calls": calls}, self.name, self.model,
                              usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), int((time.time() - t0) * 1000), attempts, notes + ([f"using Groq {slot} key"] if slot != "primary" else []))
        raise last


class FallbackProvider(Provider):
    """Try providers in order; move on when one fails (never on cancellation)."""
    name = "fallback"

    def __init__(self, providers):
        self.providers = providers
        self.model = providers[0].model

    def chat(self, messages, tools, cancel_event=None, holder=None, on_token=None):
        notes = []
        last = None
        for p in self.providers:
            try:
                c = p.chat(messages, tools, cancel_event, holder, on_token)
                c.notes = notes + c.notes
                return c
            except Cancelled:
                raise
            except Exception as exc:
                if cancel_event is not None and cancel_event.is_set():
                    raise Cancelled("Generation cancelled.")
                last = exc
                if on_token: on_token(None)
                notes.append(f"{p.name}:{p.model} failed ({type(exc).__name__}: {exc}); falling back")
        raise last


def estimate_cost(completion, prices):
    """prices: {'model-id': {'input': usd_per_1M, 'output': usd_per_1M}} (user-supplied; local models cost 0)."""
    p = (prices or {}).get(completion.model)
    if not p:
        return 0.0
    return (completion.prompt_tokens * p.get("input", 0) + completion.completion_tokens * p.get("output", 0)) / 1e6
