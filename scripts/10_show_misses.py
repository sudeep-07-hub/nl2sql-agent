#!/usr/bin/env python3
"""Print full detail for chosen eval ids: question, gold SQL, predicted SQL, tables."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.config import RESULTS_DIR  # noqa: E402
from nl2sql.evaldata import load_eval_set  # noqa: E402


def load(path: Path) -> dict[str, dict]:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                t = json.loads(line)
                out[t["id"]] = t
    return out


def main() -> None:
    policy = sys.argv[1] if len(sys.argv) > 1 else "direct"
    ids = sys.argv[2:]
    ev = {x["id"]: x for x in load_eval_set()["items"]}
    tr = load(RESULTS_DIR / "traces" / f"{policy}.jsonl")
    tr.update(load(RESULTS_DIR / "traces" / f"{policy}_retry.jsonl"))
    for i in ids:
        it, t = ev[i], tr.get(i, {})
        print(f"\n[{i}] {it['complexity']}  {it['question']}")
        print(f"  gold : {it['gold_sql']}")
        print(f"  pred : {t.get('final_sql')}")
        print(f"  answer={t.get('answer')} linked={t.get('linked_tables')} "
              f"rows pred={t.get('row_count')} gold={it.get('gold_rows')}")


if __name__ == "__main__":
    main()
