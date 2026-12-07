"""Calendar tools: Gregorian + Persian (Jalali/Solar Hijri) conversion and a small local event store.

 * Conversion uses the 33-year arithmetic rule (leap if (25*y+11) % 33 < 8), anchored at 1 Farvardin 1404 = 2025-03-21.
   It matches the official calendar for years 1178-1633 (1403 is leap, 1404 is not).
 * Events are stored as Gregorian ISO dates in data/calendar.json; recurrence (monthly/yearly) can follow the Persian
   calendar, so e.g. a birthday on 15 Mehr recurs on 15 Mehr every year.
 * Fixed-date Persian solar holidays are included; lunar (Hijri) holidays shift yearly and are NOT included.
"""
import json
import re
import threading
import uuid
from datetime import date, datetime, timedelta

from paths import DATA_DIR

STORE = DATA_DIR / "calendar.json"
_LOCK = threading.Lock()
P_MONTHS = ["Farvardin", "Ordibehesht", "Khordad", "Tir", "Mordad", "Shahrivar", "Mehr", "Aban", "Azar", "Dey", "Bahman", "Esfand"]
P_WEEKDAYS = ["Shanbe", "Yekshanbe", "Doshanbe", "Seshanbe", "Chaharshanbe", "Panjshanbe", "Jomeh"]          # Saturday first
FIXED_HOLIDAYS = {(1, 1): "Nowruz", (1, 2): "Nowruz", (1, 3): "Nowruz", (1, 4): "Nowruz", (1, 12): "Islamic Republic Day", (1, 13): "Sizdah Bedar",
                  (3, 14): "Demise of Khomeini", (3, 15): "15 Khordad uprising", (11, 22): "Revolution Day", (12, 29): "Oil Nationalization Day"}
_ANCHOR_J, _ANCHOR_G = (1404, 1, 1), date(2025, 3, 21)
REPEATS = ("none", "daily", "weekly", "monthly", "yearly")


def is_leap_j(y): return (25 * y + 11) % 33 < 8


def days_in_month_j(y, m): return 31 if m <= 6 else 30 if m <= 11 else (30 if is_leap_j(y) else 29)


_CUM = [0, 0]                           # _CUM[y] = days from 1 Farvardin of year 1 to 1 Farvardin of year y


def _days_before_year(y):
    while len(_CUM) <= y: _CUM.append(_CUM[-1] + 365 + is_leap_j(len(_CUM) - 1))
    return _CUM[y]


def _jdays(y, m, d):                    # day index of (y, m, d) counted from 1/1/1
    before = sum(31 if i <= 6 else 30 for i in range(1, m))
    return _days_before_year(y) + before + d - 1


def to_persian(g):
    """date -> (year, month, day)."""
    delta = (g - _ANCHOR_G).days + _jdays(*_ANCHOR_J)
    y = max(1, delta // 366)
    while _days_before_year(y + 1) <= delta: y += 1
    rem = delta - _days_before_year(y)
    for m in range(1, 13):
        n = days_in_month_j(y, m)
        if rem < n: return y, m, rem + 1
        rem -= n
    raise ValueError("date out of range")


def to_gregorian(y, m, d):
    if not (1 <= m <= 12 and 1 <= d <= days_in_month_j(y, m)): raise ValueError(f"Invalid Persian date {y}-{m:02d}-{d:02d}")
    return _ANCHOR_G + timedelta(days=_jdays(y, m, d) - _jdays(*_ANCHOR_J))


def fmt_persian(p, names=True):
    s = f"{p[2]} {P_MONTHS[p[1] - 1]} {p[0]}" if names else f"{p[0]:04d}-{p[1]:02d}-{p[2]:02d}"
    return s


def weekday_fa(g): return P_WEEKDAYS[(g.weekday() + 2) % 7]       # Monday=0 -> index 2 (Doshanbe)


def parse_date(text, calendar="gregorian"):
    """'2025-03-21' or '2025/3/21'; calendar says how to read it. Also accepts 'today'/'tomorrow'."""
    t = str(text).strip().lower()
    today = date.today()
    if t in ("today"): return today
    if t in ("tomorrow",): return today + timedelta(days=1)
    m = re.fullmatch(r"(\d{3,4})[-/.](\d{1,2})[-/.](\d{1,2})", t)
    if not m: raise ValueError(f"Cannot read date '{text}'. Use YYYY-MM-DD.")
    y, mo, d = map(int, m.groups())
    if calendar == "persian": return to_gregorian(y, mo, d)
    return date(y, mo, d)


def describe(g):
    p = to_persian(g)
    return {"gregorian": g.isoformat(), "weekday": g.strftime("%A"), "persian": fmt_persian(p, names=False), "persian_text": fmt_persian(p),
            "persian_weekday": weekday_fa(g), "holiday": FIXED_HOLIDAYS.get((p[1], p[2]), "")}


# ---------------------------------------------------------------- event store
def _load():
    try: return json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError): return []


def _save(events):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(events, ensure_ascii=False, indent=1), encoding="utf-8")


def add_event(title, day, time="", calendar="gregorian", repeat="none", notes=""):
    if not str(title).strip(): return {"ok": False, "error": "Title is required."}
    if repeat not in REPEATS: return {"ok": False, "error": f"repeat must be one of {REPEATS}"}
    if calendar not in ("gregorian", "persian"): return {"ok": False, "error": "calendar must be gregorian or persian"}
    if time and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time): return {"ok": False, "error": "time must be HH:MM (24h)"}
    try: g = parse_date(day, calendar)
    except ValueError as exc: return {"ok": False, "error": str(exc)}
    ev = {"id": uuid.uuid4().hex[:8], "title": str(title).strip()[:200], "date": g.isoformat(), "time": time, "repeat": repeat, "calendar": calendar, "notes": str(notes)[:500]}
    with _LOCK:
        events = _load(); events.append(ev); _save(events)
    return {"ok": True, "event": ev, "when": describe(g)}


def delete_event(event_id):
    with _LOCK:
        events = _load(); keep = [e for e in events if e["id"] != event_id]
        if len(keep) == len(events): return {"ok": False, "error": f"No event with id {event_id}"}
        _save(keep)
    return {"ok": True, "deleted": event_id}


def _occurs(ev, d):
    s = date.fromisoformat(ev["date"])
    if d < s: return False
    r = ev.get("repeat", "none")
    if r == "none": return d == s
    if r == "daily": return True
    if r == "weekly": return (d - s).days % 7 == 0
    if ev.get("calendar") == "persian":
        ps, pd = to_persian(s), to_persian(d)
        if r == "monthly": return pd[2] == ps[2]
        return pd[1:] == ps[1:] or (ps[1:] == (12, 30) and pd[1:] == (12, 29) and not is_leap_j(pd[0]))
    if r == "monthly": return d.day == s.day
    return (d.month, d.day) == (s.month, s.day) or (s.month, s.day) == (2, 29) and (d.month, d.day) == (2, 28) and d.year % 4 != 0


def events_between(start, end, include_holidays=True):
    """All event occurrences from start to end inclusive (dates), sorted by date/time."""
    store, out, d = _load(), [], start
    if (end - start).days > 3700: end = start + timedelta(days=3700)
    while d <= end:
        for ev in store:
            if _occurs(ev, d): out.append({"id": ev["id"], "title": ev["title"], "date": d.isoformat(), "time": ev.get("time", ""), "repeat": ev.get("repeat", "none"), "persian": fmt_persian(to_persian(d), names=False)})
        if include_holidays:
            h = FIXED_HOLIDAYS.get(to_persian(d)[1:])
            if h: out.append({"id": "", "title": h, "date": d.isoformat(), "time": "", "repeat": "holiday", "persian": fmt_persian(to_persian(d), names=False)})
        d += timedelta(days=1)
    return sorted(out, key=lambda e: (e["date"], e["time"] or "99"))


def month_grid(year, month, calendar="gregorian"):
    """-> (title, header[7], weeks[[(label, date|None)]]). Persian weeks start Saturday."""
    if calendar == "persian":
        first = to_gregorian(year, month, 1); n = days_in_month_j(year, month); lead = (first.weekday() + 2) % 7
        head = ["Sa", "Su", "Mo", "Tu", "We", "Th", "Fr"]; title = f"{P_MONTHS[month - 1]} {year}"
        days = [(str(i), to_gregorian(year, month, i)) for i in range(1, n + 1)]
    else:
        first = date(year, month, 1); nxt = date(year + (month == 12), month % 12 + 1, 1); n = (nxt - first).days; lead = first.weekday()
        head = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]; title = first.strftime("%B %Y")
        days = [(str(i), first + timedelta(days=i - 1)) for i in range(1, n + 1)]
    cells = [("", None)] * lead + days
    cells += [("", None)] * (-len(cells) % 7)
    return title, head, [cells[i:i + 7] for i in range(0, len(cells), 7)]


# ---------------------------------------------------------------- tool entry points
def today_info():
    return {"ok": True, **describe(date.today()), "time": datetime.now().strftime("%H:%M")}


def convert(day, from_calendar="gregorian"):
    try: g = parse_date(day, from_calendar)
    except ValueError as exc: return {"ok": False, "error": str(exc)}
    return {"ok": True, **describe(g)}


def list_events(start="today", days=7):
    try: s = parse_date(start); n = max(1, min(int(days), 366))
    except (ValueError, TypeError) as exc: return {"ok": False, "error": str(exc)}
    return {"ok": True, "events": events_between(s, s + timedelta(days=n - 1)), "from": s.isoformat(), "days": n}


def brief_line(today=None):
    """One-line agenda for the morning brief."""
    today = today or date.today(); d = describe(today); evs = events_between(today, today)
    head = f"📅 {d['weekday']} · {d['persian_weekday']} {fmt_persian(to_persian(today))}"
    if not evs: return head
    return head + "\n" + "\n".join(f"  • {(e['time'] + ' ') if e['time'] else ''}{e['title']}" for e in evs[:6])
