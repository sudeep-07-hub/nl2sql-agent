#!/usr/bin/env python3
"""Stage 3 smoke: guardrail checks (no model) + a few agent runs (model)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.agent import Agent  # noqa: E402
from nl2sql.config import RESULTS_DIR  # noqa: E402
from nl2sql.evaldata import load_eval_set  # noqa: E402
from nl2sql.executor import GuardedExecutor, validate_sql  # noqa: E402


def guardrail_checks() -> None:
    cases = {
        "DELETE FROM singer": False,
        "UPDATE singer SET Age = 1": False,
        "SELECT 1; DROP TABLE singer": False,
        "PRAGMA table_info(singer)": False,
        "ATTACH DATABASE 'x.db' AS x": False,
        "WITH x AS (SELECT 1) SELECT * FROM x": True,
        "SELECT COUNT(*) FROM singer": True,
    }
    for sql, expected in cases.items():
        ok, err = validate_sql(sql)
        assert ok == expected, (sql, ok, err)
        print(f"guard {'OK ' if expected else 'BLOCK'} {sql[:50]:52s} {err or ''}")

    ex = GuardedExecutor()
    r = ex.run("concert_singer", "SELECT COUNT(*) AS n FROM singer")
    assert r.ok and r.n_rows == 1, r
    print("exec ok:", r.columns, r.rows)
    r2 = ex.run("concert_singer", "SELECT * FROM no_such_table")
    assert not r2.ok and r2.error
    print("exec error path:", r2.error)


def main() -> None:
    guardrail_checks()
    ev = {x["id"]: x for x in load_eval_set()["items"]}
    agent = Agent()
    plan = [("direct", "q011"), ("direct", "u001"), ("plan", "q011")]
    out = []
    for policy, item_id in plan:
        tr = agent.run(ev[item_id], policy=policy)
        out.append(tr)
        print(f"\n[{item_id}] {policy} -> answer={tr['answer']} "
              f"tables={tr['linked_tables']} schema_chars={tr['schema_chars']}")
        if tr.get("plan") is not None:
            print("  plan:", json.dumps(tr["plan"], ensure_ascii=False)[:400])
        for a in tr.get("attempts", []):
            print(f"  attempt {a['step']}: ok={a['ok']} rows={a['rows']} err={a['error']}")
        print("  final_sql:", tr.get("final_sql"))
        print("  rows_preview:", tr.get("rows_preview"))
        print("  llm:", [(x["stage"], x["completion_tokens"], x["latency_ms"], x["done_reason"])
                         for x in tr["llm"]])
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "stage3_smoke.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"\nwrote {RESULTS_DIR / 'stage3_smoke.json'}")


if __name__ == "__main__":
    main()
