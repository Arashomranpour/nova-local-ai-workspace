"""Live market prices from free, key-less public APIs: dollar, euro, Russian ruble, Iran toman (free-market rate), tether and gold.

Honest limits (shown in the UI too):
 * Official fiat rates (USD/EUR/RUB) are published once or a few times a day by free APIs; there is no free tick-by-tick fiat feed.
 * Tether and gold are genuinely live (exchange tickers; gold = PAXG, a token backed 1:1 by one troy ounce of gold).
 * The toman price is the free-market rate implied by USDT/TMN on Iranian exchanges (Nobitex, Wallex), not a bank rate.
Every price carries its source and age. Each quantity has several fallback sources; a source that fails is skipped, and the
last good value is kept (marked stale) instead of showing nothing. Endpoints are public, unauthenticated and may change or be
blocked in your country: configure `rates.custom_toman` ({"url","path","unit"}) to use any other free JSON API.
"""
import threading
import time

import requests

UA = {"User-Agent": "Nova-Local-AI-Workspace/1.0"}
OZ_G = 31.1034768
TTL = {"fiat": 600, "crypto": 15, "toman": 15}
STALE_AFTER = {"fiat": 6 * 3600, "crypto": 90, "toman": 90}
BASES = {"toman": "Toman", "usd": "USD", "eur": "EUR", "rub": "RUB"}
ASSETS = [("usd", "US Dollar", "USD"), ("eur", "Euro", "EUR"), ("rub", "Russian Ruble", "RUB"), ("toman", "Iran Toman", "TMN"), ("usdt", "Tether", "USDT"), ("gold_oz", "Gold ounce", "XAU/oz"), ("gold_g24", "Gold gram 24k", "XAU/g"), ("gold_g18", "Gold gram 18k", "18k/g")]


def _json(get, url, method="GET", **kw):
    r = (getattr(get, "post", requests.post) if method == "POST" else get)(url, timeout=6, headers=UA, **kw)
    r.raise_for_status()
    return r.json()


def _dig(obj, path):
    for part in str(path).split("."):
        obj = obj[int(part)] if isinstance(obj, list) else obj[part]
    return obj


def _positive(x):
    v = float(x)
    if not v > 0: raise ValueError("non-positive price")
    return v


# ------------------------------------------------------------ sources: each returns ({key: value}, timestamp)
def src_coingecko(get):
    j = _json(get, "https://api.coingecko.com/api/v3/simple/price", params={"ids": "tether,pax-gold", "vs_currencies": "usd", "include_last_updated_at": "true"})
    ts = min(j["tether"].get("last_updated_at") or time.time(), j["pax-gold"].get("last_updated_at") or time.time())
    return {"usdt_usd": _positive(j["tether"]["usd"]), "gold_usd_oz": _positive(j["pax-gold"]["usd"])}, ts


def src_kraken(get):
    j = _json(get, "https://api.kraken.com/0/public/Ticker", params={"pair": "USDTUSD,PAXGUSD"})
    if j.get("error"): raise RuntimeError(str(j["error"]))
    out = {}
    for k, v in j["result"].items():
        if "USDT" in k: out["usdt_usd"] = _positive(v["c"][0])
        elif "PAXG" in k: out["gold_usd_oz"] = _positive(v["c"][0])
    if not out: raise RuntimeError("no tickers")
    return out, time.time()


def src_er_api(get):
    j = _json(get, "https://open.er-api.com/v6/latest/USD")
    if j.get("result") != "success": raise RuntimeError("er-api: " + str(j.get("error-type")))
    r = j["rates"]
    return {"usd_per_eur": 1 / _positive(r["EUR"]), "rub_per_usd": _positive(r["RUB"])}, j.get("time_last_update_unix") or time.time()


def src_cbr(get):
    j = _json(get, "https://www.cbr-xml-daily.ru/daily_json.js")
    v = j["Valute"]; usd = v["USD"]["Value"] / v["USD"]["Nominal"]; eur = v["EUR"]["Value"] / v["EUR"]["Nominal"]
    return {"rub_per_usd": _positive(usd), "usd_per_eur": _positive(eur / usd)}, time.time()


def src_frankfurter(get):
    j = _json(get, "https://api.frankfurter.dev/v1/latest", params={"base": "EUR", "symbols": "USD"})
    return {"usd_per_eur": _positive(j["rates"]["USD"])}, time.time()


def src_nobitex_stats(get):               # rial -> toman
    j = _json(get, "https://api.nobitex.ir/market/stats", method="POST", data={"srcCurrency": "usdt", "dstCurrency": "rls"})
    s = j["stats"]["usdt-rls"]; return {"tmn_per_usdt": _positive(s.get("latest") or s["bestSell"]) / 10}, time.time()


def src_wallex(get):                      # already toman
    j = _json(get, "https://api.wallex.ir/v1/markets")
    return {"tmn_per_usdt": _positive(j["result"]["symbols"]["USDTTMN"]["stats"]["lastPrice"])}, time.time()


def src_nobitex_v3(get):                  # IRT = toman
    j = _json(get, "https://api.nobitex.ir/v3/orderbook/USDTIRT")
    return {"tmn_per_usdt": _positive(j["lastTradePrice"])}, time.time()


def custom_toman_source(cfg):
    """User-supplied free JSON API: {"url": "...", "path": "data.price", "unit": "toman"|"rial"} -> toman per USDT/USD."""
    def fetch(get):
        j = _json(get, cfg["url"]); v = _positive(_dig(j, cfg["path"]))
        return {"tmn_per_usdt": v / 10 if str(cfg.get("unit", "toman")).lower() in ("rial", "rials", "rls", "irr") else v}, time.time()
    fetch.__name__ = "custom"
    return fetch


GROUPS = {"crypto": ([src_coingecko, src_kraken], ["usdt_usd", "gold_usd_oz"]),
          "fiat": ([src_er_api, src_cbr, src_frankfurter], ["usd_per_eur", "rub_per_usd"]),
          "toman": ([src_nobitex_stats, src_wallex, src_nobitex_v3], ["tmn_per_usdt"])}
SANE = {"tmn_per_usdt": (1_000, 5_000_000), "usdt_usd": (0.5, 1.5), "gold_usd_oz": (200, 50_000), "usd_per_eur": (0.3, 3), "rub_per_usd": (5, 1_000)}


def run_group(get, sources, keys):
    """Try sources in order; fill only the keys still missing. -> ({key: (value, source, ts)}, [errors])"""
    got, errors = {}, []
    for src in sources:
        if all(k in got for k in keys): break
        try:
            vals, ts = src(get)
        except Exception as exc:
            errors.append(f"{src.__name__.replace('src_', '')}: {type(exc).__name__}: {str(exc)[:80]}"); continue
        for k, v in vals.items():
            lo, hi = SANE.get(k, (0, float("inf")))
            if k in keys and k not in got and lo <= v <= hi: got[k] = (v, src.__name__.replace("src_", ""), float(ts))
    return got, errors


class RatesService:
    def __init__(self, get=requests.get, cfg_getter=lambda: {}, now=time.time):
        self.get, self.cfg_getter, self.now = get, cfg_getter, now
        self.q, self.fetched, self.errors, self.lock = {}, {}, {}, threading.Lock()
        self.prev = {}

    def _sources(self, group):
        sources, keys = GROUPS[group]
        c = (self.cfg_getter() or {}).get("custom_toman") if group == "toman" else None
        return ([custom_toman_source(c)] if c and c.get("url") and c.get("path") else []) + list(sources), keys

    def refresh(self, force=False):
        due = [g for g in GROUPS if force or self.now() - self.fetched.get(g, 0) >= TTL[g]]
        def work(g):
            sources, keys = self._sources(g); got, errs = run_group(self.get, sources, keys)
            with self.lock:
                for k, (v, s, ts) in got.items(): self.prev[k] = self.q.get(k, {}).get("value"); self.q[k] = {"value": v, "source": s, "ts": ts, "group": g}
                self.errors[g] = errs if len(got) < len(keys) else []; self.fetched[g] = self.now()
        threads = [threading.Thread(target=work, args=(g,), daemon=True) for g in due]
        for t in threads: t.start()
        for t in threads: t.join(15)
        return due

    def snapshot(self, base="toman"):
        base = base if base in BASES else "toman"; now = self.now()
        with self.lock: q = {k: dict(v) for k, v in self.q.items()}; prev = dict(self.prev); errors = {g: list(e) for g, e in self.errors.items()}
        v = lambda k: q.get(k, {}).get("value")
        usd = {"usd": 1.0, "eur": v("usd_per_eur"), "rub": (1 / v("rub_per_usd")) if v("rub_per_usd") else None, "usdt": v("usdt_usd"), "gold_oz": v("gold_usd_oz")}
        tmn_usd = (v("tmn_per_usdt") / v("usdt_usd")) if v("tmn_per_usdt") and v("usdt_usd") else v("tmn_per_usdt")      # dollar in toman (USDT ~ USD)
        usd["toman"] = (1 / tmn_usd) if tmn_usd else None
        if usd["gold_oz"]: usd["gold_g24"] = usd["gold_oz"] / OZ_G; usd["gold_g18"] = usd["gold_oz"] / OZ_G * 0.75
        else: usd["gold_g24"] = usd["gold_g18"] = None
        per_base = usd.get(base) if base != "toman" else usd["toman"]               # USD value of 1 unit of base
        needs = {"usd": [], "eur": ["usd_per_eur"], "rub": ["rub_per_usd"], "toman": ["tmn_per_usdt"], "usdt": ["usdt_usd"], "gold_oz": ["gold_usd_oz"], "gold_g24": ["gold_usd_oz"], "gold_g18": ["gold_usd_oz"]}
        cards = []
        for aid, name, sym in ASSETS:
            keys = needs[aid] + (["tmn_per_usdt"] if base == "toman" and aid not in ("toman",) else []) + {"eur": [], "rub": [], "toman": ["usdt_usd"]}.get(aid, [])
            if base == "eur": keys += ["usd_per_eur"]
            if base == "rub": keys += ["rub_per_usd"]
            keys = list(dict.fromkeys(keys)); srcs = sorted({q[k]["source"] for k in keys if k in q}); ts = min([q[k]["ts"] for k in keys if k in q] or [now])
            if aid == "toman": price, unit = tmn_usd, "toman per 1 USD"
            elif aid == "usd" and base == "usd": price, unit = 1.0, BASES[base]
            else:
                price = (usd[aid] / per_base) if usd.get(aid) and per_base else None; unit = BASES[base] if aid != base else BASES[base]
            if aid == base and aid != "toman": price = 1.0
            age = int(now - ts) if any(k in q for k in keys) else None
            group_ttl = max((STALE_AFTER[q[k]["group"]] for k in keys if k in q), default=0)
            prev_price = None
            if aid == "usdt" and base == "toman": prev_price = prev.get("tmn_per_usdt")
            elif aid == "gold_oz" and base == "usd": prev_price = prev.get("gold_usd_oz")
            cards.append({"id": aid, "name": name, "symbol": sym, "price": price, "unit": unit, "sources": srcs, "age_s": age, "stale": bool(age is not None and age > group_ttl) if group_ttl else False,
                          "derived": aid in ("gold_g24", "gold_g18") or (base not in ("usd",) and aid not in ("toman",) and aid != base), "missing": price is None, "prev": prev_price})
        gt = []
        for gid, gname, gsym, gv in (("gold_t18", "Gold gram 18k", "18k/g", usd["gold_g18"]), ("gold_t24", "Gold gram 24k", "24k/g", usd["gold_g24"]), ("gold_toz", "Gold ounce", "XAU/oz", usd["gold_oz"])):
            price = gv * tmn_usd if gv and tmn_usd else None
            ks = [k for k in ("gold_usd_oz", "tmn_per_usdt", "usdt_usd") if k in q]
            gt.append({"id": gid, "name": gname, "symbol": gsym, "price": price, "unit": "Toman", "sources": sorted({q[k]["source"] for k in ks}), "age_s": int(now - min(q[k]["ts"] for k in ks)) if ks else None, "stale": False, "derived": True, "missing": price is None, "prev": None})
        return {"ok": True, "base": base, "cards": cards, "gold_toman": gt, "errors": {g: e for g, e in errors.items() if e}, "updated": now,
                "notes": ["Official fiat rates update about daily; tether, gold and toman are live exchange prices.", "Gold is PAXG (1 token = 1 troy ounce); the toman rate is the free-market USDT/TMN price from Iranian exchanges, not a bank rate."]}


SERVICE = None


def service(cfg_getter=lambda: {}):
    global SERVICE
    if SERVICE is None: SERVICE = RatesService(cfg_getter=cfg_getter)
    return SERVICE


def format_snapshot(s):
    if not s.get("cards"): return "No rates available."
    fmt = lambda c: "unavailable" if c["price"] is None else (f"{c['price']:,.0f}" if c["price"] >= 1000 else f"{c['price']:,.4f}".rstrip("0").rstrip(".") if c["price"] < 1 else f"{c['price']:,.2f}")
    lines = [f"{c['name']}: {fmt(c)} {c['unit']}" + (f"  ({c['age_s']}s ago via {', '.join(c['sources'])})" if c["age_s"] is not None and c["sources"] else "") for c in s["cards"]]
    return f"Live prices in {BASES[s['base']]}:\n" + "\n".join("  " + x for x in lines) + "\n" + s["notes"][0]
