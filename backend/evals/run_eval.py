"""RAG evaluation: does retrieval put the answer-bearing passage in the top results?

Usage (from the backend folder, venv active):
    python evals/run_eval.py                  # retrieval quality with the REAL embedding model
    python evals/run_eval.py --answers        # also asks Groq each question and checks the answer
    python evals/run_eval.py --fake-embeddings  # smoke test of this script only (no model download)

It loads the 4 sample documents in dataset.json under a temporary user, measures retrieval for
vector-only, keyword-only and hybrid search, prints a table, then deletes everything it created.
Exit code is 1 when hybrid Hit@5 is below --min-hit5 (default 0.85), so it can gate a release.
"""
import argparse
import json
import re
import sys
import types
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

KS = (1, 3, 5)


def install_fake_embeddings() -> None:
    import hashlib

    import numpy as np

    def vec(text):
        v = np.zeros(384, dtype=np.float32)
        for word in re.findall(r"\w+", text.lower()):
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % 384] += 1.0
        norm = np.linalg.norm(v)
        return v / norm if norm else v

    class FakeTextEmbedding:
        def __init__(self, model_name=None):
            pass

        def embed(self, texts, batch_size=32):
            for text in texts:
                yield vec(text)

        def query_embed(self, query):
            yield vec(query)

    sys.modules["fastembed"] = types.SimpleNamespace(TextEmbedding=FakeTextEmbedding)


def first_hit_rank(texts: list[str], phrases: list[str]):
    """1-based rank of the first passage containing any answer phrase, or None."""
    for rank, text in enumerate(texts, start=1):
        lowered = text.lower()
        if any(p.lower() in lowered for p in phrases):
            return rank
    return None


def summarize(ranks: list) -> dict:
    n = len(ranks)
    summary = {f"hit@{k}": sum(1 for r in ranks if r is not None and r <= k) / n for k in KS}
    summary["mrr"] = sum(1 / r for r in ranks if r) / n
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", default=str(Path(__file__).with_name("dataset.json")))
    parser.add_argument("--chunk-size", type=int, default=300, help="small chunks make the test meaningful")
    parser.add_argument("--min-hit5", type=float, default=0.85)
    parser.add_argument("--answers", action="store_true", help="also test generated answers (uses your Groq key)")
    parser.add_argument("--fake-embeddings", action="store_true", help="smoke test only; results are not meaningful")
    parser.add_argument("--json", dest="json_path", help="write the full results to this file")
    args = parser.parse_args()

    if args.fake_embeddings:
        install_fake_embeddings()

    from sqlalchemy import delete

    from app.db import Chunk, Document, SessionLocal, settings
    from app.ingestion import process_document
    from app.rag import answer_question
    from app.retrieval import _keyword_ids, _rrf, _vector_ids, hybrid_search
    from app.ingestion import embed_query

    data = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    owner = f"eval-{uuid.uuid4().hex[:12]}"
    settings.chunk_size = args.chunk_size
    settings.chunk_overlap = max(20, args.chunk_size // 8)

    rows = {"vector": [], "keyword": [], "hybrid": []}
    details, answer_results = [], []
    try:
        with SessionLocal() as db:
            for doc in data["documents"]:
                record = Document(owner_id=owner, filename=doc["name"], size_bytes=len(doc["text"]))
                db.add(record)
                db.commit()
                process_document(record.id, doc["text"].encode("utf-8"), doc["name"])
                db.refresh(record)
                if record.status != "ready":
                    print(f"Could not load {doc['name']}: {record.error}")
                    return 2

            chunk_texts = {c.id: c.content for c in db.query(Chunk).filter(Chunk.owner_id == owner)}
            print(f"Loaded {len(data['documents'])} documents as {len(chunk_texts)} chunks (chunk size {args.chunk_size}).\n")

            for item in data["questions"]:
                question, phrases = item["q"], item["must_contain"]
                vector_ids = _vector_ids(db, owner, embed_query(question), None)[: max(KS)]
                keyword_ids = _keyword_ids(db, owner, question, None)[: max(KS)]
                hybrid = hybrid_search(db, owner, question, k=max(KS))

                ranks = {
                    "vector": first_hit_rank([chunk_texts[i] for i in vector_ids], phrases),
                    "keyword": first_hit_rank([chunk_texts[i] for i in keyword_ids], phrases),
                    "hybrid": first_hit_rank([h["content"] for h in hybrid], phrases),
                }
                for mode, rank in ranks.items():
                    rows[mode].append(rank)
                details.append({"question": question, "ranks": ranks})

                if args.answers:
                    result = answer_question(question, hybrid)
                    ok_text = any(p.lower() in result["answer"].lower() for p in phrases)
                    ok_cite = any(s["cited"] for s in result["sources"])
                    answer_results.append({"question": question, "answer": result["answer"], "correct": ok_text, "cited": ok_cite})
    finally:
        with SessionLocal() as db:
            db.execute(delete(Document).where(Document.owner_id == owner))  # chunks cascade
            db.commit()

    print(f"{'mode':<9} " + " ".join(f"{'Hit@' + str(k):>7}" for k in KS) + f" {'MRR':>7}")
    print("-" * 36)
    table = {}
    for mode in ("vector", "keyword", "hybrid"):
        table[mode] = summarize(rows[mode])
        s = table[mode]
        print(f"{mode:<9} " + " ".join(f"{s[f'hit@{k}']:>7.0%}" for k in KS) + f" {s['mrr']:>7.2f}")

    misses = [d["question"] for d in details if d["ranks"]["hybrid"] is None]
    if misses:
        print("\nHybrid search missed (answer not in top 5):")
        for question in misses:
            print(f"  - {question}")

    if args.answers:
        correct = sum(r["correct"] for r in answer_results)
        cited = sum(r["cited"] for r in answer_results)
        print(f"\nAnswers: {correct}/{len(answer_results)} contain the expected fact, {cited}/{len(answer_results)} include a citation.")
        for r in answer_results:
            if not r["correct"]:
                print(f"  - WRONG: {r['question']}\n    {r['answer'][:160]}")

    if args.json_path:
        Path(args.json_path).write_text(json.dumps({"summary": table, "details": details, "answers": answer_results}, indent=2), encoding="utf-8")

    hit5 = table["hybrid"]["hit@5"]
    if args.fake_embeddings:
        print("\n(fake embeddings: this only proves the script works. Run without the flag for real numbers.)")
        return 0
    if hit5 < args.min_hit5:
        print(f"\nFAIL: hybrid Hit@5 {hit5:.0%} is below the {args.min_hit5:.0%} threshold.")
        return 1
    print(f"\nPASS: hybrid Hit@5 {hit5:.0%} meets the {args.min_hit5:.0%} threshold.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
