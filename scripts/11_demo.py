#!/usr/bin/env python3
"""End-to-end demo for one question.

    python3 scripts/11_demo.py                          # eval item q011 (cached, instant)
    python3 scripts/11_demo.py --id q002
    python3 scripts/11_demo.py --db concert_singer --question "How many singers are there?"
    python3 scripts/11_demo.py --id q011 --policy plan

A new question hits the live model (tens of seconds to a few minutes).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.agent import Agent  # noqa: E402
from nl2sql.catalog import render_schema  # noqa: E402
from nl2sql.evaldata import load_eval_set  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", default="q011", help="eval item id (default q011)")
    ap.add_argument("--db", default=None)
    ap.add_argument("--question", default=None)
    ap.add_argument("--policy", choices=["direct", "plan"], default="direct")
    ap.add_argument("--k", type=int, default=3)
    args = ap.parse_args()

    if args.db and args.question:
        item = {"id": "demo", "db_id": args.db, "question": args.question,
                "complexity": "demo", "unanswerable": False}
    else:
        items = {x["id"]: x for x in load_eval_set()["items"]}
        item = items[args.id]

    agent = Agent(k_tables=args.k)
    tables, scores = agent.link(item["question"], item["db_id"])
    schema = render_schema(agent.catalog(item["db_id"]), tables=tables,
                           include_values=True, include_samples=False)

    print(f"question : {item['question']}")
    print(f"database : {item['db_id']}")
    print(f"linked   : {[(t, scores[t]) for t in tables]}")
    print("\n--- schema block sent to the model ---")
    print(schema)
    print("--------------------------------------")

    tr = agent.run(item, policy=args.policy)
    if tr.get("plan") is not None:
        print("plan     :", json.dumps(tr["plan"], ensure_ascii=False))
    print("answer   :", tr["answer"])
    print("sql      :", tr.get("final_sql"))
    for a in tr.get("attempts") or []:
        print(f"  attempt {a['step']}: ok={a['ok']} rows={a['rows']} err={a['error']}")
    print("rows     :", tr.get("row_count"), tr.get("rows_preview"))
    print("llm      :", [(c["stage"], c["completion_tokens"], round(c["latency_ms"] / 1000, 1),
                         c["done_reason"], c["cached"]) for c in tr["llm"]])


if __name__ == "__main__":
    main()
