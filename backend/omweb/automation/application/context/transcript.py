# backend/omweb/automation/application/context/transcript.py

"""Pure helper that formats conversation history into a bounded transcript.

Keeps the NEWEST messages within the character budget, drops the
oldest, and flattens newlines inside each message so a user message
cannot forge a fake ``Assistant:`` line.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from omweb.automation.ports.conversation_history import HistoryMessage


@dataclass(frozen=True, slots=True)
class Transcript:
    text: str
    included: int
    dropped: int


def _clip(text: str, limit: int) -> str:
    flat = " ".join(text.split())          # no newlines: blocks line forgery
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def format_transcript(
    messages: Sequence[HistoryMessage],
    *,
    max_chars: int = 6000,
    per_message_chars: int = 1200,
    user_label: str = "User",
    assistant_label: str = "Assistant",
) -> Transcript:
    lines: list[str] = []
    used = 0
    for m in reversed(messages):            # newest first
        label = user_label if m.role == "user" else assistant_label
        stamp = m.created_at[:16].replace("T", " ")
        line = f"[{stamp}] {label}: {_clip(m.text, per_message_chars)}"[:max_chars]
        cost = len(line) + 1
        if lines and used + cost > max_chars:
            break
        lines.append(line)
        used += cost
    lines.reverse()                         # back to oldest first
    return Transcript(
        text="\n".join(lines),
        included=len(lines),
        dropped=len(messages) - len(lines),
    )


__all__ = ["Transcript", "format_transcript"]
