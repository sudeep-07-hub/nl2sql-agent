"""Stage 3: prompts for the two generation policies (direct SQL; plan -> SQL)."""

from __future__ import annotations

SYSTEM_DIRECT = """You are a SQLite expert. Write one correct SQLite query for the question using only the schema provided.

Rules:
- Use only the tables and columns listed in the schema. Never invent a table, a column or a value.
- SQLite dialect: LIMIT (not TOP); single-quoted string literals; quote identifiers that contain spaces or special characters with double quotes.
- If the question mentions a literal (a name, a status, a category, a year), match it to the stored values listed next to the column. Do not change the value: if the column lists 'complete', the literal is 'complete', not 'completed'.
- Respect the join conditions given in the RELATIONSHIPS section; do not join on columns that are not a listed foreign key or primary key unless the question demands it.
- If the question cannot be answered from this schema (a missing table, column, attribute or value), reply exactly: CANNOT_ANSWER
- Otherwise reply with ONE SQLite query inside a ```sql fence and nothing else. SELECT or WITH only; a single statement.
"""

SYSTEM_PLAN = """You are a SQLite query planner. Read the schema and the question, then output a JSON query plan and nothing else.

Return ONE JSON object with these keys:
{
  "answerable": true or false,
  "tables": ["table_name", ...],
  "columns": ["table.column", ...],
  "joins": [{"left": "table.column", "right": "table.column"}],
  "filters": [{"column": "table.column", "op": "=", "value": "literal from the column values"}],
  "group_by": ["table.column", ...],
  "aggregations": [{"fn": "COUNT|SUM|AVG|MIN|MAX", "column": "table.column or *"}],
  "order_by": [{"column": "table.column", "direction": "ASC|DESC"}],
  "limit": null
}

Rules:
- Use only tables and columns that appear in the schema. Copy their names exactly.
- Joins must come from the RELATIONSHIPS section.
- Filters on text columns must use a value listed for that column (keep the stored spelling).
- Use empty lists for unused keys; "limit" is null when no LIMIT is needed.
- If the question cannot be answered from this schema, return {"answerable": false, "reason": "..."}.
- Output the JSON object only: no prose, no markdown.
"""

SYSTEM_REPAIR = (
    "You are a SQLite expert. The query below failed when executed. Fix it using only the "
    "tables and columns of the schema. Reply with ONE corrected SQLite query inside a ```sql "
    "fence and nothing else, or reply exactly CANNOT_ANSWER if the schema cannot answer the "
    "question."
)


def build_user_sql(schema: str, question: str, plan_text: str | None = None,
                   conversation_context: str | None = None) -> str:
    parts = [f"### Database schema (SQLite)\n{schema}"]
    if conversation_context:
        parts.append(
            "### Conversation context (previous turns)\n"
            "If the new question refers to earlier results (\"those\", \"that\", "
            "\"only the ones\"), treat it as a follow-up to the last query below and "
            "adapt its SQL; otherwise ignore this block.\n\n" + conversation_context)
    parts.append(f"### Question\n{question}")
    if plan_text:
        parts.append(f"### Query plan (JSON)\n{plan_text}")
    parts.append("### SQL")
    return "\n\n".join(parts)


def build_user_plan(schema: str, question: str) -> str:
    return (f"### Database schema (SQLite)\n{schema}\n\n"
            f"### Question\n{question}\n\n### Query plan (JSON)")


def build_repair_user(error: str, previous_sql: str) -> str:
    return ("The query failed when executed.\n\n"
            f"### Previous query\n```sql\n{previous_sql}\n```\n\n"
            f"### SQLite error\n{error}\n\n"
            "Fix the query. Reply with the corrected SQLite query inside a ```sql fence, "
            "or CANNOT_ANSWER if the schema cannot answer the question.")
