import sys, pathlib, types, requests
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "app"))
sys.modules.setdefault("gmail_service", types.SimpleNamespace(list_emails=None, read_email=None, create_draft=None, gmail_status=lambda *a, **k: {"connected": False}, connect_gmail=None))
import pytest
import providers as P


class Resp:
    def __init__(self, status=200, headers=None, text="", lines=()):
        self.status_code, self.headers, self.text, self._lines = status, headers or {}, text, lines
    def raise_for_status(self):
        if self.status_code >= 400: raise requests.HTTPError(f"{self.status_code}", response=self)
    def iter_lines(self, decode_unicode=False): return iter(self._lines)
    def close(self): pass


OK = [b'data: {"choices":[{"delta":{"content":"hi"}}]}', b'data: {"choices":[{"delta":{}}],"usage":{"prompt_tokens":3,"completion_tokens":1}}', b"data: [DONE]"]


@pytest.fixture(autouse=True)
def clean():
    P.KeyHealth.clear(); yield; P.KeyHealth.clear()


def fake_post(monkeypatch, plan):
    seen = []
    def post(url, stream=True, timeout=None, headers=None, json=None, **kw):
        key = headers["Authorization"].split()[1]; seen.append(key); return plan[key]()
    monkeypatch.setattr(P.requests, "post", post); return seen


def test_failover_on_429_uses_backup_and_remembers(monkeypatch):
    seen = fake_post(monkeypatch, {"gsk_a": lambda: Resp(429, {"Retry-After": "30"}, "rate limit"), "gsk_b": lambda: Resp(200, lines=OK)})
    g = P.GroqProvider(lambda: ["gsk_a", "gsk_b"], "m")
    c = g.chat([{"role": "user", "content": "x"}], [])
    assert c.message["content"] == "hi" and seen == ["gsk_a", "gsk_b"] and g.last_slot == "backup"
    assert any("switched" in n for n in c.notes) and any("backup" in n for n in c.notes)
    assert 0 < P.KeyHealth.cooling("gsk_a") <= 30
    seen.clear(); g.chat([{"role": "user", "content": "y"}], [])
    assert seen == ["gsk_b"]                                   # primary is skipped while cooling


def test_daily_quota_and_bad_key_cool_for_an_hour(monkeypatch):
    assert P.cooldown_for(429, {}, "Rate limit reached ... tokens per day (TPD)") == 3600
    assert P.cooldown_for(401, {}, "") == 3600 and P.cooldown_for(429, {"Retry-After": "12"}, "slow down") == 12
    fake_post(monkeypatch, {"gsk_a": lambda: Resp(401, text="invalid"), "gsk_b": lambda: Resp(200, lines=OK)})
    assert P.GroqProvider(lambda: ["gsk_a", "gsk_b"], "m").chat([{"role": "user", "content": "x"}], []).message["content"] == "hi"
    assert P.KeyHealth.cooling("gsk_a") > 3000


def test_all_keys_limited_raises_last_error_and_server_errors_do_not_failover(monkeypatch):
    fake_post(monkeypatch, {"gsk_a": lambda: Resp(429, {}, "limit"), "gsk_b": lambda: Resp(429, {"Retry-After": "0"}, "limit")})
    monkeypatch.setattr(P.time, "sleep", lambda s: None)
    with pytest.raises(requests.HTTPError): P.GroqProvider(lambda: ["gsk_a", "gsk_b"], "m").chat([{"role": "user", "content": "x"}], [])
    P.KeyHealth.clear(); seen = fake_post(monkeypatch, {"gsk_a": lambda: Resp(400, text="bad request"), "gsk_b": lambda: Resp(200, lines=OK)})
    with pytest.raises(requests.HTTPError): P.GroqProvider(lambda: ["gsk_a", "gsk_b"], "m").chat([{"role": "user", "content": "x"}], [])
    assert seen == ["gsk_a"]                                   # a 400 is our fault, not the key's


def test_single_string_key_and_no_key(monkeypatch):
    fake_post(monkeypatch, {"gsk_a": lambda: Resp(200, lines=OK)})
    assert P.GroqProvider(lambda: "gsk_a", "m").chat([], []).message["content"] == "hi"
    with pytest.raises(RuntimeError): P.GroqProvider(lambda: [], "m").chat([], [])


def test_key_slots_storage_and_status(monkeypatch, tmp_path):
    import main as h
    monkeypatch.setattr(h, "ENV_PATH", tmp_path / ".env"); monkeypatch.setitem(sys.modules, "keyring", None)
    for e in ("GROQ_API_KEY", "GROQ_API_KEY_BACKUP"): monkeypatch.delenv(e, raising=False)
    h.set_groq_key("gsk_primary000000000000", "primary"); h.set_groq_key("gsk_backup1111111111111", "backup")
    assert h.groq_keys() == ["gsk_primary000000000000", "gsk_backup1111111111111"]
    with pytest.raises(ValueError): h.set_groq_key("gsk_primary000000000000", "backup")          # same account twice is no redundancy
    with pytest.raises(ValueError): h.set_groq_key("nope", "backup")
    monkeypatch.setitem(h.CONFIG, "groq_backup_enabled", False); assert h.groq_keys() == ["gsk_primary000000000000"]
    st = h.groq_keys_status(); assert [k["slot"] for k in st] == ["primary", "backup"] and st[0]["hint"] == "…0000" and "gsk_" not in str(st)
    h.set_groq_key("", "backup"); assert not h.os.getenv("GROQ_API_KEY_BACKUP") and "BACKUP" not in (tmp_path / ".env").read_text()
    import guardrails; assert "gsk_primary000000000000" in guardrails._runtime_secrets()


def test_guardrail_masks_backup_key_in_replies(monkeypatch):
    import guardrails
    monkeypatch.setenv("GROQ_API_KEY_BACKUP", "somebackupkeyvalue123")
    assert guardrails.detect_secrets("here: somebackupkeyvalue123")
