"""Research regression protection: frozen data + recorded benchmark evidence.

These guard the evaluation-oriented system against accidental changes while the
product layer is added: eval set bytes, recorded metrics, catalog builder output
and the old agent call signature.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from conftest import FakeLLM, sql_reply

ROOT = Path(__file__).resolve().parents[1]
EVAL_SHA256 = "7260be837bab4094d1081c0c4e81793982cc2d3d0aef1787dfee44be45ef8b8c"


def test_frozen_eval_set_unchanged():
    p = ROOT / "data/eval/eval_set.json"
    assert hashlib.sha256(p.read_bytes()).hexdigest() == EVAL_SHA256
    d = json.loads(p.read_text())
    assert d["meta"]["n_answerable"] == 100
    assert d["meta"]["n_unanswerable"] == 15
    assert len(d["items"]) == 115


def test_saved_benchmark_metrics_unchanged():
    s2 = json.loads((ROOT / "results/stage2_linking.json").read_text())
    assert s2["e1"]["bm25"]["full@3"] == 0.93
    assert s2["e1"]["bm25+value+name"]["full@3"] == 0.97
    assert s2["e1"]["full(+fk)"]["full@3"] == 1.0
    assert s2["e2"]["metrics"]["full@3"] == 0.79
    assert s2["meta"]["union_tables"] == 873

    s4 = json.loads((ROOT / "results/stage4_eval.json").read_text())
    assert s4["direct"]["strict"]["answerable"]["ex"] == 0.46
    assert s4["direct"]["with_retry"]["answerable"]["ex"] == 0.83
    assert s4["plan"]["with_retry"]["answerable"]["ex"] == 0.64
    assert s4["direct"]["with_retry"]["unanswerable"]["refusal_rate"] == 0.9333


def test_benchmark_trace_counts_unchanged():
    traces = ROOT / "results/traces"
    counts = {p.name: sum(1 for l in p.read_text().splitlines() if l.strip())
              for p in sorted(traces.glob("*.jsonl"))}
    assert counts == {"direct.jsonl": 115, "direct_retry.jsonl": 51,
                      "plan.jsonl": 115, "plan_retry.jsonl": 87}


def test_spider_catalog_builder_unchanged():
    from nl2sql.catalog import build_catalog
    cat = build_catalog("concert_singer")
    saved = json.loads((ROOT / "data/catalog/concert_singer.json").read_text())
    assert cat == saved


def test_research_agent_old_call_signature_still_works():
    from nl2sql.agent import Agent
    from nl2sql.executor import GuardedExecutor

    tr = Agent(client=FakeLLM([sql_reply("SELECT count(*) FROM singer")]),
               executor=GuardedExecutor(max_rows=50, timeout_s=2.0)).run(
        {"id": "reg-1", "db_id": "concert_singer",
         "question": "How many singers are there?"},
        policy="direct")
    assert tr["answer"] == "sql"
    assert tr["row_count"] == 1
    assert "result_rows" not in tr  # capture_rows defaults off -> old trace shape
    assert "singer" in tr["linked_tables"]
