#!/usr/bin/env python3
"""Stage 1: build schema catalogs for the eval DBs and spot-check them.

Outputs data/catalog/<db_id>.json and results/stage1_catalog_stats.json.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.catalog import (  # noqa: E402
    build_catalog, catalog_summary, find_value_mentions, load_catalog,
    render_schema, save_catalog,
)
from nl2sql.config import RESULTS_DIR  # noqa: E402
from nl2sql.evaldata import answerable_items, load_eval_set  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dbs", nargs="*", default=None, help="default: eval DBs")
    ap.add_argument("--show", default=None, help="print rendered schema for this db")
    ap.add_argument("--samples", action="store_true", help="include sample rows in render")
    args = ap.parse_args()

    ev = load_eval_set()
    dbs = args.dbs or sorted({x["db_id"] for x in ev["items"]})
    t0 = time.time()
    stats = {}
    for db in dbs:
        cat = build_catalog(db)
        save_catalog(cat)
        s = catalog_summary(cat)
        stats[db] = s
        print(f"{db:30s} tables={s['tables']:2d} cols={s['columns']:3d} "
              f"val_cols={s['columns_with_values']:2d} dates={s['date_columns']:2d} "
              f"fk_edges={s['join_edges']:2d} values={s['value_entries']:4d} "
              f"schema_chars={s['schema_chars']:5d}")
    print(f"\nbuilt {len(dbs)} catalogs in {time.time() - t0:.1f}s")

    # value-dictionary coverage on the answerable eval questions
    by_db = {db: load_catalog(db) for db in dbs}
    covered, examples, total_mentions = 0, [], 0
    qs = answerable_items(ev)
    for qq in qs:
        ms = find_value_mentions(qq["question"], by_db[qq["db_id"]])
        total_mentions += len(ms)
        if ms:
            covered += 1
        if len(examples) < 12 and ms:
            examples.append({"id": qq["id"], "db_id": qq["db_id"],
                             "question": qq["question"],
                             "mentions": [{"span": m["span"], "value": m["value"],
                                           "table": m["table"], "column": m["column"],
                                           "how": m["how"], "score": m["score"]}
                                          for m in ms[:6]]})
    print(f"value mentions: {covered}/{len(qs)} questions have >=1 mention, "
          f"{total_mentions} mentions total")
    for ex in examples[:6]:
        print(f"\n[{ex['id']}] {ex['question']}")
        for m in ex["mentions"]:
            print(f"   {m['span']!r} -> {m['table']}.{m['column']} = {m['value']!r} "
                  f"({m['how']} {m['score']})")

    show = args.show or dbs[0]
    print(f"\n--- rendered schema: {show} ---")
    print(render_schema(load_catalog(show), include_samples=args.samples))

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "stage1_catalog_stats.json").write_text(json.dumps({
        "per_db": stats,
        "value_mention_coverage": {"questions": len(qs), "with_mention": covered,
                                   "mentions_total": total_mentions},
        "examples": examples,
    }, ensure_ascii=False, indent=1))
    print(f"\nwrote {RESULTS_DIR / 'stage1_catalog_stats.json'}")


if __name__ == "__main__":
    main()
