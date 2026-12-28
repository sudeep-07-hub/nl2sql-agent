#!/usr/bin/env python3
"""Stage 5: compile the experiments table and the miss list from the saved traces.

Writes results/stage5_experiments.json and results/stage5_experiments.md.
Everything is recomputed from data/eval/eval_set.json + results/traces/*.jsonl,
so it stays consistent with the evaluator (Stage 4) by construction.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.config import RESULTS_DIR  # noqa: E402
from nl2sql.evaldata import load_eval_set  # noqa: E402
from nl2sql.evaluator import Evaluator, _pct  # noqa: E402


def load_jsonl(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                try:
                    t = json.loads(line)
                    out[t["id"]] = t
                except json.JSONDecodeError:
                    pass
    return out


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join(["---"] * len(headers)) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def main() -> None:
    ev = load_eval_set()
    items = {x["id"]: x for x in ev["items"]}
    linker = json.loads((RESULTS_DIR / "stage2_linking.json").read_text())

    results, misses = {}, {}
    for pol in ("direct", "plan"):
        base = load_jsonl(RESULTS_DIR / "traces" / f"{pol}.jsonl")
        retry = load_jsonl(RESULTS_DIR / "traces" / f"{pol}_retry.jsonl")
        merged = dict(base)
        merged.update(retry)
        strict = Evaluator(ev).evaluate(base, pol)["summary"]
        final = Evaluator(ev).evaluate(merged, pol)
        results[pol] = {"strict": strict, "with_retry": final["summary"]}
        m = []
        for j in final["judged"]:
            if j["correct"]:
                continue
            tr, it = merged.get(j["id"], {}), items[j["id"]]
            m.append({
                "id": j["id"], "label": j["label"], "unanswerable": j["unanswerable"],
                "complexity": j["complexity"], "question": it["question"],
                "gold_sql": it.get("gold_sql"), "final_sql": tr.get("final_sql"),
                "answer": tr.get("answer"), "causes": j.get("causes", []),
                "linked_tables": tr.get("linked_tables"),
                "pred_rows": tr.get("row_count"), "gold_rows": it.get("gold_rows"),
            })
        misses[pol] = m

    out = {"results": results, "linker": linker, "misses": misses}
    (RESULTS_DIR / "stage5_experiments.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1))

    # --- markdown tables -------------------------------------------------
    md: list[str] = ["# Stage 5 experiments", ""]

    md.append("## Schema linking (Stage 2): full recall@k = every gold table in top-k\n")
    rows = []
    for variant, m in linker["e1"].items():
        rows.append([variant, _pct(m["full@1"]), _pct(m["full@3"]),
                     _pct(m["full@5"]), _pct(m["part@3"])])
    md.append(md_table(["variant (per-DB, 20 DBs)", "full@1", "full@3", "full@5", "partial@3"], rows))
    big = linker.get("e1_big_schema_subset", {})
    if big:
        rows = [[v, _pct(m["full@3"]), _pct(m["part@3"]), _pct(m["full@5"])]
                for v, m in big["metrics"].items()]
        md.append(f"\nHarder subset: DBs with >5 tables "
                  f"({', '.join(big['dbs'])}, {big['n_questions']} questions)\n")
        md.append(md_table(["variant", "full@3", "partial@3", "full@5"], rows))
    e2, rand = linker["e2"]["metrics"], linker["e2"]["random_full"]
    ks = list(rand.keys())
    rows = [["BM25 + name boost"] + [_pct(e2[f"full@{k}"]) for k in ks],
            ["random (analytic)"] + [_pct(float(rand[k])) for k in ks]]
    md.append(f"\nUnion schema: {linker['meta']['union_tables']} tables from "
              f"{linker['meta']['union_dbs']} Spider DBs\n")
    md.append(md_table(["retriever"] + [f"full@{k}" for k in ks], rows))

    md.append("\n## Main results (Stage 4/5)\n")
    rows = []
    for pol in ("direct", "plan"):
        for mode in ("strict", "with_retry"):
            s = results[pol][mode]
            rows.append([pol, mode, f"{s['answerable']['correct']}/{s['answerable']['n']}",
                         _pct(s["answerable"]["ex"]),
                         f"{s['unanswerable']['refused_correct']}/{s['unanswerable']['n']}",
                         _pct(s["unanswerable"]["refusal_rate"]), _pct(s["overall"])])
    md.append(md_table(["policy", "budget mode", "EX", "EX%", "refusal", "refusal%", "overall"], rows))

    rows = []
    for pol in ("direct", "plan"):
        s = results[pol]["with_retry"]
        for cx, v in s["by_complexity"].items():
            rows.append([pol, cx, f"{v['correct']}/{v['n']}", _pct(v["acc"])])
    md.append("\n### By complexity (with retry)\n")
    md.append(md_table(["policy", "bucket", "correct", "acc"], rows))

    rows = []
    for pol in ("direct", "plan"):
        s = results[pol]["with_retry"]
        for lab, n in s["answerable_labels"].items():
            rows.append([pol, lab, str(n)])
    md.append("\n### Answerable outcome labels (with retry)\n")
    md.append(md_table(["policy", "label", "n"], rows))

    md.append("\n### Cost\n")
    rows = []
    for pol in ("direct", "plan"):
        s = results[pol]["with_retry"]
        lat = s["latency"]
        rows.append([pol, str(lat["llm_calls_total"]), str(lat["completion_tokens_total"]),
                     f"{lat['llm_ms_mean'] / 1000:.0f}s"])
    md.append(md_table(["policy", "LLM calls", "completion tokens", "mean LLM time/item"], rows))

    md.append("\n## Misses, direct with-retry\n")
    rows = []
    for m in misses["direct"]:
        rows.append([m["id"], "unans" if m["unanswerable"] else m["complexity"], m["label"],
                     m["question"][:70].replace("|", "\\|")])
    md.append(md_table(["id", "bucket", "label", "question"], rows))

    (RESULTS_DIR / "stage5_experiments.md").write_text("\n".join(md) + "\n")

    print("\n".join(md[:60]))
    print(f"\nwrote {RESULTS_DIR / 'stage5_experiments.json'} and stage5_experiments.md")
    print(f"\ndirect misses ({len(misses['direct'])}):")
    for m in misses["direct"]:
        print(f"  {m['id']} [{m['label']}] {m['question'][:80]}")
        print(f"      gold: {(m['gold_sql'] or '')[:110]}")
        print(f"      pred: {(m['final_sql'] or '')[:110]}")


if __name__ == "__main__":
    main()
