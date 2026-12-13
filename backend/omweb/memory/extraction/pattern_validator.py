# backend/omweb/memory/extraction/pattern_validator.py
"""Deterministic pattern validation for PERSONAL scope candidates.

The LLM classifies; this validator CHECKS the classification
against deterministic regex patterns. If the LLM says
'personal' but the text contains strong project signals, the
validator overrides and downgrades.

Design invariant: this is a FALSE-POSITIVE filter. It NEVER
upgrades a non-personal candidate to personal. It only
downgrades false positives. This keeps the safety property
(never leak project content into user:default) without
preventing legitimate personal saves.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Pattern

from omweb.memory.extraction.contracts import MemoryCandidate
from peldrun.memory.domain.suggested_scope import SuggestedScope


logger = logging.getLogger(__name__)


_PERSONAL_PATTERNS: tuple[Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(I\s+am|I'm|my\s+name\s+is|call\s+me)\b",
        r"\b(I\s+love|I\s+like|I\s+hate|I\s+prefer|I\s+enjoy|I\s+dislike)\b",
        r"\b(I\s+always|I\s+usually|I\s+never|I\s+tend\s+to)\b",
        r"\b(my\s+favorite|my\s+preferred|my\s+style)\b",
        r"\b(I\s+work\s+as|I\s+live\s+in|I\s+speak|I'm\s+from)\b",
        r"\b(birthday|born|hometown|native\s+language)\b",
        r"\b(remember\s+that\s+I|note\s+that\s+I)\b",
    )
)


_PROJECT_PATTERNS: tuple[Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(the\s+project|this\s+project|our\s+app|the\s+system|the\s+codebase)\b",
        r"\b(we\s+use|we\s+chose|we\s+decided|we\s+need|we\s+require)\b",
        r"\b(database|API|endpoint|schema|deployment|migration)\b",
        r"\b(requirement|deadline|milestone|sprint|ticket)\b",
    )
)


_PROJECT_INTENT_PATTERNS: tuple[Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bI\s+(want|need|plan|intend|am\s+going)\s+to\s+(build|create|make|develop|deploy)\b",
        r"\bI'm\s+(building|creating|developing|implementing)\b",
    )
)


_ASSISTANT_VOICE_PATTERNS: tuple[Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^\s*(the\s+user|user\s+said|user\s+mentioned|user\s+asked)\b",
        r"^\s*(according\s+to\s+the\s+user)\b",
    )
)


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of pattern validation."""

    passed: bool
    """True if the candidate may proceed to personal scope."""

    downgrade_to: SuggestedScope | None
    """When passed=False and downgrade_to is set, the policy
    should use this scope instead of PERSONAL."""

    reason: str
    """Human-readable reason; stored in the audit log."""


class PatternValidator:
    """Validates PERSONAL candidates against deterministic patterns."""

    def validate(self, candidate: MemoryCandidate) -> ValidationResult:
        """Check whether a PERSONAL-classified candidate is safe."""
        if candidate.suggested_scope != SuggestedScope.PERSONAL:
            return ValidationResult(True, None, "not_personal")

        text = candidate.content.strip()
        if not text:
            return ValidationResult(
                False, SuggestedScope.TRANSIENT, "empty_content"
            )

        for p in _ASSISTANT_VOICE_PATTERNS:
            if p.search(text):
                return ValidationResult(
                    False, SuggestedScope.CHAT, "assistant_voice"
                )

        for p in _PROJECT_INTENT_PATTERNS:
            if p.search(text):
                return ValidationResult(
                    False, SuggestedScope.PROJECT, "project_intent"
                )

        has_personal = any(p.search(text) for p in _PERSONAL_PATTERNS)
        if not has_personal:
            return ValidationResult(
                False, SuggestedScope.CHAT, "no_personal_pattern"
            )

        has_project = any(p.search(text) for p in _PROJECT_PATTERNS)
        if has_project and len(text) > 80:
            return ValidationResult(
                False,
                SuggestedScope.PROJECT,
                "project_pattern_in_long_text",
            )

        return ValidationResult(True, None, "personal_validated")


__all__ = ["PatternValidator", "ValidationResult"]