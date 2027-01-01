"""Release 1.1 M1 research regression check (read-only on all Release 1 evidence).

Recomputes, from the frozen inputs and saved traces:
  - sha256 of the frozen eval set, stage-2/4/5 results and the four trace files
  - execution-accuracy metrics from the saved traces (stage 4, direct + plan)
  - schema-linker E1 (per-DB) and E2 (873-table union) metrics from scratch
and compares everything with the recorded values. Writes a NEW output file under
results/release1_1/ -- it never touches the Release 1 result files.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nl2sql.catalog import load_catalog, normalise  # noqa: E402
from nl2sql.evaldata import answerable_items, load_eval_set  # noqa: E402
from nl2sql.evaluator import Evaluator  # noqa: E402
from nl2sql.linker import (  # noqa: E402
    build_index, build_union_catalog, build_union_index, extract_tables, rank_tables, stem,
)


def main() -> int:
    out: dict = {"hashes": {}, "eval": {}, "linker": {}}
    files = [
        "data/eval/eval_set.json",
        "results/stage2_linking.json",
        "results/stage4_eval.json",
        "results/stage5_experiments.json",
        "results/traces/direct.jsonl",
        "results/traces/direct_retry.jsonl",
        "results/traces/plan.jsonl",
        "results/traces/plan_retry.jsonl",
    ]
    for f in files:
        out["hashes"][f] = hashlib.sha256((ROOT / f).read_bytes()).hexdigest()

    ev = load_eval_set()

    def load(policy_file: str) -> dict:
        d = {}
        for line in (ROOT / "results/traces" / policy_file).read_text().splitlines():
            if line.strip():
                t = json.loads(line)
                d[t["id"]] = t
        return d

    saved4 = json.loads((ROOT / "results/stage4_eval.json").read_text())
    for pol in ("direct", "plan"):
        base = load(f"{pol}.jsonl")
        retry = load(f"{pol}_retry.jsonl")
        merged = dict(base)
        merged.update(retry)
        strict = Evaluator(ev).evaluate(base, pol)["summary"]
        final = Evaluator(ev).evaluate(merged, pol)["summary"]
        out["eval"][pol] = {
            "strict_ex": strict["answerable"]["ex"],
            "with_retry_ex": final["answerable"]["ex"],
            "strict_refusal": strict["unanswerable"]["refusal_rate"],
            "with_retry_refusal": final["unanswerable"]["refusal_rate"],
            "n_missing": final["n_missing"],
            "matches_saved": (
                abs(strict["answerable"]["ex"] - saved4[pol]["strict"]["answerable"]["ex"]) < 1e-9
                and abs(final["answerable"]["ex"] - saved4[pol]["with_retry"]["answerable"]["ex"]) < 1e-9
                and abs(final["unanswerable"]["refusal_rate"] - saved4[pol]["with_retry"]["unanswerable"]["refusal_rate"]) < 1e-9
                and final["answerable_labels"] == saved4[pol]["with_retry"]["answerable_labels"]
            ),
        }

    saved2 = json.loads((ROOT / "results/stage2_linking.json").read_text())
    qs = answerable_items(ev)
    dbs = sorted({q["db_id"] for q in qs})
    cats = {db: load_catalog(db) for db in dbs}
    idxs = {db: build_index(cats[db]) for db in dbs}
    known = {db: {t["name"].lower(): t["name"] for t in cats[db]["tables"]} for db in dbs}
    gold = {q["id"]: extract_tables(q["gold_sql"], known[q["db_id"]]) for q in qs}

    for name, opts in [
        ("bm25", dict(use_values=False, use_names=False, fk_expansion=False)),
        ("full(+fk)", dict(use_values=True, use_names=True, fk_expansion=True)),
    ]:
        hits = 0
        for q in qs:
            rk = rank_tables(q["question"], cats[q["db_id"]], index=idxs[q["db_id"]], **opts)
            top3 = {t for t, _ in rk["ranking"][:3]}
            hits += 1 if gold[q["id"]] <= top3 else 0
        out["linker"][f"e1_{name}_full@3"] = round(hits / len(qs), 4)
        out["linker"][f"e1_{name}_saved"] = saved2["e1"][name]["full@3"]

    tj = json.loads((ROOT / "data/raw/spider/tables.json").read_text())
    union = build_union_catalog(tj, sep="::")
    uidx = build_union_index(union)
    SKIP = {"the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "is", "are",
            "was", "were", "be", "by", "with", "that", "this", "from", "as", "how", "many",
            "much", "what", "which", "who", "when", "where", "why", "do", "does", "did",
            "have", "has", "had", "there", "their", "all", "each", "every", "not", "no",
            "list", "show", "give", "find", "get", "tell", "please", "total", "count"}

    def tok(text: str) -> list[str]:
        return [stem(t) for t in re.findall(r"[A-Za-z0-9]+", text.lower())
                if len(t) > 1 and t not in SKIP]

    udocs = {t["name"]: normalise(t["_doc_name"].replace("_", " ")) for t in union["tables"]}
    hits = 0
    for q in qs:
        sc = uidx.scores(tok(q["question"]))
        qn = f" {normalise(q['question'])} "
        for tname, dn in udocs.items():
            if dn and f" {dn} " in qn:
                sc[tname] = sc.get(tname, 0.0) + 3.0
        ranking = [t for t, _ in sorted(sc.items(), key=lambda x: (-x[1], x[0]))]
        g = {f"{q['db_id']}::{t}" for t in gold[q["id"]]}
        hits += 1 if g <= set(ranking[:3]) else 0
    out["linker"]["e2_full@3"] = round(hits / len(qs), 4)
    out["linker"]["e2_saved"] = saved2["e2"]["metrics"]["full@3"]
    out["linker"]["e2_tables"] = len(union["tables"])

    out["all_match"] = (
        all(v["matches_saved"] for v in out["eval"].values())
        and out["linker"]["e1_bm25_full@3"] == out["linker"]["e1_bm25_saved"]
        and out["linker"]["e1_full(+fk)_full@3"] == out["linker"]["e1_full(+fk)_saved"]
        and out["linker"]["e2_full@3"] == out["linker"]["e2_saved"]
    )

    dest = ROOT / "results" / "release1_1"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "m1_research_regression.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))
    print("ALL_MATCH:", out["all_match"])
    return 0 if out["all_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
