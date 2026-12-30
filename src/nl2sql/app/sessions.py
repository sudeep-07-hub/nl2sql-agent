"""Conversation state for follow-up questions (Release 1, in-memory).

Per conversation_id we keep the turns (question, answer type, SQL that ran,
columns, row count). `context_text()` renders the last <= 2 successful SQL turns
into the prompt block the agent appends; the agent still re-links the schema,
re-prompts the model and re-executes for the new question — previous SQL is
context, never reused verbatim.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field

MAX_CONVERSATIONS = 500


@dataclass
class Turn:
    question: str
    answer: str
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    row_count: int | None = None
    created_utc: str = ""


class ConversationStore:
    def __init__(self, context_turns: int = 2, max_turns: int = 40):
        self.context_turns = context_turns
        self.max_turns = max_turns
        self._convs: OrderedDict[str, list[Turn]] = OrderedDict()
        self._lock = threading.Lock()

    def record(self, conversation_id: str, turn: Turn) -> None:
        with self._lock:
            turns = self._convs.setdefault(conversation_id, [])
            turns.append(turn)
            if len(turns) > self.max_turns:
                del turns[: len(turns) - self.max_turns]
            self._convs.move_to_end(conversation_id)
            while len(self._convs) > MAX_CONVERSATIONS:
                self._convs.popitem(last=False)

    def turns(self, conversation_id: str) -> list[Turn]:
        with self._lock:
            return list(self._convs.get(conversation_id, []))

    def reset(self, conversation_id: str) -> None:
        with self._lock:
            self._convs.pop(conversation_id, None)

    def context_text(self, conversation_id: str) -> str | None:
        with self._lock:
            turns = [t for t in self._convs.get(conversation_id, [])
                     if t.sql and t.answer == "sql"]
        turns = turns[-self.context_turns:]
        if not turns:
            return None
        blocks = []
        for i, t in enumerate(turns, 1):
            lines = [f"Turn {i} question: {t.question}", f"Turn {i} SQL: {t.sql}"]
            if t.columns:
                lines.append("Turn %d result columns: %s" % (i, ", ".join(map(str, t.columns[:20]))))
            if t.row_count is not None:
                lines.append(f"Turn {i} rows returned: {t.row_count}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)
