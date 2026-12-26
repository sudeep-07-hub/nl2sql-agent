#!/usr/bin/env python3
"""Stage 0 smoke test: qwen3:4b generates SQL for 3 eval questions.

Naive baseline prompt (CREATE statements + question) - stage 1 replaces the
schema block with the built catalog, this only proves the adapter works.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.config import MODEL, RESULTS_DIR  # noqa: E402
from nl2sql.evaldata import answerable_items, db_path, load_eval_set  # noqa: E402
from nl2sql.llm import OllamaClient  # noqa: E402
from nl2sql.parsing import extract_sql  # noqa: E402

SYSTEM = (
    "You are a SQLite expert. Reply with a single SQLite query inside a ```sql fence "
    "and nothing else. If the question cannot be answered from the schema, reply "
    "CANNOT_ANSWER."
)


def schema_ddl(db_id: str) -> str:
    con = sqlite3.connect(f"file:{db_path(db_id)}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name").fetchall()
    con.close()
    return "\n\n".join(r[0] + ";" for r in rows if r[0])


def main() -> None:
    client = OllamaClient()
    print("ollama models:", client.tags())
    items = answerable_items(load_eval_set())
    # one easy question from three different DBs
    picked, seen_db = [], set()
    for q in items:
        if q["complexity"] == "easy" and q["db_id"] not in seen_db:
            picked.append(q)
            seen_db.add(q["db_id"])
        if len(picked) == 3:
            break

    out = []
    for q in picked:
        prompt = (f"### Database schema\n{schema_ddl(q['db_id'])}\n\n"
                  f"### Question\n{q['question']}\n\nSQL:")
        r = client.chat([{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": prompt}])
        sql = extract_sql(r.text)
        print(f"\n[{q['id']}] {q['db_id']} ({q['complexity']})  {q['question']}")
        print(f"  model: {r.latency_ms:.0f}ms  tok={r.prompt_tokens}+{r.completion_tokens} "
              f"cached={r.cached} done={r.meta.get('done_reason')} "
              f"reasoning_chars={len(r.meta.get('reasoning') or '')}")
        print(f"  raw : {r.text[:300]!r}")
        print(f"  sql : {sql}")
        print(f"  gold: {q['gold_sql']}")
        out.append({"id": q["id"], "db_id": q["db_id"], "question": q["question"],
                    "model_sql": sql, "gold_sql": q["gold_sql"],
                    "latency_ms": r.latency_ms, "prompt_tokens": r.prompt_tokens,
                    "completion_tokens": r.completion_tokens, "cached": r.cached,
                    "raw": r.text})

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    p = RESULTS_DIR / "stage0_smoke.json"
    p.write_text(json.dumps({"model": MODEL, "items": out}, ensure_ascii=False, indent=1))
    print(f"\nwrote {p}")


if __name__ == "__main__":
    main()
