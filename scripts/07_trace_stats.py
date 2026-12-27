#!/usr/bin/env python3
"""Diagnostic: per-trace-file answer types and why empty answers happened."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def stats(path: Path) -> None:
    rows = []
    for line in path.read_text().splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    if not rows:
        return
    print(f"\n== {path.name}: {len(rows)} traces")
    print("   answers:", dict(Counter(r.get("answer") for r in rows).most_common()))
    errs = [r["id"] for r in rows if r.get("error")]
    if errs:
        print("   trace errors:", len(errs), errs[:10])
        for r in rows:
            if r.get("error"):
                print("     ", r["id"], str(r["error"])[:200])
                break
    # first LLM call per trace: stage + done_reason + empty content
    first = []
    for r in rows:
        llm = r.get("llm") or []
        if llm:
            first.append((llm[0].get("stage"), llm[0].get("done_reason")))
    print("   first call (stage, done_reason):", dict(Counter(first).most_common(8)))
    plan_un = [r for r in rows if r.get("answer") == "plan_unparseable"]
    if plan_un:
        reasons = Counter()
        empty_raw = 0
        for r in plan_un:
            llm = (r.get("llm") or [{}])[0]
            reasons[(llm.get("stage"), llm.get("done_reason"))] += 1
            if not (r.get("plan_raw") or "").strip():
                empty_raw += 1
        print("   plan_unparseable: first-call causes", dict(reasons.most_common(5)),
              f"| empty plan_raw: {empty_raw}/{len(plan_un)}")
        ex = plan_un[0]
        print("     example:", ex["id"], "plan_raw[:200]=", repr((ex.get("plan_raw") or "")[:200]))
    nos = [r for r in rows if r.get("answer") == "no_sql"]
    if nos:
        print("   no_sql items:", len(nos),
              "| done_reason:", dict(Counter(((r.get("llm") or [{}])[-1].get("done_reason")) for r in nos)))
    walls = sorted(r.get("wall_s", 0) for r in rows)
    if walls:
        print(f"   wall_s: median={walls[len(walls) // 2]:.0f} max={walls[-1]:.0f}")


def main() -> None:
    d = ROOT / "results" / "traces"
    files = sys.argv[1:] or sorted(p.name for p in d.glob("*.jsonl"))
    for f in files:
        stats(d / f)


if __name__ == "__main__":
    main()
