import sys, time, pathlib, threading
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "app"))
import pytest
import telegram_bot as tb
from agent import Agent
from policy import Policy
from testing import FakeToolBox, ScriptedProvider, call

class FakeClient:
    """Models Telegram message state: edits replace text, deletes remove; `sent` keeps every sendMessage payload."""
    token = "123:SECRET"
    def __init__(self): self.sent, self.calls, self.msgs, self.edits = [], [], {}, 0
    def _clean(self, t): return str(t).replace(self.token, "[TOKEN]")
    def call(self, method, timeout=15, **p):
        self.calls.append((method, p))
        if method == "sendMessage":
            self.sent.append(p); mid = len(self.sent); self.msgs[mid] = p["text"]; return {"message_id": mid}
        if method == "editMessageText": self.edits += 1; self.msgs[p["message_id"]] = p["text"]
        if method == "deleteMessage": self.msgs.pop(p["message_id"], None)
        return {}

def upd(i, text, uid=1, chat_type="private", age=0, chat=1):
    return {"update_id": i, "message": {"text": text, "date": time.time() - age, "chat": {"id": chat, "type": chat_type}, "from": {"id": uid}, "message_id": i}}

def make(script, allowed=(1,), tools=None, limit=0, policy=None, usage_path=None):
    client, prov, ftb = FakeClient(), ScriptedProvider(script), tools or FakeToolBox()
    def factory(box):
        inner = ftb
        class W(type(box)): pass
        box.bind(inner)
        return Agent({"small": prov}, box, Policy({**tb.DEFAULT_TG_POLICY, **(policy or {})}, audit_path=usage_path.parent / "a.jsonl"), max_rounds=4)
    bot = tb.TelegramBot(client, factory, allowed, tb.UsageTracker(usage_path), limit, min_interval=0)
    return bot, client, prov, ftb

@pytest.fixture(autouse=True)
def fake_main(monkeypatch):
    import types
    m = types.SimpleNamespace(_tl=threading.local()); monkeypatch.setitem(sys.modules, "main", m); return m

def texts(c): return list(c.msgs.values())

def test_unauthorised_user_never_reaches_agent(tmp_path):
    bot, c, p, _ = make([{"content": "SECRET"}], allowed=(1,), usage_path=tmp_path / "u.json")
    bot.handle_update(upd(1, "read my emails", uid=999)); bot.wait_idle()
    assert p.i == 0 and "999" in texts(c)[0] and "Not authorised" in texts(c)[0]

def test_groups_and_stale_ignored(tmp_path):
    bot, c, p, _ = make([{"content": "x"}], usage_path=tmp_path / "u.json")
    bot.handle_update(upd(1, "hi", chat_type="supergroup")); bot.handle_update(upd(2, "hi", age=3600)); bot.wait_idle()
    assert c.sent == [] and p.i == 0

def test_normal_reply_and_usage(tmp_path):
    bot, c, p, _ = make([{"content": "Hello there"}], usage_path=tmp_path / "u.json")
    bot.handle_update(upd(1, "hi")); bot.wait_idle()
    assert texts(c)[-1] == "Hello there" and bot.usage.used(1) == 15

def test_direct_route_costs_no_tokens(tmp_path):
    p = ScriptedProvider([{"content": "never"}])
    import tax_engine
    client = FakeClient()
    bot = tb.TelegramBot(client, lambda box: Agent({"small": p}, box.bind(FakeToolBox()), Policy(audit_path=tmp_path / "a.jsonl"),
                         direct_tools={"calculate_net_salary": lambda country, gross: {"ok": True, **tax_engine.calculate(country, gross)}}), [1], tb.UsageTracker(tmp_path / "u.json"), min_interval=0)
    bot.handle_update(upd(1, "net salary on 45k in Spain")); bot.wait_idle()
    assert "Net per year" in texts(client)[-1] and p.i == 0 and bot.usage.used(1) == 0

def test_daily_limit_blocks_llm_turns(tmp_path):
    bot, c, p, _ = make([{"content": "x"}], limit=10, usage_path=tmp_path / "u.json")
    bot.usage.add(1, 10); bot.handle_update(upd(1, "hi")); bot.wait_idle()
    assert p.i == 0 and "Daily token limit" in texts(c)[0]

def test_risky_tools_denied_by_default(tmp_path):
    ftb = FakeToolBox()
    bot, c, p, _ = make([{"tool_calls": [call("list_files", {})]}, {"content": "blocked"}], tools=ftb, usage_path=tmp_path / "u.json")
    bot.handle_update(upd(1, "list my files")); bot.wait_idle()
    assert ftb.calls == [] and texts(c)[-1] == "blocked"

def test_approval_flow_approve_and_deny(tmp_path):
    for button, executed in (("ok", 1), ("no", 0)):
        ftb = FakeToolBox()
        bot, c, p, _ = make([{"tool_calls": [call("create_gmail_draft", {"to": "a@b.c", "subject": "s", "body": "b"})]}, {"content": "done"}], tools=ftb, usage_path=tmp_path / f"{button}.json")
        bot.handle_update(upd(1, "draft a reply"))
        for _ in range(100):
            if bot.pending: break
            time.sleep(0.02)
        token = next(iter(bot.pending))
        # a different (unauthorised) user pressing the button is ignored
        bot.handle_update({"update_id": 90, "callback_query": {"id": "x", "from": {"id": 666}, "data": f"ok|{token}", "message": {"chat": {"id": 1}, "message_id": 5}}})
        assert bot.pending
        bot.handle_update({"update_id": 91, "callback_query": {"id": "y", "from": {"id": 1}, "data": f"{button}|{token}", "message": {"chat": {"id": 1}, "message_id": 5}}})
        bot.wait_idle()
        assert len(ftb.calls) == executed and "done" in texts(c)
        assert any(m == "answerCallbackQuery" for m, _ in c.calls)

def test_clear_status_help_cancel_and_busy(tmp_path):
    bot, c, p, _ = make([{"content": "x"}], usage_path=tmp_path / "u.json")
    for i, t in enumerate(["/start", "/clear", "/status", "/cancel"], 1): bot.handle_update(upd(i, t))
    assert "Commands:" in texts(c)[0] and "cleared" in texts(c)[1] and "Tokens used today" in texts(c)[2] and "Nothing to cancel" in texts(c)[3]

def test_history_kept_between_messages(tmp_path):
    bot, c, p, _ = make([{"content": "first"}, {"content": "second"}], usage_path=tmp_path / "u.json")
    bot.handle_update(upd(1, "one")); bot.wait_idle(); bot.handle_update(upd(2, "two")); bot.wait_idle()
    assert [m["content"] for m in p.seen[1] if m["role"] in ("user", "assistant")] == ["one", "first", "two"]

def test_duplicate_update_ignored(tmp_path):
    bot, c, p, _ = make([{"content": "x"}], usage_path=tmp_path / "u.json")
    bot.handle_update(upd(1, "hi")); bot.wait_idle(); bot.handle_update(upd(1, "hi")); bot.wait_idle()
    assert p.i == 1

def test_chunking_and_token_never_leaks():
    parts = tb.chunk_message("a" * 5000 + "\n" + "b" * 100)
    assert all(len(x) <= 4096 for x in parts) and "".join(parts).replace("\n", "") == "a" * 5000 + "b" * 100
    class S:
        def post(self, *a, **k): raise __import__("requests").ConnectionError(f"boom {a[0]}")
    with pytest.raises(tb.TelegramError) as e: tb.TelegramClient("123:SECRET", S()).call("getMe")
    assert "SECRET" not in str(e.value)

def test_provider_rate_limit_message(tmp_path):
    class Limited(ScriptedProvider):
        def chat(self, *a, **k): raise RuntimeError("429 Client Error: Too Many Requests for url: https://api.groq.com/...")
    client = FakeClient(); bot = tb.TelegramBot(client, lambda box: Agent({"small": Limited([])}, box.bind(FakeToolBox()), Policy(audit_path=tmp_path / "a.jsonl")), [1], tb.UsageTracker(tmp_path / "u.json"), min_interval=0)
    bot.handle_update(upd(1, "hi")); bot.wait_idle()
    assert "rate-limiting" in texts(client)[-1]
