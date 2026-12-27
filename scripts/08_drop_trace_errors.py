#!/usr/bin/env python3
"""Drop trace lines that carry a top-level 'error' (e.g. one HTTP timeout) so
the resume logic of 05_run_agent.py re-runs those ids.

Usage: python3 scripts/08_drop_trace_errors.py results/traces/direct_retry.jsonl ...
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def clean(path: Path) -> None:
    lines = [l for l in path.read_text().splitlines() if l.strip()]
    keep, removed = [], []
    for l in lines:
        try:
            t = json.loads(l)
        except json.JSONDecodeError:
            continue
        if t.get("error"):
            removed.append(t.get("id"))
        else:
            keep.append(l)
    path.write_text("\n".join(keep) + ("\n" if keep else ""))
    print(f"{path.name}: kept {len(keep)}, removed {len(removed)} error traces: {removed}")


if __name__ == "__main__":
    for p in sys.argv[1:]:
        clean(Path(p))
