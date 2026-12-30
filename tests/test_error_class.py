"""Error classification vocabulary for SQL attempts."""

from __future__ import annotations

import pytest

from nl2sql.app.error_class import classify_sql_error


@pytest.mark.parametrize("msg,expected", [
    (None, "none"),
    ("OperationalError: syntax error near FROM", "sql_syntax"),
    ("OperationalError: incomplete input", "sql_syntax"),
    ("OperationalError: no such table: foo", "missing_table"),
    ("OperationalError: no such column: nope", "missing_column"),
    ("OperationalError: misuse of aggregate: count()", "type_or_value"),
    ("OperationalError: datatype mismatch", "type_or_value"),
    ("OperationalError: interrupted", "timeout"),
    ("guardrail: forbidden keyword 'DELETE'", "permission"),
    ("DatabaseError: not authorized", "permission"),
    ("OperationalError: attempt to write a readonly database", "permission"),
    ("OperationalError: not supported", "unsupported"),
    ("OperationalError: something odd happened", "internal"),
])
def test_classify_sql_error(msg, expected):
    assert classify_sql_error(msg) == expected
