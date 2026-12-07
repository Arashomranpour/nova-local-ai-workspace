"""Progressive-bracket net salary engine (single employee, no dependants).

Tax year 2025 figures, kept in the DATA block so they can be updated yearly.
Supported: Spain (state+default regional scale), Germany (Steuerklasse I, no
church tax), United Kingdom (England/Wales/NI), Ireland (single PAYE worker).
Anything else must use the rough fallback in the UI. Planning estimates only.
"""

TAX_YEAR = 2025

DATA = {
    "Spain": {
        "currency": "EUR",
        # combined state + default autonomic general scale
        "brackets": [(12450, .19), (20200, .24), (35200, .30), (60000, .37), (300000, .45), (float("inf"), .47)],
        "personal_minimum": 5550, "work_expenses": 2000,
        "ss_rate": 0.0648,  # 4.70 contingencias + 1.55 paro + 0.10 FP + 0.13 MEI
        "ss_cap": 58914,    # 4,909.50/month
    },
    "Germany": {
        "currency": "EUR",
        "grundfreibetrag": 12096, "werbungskosten": 1230, "sonderausgaben": 36,
        "pension": 0.093, "unemployment": 0.013, "bbg_pension": 96600,
        "health": 0.073 + 0.0125, "care": 0.018 + 0.006, "bbg_health": 66150,  # childless, avg Zusatzbeitrag 2.5%
        "soli_threshold": 19950, "soli_rate": 0.055,
    },
    "United Kingdom": {
        "currency": "GBP",
        "allowance": 12570, "taper_start": 100000,
        "ni_lower": 12570, "ni_upper": 50270, "ni_main": .08, "ni_above": .02,
    },
    "Ireland": {
        "currency": "EUR",
        "std_band": 44000, "rates": (.20, .40), "credits": 4000,
        "usc": [(12012, .005), (27382, .02), (70044, .03), (float("inf"), .08)],
        "prsi": 0.041,
    },
}
SUPPORTED = list(DATA)


def _scale(base, brackets):
    tax, lo = 0.0, 0.0
    for hi, rate in brackets:
        if base > lo:
            tax += (min(base, hi) - lo) * rate
        lo = hi
    return tax


def _spain(g, d):
    ss = min(g, d["ss_cap"]) * d["ss_rate"]
    rn = max(0.0, g - ss - d["work_expenses"])
    if rn <= 14852: red = 7302
    elif rn <= 17673.52: red = 7302 - 1.75 * (rn - 14852)
    elif rn <= 19747.5: red = 2364 - 1.14 * (rn - 17673.52)
    else: red = 0
    base = max(0.0, rn - max(0.0, red))
    tax = max(0.0, _scale(base, d["brackets"]) - _scale(d["personal_minimum"], d["brackets"]))
    return [("Social security (employee)", ss), ("Income tax (IRPF)", tax)], [
        "Uses the common state + default regional scale; some regions differ by a few points.",
        "Single, no dependants, general contract, no pension-plan or other deductions."]


def _germany(g, d):
    pen = min(g, d["bbg_pension"]) * d["pension"]
    unemp = min(g, d["bbg_pension"]) * d["unemployment"]
    hlth = min(g, d["bbg_health"]) * d["health"]
    care = min(g, d["bbg_health"]) * d["care"]
    zve = max(0.0, g - d["werbungskosten"] - d["sonderausgaben"] - pen - hlth - care)
    zve = int(zve)
    if zve <= d["grundfreibetrag"]: tax = 0.0
    elif zve <= 17443:
        y = (zve - 12096) / 10000; tax = (932.30 * y + 1400) * y
    elif zve <= 68480:
        z = (zve - 17443) / 10000; tax = (176.64 * z + 2397) * z + 1015.13
    elif zve <= 277825: tax = 0.42 * zve - 10911.92
    else: tax = 0.45 * zve - 19246.67
    tax = int(tax)
    soli = 0.0
    if tax > d["soli_threshold"]:
        soli = min(d["soli_rate"] * tax, 0.119 * (tax - d["soli_threshold"]))
    return [("Pension insurance", pen), ("Unemployment insurance", unemp), ("Health insurance", hlth),
            ("Long-term care insurance", care), ("Income tax (Lohnsteuer)", tax), ("Solidarity surcharge", soli)], [
        "Tax class I, no church tax, no children (higher care rate), statutory health insurance.",
        "Unemployment contributions are not deducted from taxable income (simplification of the Vorsorgepauschale)."]


def _uk(g, d):
    pa = d["allowance"] - max(0.0, (g - d["taper_start"]) / 2)
    pa = max(0.0, pa)
    taxable = max(0.0, g - pa)
    basic = 37700
    tax = 0.0
    t = taxable
    b1 = min(t, basic); tax += b1 * .20; t -= b1
    if t > 0:
        b2_width = max(0.0, 125140 - pa - basic) if g > 125140 else t
        b2 = min(t, b2_width); tax += b2 * .40; t -= b2
    if t > 0: tax += t * .45
    ni = max(0.0, min(g, d["ni_upper"]) - d["ni_lower"]) * d["ni_main"] + max(0.0, g - d["ni_upper"]) * d["ni_above"]
    return [("Income tax", tax), ("National Insurance", ni)], [
        "2025/26, England/Wales/Northern Ireland rates (Scotland differs). Tax code 1257L, no pension or student loan."]


def _ireland(g, d):
    tax = min(g, d["std_band"]) * d["rates"][0] + max(0.0, g - d["std_band"]) * d["rates"][1]
    tax = max(0.0, tax - d["credits"])
    usc = _scale(g, d["usc"]) if g > 13000 else 0.0
    prsi = g * d["prsi"] if g > 18304 else 0.0
    return [("Income tax (PAYE)", tax), ("USC", usc), ("PRSI", prsi)], [
        "Single person, standard rate band €44,000, personal + employee credits €4,000.",
        "PRSI uses 4.1%; the rate changed during 2025 and again in later years."]


_FN = {"Spain": _spain, "Germany": _germany, "United Kingdom": _uk, "Ireland": _ireland}


def calculate(country, gross):
    if country not in _FN:
        raise ValueError(f"No tax engine for {country}. Supported: {', '.join(SUPPORTED)}")
    if gross <= 0:
        raise ValueError("Gross salary must be positive.")
    d = DATA[country]
    lines, notes = _FN[country](gross, d)
    total = sum(a for _, a in lines)
    net = gross - total
    bump = _FN[country](gross + 100, d)[0]
    return {"country": country, "currency": d["currency"], "tax_year": TAX_YEAR, "gross": gross,
            "lines": [(n, round(a, 2)) for n, a in lines], "total_deductions": round(total, 2),
            "net_annual": round(net, 2), "net_monthly_12": round(net / 12, 2),
            "effective_rate": total / gross, "marginal_rate": (sum(a for _, a in bump) - total) / 100,
            "notes": notes}
