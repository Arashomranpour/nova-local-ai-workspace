"""Cheap deterministic router: answer with a direct API when possible, else pick a model tier."""
import re
from dataclasses import dataclass, field

import tax_engine

_WEATHER = re.compile(r"\b(?:weather|temperature|forecast)\b.*?\b(?:in|for|at)\s+([A-Za-z][A-Za-z .,'\-]{1,60}?)\s*[?.!]*$", re.I)
_SALARY = re.compile(r"(?:net|take[- ]?home).{0,40}?(\d[\d,. ]*)\s*(k)?\b.{0,30}?\b(?:in|for)\s+(?:the\s+)?(spain|germany|ireland|united kingdom|uk)\b", re.I)
_LARGE_HINTS = re.compile(r"\b(analy[sz]e|compare|plan|write (?:a )?(?:code|script|essay|report)|summari[sz]e|explain why|step[- ]by[- ]step|draft)\b", re.I)


@dataclass
class Route:
    kind: str                      # "direct" | "llm"
    tier: str = "small"            # llm: small | large
    tool: str = ""
    args: dict = field(default_factory=dict)
    reason: str = ""


_TRIAGE = re.compile(r"\b(triage|sort|prioriti[sz]e)\b.{0,20}\b(inbox|emails?|mail)\b", re.I)


def route(text):
    t = (text or "").strip()
    if t.lower().startswith("/plan "):
        return Route("plan", tier="large", args={"goal": t[6:].strip()}, reason="explicit plan-execute-critic mode")
    if t.lower() in ("/today", "/date"):
        return Route("direct", tool="calendar_today", args={}, reason="calendar lookup (both calendars)")
    if t.lower().startswith("/research "):
        return Route("direct", tool="research_web", args={"question": t[10:].strip()}, reason="multi-step web research with citations")
    if t.lower().startswith("/docs "):
        return Route("direct", tool="ask_documents", args={"question": t[6:].strip()}, reason="retrieval-augmented answer with citations")
    if _TRIAGE.search(t):
        return Route("direct", tool="triage_inbox", args={}, reason="inbox triage pipeline")
    m = _WEATHER.search(t)
    if m:
        return Route("direct", tool="get_weather", args={"location": m.group(1).strip(" .,")}, reason="weather lookup via Open-Meteo")
    m = _SALARY.search(t)
    if m:
        num = float(re.sub(r"[ ,]", "", m.group(1)).rstrip("."))
        if m.group(2):
            num *= 1000
        c = {"uk": "United Kingdom"}.get(m.group(3).lower(), m.group(3).title())
        if c in tax_engine.SUPPORTED and num > 0:
            return Route("direct", tool="calculate_net_salary", args={"country": c, "gross": num}, reason="deterministic tax engine")
    if len(t) > 400 or _LARGE_HINTS.search(t):
        return Route("llm", tier="large", reason="complex request")
    return Route("llm", tier="small", reason="short/simple request")


def format_direct(tool, result):
    if not result.get("ok", True):
        return "Sorry, that failed: " + str(result.get("error", "unknown error"))
    if tool == "get_weather":
        return (f"{result['location']}, {result.get('country','')}: {result['condition']}, {result['temperature_c']}°C "
                f"(feels {result['feels_like_c']}°C), high {result['today_high_c']}° / low {result['today_low_c']}°, "
                f"rain chance {result['rain_probability_percent']}%, wind {result['wind_kph']} km/h. Source: Open-Meteo.")
    if tool == "calculate_net_salary":
        lines = "\n".join(f"  - {n}: {result['currency']} {a:,.2f}" for n, a in result["lines"])
        return (f"{result['country']} (tax year {result['tax_year']}) on {result['currency']} {result['gross']:,.0f} gross:\n{lines}\n"
                f"Net per year: {result['currency']} {result['net_annual']:,.2f} (≈ {result['net_monthly_12']:,.2f}/month over 12). "
                f"Effective rate {result['effective_rate']*100:.1f}%, marginal {result['marginal_rate']*100:.1f}%. Planning estimate only.")
    if tool == "ask_documents":
        src = "\n".join(f"  [{x['cite']}] {x['preview']}…" for x in result.get("sources", []))
        warn = "" if result.get("citations_ok") else "\n(Warning: citations could not be fully verified.)"
        return f"{result.get('answer','')}{warn}\n\nSources:\n{src}"
    if tool == "research_web":
        import research
        return research.format_result(result)
    if tool == "calendar_today":
        return f"{result['weekday']} {result['gregorian']} · {result['persian_weekday']} {result['persian_text']} ({result['persian']})"
    if tool == "triage_inbox":
        head = ", ".join(f"{k}: {v}" for k, v in result["counts"].items() if v)
        rows = "\n".join(f"  [{e['category']}] {e['subject'][:60]} — {e['summary'][:80]}" for e in result["emails"])
        return f"Inbox triage ({head or 'empty'}):\n{rows}"
    return str(result)
