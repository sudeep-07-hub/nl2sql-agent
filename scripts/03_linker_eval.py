#!/usr/bin/env python3
"""Stage 2 evaluation: does schema linking put the gold tables in the top-k?

E1  per-DB catalogs (20 DBs, 100 questions), 3 ablation variants:
      bm25 | bm25+value+name | full (+FK expansion)
E2  one synthetic union schema holding every table of every Spider DB
    (tables.json, all 166 DBs) - the linker must pick the right tables out of
    a ~600-table pool. BM25 + name boost; random baseline is analytic.

Metric: full recall@k (every gold table inside the top-k) and partial
recall@k (fraction of gold tables inside the top-k).
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.catalog import load_catalog, normalise  # noqa: E402
from nl2sql.config import RAW_DIR, RESULTS_DIR  # noqa: E402
from nl2sql.evaldata import answerable_items, load_eval_set  # noqa: E402
from nl2sql.linker import (  # noqa: E402
    build_index, build_union_catalog, build_union_index, extract_tables,
    rank_tables, stem,
)
import re  # noqa: E402

KS = (1, 2, 3, 5)
KS_UNION = (1, 3, 5, 10)
SKIP = {"the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "is", "are",
        "was", "were", "be", "by", "with", "that", "this", "from", "as", "how", "many",
        "much", "what", "which", "who", "when", "where", "why", "do", "does", "did",
        "have", "has", "had", "there", "their", "all", "each", "every", "not", "no",
        "list", "show", "give", "find", "get", "tell", "please", "total", "count"}

VARIANTS = {
    "bm25": dict(use_values=False, use_names=False, fk_expansion=False),
    "bm25+value+name": dict(use_values=True, use_names=True, fk_expansion=False),
    "full(+fk)": dict(use_values=True, use_names=True, fk_expansion=True),
}


def _tok(text: str) -> list[str]:
    return [stem(t) for t in re.findall(r"[A-Za-z0-9]+", text.lower())
            if len(t) > 1 and t not in SKIP]


def recall_metrics(ranking_names: list[str], gold: set[str], ks) -> dict:
    out = {}
    for k in ks:
        top = set(ranking_names[:k])
        out[f"full@{k}"] = 1.0 if gold and gold <= top else 0.0
        out[f"part@{k}"] = len(gold & top) / len(gold) if gold else 0.0
    return out


def mean(xs: list[float]) -> float:
    return round(sum(xs) / len(xs), 4) if xs else 0.0


def pct(x: float) -> str:
    return f"{100 * x:5.1f}%"


def main() -> None:
    ev = load_eval_set()
    qs = answerable_items(ev)
    dbs = sorted({q["db_id"] for q in qs})
    cats = {db: load_catalog(db) for db in dbs}
    idxs = {db: build_index(cats[db]) for db in dbs}
    known = {db: {t["name"].lower(): t["name"] for t in cats[db]["tables"]} for db in dbs}

    # --- gold tables -----------------------------------------------------
    gold_by_id: dict[str, set[str]] = {}
    bad = []
    for q in qs:
        g = extract_tables(q["gold_sql"], known[q["db_id"]])
        gold_by_id[q["id"]] = g
        if not g:
            bad.append(q["id"])
    if bad:
        print(f"WARNING: no gold tables extracted for {bad}")
    sizes = Counter(len(g) for g in gold_by_id.values())

    e1: dict[str, dict] = {}
    for vname, vopts in VARIANTS.items():
        rows = []
        for q in qs:
            rk = rank_tables(q["question"], cats[q["db_id"]], index=idxs[q["db_id"]],
                             **vopts)
            names = [t for t, _ in rk["ranking"]]
            rows.append(recall_metrics(names, gold_by_id[q["id"]], KS))
        e1[vname] = {m: mean([r[m] for r in rows]) for m in rows[0]}

    print(f"\nE1  per-DB linking, {len(qs)} questions, {len(dbs)} DBs")
    print("gold tables/question:", dict(sorted(sizes.items())),
          f" (avg {sum(k * v for k, v in sizes.items()) / sum(sizes.values()):.2f})")
    print(f"{'variant':18s} " + " ".join(f"full@{k:<2d}" for k in KS)
          + "   " + " ".join(f"part@{k:<2d}" for k in KS))
    for vname, m in e1.items():
        print(f"{vname:18s} " + " ".join(f"{pct(m[f'full@{k}'])}  " for k in KS)
              + "   " + " ".join(f"{pct(m[f'part@{k}'])}  " for k in KS))

    # harder subset: DBs with more than 5 tables (small DBs are trivially covered
    # by top-3, so full@3 over all 20 DBs flatters the linker)
    big_dbs = {db for db in dbs if len(cats[db]["tables"]) > 5}
    big_qs = [q for q in qs if q["db_id"] in big_dbs]
    e1_big: dict[str, dict] = {}
    for vname, vopts in VARIANTS.items():
        rows = []
        for q in big_qs:
            rk = rank_tables(q["question"], cats[q["db_id"]], index=idxs[q["db_id"]],
                             **vopts)
            names = [t for t, _ in rk["ranking"]]
            rows.append(recall_metrics(names, gold_by_id[q["id"]], KS))
        e1_big[vname] = {m: mean([r[m] for r in rows]) for m in rows[0]}
    print(f"\nE1-big  DBs with >5 tables: {sorted(big_dbs)} "
          f"({len(big_qs)} questions, tables/DB "
          f"{ {d: len(cats[d]['tables']) for d in sorted(big_dbs)} })")
    for vname, m in e1_big.items():
        print(f"{vname:18s} full@3={pct(m['full@3'])}  part@3={pct(m['part@3'])}  "
              f"full@5={pct(m['full@5'])}")

    # --- E2: union schema of every Spider DB ------------------------------
    tables_json = json.loads((RAW_DIR / "tables.json").read_text())
    union = build_union_catalog(tables_json, sep="::")
    uidx = build_union_index(union)
    N = len(union["tables"])
    udocs = {t["name"]: normalise(t["_doc_name"].replace("_", " ")) for t in union["tables"]}

    rows = []
    examples = []
    for q in qs:
        sc = uidx.scores(_tok(q["question"]))
        qn = f" {normalise(q['question'])} "
        for tname, dn in udocs.items():
            if dn and f" {dn} " in qn:
                sc[tname] = sc.get(tname, 0.0) + 3.0
        ranking = [t for t, _ in sorted(sc.items(), key=lambda x: (-x[1], x[0]))]
        gold = {f"{q['db_id']}::{t}" for t in gold_by_id[q["id"]]}
        rows.append(recall_metrics(ranking, gold, KS_UNION))
        if len(examples) < 4 or (not examples[-1]["hit"] and rows[-1]["full@3"] == 0):
            if len(examples) < 8:
                examples.append({
                    "id": q["id"], "db_id": q["db_id"], "question": q["question"],
                    "gold": sorted(gold), "top5": ranking[:5],
                    "hit": rows[-1]["full@3"] > 0,
                })

    e2 = {m: mean([r[m] for r in rows]) for m in rows[0]}
    m_gold = sum(len(gold_by_id[q["id"]]) for q in qs) / len(qs)
    rand = []
    for k in KS_UNION:
        ps = []
        for g in gold_by_id.values():
            m = len(g)
            ps.append(math.comb(k, m) / math.comb(N, m) if k >= m else 0.0)
        rand.append(sum(ps) / len(ps))

    print(f"\nE2  union schema: N={N} tables (all {len(tables_json)} Spider DBs), "
          f"{len(qs)} questions, avg gold tables {m_gold:.2f}")
    print(f"    {'metric':10s} " + " ".join(f"@{k:<3d}" for k in KS_UNION))
    print(f"    {'full':10s} " + " ".join(f"{pct(e2[f'full@{k}'])}" for k in KS_UNION))
    print(f"    {'partial':10s} " + " ".join(f"{pct(e2[f'part@{k}'])}" for k in KS_UNION))
    print(f"    {'random':10s} " + " ".join(f"{pct(r)}" for r in rand))

    misses = [x for x in examples if not x["hit"]]
    for ex in (misses[:2] if misses else []):
        print(f"\n   miss [{ex['id']}] {ex['question'][:90]}")
        print(f"     gold  : {ex['gold']}")
        print(f"     top-5 : {ex['top5']}")

    RESPATH = RESULTS_DIR / "stage2_linking.json"
    RESPATH.write_text(json.dumps({
        "meta": {"n_questions": len(qs), "n_dbs": len(dbs), "ks": KS,
                 "ks_union": KS_UNION, "gold_table_sizes": dict(sizes),
                 "union_tables": N, "union_dbs": len(tables_json)},
        "e1": e1,
        "e1_big_schema_subset": {"dbs": sorted(big_dbs), "n_questions": len(big_qs),
                                 "metrics": e1_big},
        "e2": {"metrics": e2, "random_full": dict(zip(KS_UNION, [round(r, 4) for r in rand]))},
        "examples_union": examples,
    }, ensure_ascii=False, indent=1))
    print(f"\nwrote {RESPATH}")


if __name__ == "__main__":
    main()
