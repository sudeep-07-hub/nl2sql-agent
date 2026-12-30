"""Product trace and history storage under <app_data>.

Separate from the benchmark evidence in results/: nothing here touches
results/, data/eval/ or the user's database. Result rows are NOT written to
disk by default (only metadata, SQL, attempts, timings, the 3-row preview is
dropped too); set NL2SQL_PERSIST_ROWS=1 to keep full rows in the trace JSON.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TraceStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.traces_dir = self.root / "traces"
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        self.history_path = self.root / "history.jsonl"
        self._lock = threading.Lock()

    def _trace_path(self, query_id: str) -> Path | None:
        if not _SAFE_ID.match(query_id or ""):
            return None
        return self.traces_dir / f"{query_id}.json"

    def write_trace(self, query_id: str, trace: dict) -> Path | None:
        p = self._trace_path(query_id)
        if p is None:
            return None
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(trace, ensure_ascii=False, indent=1))
        tmp.replace(p)
        return p

    def read_trace(self, query_id: str) -> dict | None:
        p = self._trace_path(query_id)
        if p is None or not p.exists():
            return None
        try:
            return json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            return None

    def append_history(self, entry: dict) -> None:
        with self._lock:
            with self.history_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def list_history(self, limit: int = 100) -> list[dict]:
        with self._lock:
            if not self.history_path.exists():
                return []
            lines = self.history_path.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines[-limit:]:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        out.reverse()
        return out

    def clear(self) -> dict:
        with self._lock:
            removed = 0
            for p in self.traces_dir.glob("*.json"):
                try:
                    p.unlink()
                    removed += 1
                except OSError:
                    pass
            history_cleared = False
            if self.history_path.exists():
                try:
                    self.history_path.unlink()
                    history_cleared = True
                except OSError:
                    pass
        return {"removed_traces": removed, "history_cleared": history_cleared}
