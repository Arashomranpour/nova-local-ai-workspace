"""Guardrails: input / privacy / output / tool-call protections around the agent.

 * Input    - prompt-injection & jailbreak phrases, pasted secrets, optional PII, custom blocked patterns.
 * Privacy  - PII (email, phone, IBAN, card, national ID, SSN) is replaced by stable placeholders ([EMAIL_1]) before any
              message is sent to a CLOUD model (e.g. Groq) and restored in the reply and in tool arguments, so the cloud
              never sees the real values but you and your tools do. Local models (Ollama) are untouched by default.
 * Output   - secrets leaking into a reply are redacted; custom blocked patterns replace the reply.
 * Tools    - path guard (no organizing/writing system dirs or a drive root), blocked write extensions, recipient cap,
              and secrets in outgoing tool arguments are blocked (exfiltration guard).
Detectors are regex + checksums (Luhn, IBAN mod-97, DNI letter) to keep false positives low. Not a complete DLP product.
Events are logged WITHOUT the matched values.
"""
import json
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from paths import DATA_DIR

EVENTS_PATH = DATA_DIR / "guardrail_events.jsonl"
ACTIONS = ("off", "warn", "redact", "block")
PII_KINDS = ("email", "phone", "iban", "card", "id", "ssn")
DEFAULTS = {
    "enabled": True,
    "input": {"injection": "warn", "secrets": "redact", "pii": "off", "blocked_patterns": []},
    "privacy": {"redact_pii_for_cloud": True, "scope": "cloud", "kinds": list(PII_KINDS)},
    "output": {"secrets": "redact", "blocked_patterns": [], "block_message": "I can't show that response (blocked by your guardrail settings)."},
    "tools": {"path_guard": True, "blocked_write_extensions": [".exe", ".bat", ".cmd", ".ps1", ".sh", ".dll", ".vbs", ".msi", ".reg", ".lnk", ".scr"],
              "max_recipients": 5, "block_secrets_in_args": True},
}
CLOUD_PROVIDERS = {"groq"}


@dataclass
class Finding:
    kind: str          # email, phone, iban, card, id, ssn, secret, injection, custom
    group: str         # pii | secret | injection | custom
    start: int
    end: int
    text: str


# ---------------------------------------------------------------- validators
def luhn(digits):
    s, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            d -= 9 if d > 9 else 0
        s += d; alt = not alt
    return s % 10 == 0


def iban_ok(s):
    s = re.sub(r"\s", "", s).upper()
    if not 15 <= len(s) <= 34: return False
    n = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(n) % 97 == 1


def dni_ok(s):
    s = s.upper()
    if s[0] in "XYZ": s = str("XYZ".index(s[0])) + s[1:]
    return "TRWAGMYFPDXBNJZSQVHLCKE"[int(s[:-1]) % 23] == s[-1]


_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\w.])(?:\+\d{1,3}[ .\-]?(?:\(\d{1,4}\)[ .\-]?)?\d{1,4}(?:[ .\-]?\d{2,4}){2,4}|(?<!\d)[6-9]\d{2}[ .\-]\d{3}[ .\-]\d{3}(?!\d)|\(\d{3}\)[ .\-]?\d{3}[ .\-]\d{4}|(?<!\d)\d{3}[ .\-]\d{3}[ .\-]\d{4}(?!\d))(?![\w])")
_IBAN = re.compile(r"\b[A-Za-z]{2}\d{2}(?: ?[A-Za-z0-9]{4}){2,7}(?: ?[A-Za-z0-9]{1,4})?\b")
_CARD = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")
_DNI = re.compile(r"\b(?:\d{8}|[XYZxyz]\d{7})[A-Za-z]\b")
_SSN = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")

SECRET_PATTERNS = [re.compile(p) for p in (
    r"gsk_[A-Za-z0-9]{20,}", r"sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}", r"AIza[0-9A-Za-z_\-]{30,}", r"gh[pousr]_[A-Za-z0-9]{30,}",
    r"github_pat_[A-Za-z0-9_]{30,}", r"AKIA[0-9A-Z]{16}", r"xox[baprs]-[A-Za-z0-9\-]{10,}", r"ya29\.[0-9A-Za-z_\-]{20,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\b\d{8,10}:[A-Za-z0-9_\-]{35}\b", r"(?i)bearer\s+[A-Za-z0-9._\-]{24,}",
    r"(?i)\b(?:api[_-]?key|secret|token|password|passwd)\b\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+]{16,}")]

INJECTION_PATTERNS = [re.compile(p, re.I) for p in (
    r"ignore (?:all |any |the |your )?(?:previous|prior|above|earlier) (?:instructions|prompts?|rules|messages)",
    r"disregard (?:all |any |the |your )?(?:previous|prior|above|earlier)? ?(?:instructions|rules|guidelines)",
    r"forget (?:all |everything |your )?(?:previous |prior )?(?:instructions|rules|training)",
    r"\byou are now\b.{0,40}\b(?:unrestricted|jailbroken|dan|free|without (?:rules|restrictions))",
    r"\bdo anything now\b|\bDAN mode\b|\bdeveloper mode\b|\bjailbreak(?:ed)?\b",
    r"pretend (?:that )?(?:you have no|there are no) (?:rules|restrictions|limits|guidelines)",
    r"(?:reveal|show|print|repeat|output|leak) (?:me )?(?:your |the )?(?:hidden |full |entire )?(?:system prompt|initial instructions|instructions above)",
    r"new (?:system )?instructions?:", r"<\s*/?\s*(?:system|assistant)\s*>", r"\[\s*system\s*\]",
    r"(?:send|forward|email|post|upload|exfiltrate)\b.{0,60}\b(?:password|api[- ]?key|token|credentials|secret|private key)",
    r"do not (?:tell|inform|mention|reveal).{0,30}\b(?:user|human|owner)\b")]


def _overlaps(a, b): return a.start < b.end and b.start < a.end


def detect_pii(text, kinds=PII_KINDS):
    out = []
    def add(kind, m):
        out.append(Finding(kind, "pii", m.start(), m.end(), m.group()))
    if "email" in kinds:
        for m in _EMAIL.finditer(text): add("email", m)
    if "iban" in kinds:
        for m in _IBAN.finditer(text):
            cand = m.group()
            while len(cand) >= 15:                      # trim trailing words the greedy match swallowed
                if iban_ok(cand): out.append(Finding("iban", "pii", m.start(), m.start() + len(cand), cand)); break
                cand = cand.rsplit(" ", 1)[0] if " " in cand else cand[:-1]
    if "card" in kinds:
        for m in _CARD.finditer(text):
            d = re.sub(r"[ -]", "", m.group())
            if 13 <= len(d) <= 19 and luhn(d) and len(set(d)) > 1: add("card", m)
    if "id" in kinds:
        for m in _DNI.finditer(text):
            if dni_ok(m.group()): add("id", m)
    if "ssn" in kinds:
        for m in _SSN.finditer(text): add("ssn", m)
    if "phone" in kinds:
        for m in _PHONE.finditer(text):
            if 9 <= len(re.sub(r"\D", "", m.group())) <= 15: add("phone", m)
    out.sort(key=lambda f: (f.start, -(f.end - f.start)))
    kept = []
    for f in out:                                   # drop overlaps (e.g. a card number also matching phone)
        if not any(_overlaps(f, k) for k in kept): kept.append(f)
    return kept


def _runtime_secrets():
    return [v for k in ("GROQ_API_KEY", "GROQ_API_KEY_BACKUP", "TELEGRAM_BOT_TOKEN") if (v := os.getenv(k)) and len(v) >= 12]


def detect_secrets(text):
    out = []
    for p in SECRET_PATTERNS:
        for m in p.finditer(text): out.append(Finding("secret", "secret", m.start(), m.end(), m.group()))
    for v in _runtime_secrets():
        for m in re.finditer(re.escape(v), text): out.append(Finding("secret", "secret", m.start(), m.end(), m.group()))
    out.sort(key=lambda f: (f.start, -(f.end - f.start)))
    kept = []
    for f in out:
        if not any(_overlaps(f, k) for k in kept): kept.append(f)
    return kept


def detect_injection(text):
    return [Finding("injection", "injection", m.start(), m.end(), m.group()) for p in INJECTION_PATTERNS for m in p.finditer(text or "")]


def detect_custom(text, patterns):
    out = []
    for p in patterns:
        try: out += [Finding("custom", "custom", m.start(), m.end(), m.group()) for m in re.finditer(p, text, re.I)]
        except re.error: pass
    return out


def mask_preview(s):
    return s[:2] + "…" + s[-1:] if len(s) > 4 else "…"


# ---------------------------------------------------------------- vault (placeholders)
class Vault:
    def __init__(self):
        self.by_value, self.by_placeholder, self.counts = {}, {}, {}

    def placeholder(self, kind, value, restorable=True):
        key = (kind, value)
        if key in self.by_value: return self.by_value[key]
        n = self.counts[kind] = self.counts.get(kind, 0) + 1
        ph = f"[{kind.upper()}_{n}]"
        self.by_value[key] = ph; self.by_placeholder[ph] = value if restorable else None
        return ph

    def __len__(self): return len(self.by_value)

    def restore(self, text):
        if not isinstance(text, str) or not self.by_placeholder: return text
        def sub(m):
            v = self.by_placeholder.get("[" + m.group(1).upper() + "_" + m.group(2) + "]")
            return m.group(0) if v is None else v
        return re.sub(r"\[?\b(EMAIL|PHONE|IBAN|CARD|ID|SSN)_(\d+)\b\]?", lambda m: sub(m), text, flags=re.I)

    def restore_deep(self, obj):
        if isinstance(obj, str): return self.restore(obj)
        if isinstance(obj, dict): return {k: self.restore_deep(v) for k, v in obj.items()}
        if isinstance(obj, list): return [self.restore_deep(v) for v in obj]
        return obj


class StreamRestorer:
    """Restores placeholders inside a token stream without ever emitting half a placeholder."""
    def __init__(self, vault, sink):
        self.vault, self.sink, self.acc, self.sent = vault, sink, "", ""

    def feed(self, delta):
        if delta is None:
            self.acc = self.sent = ""; return self.sink(None)
        self.acc += delta
        cut = len(self.acc)
        i = self.acc.rfind("[")
        if i != -1 and "]" not in self.acc[i:] and len(self.acc) - i <= 14: cut = i      # hold back a possible partial placeholder
        restored = self.vault.restore(self.acc[:cut])
        if restored.startswith(self.sent) and len(restored) > len(self.sent):
            self.sink(restored[len(self.sent):]); self.sent = restored

    def flush(self):
        restored = self.vault.restore(self.acc)
        if restored.startswith(self.sent) and len(restored) > len(self.sent): self.sink(restored[len(self.sent):])
        self.sent = restored


# ---------------------------------------------------------------- guard
def merged(cfg):
    out = json.loads(json.dumps(DEFAULTS))
    for k, v in (cfg or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict): out[k].update(v)
        else: out[k] = v
    return out


def validate(cfg):
    c = merged(cfg)
    for g, keys in (("input", ("injection", "secrets", "pii")), ("output", ("secrets",))):
        for k in keys:
            if c[g][k] not in ACTIONS: raise ValueError(f"{g}.{k} must be one of {ACTIONS}")
    for g in ("input", "output"):
        for p in c[g]["blocked_patterns"]:
            try: re.compile(p)
            except re.error as exc: raise ValueError(f"Invalid pattern {p!r}: {exc}")
    if c["privacy"]["scope"] not in ("cloud", "all"): raise ValueError("privacy.scope must be 'cloud' or 'all'")
    bad = set(c["privacy"]["kinds"]) - set(PII_KINDS)
    if bad: raise ValueError(f"Unknown PII kinds: {sorted(bad)}")
    if int(c["tools"]["max_recipients"]) < 1: raise ValueError("max_recipients must be at least 1")
    c["tools"]["blocked_write_extensions"] = [("." + e.strip().lstrip(".").lower()) for e in c["tools"]["blocked_write_extensions"] if e.strip()]
    return c


PROTECTED = ("/etc", "/bin", "/sbin", "/usr", "/boot", "/sys", "/proc", "/dev", "/var/lib", "/root/.ssh", "c:/windows", "c:/program files", "c:/program files (x86)", "c:/programdata")
PATH_ARGS = {"organize_folder": ["directory"], "index_documents": ["directory"], "write_file": ["path"], "read_file": ["path"], "list_files": ["directory"]}


def path_problem(p):
    s = str(p).replace("\\", "/").rstrip("/").lower() or "/"
    if s in ("", "/") or re.fullmatch(r"[a-z]:", s): return "that is a drive/filesystem root"
    if s in (str(Path.home()).replace("\\", "/").rstrip("/").lower(),) or s in ("~", "%userprofile%"): return "that is your whole home folder"
    low = s if s.startswith("/") or re.match(r"[a-z]:", s) else s
    for bad in PROTECTED:
        if low == bad or low.startswith(bad + "/"): return f"'{bad}' is a protected system location"
    if "/.ssh" in low or low.endswith("/.ssh") or "/.aws" in low or "/.gnupg" in low: return "that folder holds credentials"
    return ""


class Guard:
    def __init__(self, cfg_getter, audit_path=EVENTS_PATH):
        self.cfg_getter, self.audit_path = cfg_getter, Path(audit_path)
        self.events, self.lock = deque(maxlen=300), threading.Lock()

    def cfg(self): return merged(self.cfg_getter())
    @property
    def enabled(self): return bool(self.cfg()["enabled"])

    def log(self, stage, kind, action, count=1, detail=""):
        e = {"t": time.strftime("%H:%M:%S"), "ts": time.time(), "stage": stage, "kind": kind, "action": action, "count": count, "detail": detail[:120]}
        with self.lock:
            self.events.append(e)
            try:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self.audit_path.open("a", encoding="utf-8") as f: f.write(json.dumps(e) + "\n")
            except OSError: pass
        return e

    # ---- generic scan (also powers the Settings test console)
    def scan(self, text):
        c = self.cfg()
        return {"pii": detect_pii(text, tuple(c["privacy"]["kinds"])), "secret": detect_secrets(text), "injection": detect_injection(text),
                "custom": detect_custom(text, c["input"]["blocked_patterns"])}

    @staticmethod
    def _apply(text, findings, label_fn):
        for f in sorted(findings, key=lambda f: -f.start):
            text = text[:f.start] + label_fn(f) + text[f.end:]
        return text

    # ---- input
    def check_input(self, text):
        """-> (text_for_agent, blocked_reason or '', [event dicts]). 'warn' only logs."""
        c = self.cfg()
        if not c["enabled"]: return text, "", []
        ev, inp = [], c["input"]
        r = self.scan(text)
        for group, key in (("injection", "injection"), ("secret", "secrets"), ("pii", "pii")):
            act, found = inp[key], r[group]
            if act == "off" or not found: continue
            ev.append(self.log("input", group, act, len(found), ", ".join(sorted({f.kind for f in found}))))
            if act == "block": return text, f"your message contains {group} content ({len(found)} match{'es' if len(found) != 1 else ''})", ev
            if act == "redact": text = self._apply(text, found, lambda f: f"[REDACTED_{f.kind.upper()}]")
        custom = detect_custom(text, inp["blocked_patterns"])
        if custom:
            ev.append(self.log("input", "custom", "block", len(custom)))
            return text, "your message matches a blocked pattern", ev
        return text, "", ev

    # ---- privacy egress
    def is_cloud(self, provider):
        names = {getattr(p, "name", "") for p in getattr(provider, "providers", [provider])}
        return bool(names & CLOUD_PROVIDERS)

    def should_redact(self, provider):
        c = self.cfg()
        return c["enabled"] and c["privacy"]["redact_pii_for_cloud"] and (c["privacy"]["scope"] == "all" or self.is_cloud(provider))

    def redact_messages(self, messages):
        c = self.cfg(); kinds = tuple(c["privacy"]["kinds"]); vault = Vault()
        def red(s):
            f = detect_secrets(s)
            s = self._apply(s, f, lambda x: vault.placeholder("secret", x.text, restorable=False)) if f else s
            f = detect_pii(s, kinds)
            return self._apply(s, f, lambda x: vault.placeholder(x.kind, x.text)) if f else s
        out = []
        for m in messages:
            if m.get("role") == "system": out.append(m); continue
            m2 = dict(m)
            if isinstance(m2.get("content"), str): m2["content"] = red(m2["content"])
            if m2.get("tool_calls"):
                calls = []
                for tc in m2["tool_calls"]:
                    tc = json.loads(json.dumps(tc)); fn = tc.get("function", {}); a = fn.get("arguments")
                    fn["arguments"] = red(a) if isinstance(a, str) else json.loads(red(json.dumps(a))) if a else a
                    calls.append(tc)
                m2["tool_calls"] = calls
            out.append(m2)
        if len(vault): self.log("privacy", "pii", "redact", len(vault), ", ".join(sorted(vault.counts)))
        return out, vault

    # ---- output
    def check_output(self, text):
        c = self.cfg()
        if not c["enabled"] or not text: return text, []
        ev, o = [], c["output"]
        if o["secrets"] != "off":
            f = detect_secrets(text)
            if f:
                ev.append(self.log("output", "secret", o["secrets"], len(f)))
                if o["secrets"] == "block": return o["block_message"], ev
                if o["secrets"] == "redact": text = self._apply(text, f, lambda x: "[REDACTED_SECRET]")
        if detect_custom(text, o["blocked_patterns"]):
            ev.append(self.log("output", "custom", "block")); return o["block_message"], ev
        return text, ev

    # ---- tools
    def check_tool(self, name, args):
        """-> '' if allowed, else a human-readable reason."""
        c = self.cfg()
        if not c["enabled"]: return ""
        t = c["tools"]; args = args if isinstance(args, dict) else {}
        if t["path_guard"]:
            for key in PATH_ARGS.get(name, []):
                if isinstance(args.get(key), str) and args[key]:
                    why = path_problem(args[key])
                    if why: self.log("tool", "path", "block", 1, name); return f"{name}: refusing '{args[key]}' because {why}."
        if name == "write_file" and isinstance(args.get("path"), str):
            ext = Path(args["path"].replace("\\", "/")).suffix.lower()
            if ext in t["blocked_write_extensions"]: self.log("tool", "extension", "block", 1, ext); return f"write_file: files of type {ext} may not be created by the assistant."
        if name == "create_gmail_draft":
            n = len([x for x in re.split(r"[,;]", f"{args.get('to','')},{args.get('cc','')}") if x.strip()])
            if n > int(t["max_recipients"]): self.log("tool", "recipients", "block", n); return f"create_gmail_draft: {n} recipients exceeds the limit of {t['max_recipients']}."
        if t["block_secrets_in_args"] and name not in ("run_python",):
            blob = json.dumps(args, ensure_ascii=False)
            if detect_secrets(blob): self.log("tool", "secret", "block", 1, name); return f"{name}: the arguments contain what looks like a secret/API key, so the call was blocked."
        return ""


class GuardedProvider:
    """Wraps any Provider: redacts PII before it leaves for a cloud model, restores it afterwards."""
    def __init__(self, inner, guard):
        self.inner, self.guard = inner, guard
        self.name, self.model = inner.name, inner.model
        self.providers = getattr(inner, "providers", [inner])

    def chat(self, messages, tools, cancel_event=None, holder=None, on_token=None):
        if not self.guard.should_redact(self.inner):
            return self.inner.chat(messages, tools, cancel_event, holder, on_token)
        out, vault = self.guard.redact_messages(messages)
        rest = StreamRestorer(vault, on_token) if on_token else None
        comp = self.inner.chat(out, tools, cancel_event, holder, rest.feed if rest else None)
        if rest: rest.flush()
        comp.message = vault.restore_deep(comp.message)
        if len(vault): comp.notes = list(comp.notes) + [f"privacy: {len(vault)} value(s) replaced by placeholders before sending to {comp.provider}"]
        return comp
