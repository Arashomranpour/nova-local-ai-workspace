import json, sys, time, types, pathlib, threading
APP = str(pathlib.Path(__file__).resolve().parent.parent / "app")
sys.path.insert(0, APP)
import pytest
from agent import Agent
from policy import Policy
from providers import FallbackProvider, parse_openai_sse, parse_ollama_ndjson
from testing import FakeToolBox, ScriptedProvider, call

def run(script, text="hi", **kw):
    ev = []
    a = Agent({"small": ScriptedProvider(script)}, FakeToolBox(), Policy(audit_path=pathlib.Path("/tmp/x_audit.jsonl")), **kw)
    r = a.run([], text, on_event=lambda k, i: ev.append((k, i)))
    return r, ev

def test_tokens_streamed_in_order_and_usage_emitted():
    r, ev = run([{"content": "Hello world!"}])
    assert "".join(i for k, i in ev if k == "token") == "Hello world!" and any(k == "usage" for k, _ in ev)

def test_tool_round_resets_stream_and_emits_timeline():
    r, ev = run([{"content": "Let me check", "tool_calls": [call("list_files", {})]}, {"content": "done"}])
    kinds = [k for k, _ in ev]
    assert kinds.index("stream_reset") < kinds.index("tool_start") < kinds.index("tool_end")
    end = json.loads(next(i for k, i in ev if k == "tool_end")); assert end["tool"] == "list_files" and end["ok"] is True

def test_parsers_call_on_token():
    got = []
    parse_openai_sse(['data: {"choices":[{"delta":{"content":"a"}}]}', 'data: {"choices":[{"delta":{"content":"b"}}]}', "data: [DONE]"], on_token=got.append)
    parse_ollama_ndjson([b'{"message":{"content":"x"}}', b'{"message":{"content":"y"},"done":true}'], on_token=got.append)
    assert got == ["a", "b", "x", "y"]

def test_fallback_signals_reset_to_ui():
    class Bad(ScriptedProvider):
        name = "bad"
        def chat(self, messages, tools, cancel_event=None, holder=None, on_token=None): on_token("partial"); raise RuntimeError("boom")
    seen = []
    FallbackProvider([Bad([]), ScriptedProvider([{"content": "ok"}])]).chat([], [], on_token=seen.append)
    assert seen[:2] == ["partial", None] and "".join(s for s in seen if s) == "partialok"

def test_save_telegram_settings_validation_and_persistence(tmp_path, monkeypatch):
    g = types.ModuleType("gmail_service")
    for n in ("list_emails", "read_email", "create_draft", "gmail_status"): setattr(g, n, lambda *a, **k: {})
    sys.modules.setdefault("gmail_service", g)
    import main
    monkeypatch.setattr(main, "CONFIG_PATH", tmp_path / "config.json"); monkeypatch.setattr(main, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setitem(sys.modules, "keyring", None)           # force the .env fallback
    r = main.save_telegram_settings("123456:ABCdef", "111, 222;333", True, 5000, 900, 1200, {"run_python": "ask"})
    cfg = json.loads((tmp_path / "config.json").read_text())["telegram"]
    assert r["allowed_user_ids"] == [111, 222, 333] and cfg["daily_token_limit"] == 5000 and cfg["tool_policy"] == {"run_python": "ask"}
    assert "TELEGRAM_BOT_TOKEN=123456:ABCdef" in (tmp_path / ".env").read_text()
    for bad in (dict(token="nocolon"), dict(tool_policy={"x": "maybe"}), dict(daily_token_limit=-1)):
        args = dict(token="", allowed_ids="1", enabled=False, daily_token_limit=1, tool_policy=None); args.update(bad)
        with pytest.raises(ValueError): main.save_telegram_settings(**args)

def test_telegram_test_and_detect(monkeypatch):
    import telegram_bot as tb, main
    class C:
        def __init__(s, t): s.t = t
        def call(s, m, **k): return {"username": "my_bot", "first_name": "My Bot"}
        def get_updates(s, o, t): return [{"message": {"from": {"id": 7, "first_name": "Ann", "username": "ann"}, "chat": {"type": "private"}}},
                                          {"message": {"from": {"id": 8}, "chat": {"type": "group"}}}]
    monkeypatch.setattr(tb, "TelegramClient", C)
    assert main.telegram_test("1:x") == {"ok": True, "username": "my_bot", "name": "My Bot"}
    assert main.telegram_detect_ids("1:x")["users"] == [{"id": 7, "name": "Ann @ann"}]
