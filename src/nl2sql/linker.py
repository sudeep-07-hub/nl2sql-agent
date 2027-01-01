"""Stage 2: schema linking (table-level).

Score every table in a catalog against the question with four signals:
  1. BM25 over the table document (table-name tokens + all column-name tokens)
  2. exact table-name phrase in the question
  3. value mentions from the stage-1 value dictionary (a literal like 'Fiat'
     points at every table that stores it)
  4. FK expansion: join neighbours of the top seeds get a discounted score, so
     a query needing a join pulls in both sides of the edge

Also: gold-table extraction from a gold SQL (for the recall@k evaluation) and
a thin union-catalog builder for the many-table stress test.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Any

from .catalog import _STOP, find_value_mentions, normalise, render_schema

# weights
W_VALUE = 2.0
W_NAME = 3.0
W_FK = 0.40
SEED_N = 2

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def ident_tokens(name: str) -> list[str]:
    """'Is_male' -> ['is','male']; 'SingerID' -> ['Singer','ID'] -> lower."""
    out: list[str] = []
    for part in re.split(r"[^A-Za-z0-9]+", name):
        if not part:
            continue
        out.extend(_CAMEL.split(part))
    return [t.lower() for t in out if t]


def stem(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def tokenize(text: str) -> list[str]:
    toks = re.findall(r"[A-Za-z0-9]+", text.lower())
    return [stem(t) for t in toks if len(t) > 1 and t not in _STOP]


class BM25Index:
    def __init__(self, docs: dict[str, list[str]], k1: float = 1.5, b: float = 0.75):
        self.N = max(1, len(docs))
        self.k1, self.b = k1, b
        self.doc_len = {d: max(1, len(t)) for d, t in docs.items()}
        self.avgdl = sum(self.doc_len.values()) / self.N
        self.postings: dict[str, list[tuple[str, int]]] = defaultdict(list)
        df: Counter = Counter()
        for d, toks in docs.items():
            tf = Counter(toks)
            df.update(tf.keys())
            for term, f in tf.items():
                self.postings[term].append((d, f))
        self.idf = {t: math.log(1 + (self.N - f + 0.5) / (f + 0.5))
                    for t, f in df.items()}

    def scores(self, query: list[str]) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for term in set(query):
            idf = self.idf.get(term)
            if idf is None:
                continue
            for d, f in self.postings.get(term, ()):
                denom = f + self.k1 * (1 - self.b + self.b * self.doc_len[d] / self.avgdl)
                out[d] += idf * f * (self.k1 + 1) / denom
        return dict(out)


def table_doc(table: dict) -> list[str]:
    """Tokens of a table document: table-name tokens + column-name tokens."""
    toks = tokenize(" ".join(ident_tokens(table["name"])))
    for c in table["columns"]:
        toks += tokenize(" ".join(ident_tokens(c["name"])))
    return toks


def build_index(catalog: dict) -> BM25Index:
    return BM25Index({t["name"]: table_doc(t) for t in catalog["tables"]})


def fk_neighbors(catalog: dict) -> dict[str, set[str]]:
    nb: dict[str, set[str]] = defaultdict(set)
    for e in catalog.get("join_graph", []):
        lt = e["left"].split(".")[0]
        rt = e["right"].split(".")[0]
        if lt != rt:
            nb[lt].add(rt)
            nb[rt].add(lt)
    return nb


def rank_tables(question: str, catalog: dict, *, index: BM25Index | None = None,
                use_values: bool = True, use_names: bool = True,
                fk_expansion: bool = True, seed_n: int = SEED_N) -> dict:
    """Return {'ranking': [(table, score)...], 'signals': {...}} (best first)."""
    if index is None:
        index = build_index(catalog)
    q_tokens = tokenize(question)
    sc = index.scores(q_tokens)
    signals: dict[str, dict] = {}

    def add(table: str, why: str, amount: float) -> None:
        sc[table] = sc.get(table, 0.0) + amount
        signals.setdefault(table, {})[why] = round(
            signals.get(table, {}).get(why, 0.0) + amount, 3)

    if use_values:
        seen: set[tuple[str, str]] = set()
        for m in find_value_mentions(question, catalog):
            key = (m["table"], m["column"])
            if key in seen:
                continue
            seen.add(key)
            add(m["table"], "value", W_VALUE)

    if use_names:
        qn = f" {normalise(question)} "
        for t in catalog["tables"]:
            tn = normalise(t["name"].replace("_", " "))
            if tn and f" {tn} " in qn:
                add(t["name"], "name", W_NAME)

    if fk_expansion:
        nb = fk_neighbors(catalog)
        seeds = [t for t, _ in sorted(sc.items(), key=lambda x: (-x[1], x[0]))
                 if sc.get(t, 0) > 0][:seed_n]
        for s in seeds:
            for n in nb.get(s, ()):
                if n not in sc or sc[n] <= 0:
                    add(n, f"fk:{s}", W_FK * sc.get(s, 0.0))

    ranking = sorted(sc.items(), key=lambda x: (-x[1], x[0]))
    return {"ranking": ranking, "signals": signals, "query_tokens": q_tokens}


FALLBACK_SCHEMA_BUDGET = 6000


def fallback_tables(catalog: dict, k: int = 3,
                    max_chars: int = FALLBACK_SCHEMA_BUDGET) -> list[str]:
    """Deterministic candidate set used ONLY when lexical linking found nothing.

    Ordering: FK degree (how connected the object is), then row count (known
    counts descending; unknown counts — e.g. restricted catalogs where row_count
    is None — last, never treated as a real count), then base tables before
    views, then name. At most `k` objects. The character budget is a HARD limit on
    the rendered schema (include_values=True, include_samples=False): a candidate
    whose inclusion would exceed `max_chars` is skipped (the next candidate may
    still be small enough); the schema is never truncated or malformed to fit. If
    no candidate fits the budget, [] is returned and the caller reports a
    controlled no-schema outcome. No relevance is invented: callers record that
    fallback was used.
    """
    tabs = {t["name"]: t for t in catalog.get("tables") or []}
    if not tabs:
        return []
    degree: Counter = Counter()
    for e in catalog.get("join_graph") or []:
        lt, rt = e["left"].split(".")[0], e["right"].split(".")[0]
        if lt in tabs and rt in tabs and lt != rt:
            degree[lt] += 1
            degree[rt] += 1
    def _count_key(t: dict) -> tuple[int, int]:
        rc = t.get("row_count")
        # Known counts first (largest first); unknown counts (None) share one
        # deterministic group after them and are never compared as numbers.
        return (0, -int(rc)) if rc is not None else (1, 0)

    ordered = sorted(tabs.values(), key=lambda t: (
        -degree.get(t["name"], 0),
        *_count_key(t),
        1 if t.get("type") == "view" else 0,
        t["name"],
    ))
    selected: list[str] = []
    for t in ordered:
        if len(selected) >= k:
            break
        trial = selected + [t["name"]]
        rendered = render_schema(catalog, tables=trial, include_values=True,
                                 include_samples=False)
        if len(rendered) <= max_chars:
            selected = trial
        # else: this candidate does not fit the hard budget -> skip it (a later,
        # smaller candidate may still fit); never emit an oversized schema.
    return selected


# --- gold tables from the gold SQL -------------------------------------------

KEYWORDS = {
    "where", "group", "order", "limit", "having", "union", "intersect", "except",
    "on", "using", "join", "inner", "left", "right", "full", "cross", "natural",
    "as", "by", "and", "or", "not", "select", "from", "distinct", "case", "when",
    "then", "else", "end", "between", "like", "in", "is", "null", "asc", "desc",
}


def extract_tables(sql: str, known: dict[str, str]) -> set[str]:
    """Tables referenced by a SQL string, restricted to `known` (lower -> canonical)."""
    toks = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[().,;]", sql)
    found: set[str] = set()
    i = 0
    while i < len(toks):
        if toks[i].lower() in ("from", "join"):
            j = i + 1
            while j < len(toks):
                if toks[j] == "(":
                    break  # subquery: its own FROM is picked up later in the scan
                name = toks[j].lower()
                if name in known:
                    found.add(known[name])
                    j += 1
                else:
                    break
                if j < len(toks) and toks[j] == ",":
                    j += 1
                    continue
                # optional alias, then stop this FROM list
                if (j < len(toks) and toks[j].lower() not in KEYWORDS
                        and toks[j] not in (",", ")", "(")):
                    j += 1
                break
            i = j
        else:
            i += 1
    return found


# --- union catalog for the many-table stress test ----------------------------

def build_union_catalog(tables_json: list[dict], sep: str = "::") -> dict:
    """One synthetic catalog holding every table of every Spider DB.

    Names are prefixed `<db_id>::<table>`; the BM25 document uses only the
    table name and column names (not the db prefix), so db_id cannot leak into
    retrieval. No stats, values or FK edges: only what tables.json gives.
    """
    tabs = []
    for t in tables_json:
        db = t["db_id"]
        for ti, tn in enumerate(t["table_names_original"]):
            if tn.lower().startswith("sqlite_"):
                continue
            cols = [{"name": c[1]} for c in t["column_names_original"]
                    if c[0] == ti and c[1] != "*"]
            tabs.append({"name": f"{db}{sep}{tn}", "columns": cols})
    # strip the prefix for scoring
    for t in tabs:
        t["_doc_name"] = t["name"].split(sep, 1)[1]
    return {"db_id": "_union", "tables": tabs, "join_graph": []}


def table_doc_union(table: dict) -> list[str]:
    toks = tokenize(" ".join(ident_tokens(table.get("_doc_name", table["name"]))))
    for c in table["columns"]:
        toks += tokenize(" ".join(ident_tokens(c["name"])))
    return toks


def build_union_index(union_catalog: dict) -> BM25Index:
    return BM25Index({t["name"]: table_doc_union(t) for t in union_catalog["tables"]})
