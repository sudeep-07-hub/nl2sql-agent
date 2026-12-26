"""Central paths and run constants. One place to change them."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw" / "spider"
EVAL_DIR = DATA_DIR / "eval"
CATALOG_DIR = DATA_DIR / "catalog"
CACHE_DIR = DATA_DIR / "cache"
RESULTS_DIR = ROOT / "results"

EVAL_SET_PATH = EVAL_DIR / "eval_set.json"

# Ollama (local only)
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MODEL = os.environ.get("NL2SQL_MODEL", "qwen3:4b")

# Determinism
SEED = 42
TEMPERATURE = 0.0
NUM_CTX = 8192
NUM_PREDICT = 1536   # qwen3:4b spends tokens on reasoning before the answer

# Eval set
EVAL_PER_DB = 5          # 20 dev DBs x 5 = 100 answerable questions
N_UNANSWERABLE = 15
