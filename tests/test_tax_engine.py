import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "app"))
import pytest, tax_engine as t

def test_uk_50k():
    r = t.calculate("United Kingdom", 50000)
    assert r["lines"] == [("Income tax", 7486.0), ("National Insurance", 2994.4)]

def test_uk_taper_effective_marginal_62():
    assert round(t.calculate("United Kingdom", 110000)["marginal_rate"], 2) == 0.62

def test_uk_additional_rate():
    assert t.calculate("United Kingdom", 150000)["lines"][0][1] == 53703.0

def test_ireland_50k():
    r = t.calculate("Ireland", 50000)
    assert r["net_annual"] == 39704.0

def test_spain_low_income_no_tax():
    assert dict(t.calculate("Spain", 15000)["lines"])["Income tax (IRPF)"] == 0

def test_germany_in_plausible_range():
    assert 32000 < t.calculate("Germany", 50000)["net_annual"] < 32800

@pytest.mark.parametrize("c", t.SUPPORTED)
def test_net_monotonic_and_bounded(c):
    prev = 0
    for g in range(10000, 300001, 5000):
        n = t.calculate(c, g)["net_annual"]
        assert n >= prev - 1e-6 and 0 < n <= g   # more gross never means less net
        prev = n

def test_unsupported():
    with pytest.raises(ValueError): t.calculate("France", 50000)
