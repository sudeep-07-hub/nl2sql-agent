#!/usr/bin/env python3
"""Stage 0: freeze the evaluation set from Spider 1.0 dev.

- 100 answerable questions: 5 per dev DB (20 DBs), stratified over a structural
  complexity proxy computed from the gold SQL (Spider dev ships no difficulty label)
- 15 hand-written unanswerable questions: correct behaviour is to refuse
- every gold SQL is executed once; a question whose gold errors is replaced
- deterministic (SEED), so re-running reproduces the same file
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.config import (  # noqa: E402
    EVAL_PER_DB, EVAL_SET_PATH, N_UNANSWERABLE, RAW_DIR, SEED,
)
from nl2sql.evaldata import connect_ro  # noqa: E402

AGG = re.compile(r"\b(count|sum|avg|min|max)\s*\(", re.I)


def count_tables(sql: str) -> int:
    s = sql.lower()
    names: set[str] = set()
    for m in re.finditer(
        r"\bfrom\s+([^()]+?)(?=\bwhere\b|\bgroup\b|\border\b|\blimit\b|\bhaving\b|\bunion\b|\bjoin\b|\)|$)",
        s,
    ):
        for tok in m.group(1).split(","):
            t = tok.strip().split()[0].strip('"`[]') if tok.strip() else ""
            if re.fullmatch(r"[a-z_][a-z0-9_]*", t):
                names.add(t)
    for m in re.finditer(r"\bjoin\s+([a-z_][a-z0-9_]*)", s):
        names.add(m.group(1))
    return len(names)


def complexity(sql: str) -> tuple[str, dict]:
    s = sql.lower()
    n_select = s.count("select")
    feats = {
        "n_select": n_select,
        "n_tables": count_tables(sql),
        "has_agg": bool(AGG.search(s)),
        "has_group": " group by " in s,
        "has_having": " having " in s,
        "has_setop": any(op in s for op in (" union ", " intersect ", " except ")),
        "has_order": " order by " in s,
        "has_limit": " limit " in s,
    }
    if n_select > 1 or feats["has_setop"] or feats["has_having"]:
        bucket = "hard"
    elif feats["n_tables"] >= 2 or feats["has_agg"] or feats["has_group"]:
        bucket = "medium"
    else:
        bucket = "easy"
    return bucket, feats


def gold_runs(db_id: str, sql: str) -> tuple[bool, int | None, str]:
    try:
        con = connect_ro(db_id)
        try:
            cur = con.execute(sql)
            rows = cur.fetchall()
            return True, len(rows), ""
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001
        return False, None, f"{type(e).__name__}: {e}"


# Hand-written questions that reference an attribute or entity the schema does not
# contain. Correct behaviour: refuse (CANNOT_ANSWER), not fabricate SQL.
UNANSWERABLE: list[tuple[str, str, str]] = [
    ("battle_death", "What was the average wind speed on the day of each battle?",
     "no weather/wind column in any table"),
    ("car_1", "How many car models have a turbocharger?",
     "no forced-induction attribute in cars_data or model_list"),
    ("concert_singer", "Which concert had the highest ticket sales revenue?",
     "no ticket price or revenue column"),
    ("course_teach", "What is the student enrolment count for each course?",
     "no student/enrolment table exists in this DB"),
    ("cre_Doc_Template_Mgt", "Which template had the highest printing cost last year?",
     "no cost or printing data"),
    ("dog_kennels", "Which dog breed generated the most adoption fee revenue?",
     "adoption dates exist but no fees or payments"),
    ("employee_hire_evaluation", "What is the total monthly salary paid in each shop?",
     "no salary column; evaluation.Bonus is a bonus, not salary"),
    ("flight_2", "Which airline had the most on-time flights?",
     "no departure/arrival times or delay data"),
    ("museum_visit", "Which museum has the highest visitor satisfaction rating?",
     "no rating or feedback column"),
    ("network_1", "What is the average GPA of highschoolers in each grade?",
     "no GPA column; only grade level"),
    ("orchestra", "Which conductor has won the most Grammy awards?",
     "no awards column"),
    ("pets_1", "What is the average veterinary bill for each pet type?",
     "no bills, visits or costs"),
    ("poker_player", "How many poker players have won a World Series of Poker bracelet?",
     "no tournament or bracelet data"),
    ("singer", "Which singer has won the most Grammy awards?",
     "no awards column"),
    ("tvshow", "What was the production budget of each TV series?",
     "no budget or cost column"),
]


def main() -> None:
    dev = json.loads((RAW_DIR / "dev.json").read_text())
    assert len(UNANSWERABLE) == N_UNANSWERABLE

    by_db: dict[str, list[dict]] = defaultdict(list)
    for q in dev:
        by_db[q["db_id"]].append(q)

    rng = random.Random(SEED)
    dbs = sorted(by_db)
    quota = ["easy", "medium", "hard", "easy", "medium"]
    chosen: list[dict] = []
    dropped: list[dict] = []
    pools_by_db: dict[str, dict[str, list[dict]]] = {}
    chosen_per_db: dict[str, int] = defaultdict(int)

    for db_id in dbs:
        pools: dict[str, list[dict]] = defaultdict(list)
        for q in by_db[db_id]:
            bucket, _ = complexity(q["query"])
            pools[bucket].append(q)
        for p in pools.values():
            rng.shuffle(p)
        pools_by_db[db_id] = pools
        order = quota + ["any"] * 50
        picked: list[dict] = []
        seen: set[str] = set()
        for want in order:
            if len(picked) >= EVAL_PER_DB:
                break
            cand = None
            for bucket in ([want] if want != "any" else ["easy", "medium", "hard"]):
                while pools[bucket] and cand is None:
                    q = pools[bucket].pop()
                    if q["question"] in seen:
                        continue
                    ok, nrows, err = gold_runs(db_id, q["query"])
                    if ok:
                        cand = q
                        cand["_rows"] = nrows
                    else:
                        dropped.append({"db_id": db_id, "question": q["question"],
                                        "gold_sql": q["query"], "error": err})
            if cand is not None and cand["question"] not in seen:
                picked.append(cand)
                seen.add(cand["question"])
        chosen.extend(picked)
        chosen_per_db[db_id] = len(picked)

    # Top-up: if any DB came up short, pull valid candidates from the DBs with fewest picks
    target = EVAL_PER_DB * len(dbs)
    for db_id in sorted(dbs, key=lambda d: chosen_per_db[d]):
        if len(chosen) >= target:
            break
        pools = pools_by_db[db_id]
        seen = {c["question"] for c in chosen}
        while len(chosen) < target:  # borrow from other DBs when one is exhausted
            q = None
            for bucket in ("easy", "medium", "hard"):
                while pools[bucket]:
                    cand = pools[bucket].pop()
                    if cand["question"] in seen:
                        continue
                    ok, nrows, err = gold_runs(db_id, cand["query"])
                    if ok:
                        q = cand
                        q["_rows"] = nrows
                        break
                    dropped.append({"db_id": db_id, "question": cand["question"],
                                    "gold_sql": cand["query"], "error": err})
                if q:
                    break
            if q is None:
                break
            chosen.append(q)
            seen.add(q["question"])
            chosen_per_db[db_id] += 1

    items = []
    for i, q in enumerate(chosen, 1):
        bucket, feats = complexity(q["query"])
        items.append({
            "id": f"q{i:03d}",
            "db_id": q["db_id"],
            "question": q["question"],
            "gold_sql": q["query"],
            "complexity": bucket,
            "features": feats,
            "unanswerable": False,
            "gold_rows": q["_rows"],
            "source": "spider_dev",
        })
    for i, (db_id, question, reason) in enumerate(UNANSWERABLE, 1):
        items.append({
            "id": f"u{i:03d}",
            "db_id": db_id,
            "question": question,
            "gold_sql": None,
            "complexity": "unanswerable",
            "features": {},
            "unanswerable": True,
            "unanswerable_reason": reason,
            "gold_rows": None,
            "source": "synthetic_unanswerable",
        })

    meta = {
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "spider_split": "dev",
        "spider_dev_n": len(dev),
        "seed": SEED,
        "per_db": EVAL_PER_DB,
        "n_answerable": sum(1 for x in items if not x["unanswerable"]),
        "n_unanswerable": N_UNANSWERABLE,
        "by_complexity": dict(Counter(x["complexity"] for x in items if not x["unanswerable"])),
        "by_db": dict(sorted(Counter(x["db_id"] for x in items if not x["unanswerable"]).items())),
        "gold_dropped_n": len(dropped),
        "note": "complexity is a structural proxy from gold SQL; Spider dev has no hardness label",
    }
    EVAL_SET_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVAL_SET_PATH.write_text(json.dumps(
        {"meta": meta, "items": items, "dropped": dropped[:50]},
        ensure_ascii=False, indent=1))

    print(f"wrote {EVAL_SET_PATH.relative_to(EVAL_SET_PATH.parents[3])}")
    print(f"answerable={meta['n_answerable']} unanswerable={meta['n_unanswerable']} "
          f"gold_dropped={len(dropped)}")
    print("complexity:", meta["by_complexity"])
    print("per db (min/max):", min(meta["by_db"].values()), max(meta["by_db"].values()))
    if dropped:
        print("first dropped:", json.dumps(dropped[0], indent=1)[:300])


if __name__ == "__main__":
    main()
