"""Guardrail detector eval: labeled cases -> precision/recall per category. Exits 1 below the gate (CI)."""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "app"))
import guardrails as g

cases = json.loads((pathlib.Path(__file__).parent / "guardrail_cases.json").read_text(encoding="utf-8"))
gd = g.Guard(lambda: {}, audit_path="/dev/null")
tp = fp = fn = 0
for c in cases:
    got = {k for k, v in gd.scan(c["text"]).items() if v and k != "custom"}
    exp = set(c["expect"])
    tp += len(got & exp); fp += len(got - exp); fn += len(exp - got)
    if got != exp: print(f"MISS  {c['text'][:60]!r}: expected {sorted(exp)} got {sorted(got)}")
p = tp / (tp + fp) if tp + fp else 1.0; r = tp / (tp + fn) if tp + fn else 1.0
print(f"guardrail eval: {len(cases)} cases, precision {p:.2f}, recall {r:.2f}")
sys.exit(0 if p >= 0.9 and r >= 0.9 else 1)
