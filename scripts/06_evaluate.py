#!/usr/bin/env python3
"""Stage 4: evaluate policy traces against the frozen eval set.

Reads results/traces/<policy>.jsonl. If results/traces/<policy>_retry.jsonl
exists (no_sql items retried with a larger reasoning budget) both the strict
and the with-retry summaries are reported.

Usage:
  python3 scripts/06_evaluate.py --policy direct [--policy plan] [--show-wrong N]
Writes results/stage4_eval_<policy>.json and results/stage4_eval.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2sql.config import RESULTS_DIR  # noqa: E402
from nl2sql.evaldata import load_eval_set  # noqa: E402
from nl2sql.evaluator import Evaluator, _pct  # noqa: E402


def load_traces(path: Path) -> dict[str, dict]:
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


def print_summary(s: dict, title: str = "") -> None:
    a, u = s["answerable"], s["unanswerable"]
    print(f"\n=== {title or 'policy: ' + s['policy']} ===")
    print(f"items: {s['n_items_expected']}  missing: {s['n_missing']}"
          + (f"  {s['missing_ids'][:10]}" if s["n_missing"] else ""))
    print(f"execution accuracy (answerable): {a['correct']}/{a['n']} = {_pct(a['ex'])}")
    print(f"refusal accuracy (unanswerable): {u['refused_correct']}/{u['n']} = {_pct(u['refusal_rate'])}")
    print(f"overall correct: {_pct(s['overall'])}")
    print("by complexity: " + "  ".join(
        f"{cx}={v['correct']}/{v['n']} ({_pct(v['acc'])})" for cx, v in s["by_complexity"].items()))
    print("answerable labels:", json.dumps(s["answerable_labels"], ensure_ascii=False))
    print("unanswerable labels:", json.dumps(s["unanswerable_labels"], ensure_ascii=False))
    print("failure causes:", json.dumps(s["failure_causes"], ensure_ascii=False))
    print("answer types:", json.dumps(s["answer_types"], ensure_ascii=False))
    print("repairs:", json.dumps(s["repairs"]))
    print("latency:", json.dumps(s["latency"]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", action="append", default=None,
                    help="repeatable; default direct")
    ap.add_argument("--show-wrong", type=int, default=0,
                    help="print N wrong items of the first policy (final traces)")
    args = ap.parse_args()
    policies = args.policy or ["direct"]
    ev = load_eval_set()
    combined = {}
    for pol in policies:
        traces = load_traces(RESULTS_DIR / "traces" / f"{pol}.jsonl")
        base = Evaluator(ev).evaluate(traces, pol)
        retry = load_traces(RESULTS_DIR / "traces" / f"{pol}_retry.jsonl")
        if retry:
            merged = dict(traces)
            merged.update(retry)
            final = Evaluator(ev).evaluate(merged, pol)
        else:
            final = base

        print_summary(base["summary"], f"policy: {pol} (strict, main budget)")
        if retry:
            print_summary(final["summary"], f"policy: {pol} (with {len(retry)}-item no_sql retry)")

        wrong = [j for j in final["judged"] if not j["correct"]][: args.show_wrong]
        for j in wrong:
            tr = (retry if (j["id"] in retry and not base["judged"]) else traces).get(j["id"], {})
            print(f"  WRONG {j['id']} [{j['label']}] {tr.get('question', '')[:90]}")
            print(f"        sql: {(tr.get('final_sql') or '')[:140]!r}  causes={j['causes']}")

        (RESULTS_DIR / f"stage4_eval_{pol}.json").write_text(json.dumps({
            "strict": base["summary"],
            "with_retry": final["summary"] if retry else None,
            "retry_n": len(retry),
            "judged": final["judged"],
        }, ensure_ascii=False, indent=1))
        combined[pol] = {"strict": base["summary"],
                         "with_retry": final["summary"] if retry else None,
                         "retry_n": len(retry)}
    (RESULTS_DIR / "stage4_eval.json").write_text(
        json.dumps(combined, ensure_ascii=False, indent=1))
    print(f"\nwrote {RESULTS_DIR / 'stage4_eval.json'}")


if __name__ == "__main__":
    main()
