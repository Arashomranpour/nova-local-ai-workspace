"""Retrieval eval: recall@k and MRR over a small labelled corpus (BM25 baseline; add --embedding-model for hybrid via Ollama).
   python evals/run_rag_eval.py [--embedding-model nomic-embed-text] [--min-recall 0.9]"""
import argparse, json, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import rag

ap = argparse.ArgumentParser(); ap.add_argument("--embedding-model"); ap.add_argument("--ollama-url", default="http://localhost:11434")
ap.add_argument("--k", type=int, default=3); ap.add_argument("--min-recall", type=float, default=0.0); a = ap.parse_args()
qs = json.loads((ROOT / "evals" / "rag_questions.json").read_text())
with tempfile.TemporaryDirectory() as d:
    ix = rag.DocIndex(Path(d) / "i.sqlite", rag.OllamaEmbedder(a.ollama_url, a.embedding_model) if a.embedding_model else None)
    ix.index_folder(ROOT / "evals" / "corpus")
    hits, rr = 0, 0.0
    for q in qs:
        res = ix.search(q["q"], a.k); srcs = [r["source"] for r in res]
        if q["source"] in srcs: hits += 1; rr += 1 / (srcs.index(q["source"]) + 1)
        else: print("MISS:", q["q"], "->", srcs)
    mode = res[0]["mode"] if res else "none"
recall = hits / len(qs)
print(f"retrieval mode={mode}  recall@{a.k}={recall:.2f}  MRR={rr/len(qs):.2f}  ({hits}/{len(qs)})")
sys.exit(0 if recall >= a.min_recall else 1)
