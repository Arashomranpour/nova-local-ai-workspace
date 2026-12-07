import json, sys, time, threading, pathlib
from datetime import datetime
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "app"))
import pytest
import telegram_bot as tb, proactive
from agent import Agent
from policy import Policy
from testing import FakeToolBox, ScriptedProvider
from test_telegram import FakeClient, upd, texts, fake_main

# ---------------- streaming ----------------
class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t

def test_live_message_throttles_edits_and_finishes_in_place():
    c, clk = FakeClient(), Clock()
    lm = tb.LiveMessage(c, 1, interval=1.5, clock=clk)
    lm.token("Hel"); assert c.sent and c.msgs[1].startswith("Hel")            # first token appears at once
    for ch in "lo wor": lm.token(ch)                                          # no time passed -> no edits
    assert c.edits == 0
    clk.t = 2.0; lm.token("ld"); assert c.edits == 1 and c.msgs[1].startswith("Hello world")
    lm.finish("Hello world!"); assert c.msgs[1] == "Hello world!" and len(c.msgs) == 1 and tb.LiveMessage.CURSOR not in c.msgs[1]

def test_live_message_long_answer_overflows_to_extra_messages():
    c = FakeClient(); lm = tb.LiveMessage(c, 1, clock=Clock()); lm.token("x")
    lm.finish("a" * 5000)
    assert len(c.msgs) == 2 and sum(len(v) for v in c.msgs.values()) == 5000

def test_live_message_not_modified_is_tolerated():
    class C(FakeClient):
        def call(self, m, **p):
            if m == "editMessageText": raise tb.TelegramError("editMessageText: Bad Request: message is not modified")
            return super().call(m, **p)
    c = C(); lm = tb.LiveMessage(c, 1, clock=Clock()); lm.token("a"); lm.finish("a")           # must not raise

def test_streaming_end_to_end_single_message(tmp_path):
    client, p = FakeClient(), ScriptedProvider([{"content": "The quick brown fox jumps over the lazy dog."}])
    bot = tb.TelegramBot(client, lambda box: Agent({"small": p}, box.bind(FakeToolBox()), Policy(audit_path=tmp_path / "a.jsonl")), [1],
                         tb.UsageTracker(tmp_path / "u.json"), min_interval=0, stream_interval=0.2)
    bot.handle_update(upd(1, "tell me")); bot.wait_idle()
    assert texts(client) == ["The quick brown fox jumps over the lazy dog."] and len(client.sent) == 1

def test_streaming_disabled_still_single_final_message(tmp_path):
    client, p = FakeClient(), ScriptedProvider([{"content": "Plain answer"}])
    bot = tb.TelegramBot(client, lambda box: Agent({"small": p}, box.bind(FakeToolBox()), Policy(audit_path=tmp_path / "a.jsonl")), [1],
                         tb.UsageTracker(tmp_path / "u.json"), min_interval=0, stream=False)
    bot.handle_update(upd(1, "x")); bot.wait_idle()
    assert texts(client) == ["Plain answer"] and client.edits == 0

# ---------------- quick buttons ----------------
def mkbot(tmp_path, **kw):
    client = FakeClient(); p = ScriptedProvider([{"content": "model answer"}])
    kw.setdefault("min_interval", 0)
    import tax_engine
    direct = {"calculate_net_salary": lambda country, gross: {"ok": True, **tax_engine.calculate(country, gross)},
              "get_weather": lambda location: {"ok": True, "location": location, "country": "X", "condition": "Clear", "temperature_c": 20, "feels_like_c": 20, "today_high_c": 22, "today_low_c": 10, "rain_probability_percent": 0, "wind_kph": 5}}
    bot = tb.TelegramBot(client, lambda box: Agent({"small": p}, box.bind(FakeToolBox()), Policy(audit_path=tmp_path / "a.jsonl"), direct_tools=direct), [1], tb.UsageTracker(tmp_path / "u.json"), **kw)
    return bot, client, p

def test_menu_sends_keyboard_and_can_hide(tmp_path):
    bot, c, _ = mkbot(tmp_path)
    bot.handle_update(upd(1, "/start")); bot.handle_update(upd(2, "/hide"))
    assert c.sent[0]["reply_markup"]["keyboard"][0][0]["text"] == tb.QUICK["brief"] and c.sent[1]["reply_markup"] == {"remove_keyboard": True}
    bot2, c2, _ = mkbot(tmp_path, quick_buttons=False); bot2.handle_update(upd(1, "/start")); assert "reply_markup" not in c2.sent[0]

def test_weather_button_uses_default_location_without_tokens(tmp_path):
    bot, c, p = mkbot(tmp_path, default_location=lambda: "Lisbon")
    bot.handle_update(upd(1, tb.QUICK["weather"])); bot.wait_idle()
    assert "Lisbon" in texts(c)[-1] and p.i == 0

def test_weather_button_asks_city_then_answers(tmp_path):
    bot, c, p = mkbot(tmp_path)
    bot.handle_update(upd(1, tb.QUICK["weather"])); assert texts(c)[-1] == "Which city?"
    bot.handle_update(upd(2, "Porto")); bot.wait_idle()
    assert "Porto" in texts(c)[-1] and p.i == 0

def test_salary_button_flow_and_bad_input(tmp_path):
    bot, c, p = mkbot(tmp_path)
    bot.handle_update(upd(1, tb.QUICK["salary"])); bot.handle_update(upd(2, "uk 50k")); bot.wait_idle()
    assert "39,519.60" in texts(c)[-1] and p.i == 0
    bot.handle_update(upd(3, tb.QUICK["salary"])); bot.handle_update(upd(4, "Narnia 5")); assert "Couldn't read" in texts(c)[-1]
    assert tb.parse_salary("Germany 62,000") == ("Germany", 62000.0) and tb.parse_salary("france 5") is None

def test_triage_and_brief_buttons(tmp_path):
    bot, c, p = mkbot(tmp_path); bot.brief_fn = lambda: "☀️ brief text"
    bot.handle_update(upd(1, tb.QUICK["brief"])); bot.wait_idle()
    assert "☀️ brief text" in texts(c)

def test_daily_limit_still_allows_direct_routes(tmp_path):
    bot, c, p = mkbot(tmp_path, daily_token_limit=10); bot.usage.add(1, 10)
    bot.handle_update(upd(1, "net salary on 45k in Spain")); bot.wait_idle()
    assert "Net per year" in texts(c)[-1]
    bot.handle_update(upd(2, "write me a poem")); bot.wait_idle()
    assert "Daily token limit" in texts(c)[-1]

# ---------------- proactive ----------------
def email(i, subject, snippet="", frm="Bob <b@x.com>"): return {"id": str(i), "subject": subject, "snippet": snippet, "from": frm}

class Env:
    def __init__(self, tmp_path, cfg=None, emails=()):
        self.sent, self.emails, self.cfgd = [], list(emails), {"enabled": True, "brief": {"location": "Madrid"}, **(cfg or {})}
        self.s = proactive.ProactiveScheduler(lambda: self.cfgd, self.sent.append, self.list_emails, self.weather, state_path=tmp_path / "st.json")
    def list_emails(self, q, n): return {"ok": True, "emails": self.emails}
    def weather(self, loc): return {"ok": True, "location": loc, "condition": "Clear sky", "temperature_c": 18, "today_high_c": 21, "today_low_c": 9, "rain_probability_percent": 5, "wind_kph": 7}

def at(h, m, day=7): return datetime(2026, 12, day, h, m)

def test_brief_content_and_once_per_day(tmp_path):
    e = Env(tmp_path, emails=[email(1, "URGENT: server down"), email(2, "Weekly digest unsubscribe"), email(3, "Photos")])
    assert e.s.tick(at(7, 0)) == []                                   # before the time
    assert e.s.tick(at(7, 31)) == ["brief"] and e.s.tick(at(7, 40)) == []
    b = e.sent[0]
    assert "Madrid: Clear sky" in b and "3 unread · 1 need attention" in b and "server down" in b and "1 newsletters" in b
    assert e.s.tick(at(7, 31, day=8)) == ["brief"]                    # next day again

def test_brief_catchup_window(tmp_path):
    e = Env(tmp_path); assert e.s.tick(at(10, 0)) == ["brief"]         # PC started 2.5h late: still sent
    (tmp_path / "late").mkdir(); late = Env(tmp_path / "late")
    assert late.s.tick(at(20, 0)) == []                               # 12.5h late: skipped

def test_brief_survives_gmail_and_weather_failure(tmp_path):
    e = Env(tmp_path); e.list_emails = lambda q, n: {"ok": False, "error": "not connected"}; e.s.list_emails = e.list_emails
    e.weather = lambda l: {"ok": False, "error": "offline"}; e.s.weather = e.weather
    e.s.tick(at(8, 0)); assert "Gmail unavailable" in e.sent[0] and "Weather unavailable" in e.sent[0]

def test_alerts_seed_then_notify_only_new_important_once(tmp_path):
    e = Env(tmp_path, {"brief": {"enabled": False}}, [email(1, "URGENT: old")])
    assert e.s.check_alerts(at(12, 0)) is None and not e.sent         # first poll only seeds
    e.emails += [email(2, "URGENT: prod down", "db unreachable"), email(3, "lunch photos"), email(4, "Verify your account now", "click here immediately")]
    msg = e.s.check_alerts(at(12, 5))
    assert "prod down" in msg and "suspicious" in msg and "lunch photos" not in msg and "click here" not in msg   # snippet of suspicious mail is not echoed
    assert e.s.check_alerts(at(12, 10)) is None and len(e.sent) == 1   # no repeat

def test_alert_categories_respected(tmp_path):
    e = Env(tmp_path, {"brief": {"enabled": False}, "alerts": {"categories": ["action_needed"]}}, [])
    e.s.check_alerts(at(12, 0)); e.emails += [email(1, "URGENT x"), email(2, "Can you review this?")]
    assert "review this" in e.s.check_alerts(at(12, 5)) and "URGENT x" not in e.sent[0]

def test_quiet_hours_hold_then_announce_later(tmp_path):
    e = Env(tmp_path, {"brief": {"enabled": False}}, [])
    e.s.check_alerts(at(12, 0)); e.emails += [email(1, "URGENT at night")]
    assert e.s.check_alerts(at(23, 0)) is None and not e.sent         # quiet: nothing sent, not marked seen
    assert "at night" in e.s.check_alerts(at(7, 5, day=8))             # after quiet hours: delivered
    assert proactive.in_quiet_hours(at(23, 0), {"enabled": True, "start": "22:00", "end": "07:00"}) and not proactive.in_quiet_hours(at(12, 0), {"enabled": True, "start": "22:00", "end": "07:00"})

def test_hourly_cap_holds_extra_alerts(tmp_path):
    e = Env(tmp_path, {"brief": {"enabled": False}, "alerts": {"max_per_hour": 1}, "quiet_hours": {"enabled": False}}, [])
    e.s.check_alerts(at(12, 0)); e.emails += [email(1, "URGENT a")]; assert e.s.check_alerts(at(12, 1))
    e.emails += [email(2, "URGENT b")]; assert e.s.check_alerts(at(12, 2)) is None       # capped
    e.s.state["sent_times"] = []; assert "URGENT b" in e.s.check_alerts(at(13, 5))        # next hour: still announced

def test_tick_interval_and_disabled_and_errors(tmp_path):
    e = Env(tmp_path, {"brief": {"enabled": False}, "alerts": {"interval_minutes": 10}}, [])
    e.s.tick(at(12, 0)); n = []; e.s.list_emails = lambda q, k: n.append(1) or {"ok": True, "emails": []}
    e.s.tick(at(12, 1)); assert n == []                                # within interval: no poll
    e.cfgd["enabled"] = False; e.s.state["last_check"] = 0; assert e.s.tick(at(12, 30)) == [] and n == []
    e.cfgd["enabled"] = True
    def boom(*a): raise RuntimeError("down")
    e.s.send = boom; e.s.state["last_brief_date"] = ""; e.cfgd["brief"]["enabled"] = True; e.s.tick(at(8, 0))   # must not raise

def test_state_persists_across_restart(tmp_path):
    e = Env(tmp_path, {"brief": {"enabled": False}}, [email(1, "URGENT a")]); e.s.check_alerts(at(12, 0))
    e2 = Env(tmp_path, {"brief": {"enabled": False}}, [email(1, "URGENT a")]); assert e2.s.state["seeded"] and "1" in e2.s.state["seen"]

def test_validate_settings():
    assert proactive.validate({"brief": {"time": "06:45"}})["brief"]["time"] == "06:45"
    for bad in ({"brief": {"time": "25:00"}}, {"alerts": {"interval_minutes": 0}}, {"alerts": {"categories": ["spam"]}}, {"alerts": {"max_per_hour": 0}}, {"quiet_hours": {"start": "abc"}}):
        with pytest.raises(ValueError): proactive.validate(bad)

def test_bot_scheduler_integration_sends_to_all_allowed(tmp_path):
    client = FakeClient(); bot = tb.TelegramBot(client, lambda b: None, [1, 2], tb.UsageTracker(tmp_path / "u.json"))
    bot.send_to_all("hello"); assert sorted(p["chat_id"] for p in client.sent) == [1, 2]
