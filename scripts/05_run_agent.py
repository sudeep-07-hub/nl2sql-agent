#!/usr/bin/env python3
"""Stage 3 batch runner: run a policy over the frozen eval set.

Appends one JSON object per item to results/traces/<policy>.jsonl and skips
ids already present, so a killed or interrupted run resumes where it stopped
(model responses are also cached by prompt hash in data/cache/llm).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.agent import Agent  # noqa: E402
from nl2sql.config import RESULTS_DIR  # noqa: E402
from nl2sql.evaldata import load_eval_set  # noqa: E402
from nl2sql.llm import OllamaClient  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", choices=["direct", "plan"], required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--ids", nargs="*", default=None)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--max-repairs", type=int, default=2)
    ap.add_argument("--skip-unanswerable", action="store_true")
    ap.add_argument("--num-predict", type=int, default=None,
                    help="override reasoning+SQL token budget (default: config 1536)")
    ap.add_argument("--select-no-sql-from", default=None,
                    help="JSONL of base traces; run only ids whose answer is in --select-answers")
    ap.add_argument("--select-answers", nargs="*", default=["no_sql"],
                    help="answer types to select from the base trace (default: no_sql)")
    args = ap.parse_args()

    items = load_eval_set()["items"]
    if args.select_no_sql_from:
        base = {}
        for line in Path(args.select_no_sql_from).read_text().splitlines():
            if line.strip():
                try:
                    t = json.loads(line)
                    base[t["id"]] = t
                except json.JSONDecodeError:
                    pass
        wanted = set(args.select_answers)
        picked = {i for i, t in base.items() if t.get("answer") in wanted}
        items = [x for x in items if x["id"] in picked]
    if args.ids:
        keep = set(args.ids)
        items = [x for x in items if x["id"] in keep]
    if args.skip_unanswerable:
        items = [x for x in items if not x["unanswerable"]]

    out = Path(args.out) if args.out else RESULTS_DIR / "traces" / f"{args.policy}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done: set[str] = set()
    if out.exists():
        for line in out.read_text().splitlines():
            if line.strip():
                try:
                    done.add(json.loads(line)["id"])
                except Exception:  # noqa: BLE001 - tolerate a torn last line
                    pass
    todo = [x for x in items if x["id"] not in done]
    if args.limit:
        todo = todo[: args.limit]
    print(f"policy={args.policy} total={len(items)} done={len(done)} todo={len(todo)} "
          f"out={out}", flush=True)

    agent = Agent(client=OllamaClient(num_predict=args.num_predict) if args.num_predict else None,
                  k_tables=args.k, max_repairs=args.max_repairs)
    t0 = time.time()
    with out.open("a") as f:
        for i, item in enumerate(todo, 1):
            ts = time.time()
            try:
                tr = agent.run(item, policy=args.policy)
            except Exception as e:  # noqa: BLE001 - never lose the batch to one item
                tr = {"id": item["id"], "db_id": item["db_id"], "question": item["question"],
                      "policy": args.policy, "answer": "error",
                      "error": f"{type(e).__name__}: {e}"}
            tr["wall_s"] = round(time.time() - ts, 1)
            f.write(json.dumps(tr, ensure_ascii=False) + "\n")
            f.flush()
            print(f"[{i}/{len(todo)}] {item['id']} {item['db_id']} -> {tr.get('answer')} "
                  f"sql={str(tr.get('final_sql'))[:80]!r} rows={tr.get('row_count')} "
                  f"{tr['wall_s']}s", flush=True)
    print(f"done in {(time.time() - t0) / 60:.1f} min", flush=True)


if __name__ == "__main__":
    main()
