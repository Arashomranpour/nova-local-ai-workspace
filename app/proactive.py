"""Proactive Telegram messages: a daily morning brief and new-important-email alerts.

Costs no model tokens by default (deterministic weather + heuristic triage), so it is safe on a Groq free tier.
Alerts only ever mark an email as 'seen' once it was actually delivered (or judged unimportant), so mail that arrives during
quiet hours or the hourly cap is announced later instead of being lost. The first poll only seeds the seen-set (no flood).
"""
import json
import threading
import time
from datetime import datetime, timedelta

from paths import DATA_DIR
import triage as triage_mod

STATE_PATH = DATA_DIR / "proactive_state.json"
DEFAULTS = {
    "enabled": False,
    "brief": {"enabled": True, "time": "07:30", "location": "", "weather": True, "emails": True, "catchup_hours": 4},
    "alerts": {"enabled": True, "interval_minutes": 10, "categories": ["urgent", "suspicious"], "max_per_hour": 6, "show_snippet": True},
    "quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00"},
    "use_llm_triage": False,
}
ICON = {"urgent": "🔴", "action_needed": "🟠", "suspicious": "⚠️", "fyi": "⚪", "newsletter": "📰"}


def merged(cfg):
    out = json.loads(json.dumps(DEFAULTS))
    for k, v in (cfg or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict): out[k].update(v)
        else: out[k] = v
    return out


def parse_hhmm(s):
    h, m = str(s).split(":"); h, m = int(h), int(m)
    if not (0 <= h < 24 and 0 <= m < 60): raise ValueError("time must be HH:MM")
    return h, m


def validate(cfg):
    c = merged(cfg)
    parse_hhmm(c["brief"]["time"]); parse_hhmm(c["quiet_hours"]["start"]); parse_hhmm(c["quiet_hours"]["end"])
    if not 1 <= int(c["alerts"]["interval_minutes"]) <= 1440: raise ValueError("Alert interval must be 1-1440 minutes.")
    if int(c["alerts"]["max_per_hour"]) < 1: raise ValueError("Max alerts per hour must be at least 1.")
    if not 0 <= int(c["brief"]["catchup_hours"]) <= 23: raise ValueError("Catch-up window must be 0-23 hours.")
    bad = set(c["alerts"]["categories"]) - set(triage_mod.CATEGORIES)
    if bad: raise ValueError(f"Unknown categories: {sorted(bad)}")
    return c


def in_quiet_hours(now, q):
    if not q.get("enabled"): return False
    sh, sm = parse_hhmm(q["start"]); eh, em = parse_hhmm(q["end"])
    cur, s, e = now.hour * 60 + now.minute, sh * 60 + sm, eh * 60 + em
    if s == e: return False
    return s <= cur < e if s < e else (cur >= s or cur < e)


class ProactiveScheduler:
    def __init__(self, cfg_getter, send, list_emails, weather, note=None, state_path=STATE_PATH, now_fn=datetime.now, provider=None):
        self.cfg_getter, self.send, self.list_emails, self.weather = cfg_getter, send, list_emails, weather
        self.note = note or (lambda *a, **k: None); self.state_path, self.now_fn, self.provider = state_path, now_fn, provider
        self.stop_event, self.lock = threading.Event(), threading.Lock()
        self.state = self._load()

    # ---- state ----
    def _load(self):
        try:
            s = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            s = {}
        return {"last_brief_date": s.get("last_brief_date", ""), "seeded": s.get("seeded", False), "seen": s.get("seen", []),
                "last_check": s.get("last_check", 0), "sent_times": s.get("sent_times", [])}

    def _save(self):
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(self.state), encoding="utf-8")
        except OSError:
            pass

    def cfg(self): return merged(self.cfg_getter())

    # ---- building blocks ----
    def _classified(self, emails):
        return triage_mod.triage(emails, self.provider if self.cfg().get("use_llm_triage") else None)["emails"]

    def build_brief(self, now=None):
        now = now or self.now_fn(); c = self.cfg(); b = c["brief"]
        lines = [f"☀️ Good morning — {now.strftime('%a %d %b')}"]
        try:
            import calendar_tools
            lines.append(calendar_tools.brief_line(now.date()))
        except Exception:
            pass
        if b.get("weather") and b.get("location"):
            w = self.weather(b["location"])
            lines.append(f"🌤 {w['location']}: {w['condition']}, {w['temperature_c']}°C (high {w['today_high_c']}° / low {w['today_low_c']}°), rain {w['rain_probability_percent']}%, wind {w['wind_kph']} km/h"
                         if w.get("ok") else f"🌤 Weather unavailable ({w.get('error', 'error')})")
        elif b.get("weather"):
            lines.append("🌤 Set a location in Settings → Proactive to include weather.")
        if b.get("emails"):
            r = self.list_emails("is:unread newer_than:1d", 25)
            if not r.get("ok"):
                lines.append(f"📬 Gmail unavailable ({str(r.get('error', ''))[:80]})")
            else:
                items = self._classified(r["emails"]); by = {}
                for i in items: by.setdefault(i["category"], []).append(i)
                important = by.get("urgent", []) + by.get("suspicious", []) + by.get("action_needed", [])
                lines.append(f"📬 Inbox: {len(items)} unread · {len(important)} need attention" if items else "📬 Inbox: nothing unread")
                for i in important[:6]:
                    lines.append(f"  {ICON[i['category']]} {i['subject'][:60]} — {i['from'].split('<')[0].strip()[:30]}")
                rest = len(items) - len(important)
                if rest > 0: lines.append(f"  (+{rest}: {len(by.get('newsletter', []))} newsletters, {len(by.get('fyi', []))} fyi)")
        return "\n".join(lines)

    def check_alerts(self, now=None, force=False):
        """Returns the message text sent, or None."""
        now = now or self.now_fn(); c = self.cfg(); a = c["alerts"]
        r = self.list_emails("is:unread newer_than:1d", 25)
        if not r.get("ok"):
            self.note("proactive-error", 0, "gmail: " + str(r.get("error", ""))[:100]); return None
        emails = r["emails"]; seen = set(self.state["seen"])
        if not self.state["seeded"]:
            self.state.update(seeded=True, seen=[e["id"] for e in emails][-500:]); self._save(); return None
        new = [e for e in emails if e["id"] not in seen]
        if not new: return None
        items = self._classified(new)
        want = [i for i in items if i["category"] in a["categories"]]
        unimportant = [i["id"] for i in items if i not in want]
        if not force and in_quiet_hours(now, c["quiet_hours"]):
            self._mark(unimportant); return None                 # important ones stay unseen -> announced after quiet hours
        hour_ago = time.time() - 3600
        recent = [t for t in self.state["sent_times"] if t > hour_ago]
        if want and not force and len(recent) >= int(a["max_per_hour"]):
            self._mark(unimportant); return None
        self._mark(unimportant)
        if not want: return None
        lines = [f"🚨 {len(want)} new email{'s' if len(want) != 1 else ''} need{'s' if len(want) == 1 else ''} attention"]
        for i in want[:8]:
            tag = "⚠️ suspicious — don't click links" if i["category"] == "suspicious" else i["category"].replace("_", " ")
            line = f"{ICON[i['category']]} [{tag}] {i['from'].split('<')[0].strip()[:28]}: {i['subject'][:70]}"
            if a.get("show_snippet") and i["category"] != "suspicious" and i.get("summary"): line += f"\n    {i['summary'][:110]}"
            lines.append(line)
        text = "\n".join(lines)
        self.send(text)
        self.state["sent_times"] = recent + [time.time()]; self._mark([i["id"] for i in want]); return text

    def _mark(self, ids):
        if not ids: return
        self.state["seen"] = (self.state["seen"] + list(ids))[-500:]; self._save()

    # ---- scheduling ----
    def brief_due(self, now, b):
        if not b.get("enabled"): return False
        h, m = parse_hhmm(b["time"]); due = now.replace(hour=h, minute=m, second=0, microsecond=0)
        return due <= now < due + timedelta(hours=int(b.get("catchup_hours", 4))) and self.state["last_brief_date"] != now.strftime("%Y-%m-%d")

    def tick(self, now=None):
        now = now or self.now_fn(); c = self.cfg(); done = []
        if not c.get("enabled"): return done
        with self.lock:
            if self.brief_due(now, c["brief"]):
                try: self.send(self.build_brief(now)); done.append("brief")
                except Exception as exc: self.note("proactive-error", 0, f"brief: {exc}")
                self.state["last_brief_date"] = now.strftime("%Y-%m-%d"); self._save()      # even on failure: don't retry-spam
            a = c["alerts"]
            if a.get("enabled") and time.time() - self.state["last_check"] >= int(a["interval_minutes"]) * 60:
                self.state["last_check"] = time.time(); self._save()
                try:
                    if self.check_alerts(now): done.append("alert")
                except Exception as exc: self.note("proactive-error", 0, f"alerts: {exc}")
        return done

    def run(self, poll=30):
        while not self.stop_event.is_set():
            try: self.tick()
            except Exception as exc: self.note("proactive-error", 0, str(exc))
            self.stop_event.wait(poll)

    def stop(self): self.stop_event.set()

    def status(self):
        c = self.cfg(); now = self.now_fn(); b = c["brief"]; nxt = ""
        if c["enabled"] and b["enabled"]:
            h, m = parse_hhmm(b["time"]); d = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if d <= now or self.state["last_brief_date"] == now.strftime("%Y-%m-%d") and d.date() == now.date(): d += timedelta(days=1)
            nxt = d.strftime("%a %H:%M")
        return {"enabled": c["enabled"], "last_brief": self.state["last_brief_date"] or "never", "next_brief": nxt or "—",
                "last_check": datetime.fromtimestamp(self.state["last_check"]).strftime("%H:%M:%S") if self.state["last_check"] else "never",
                "seen": len(self.state["seen"])}
