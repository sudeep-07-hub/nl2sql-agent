"""Application settings for Release 1, read from environment variables.

All values are configurable without editing source; defaults keep everything
on localhost and inside the repo's data directory.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ..config import DATA_DIR, MODEL, NUM_PREDICT, OLLAMA_URL, ROOT

APP_NAME = "NL2SQL — Local AI Database Analyst"
APP_VERSION = "1.0.0"

DEFAULT_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
]


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_roots() -> list[Path]:
    raw = os.environ.get("NL2SQL_DB_ROOTS", "")
    roots = [Path(p).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip()]
    return roots or [Path.home().resolve()]


@dataclass
class Settings:
    app_data_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("NL2SQL_APP_DATA", DATA_DIR / "app")))
    db_roots: list[Path] = field(default_factory=_env_roots)
    model: str = MODEL
    ollama_url: str = OLLAMA_URL
    num_predict: int = NUM_PREDICT
    max_rows: int = 2000
    timeout_s: float = 10.0
    policy: str = "direct"
    k_tables: int = 3
    max_repairs: int = 2
    max_question_chars: int = 2000
    history_limit: int = 200
    max_records: int = 300
    allowed_origins: list[str] = field(default_factory=lambda: list(DEFAULT_ORIGINS))
    frontend_dist: Path = field(default_factory=lambda: ROOT / "frontend" / "dist")
    # Full result rows are shown in the UI but not written to disk by default.
    persist_result_rows: bool = False
    # Access control (Release 1.1): per-database policy files live in policy_dir
    # (default <app_data>/policies). access_mode is the default for databases
    # that have no policy file: "unrestricted" (legacy compatibility) or
    # "restricted" (deny everything until a policy file allows objects).
    policy_dir: Path | None = field(
        default_factory=lambda: (Path(os.environ["NL2SQL_POLICY_DIR"])
                                 if os.environ.get("NL2SQL_POLICY_DIR") else None))
    access_mode: str = field(
        default_factory=lambda: os.environ.get("NL2SQL_ACCESS_MODE", "unrestricted"))

    def __post_init__(self) -> None:
        self.app_data_dir = Path(self.app_data_dir).expanduser().resolve()
        self.db_roots = [Path(p).expanduser().resolve() for p in self.db_roots]
        self.policy_dir = (Path(self.policy_dir).expanduser().resolve()
                           if self.policy_dir is not None
                           else self.app_data_dir / "policies")
        self.access_mode = (self.access_mode or "unrestricted").strip().lower()
        if self.access_mode not in ("unrestricted", "restricted"):
            raise ValueError(
                "NL2SQL_ACCESS_MODE must be 'unrestricted' or 'restricted'")


def load_settings() -> Settings:
    return Settings(
        model=os.environ.get("NL2SQL_MODEL", MODEL),
        ollama_url=os.environ.get("OLLAMA_URL", OLLAMA_URL),
        num_predict=_env_int("NL2SQL_NUM_PREDICT", NUM_PREDICT),
        max_rows=_env_int("NL2SQL_MAX_ROWS", 2000),
        timeout_s=_env_float("NL2SQL_QUERY_TIMEOUT_S", 10.0),
        policy=os.environ.get("NL2SQL_POLICY", "direct"),
        persist_result_rows=os.environ.get("NL2SQL_PERSIST_ROWS", "0") == "1",
    )
