# backend/peldrun/memory/domain/suggested_scope.py
"""Classification result produced by the LLM extraction pipeline.

The LLM does NOT choose the final scope. It SUGGESTS one, plus
a confidence score, and the MemoryScopePolicy makes the actual
decision. This separation is deliberate: the LLM sees text,
the policy sees system rules (settings, chat opt-outs,
confidence thresholds).
"""

from __future__ import annotations

from enum import Enum


class SuggestedScope(str, Enum):
    """The LLM's classification proposal for a candidate."""

    PERSONAL = "personal"
    """Durable facts about the user as an individual."""

    PROJECT = "project"
    """Project-specific content."""

    CHAT = "chat"
    """Conversation-local context."""

    TRANSIENT = "transient"
    """Small talk; not saved."""


__all__ = ["SuggestedScope"]