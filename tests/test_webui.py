import json, sys, pathlib, threading, time, types, urllib.request, urllib.error
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "app"))
sys.modules.setdefault("gmail_service", types.SimpleNamespace(list_emails=None, read_email=None, create_draft=None, gmail_status=lambda *a, **k: {"connected": False}, connect_gmail=None))
import pytest
import main as h
from agent import Agent
from providers import Completion
from testing import FakeToolBox, ScriptedProvider
from webui_api import Api
from webui_server import UiServer


class Prov(ScriptedProvider):
    def chat(self, messages, tools, cancel_event=None, holder=None, on_token=None):
        text = messages[-1]["content"]
        if "confirm" in text:
            msg = {"role": "assistant", "content": "approved" if h.confirm_action("Create notes.md?") else "denied"}
        else:
            msg = {"role": "assistant", "content": "Hello **there**"}
            for i in range(0, len(msg["content"]), 4):
                if on_token: on_token(msg["content"][i:i + 4])
        return Completion(msg, "scripted", "m", 20, 10, 5, 1, [])


@pytest.fixture
def ui(tmp_path, monkeypatch):
    import calendar_tools, guardrails
    monkeypatch.setattr(calendar_tools, "STORE", tmp_path / "cal.json"); monkeypatch.setattr(guardrails, "EVENTS_PATH", tmp_path / "g.jsonl")
    monkeypatch.setattr(h, "CONFIG_PATH", tmp_path / "config.json"); monkeypatch.setattr(h, "get_ollama_models", lambda: ["llama3.2:3b"])
    api = Api(agent_factory=lambda: Agent({"small": Prov([{}])}, FakeToolBox(), system="sys"))
    srv = UiServer(api).start(); yield api, srv; srv.stop()


def call(srv, name, *args, token=True, host=None):
    req = urllib.request.Request(srv.url + "api/" + name, data=json.dumps({"args": list(args)}).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    if token: req.add_header("X-Token", srv.token)
    if host: req.add_header("Host", host)
    with urllib.request.urlopen(req, timeout=10) as r: return json.loads(r.read())


def wait_for(api, typ, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        for e in api.bus.items:
            if e["type"] == typ: return e
        time.sleep(0.02)
    raise AssertionError(f"no {typ} event: {[e['type'] for e in api.bus.items]}")


def test_security_token_host_origin_and_traversal(ui):
    api, srv = ui
    with pytest.raises(urllib.error.HTTPError) as e: call(srv, "state", token=False)
    assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e: call(srv, "state", host="evil.example:80")
    assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e: call(srv, "__init__")
    assert e.value.code == 404
    with pytest.raises(urllib.error.HTTPError) as e: call(srv, "bus")
    assert e.value.code == 404
    req = urllib.request.Request(srv.url + "static/..%2fwebui_api.py")
    with pytest.raises(urllib.error.HTTPError): urllib.request.urlopen(req)
    html = urllib.request.urlopen(srv.url).read().decode()
    assert srv.token in html and "__TOKEN__" not in html
    req = urllib.request.Request(srv.url + "api/state", data=b"{}", method="POST", headers={"X-Token": srv.token, "Origin": "http://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e: urllib.request.urlopen(req)
    assert e.value.code == 403


def test_chat_streams_and_records_history(ui):
    api, srv = ui
    assert call(srv, "send", "hi")["ok"]
    a = wait_for(api, "assistant"); assert a["text"] == "Hello **there**" and a["tokens"] == 30
    assert "".join(e["text"] for e in api.bus.items if e["type"] == "token") == "Hello **there**"
    assert not api.busy and api.messages[-1]["content"] == "Hello **there**"
    assert call(srv, "send", "")["ok"] is False


def test_sse_stream_delivers_events(ui):
    api, srv = ui
    got = []
    def reader():
        with urllib.request.urlopen(f"{srv.url}api/events?token={srv.token}&after=0", timeout=10) as r:
            for line in r:
                if line.startswith(b"data:"):
                    got.append(json.loads(line[5:]))
                    if got[-1]["type"] == "assistant": return
    t = threading.Thread(target=reader, daemon=True); t.start(); time.sleep(0.2)
    call(srv, "send", "hi"); t.join(8)
    assert any(e["type"] == "assistant" for e in got) and [e["id"] for e in got] == sorted(e["id"] for e in got)


def test_confirmation_roundtrip_and_deny_on_stop(ui):
    api, srv = ui
    call(srv, "send", "please confirm"); c = wait_for(api, "confirm")
    assert "notes.md" in c["prompt"]; call(srv, "confirm_reply", c["cid"], True)
    assert wait_for(api, "assistant")["text"] == "approved"
    api.bus.items.clear(); call(srv, "send", "confirm again"); c = wait_for(api, "confirm")
    call(srv, "stop"); time.sleep(0.2); assert not api.busy and not api.confirms


def test_settings_roundtrips_and_validation(ui):
    api, srv = ui
    s = call(srv, "settings"); g = s["guardrails"]; g["input"]["pii"] = "redact"
    assert call(srv, "guard_save", g)["ok"] and call(srv, "settings")["guardrails"]["input"]["pii"] == "redact"
    g["input"]["pii"] = "nuke"; assert call(srv, "guard_save", g)["ok"] is False
    chk = call(srv, "guard_check", "mail a@b.com now"); assert chk["ok"] and "[EMAIL_1]" in chk["cloud_preview"]
    p = s["proactive"]; p["brief"]["time"] = "25:99"; assert call(srv, "proactive_save", p)["ok"] is False
    assert call(srv, "telegram_save", {**s["telegram"], "policy": s["telegram"]["policy"], "allowed_ids": "abc"})["ok"] is False
    assert call(srv, "mcp_save", {"mcpServers": {"x": {"command": ""}}})["ok"] is False
    assert call(srv, "state")["provider"] in ("ollama", "groq") and call(srv, "usage")["ok"] and call(srv, "traces")["ok"] and call(srv, "guard_log")["ok"]


def test_calendar_rpc(ui):
    api, srv = ui
    m = call(srv, "cal_month", "persian", 1404, 1); assert m["title"].startswith("Farvardin 1404") and m["head"][0] == "Sa"
    r = call(srv, "cal_add", "Dentist", "2025-03-21", "09:00", "gregorian", "none"); assert r["ok"]
    d = call(srv, "cal_day", "2025-03-21"); assert [e["title"] for e in d["events"] if e["id"]] == ["Dentist"] and d["info"]["holiday"] == "Nowruz"
    assert call(srv, "cal_delete", r["event"]["id"])["ok"] and call(srv, "cal_convert", "1404-01-01", "persian")["gregorian"] == "2025-03-21"
    assert any(c and c["marks"] for w in call(srv, "cal_month", "gregorian", 2025, 3)["weeks"] for c in w)


def test_static_assets_present_and_js_has_no_external_calls():
    web = pathlib.Path(__file__).resolve().parent.parent / "app" / "web"
    for f in ("index.html", "app.css", "app.js"): assert (web / f).stat().st_size > 1000
    blob = "".join((web / f).read_text(encoding="utf-8") for f in ("index.html", "app.css", "app.js"))
    assert "http://" not in blob.replace("http://www.w3.org", "").replace("https?:", "") and "cdn." not in blob
