"""Latency and token-cost benchmark for a RUNNING API (local or deployed).

    python scripts/bench.py --base https://your-api.onrender.com --questions 12 --concurrency 3
    python scripts/bench.py --base http://localhost:8000 --price-in 0.59 --price-out 0.79

What it does: creates throw-away user(s), uploads the 4 sample documents, asks the questions from
evals/dataset.json through the real chat endpoint, then deletes the user(s).
Prints time-to-first-token and total latency (p50/p95), tokens per question, how often the
fallback was used, and (if you pass prices per 1M tokens) the estimated cost per 1,000 questions.

Notes: the server allows 15 chat messages per minute per user, so keep --questions at 14 or less
per user (use --users up to 5 for more). Needs: pip install httpx (already in requirements).
"""
import argparse
import json
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

DATASET = Path(__file__).resolve().parents[1] / "evals" / "dataset.json"
PASSWORD = "bench-password-123"


def percentile(values, p):
    if not values:
        return float("nan")
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(p / 100 * (len(ordered) - 1))))
    return ordered[index]


def register(base):
    email = f"bench-{uuid.uuid4().hex[:10]}@example.com"
    r = httpx.post(f"{base}/api/v1/auth/register", json={"email": email, "password": PASSWORD, "name": "Bench"}, timeout=30)
    r.raise_for_status()
    return {"email": email, "token": r.json()["access_token"]}


def upload_documents(base, user, documents):
    headers = {"Authorization": f"Bearer {user['token']}"}
    ids = []
    for doc in documents:
        r = httpx.post(f"{base}/api/v1/documents", headers=headers, files={"file": (doc["name"], doc["text"].encode(), "text/plain")}, timeout=60)
        r.raise_for_status()
        ids.append(r.json()["id"])
    deadline = time.time() + 180
    pending = set(ids)
    while pending and time.time() < deadline:
        for doc_id in list(pending):
            status = httpx.get(f"{base}/api/v1/documents/{doc_id}", headers=headers, timeout=30).json()["status"]
            if status == "ready":
                pending.discard(doc_id)
            elif status == "failed":
                raise RuntimeError(f"document {doc_id} failed to process")
        if pending:
            time.sleep(1.5)
    if pending:
        raise RuntimeError("documents did not become ready in time")


def ask(base, user, question):
    headers = {"Authorization": f"Bearer {user['token']}"}
    started = time.perf_counter()
    result = {"ok": False, "status": 0, "first_token_s": None, "total_s": None, "tokens_in": 0, "tokens_out": 0, "llm_calls": 0, "fallback": False, "error": ""}
    try:
        cid = httpx.post(f"{base}/api/v1/conversations", headers=headers, json={}, timeout=30).json()["id"]
        with httpx.stream("POST", f"{base}/api/v1/conversations/{cid}/messages", headers=headers, json={"message": question}, timeout=httpx.Timeout(120.0)) as response:
            result["status"] = response.status_code
            if response.status_code != 200:
                result["error"] = response.read().decode()[:120]
                return result
            event = None
            for line in response.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data = json.loads(line[5:].strip())
                    if event == "token" and result["first_token_s"] is None:
                        result["first_token_s"] = time.perf_counter() - started
                    elif event == "done":
                        usage = data.get("usage") or {}
                        result.update(ok=True, tokens_in=usage.get("input_tokens", 0), tokens_out=usage.get("output_tokens", 0),
                                      llm_calls=usage.get("llm_calls", 0), fallback=bool(data.get("fallback")))
                    elif event == "error":
                        result["error"] = data.get("message", "error")
    except Exception as exc:  # noqa: BLE001 - a benchmark should report, not crash
        result["error"] = f"{type(exc).__name__}: {exc}"[:120]
    result["total_s"] = time.perf_counter() - started
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="http://localhost:8000")
    parser.add_argument("--questions", type=int, default=12, help="total questions to ask")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--users", type=int, default=1, help="1-5 throw-away users (server limits 15 chats/min each)")
    parser.add_argument("--price-in", type=float, default=0.0, help="USD per 1M input tokens (from your Groq pricing page)")
    parser.add_argument("--price-out", type=float, default=0.0, help="USD per 1M output tokens")
    parser.add_argument("--keep", action="store_true", help="do not delete the throw-away users afterwards")
    args = parser.parse_args()
    base = args.base.rstrip("/")
    args.users = max(1, min(5, args.users))

    data = json.loads(DATASET.read_text(encoding="utf-8"))
    questions = [data["questions"][i % len(data["questions"])]["q"] for i in range(args.questions)]

    print(f"Target {base}: {args.questions} questions, concurrency {args.concurrency}, {args.users} user(s)")
    users = []
    results = []
    try:
        for _ in range(args.users):
            user = register(base)
            upload_documents(base, user, data["documents"])
            users.append(user)
        print("Users registered and documents ready. Asking questions...\n")

        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = [pool.submit(ask, base, users[i % len(users)], q) for i, q in enumerate(questions)]
            results = [f.result() for f in futures]
        wall = time.perf_counter() - started
    finally:
        if not args.keep:
            for user in users:
                try:
                    httpx.post(f"{base}/api/v1/auth/delete-account", json={"password": PASSWORD}, headers={"Authorization": f"Bearer {user['token']}"}, timeout=30)
                except Exception:  # noqa: BLE001
                    print(f"(could not delete {user['email']}; delete it manually)")

    ok = [r for r in results if r["ok"]]
    limited = sum(1 for r in results if r["status"] == 429)
    failed = [r for r in results if not r["ok"] and r["status"] != 429]
    print(f"Answered {len(ok)}/{len(results)}  |  rate-limited {limited}  |  failed {len(failed)}  |  wall time {wall:.1f}s")
    for r in failed[:3]:
        print(f"  failure: status {r['status']} {r['error']}")
    if not ok:
        return 1

    first = [r["first_token_s"] for r in ok if r["first_token_s"] is not None]
    total = [r["total_s"] for r in ok]
    print(f"\n{'':<22}{'p50':>8}{'p95':>8}{'max':>8}")
    print(f"{'time to first token':<22}{percentile(first, 50):>7.2f}s{percentile(first, 95):>7.2f}s{max(first or [0]):>7.2f}s")
    print(f"{'total answer time':<22}{percentile(total, 50):>7.2f}s{percentile(total, 95):>7.2f}s{max(total):>7.2f}s")

    tin = statistics.mean(r["tokens_in"] for r in ok)
    tout = statistics.mean(r["tokens_out"] for r in ok)
    print(f"\nPer question: {statistics.mean(r['llm_calls'] for r in ok):.1f} LLM calls, {tin:,.0f} tokens in, {tout:,.0f} tokens out")
    print(f"Fallback used: {sum(r['fallback'] for r in ok)}/{len(ok)}")
    if tin == 0 and tout == 0:
        print("(token counts are 0: the model provider did not report usage)")
    if args.price_in or args.price_out:
        cost = (tin * args.price_in + tout * args.price_out) / 1_000_000
        print(f"Estimated model cost: ${cost:.5f} per question  =  ${cost * 1000:.2f} per 1,000 questions")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
