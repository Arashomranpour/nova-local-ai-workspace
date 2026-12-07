"""Integration with VerifierMCP (github.com/Arashomranpour/Verifier_MCP): the real server over real stdio MCP."""
import json, sys, types, pathlib
APP = str(pathlib.Path(__file__).resolve().parent.parent / "app")
sys.path.insert(0, APP)
import pytest
from agent import Agent
from policy import Policy
from testing import FakeToolBox, ScriptedProvider, call

verifier = pytest.importorskip("verifier_mcp")
from mcp_runtime import McpRuntime

CFG = {"mcpServers": {"verifier": {"enabled": True, "command": "{python}", "args": ["-m", "verifier_mcp.server"],
                                   "autoApprove": ["verify_math", "validate_schema", "check_units", "test_regex", "verify_sql"]}}}

@pytest.fixture(scope="module")
def rt():
    r = McpRuntime(); res = r.start(CFG, wait=120)
    assert r.status()["verifier"]["status"] == "ready", res
    yield r; r.stop()

def test_discovers_six_tools(rt):
    names = {s["function"]["name"] for s in rt.tool_schemas()}
    assert names == {f"mcp__verifier__{n}" for n in ("verify_math", "run_code", "validate_schema", "check_units", "test_regex", "verify_sql")}

def test_auto_approve_applies_only_to_listed_tools(rt):
    assert rt.is_read_only("mcp__verifier__verify_math") and rt.is_read_only("mcp__verifier__verify_sql")
    assert not rt.is_read_only("mcp__verifier__run_code")           # code execution still asks

def test_catches_a_wrong_identity_and_confirms_the_right_one(rt):
    bad = rt.call("mcp__verifier__verify_math", {"expression": "(x+1)**2", "claimed_result": "x**2 + 1"})
    good = rt.call("mcp__verifier__verify_math", {"expression": "(x+1)**2", "claimed_result": "x**2 + 2*x + 1"})
    assert bad["result"]["verified"] is False and good["result"]["verified"] is True        # parsed JSON, not an escaped string

def test_other_verifiers(rt):
    assert rt.call("mcp__verifier__test_regex", {"pattern": r"^\d{3}-\d{4}$", "cases": [{"text": "555-1234", "should_match": True}, {"text": "5551234", "should_match": False}]})["result"]["all_passed"]
    assert rt.call("mcp__verifier__validate_schema", {"instance": {"a": "x"}, "schema": {"type": "object", "properties": {"a": {"type": "integer"}}}})["result"]["valid"] is False
    assert rt.call("mcp__verifier__check_units", {"expression": "5 meter / second * 2 second", "expected_unit": "meter"})["result"]["matches_expected"]
    sql = rt.call("mcp__verifier__verify_sql", {"query": "SELECT name FROM u", "setup_sql": "CREATE TABLE u(name TEXT); INSERT INTO u VALUES ('Ana');", "expected_rows": [["Ana"]]})["result"]
    assert sql["valid"] and sql["rows"] == [["Ana"]]
    assert rt.call("mcp__verifier__run_code", {"code": "print(sum(range(101)))"})["result"]["stdout"].strip() == "5050"

def test_agent_self_check_loop_with_real_verifier(rt):
    """Model drafts a wrong answer, calls the verifier, reads verified=false, then corrects itself - no confirmation prompts needed."""
    class TB(FakeToolBox):
        def schemas(self): return rt.tool_schemas()
        def execute(self, name, args): self.calls.append((name, args)); return rt.call(name, args)
    seen = {}
    def final(messages):
        seen["last_tool"] = [m for m in messages if m["role"] == "tool"][-1]["content"]
        return {"content": "(x+1)^2 = x^2 + 2x + 1 (verified)"}
    script = [{"tool_calls": [call("mcp__verifier__verify_math", {"expression": "(x+1)**2", "claimed_result": "x**2 + 1"}, "c1")]},
              {"tool_calls": [call("mcp__verifier__verify_math", {"expression": "(x+1)**2", "claimed_result": "x**2 + 2*x + 1"}, "c2")]}, final]
    tb = TB(approve=False)                                          # any confirmation prompt would be declined -> proves auto-approve works
    pol = Policy(mcp_is_read_only=rt.is_read_only, audit_path=pathlib.Path("/tmp/verifier_audit.jsonl"))
    r = Agent({"small": ScriptedProvider(script)}, tb, pol).run([], "Is (x+1)^2 equal to x^2+1?")
    assert tb.confirms == [] and len(tb.calls) == 2 and "verified" in r.reply and '"verified": true' in seen["last_tool"]

def test_run_code_still_asks_for_confirmation(rt):
    class TB(FakeToolBox):
        def schemas(self): return rt.tool_schemas()
        def execute(self, name, args): self.calls.append((name, args)); return rt.call(name, args)
    tb = TB(approve=False)
    pol = Policy(mcp_is_read_only=rt.is_read_only, audit_path=pathlib.Path("/tmp/verifier_audit.jsonl"))
    Agent({"small": ScriptedProvider([{"tool_calls": [call("mcp__verifier__run_code", {"code": "print(1)"})]}, {"content": "k"}])}, tb, pol).run([], "run it")
    assert len(tb.confirms) == 1 and tb.calls == []

def test_system_prompt_hint_only_when_verifier_connected(rt, monkeypatch):
    g = types.ModuleType("gmail_service")
    for n in ("list_emails", "read_email", "create_draft", "gmail_status"): setattr(g, n, lambda *a, **k: {})
    sys.modules.setdefault("gmail_service", g)
    import main
    monkeypatch.setattr(main, "MCP", rt)
    assert "mcp__verifier__verify_math" in main.system_prompt()
    monkeypatch.setattr(main, "MCP", McpRuntime())
    assert "mcp__verifier__" not in main.system_prompt()

def test_agent_replaces_stale_system_prompt():
    p = ScriptedProvider([{"content": "ok"}])
    Agent({"small": p}, FakeToolBox(), system="NEW").run([{"role": "system", "content": "OLD"}], "hi")
    assert p.seen[0][0] == {"role": "system", "content": "NEW"} and sum(m["role"] == "system" for m in p.seen[0]) == 1
    p2 = ScriptedProvider([{"content": "ok"}]); Agent({"small": p2}, FakeToolBox(), system="NEW").run([], "hi")
    assert p2.seen[0][0]["content"] == "NEW"

def test_python_placeholder_and_config_template(monkeypatch):
    sys.modules.setdefault("gmail_service", types.SimpleNamespace(list_emails=None, read_email=None, create_draft=None, gmail_status=None))
    import main
    v = main.MCP_CONFIG_TEMPLATE["mcpServers"]["verifier"]
    assert v["command"] == "{python}" and v["enabled"] and "run_code" not in v["autoApprove"]
