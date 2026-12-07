import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import rates


class R:
    def __init__(self, j): self.j = j
    def raise_for_status(self): pass
    def json(self): return self.j


def fake_get(fail=()):
    def get(url, **kw):
        for f in fail:
            if f in url: raise ConnectionError("blocked")
        if "coingecko" in url: return R({"tether": {"usd": 1.0, "last_updated_at": 1}, "pax-gold": {"usd": 3110.34768, "last_updated_at": 1}})
        if "kraken" in url: return R({"error": [], "result": {"USDTZUSD": {"c": ["1.001"]}, "PAXGUSD": {"c": ["3100"]}}})
        if "er-api" in url: return R({"result": "success", "rates": {"EUR": 0.5, "RUB": 80}, "time_last_update_unix": 5})
        if "cbr-xml" in url: return R({"Valute": {"USD": {"Value": 80, "Nominal": 1}, "EUR": {"Value": 160, "Nominal": 1}}})
        if "frankfurter" in url: return R({"rates": {"USD": 2.0}})
        if "wallex" in url: return R({"result": {"symbols": {"USDTTMN": {"stats": {"lastPrice": "100000"}}}}})
        raise ConnectionError(url)
    def post(url, **kw): raise ConnectionError(url)
    get.post = post
    return get


def card(s, i): return next(c for c in s["cards"] if c["id"] == i)


def test_snapshot_toman_base():
    # nobitex endpoints use requests.post/get directly and fail offline -> wallex fallback
    svc = rates.RatesService(get=fake_get())
    svc.refresh(force=True)
    s = svc.snapshot("toman")
    assert card(s, "toman")["price"] == 100000
    assert round(card(s, "usdt")["price"]) == 100000
    assert round(card(s, "eur")["price"]) == 200000          # 1 EUR = 2 USD
    assert round(card(s, "rub")["price"], 1) == 1250.0       # 1 RUB = 1/80 USD
    assert round(card(s, "gold_g24")["price"]) == 10_000_000 // 1  # 3110.34768/31.1034768*100000


def test_fallback_when_source_down():
    svc = rates.RatesService(get=fake_get(fail=("coingecko", "er-api")))
    svc.refresh(force=True)
    s = svc.snapshot("usd")
    assert card(s, "usdt")["sources"] == ["kraken"]
    assert card(s, "eur")["sources"] == ["cbr"]
    assert card(s, "usd")["price"] == 1.0


def test_all_down_is_graceful():
    svc = rates.RatesService(get=fake_get(fail=("coingecko", "kraken", "er-api", "cbr", "frankfurter", "wallex")))
    svc.refresh(force=True)
    s = svc.snapshot("toman")
    assert card(s, "eur")["missing"] and s["errors"]
    assert "unavailable" in rates.format_snapshot(s)


def test_sanity_rejects_garbage_and_custom_source():
    def bad(get): return {"usdt_usd": 99.0}, 1
    got, _ = rates.run_group(None, [bad], ["usdt_usd"])
    assert got == {}
    cfg = {"url": "http://x/custom", "path": "data.0.p", "unit": "rial"}
    f = rates.custom_toman_source(cfg)
    vals, _ = f(lambda url, **kw: R({"data": [{"p": 1_000_000}]}))
    assert vals["tmn_per_usdt"] == 100000


def test_cache_ttl():
    calls = []
    g = fake_get()
    svc = rates.RatesService(get=lambda u, **k: (calls.append(u), g(u, **k))[1])
    svc.refresh(); n = len(calls); svc.refresh()
    assert len(calls) == n


def test_gold_in_toman_any_base():
    svc = rates.RatesService(get=fake_get()); svc.refresh(force=True)
    for base in ("usd", "toman"):
        g = {c["id"]: c for c in svc.snapshot(base)["gold_toman"]}
        assert round(g["gold_t24"]["price"]) == 10_000_000 and round(g["gold_t18"]["price"]) == 7_500_000
