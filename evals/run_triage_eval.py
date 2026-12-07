"""Triage eval: accuracy + per-class recall on labelled e-mails; heuristic baseline vs an LLM (--provider).
   python evals/run_triage_eval.py [--provider groq --model <id>] [--min-acc 0.8]"""
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import triage

ap = argparse.ArgumentParser(); ap.add_argument("--provider"); ap.add_argument("--model"); ap.add_argument("--min-acc", type=float, default=0.0); a = ap.parse_args()
samples = json.loads((ROOT / "evals" / "triage_samples.json").read_text())
prov = None
if a.provider:
    import main as harness; prov = harness.make_provider(a.provider, a.model)
out = triage.triage(samples, prov)["emails"]
ok = sum(o["category"] == s["label"] for o, s in zip(out, samples, strict=False))
print(f"mode={'llm+heuristic' if prov else 'heuristic baseline'}  accuracy={ok/len(samples):.2f} ({ok}/{len(samples)})")
for c in triage.CATEGORIES:
    n = [(o, s) for o, s in zip(out, samples, strict=False) if s["label"] == c]
    print(f"  {c:14s} recall {sum(o['category']==c for o,_ in n)}/{len(n)}")
for o, s in zip(out, samples, strict=False):
    if o["category"] != s["label"]: print("  WRONG:", s["snippet"][:60], "->", o["category"], "(want", s["label"] + ")")
sys.exit(0 if ok / len(samples) >= a.min_acc else 1)
