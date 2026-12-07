"""Integration: real main.py (organizer + undo + tool routing + MCP server round-trip) with Gmail stubbed."""
import sys, types, pathlib
APP = str(pathlib.Path(__file__).resolve().parent.parent / "app")
sys.path.insert(0, APP)
import pytest

@pytest.fixture(scope="module")
def harness():
    g = types.ModuleType("gmail_service")
    for n in ("list_emails", "read_email", "create_draft", "gmail_status"): setattr(g, n, lambda *a, **k: {"ok": True})
    sys.modules.setdefault("gmail_service", g)
    import main
    return main

def test_organize_then_undo(harness, tmp_path, monkeypatch):
    import organizer_journal as oj
    monkeypatch.setattr(oj, "JOURNAL_PATH", tmp_path / "j.jsonl")
    harness.CONFIRM_CALLBACK = lambda p: True
    for n in ("a.pdf", "b.jpg", "c.xyz"): (tmp_path / "work").mkdir(exist_ok=True); (tmp_path / "work" / n).write_text(n)
    res = harness.execute_tool("organize_folder", {"directory": str(tmp_path / "work")})
    assert res["moved_count"] == 3 and (tmp_path / "work" / "PDFs" / "a.pdf").exists() and res["journal_id"]
    undo = harness.execute_tool("undo_last_organize", {})
    assert undo["ok"] and sorted(p.name for p in (tmp_path / "work").iterdir()) == ["a.pdf", "b.jpg", "c.xyz"]

def test_organize_declined_moves_nothing(harness, tmp_path):
    harness.CONFIRM_CALLBACK = lambda p: False
    (tmp_path / "a.pdf").write_text("x")
    assert harness.execute_tool("organize_folder", {"directory": str(tmp_path)}).get("cancelled")
    assert (tmp_path / "a.pdf").exists()

def test_tool_dispatch(harness):
    assert harness.execute_tool("calculate_net_salary", {"country": "United Kingdom", "gross": 50000})["net_annual"] == 39519.6
    assert harness.execute_tool("nope", {})["ok"] is False

def test_own_mcp_server_roundtrip():
    pytest.importorskip("mcp")
    from mcp_runtime import McpRuntime
    r = McpRuntime()
    try:
        r.start({"mcpServers": {"ws": {"enabled": True, "command": sys.executable, "args": [APP + "/mcp_server.py"]}}}, wait=40)
        assert r.status()["ws"]["status"] == "ready"
        out = r.call("mcp__ws__calculate_net_salary", {"country": "Ireland", "gross_annual": 50000})
        assert out["ok"] and out["result"]["net_annual"] == 39704.0     # JSON text is parsed into data
    finally:
        r.stop()

def test_new_tools_dispatch(harness, tmp_path, monkeypatch):
    import rag
    monkeypatch.setattr(harness, "_INDEX", rag.DocIndex(tmp_path / "i.sqlite"))
    (tmp_path / "d").mkdir(); (tmp_path / "d" / "a.md").write_text("The launch code word is pineapple.")
    assert harness.execute_tool("index_documents", {"directory": str(tmp_path / "d")})["indexed_files"] == 1
    assert harness.execute_tool("search_documents", {"query": "launch code word"})["results"][0]["cite"] == "a.md#0"
    assert harness.execute_tool("run_python", {"code": "print(6*7)"})["stdout"].strip() == "42"

def test_build_agent_wiring(harness):
    a = harness.build_agent()
    names = [t["function"]["name"] for t in harness.all_tools()]
    assert a.orchestrator is not None and {"search_documents", "run_python", "triage_inbox", "index_documents"} <= set(names)
    assert "ask_documents" in a.direct_tools

def test_telegram_confirmation_routes_self_confirming_tools(harness, tmp_path, monkeypatch):
    import telegram_bot as tgb, organizer_journal as oj
    monkeypatch.setattr(oj, "JOURNAL_PATH", tmp_path / "j.jsonl")
    harness.CONFIRM_CALLBACK = lambda p: (_ for _ in ()).throw(AssertionError("desktop dialog must not be used"))
    (tmp_path / "w").mkdir(); (tmp_path / "w" / "a.pdf").write_text("x")
    asked = []
    class Bot:
        def ask_confirmation(self, chat, prompt): asked.append(prompt); return True
    box = tgb._ConfirmingToolBox(Bot(), 1, harness.HarnessToolBox())
    out = box.execute("organize_folder", {"directory": str(tmp_path / "w")})
    assert out["moved_count"] == 1 and asked and "Files to move" in asked[0]
    assert getattr(harness._tl, "cb", None) is None      # override cleaned up

def test_build_agent_telegram_overrides(harness):
    a = harness.build_agent(policy_rules={"read_file": "deny"}, token_budget=123, context_tokens=999)
    assert a.policy.decide("read_file") == "deny" and a.token_budget == 123 and a.context_tokens == 999
