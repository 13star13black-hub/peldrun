# backend/omweb/memory/policies/scope_policy.py
"""Single source of truth for read/write scope decisions.

This module is the ONLY place that decides:
- which scope a write goes to,
- which scopes a read pulls from.

Every consumer (trigger_router, memory_service, memory_crud,
memory_bridge) calls into this policy. No consumer re-implements
the decision logic.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from omweb.memory.extraction.contracts import MemoryCandidate
from omweb.memory.extraction.pattern_validator import (
    PatternValidator,
    ValidationResult,
)
from peldrun.memory.domain.enums import MemoryScope, MemorySourceType
from peldrun.memory.domain.scope import (
    MemoryScopeRef,
    resolve_scope,
    resolve_scope_refs,
)
from peldrun.memory.domain.suggested_scope import SuggestedScope


logger = logging.getLogger(__name__)


_DEFAULT_PROJECT_SENTINEL = "default_project"


@dataclass(frozen=True)
class PolicySettings:
    """Subset of MemorySettings that the policy reads."""

    allow_auto_personal_memory: bool = True
    personal_confidence_threshold: float = 0.85
    personal_extraction_pattern_check: bool = True
    # Mirrors ``MemorySettings.user_scope_in_projects``: a STRING
    # ("inherit" | "isolated"), not a bool. Earlier this field was
    # typed as ``bool = True``, which silently treated the string
    # "isolated" as truthy and forced user-scope inclusion in every
    # project read -- defeating the isolation setting entirely.
    # Any caller constructing PolicySettings MUST map
    # ``MemorySettings.user_scope_in_projects`` verbatim (no bool
    # conversion), and ``resolve_read_scopes`` below does the string
    # comparison.
    user_scope_in_projects: str = "isolated"


@dataclass(frozen=True)
class WriteDecision:
    """Where a candidate should be written."""

    scope: Optional[MemoryScopeRef]
    """None means DO NOT save (transient, rejected, etc.)."""

    source_type: MemorySourceType
    """Provenance source_type for the resulting MemoryEntry."""

    metadata: dict
    """Metadata to persist in classification_metadata_json."""

    reason: str
    """Human-readable justification (audit log)."""


class MemoryScopePolicy:
    """Owns read/write scope decisions."""

    def __init__(
        self,
        settings: PolicySettings,
        pattern_validator: Optional[PatternValidator] = None,
    ) -> None:
        self._settings = settings
        self._pattern_validator = pattern_validator or PatternValidator()

    # ──────────────────────────────────────────────────────────
    # WRITE: simple context decision (no classification)
    # ──────────────────────────────────────────────────────────

    def resolve_write_scope(
        self,
        *,
        chat_id: str,
        project_id: Optional[str],
    ) -> MemoryScopeRef:
        """Determine the write scope for a plain context write."""
        ref = resolve_scope(chat_id=chat_id, project_id=project_id)

        if ref.scope_type not in (MemoryScope.CHAT, MemoryScope.PROJECT):
            raise ValueError(
                f"resolve_write_scope must return CHAT or PROJECT; "
                f"got {ref.scope_type!r} for chat={chat_id!r}, "
                f"project={project_id!r}"
            )

        return ref

    # ──────────────────────────────────────────────────────────
    # WRITE: classification-based decision
    # ──────────────────────────────────────────────────────────

    def decide_write_scope(
        self,
        *,
        candidate: MemoryCandidate,
        chat_id: str,
        project_id: Optional[str],
        chat_opt_out_personal: bool = False,
    ) -> WriteDecision:
        """Full write decision including classification."""
        suggested = candidate.suggested_scope

        if suggested == SuggestedScope.TRANSIENT:
            return WriteDecision(
                scope=None,
                source_type=MemorySourceType.EXTRACTION,
                metadata={"reason": "transient"},
                reason="transient_not_saved",
            )

        if suggested == SuggestedScope.CHAT:
            return self._chat_decision(chat_id, suggested)

        if suggested == SuggestedScope.PROJECT:
            return self._project_decision(project_id, suggested)

        return self._personal_decision(
            candidate=candidate,
            chat_id=chat_id,
            project_id=project_id,
            chat_opt_out_personal=chat_opt_out_personal,
        )

    # ──────────────────────────────────────────────────────────
    # READ: scopes to query
    # ──────────────────────────────────────────────────────────

    def resolve_read_scopes(
        self,
        *,
        chat_id: Optional[str],
        project_id: Optional[str],
        user_id: Optional[str] = None,
        include_user: Optional[bool] = None,
    ) -> list[MemoryScopeRef]:
        """Determine the scopes a read should query."""
        if include_user is None:
            if project_id and project_id != _DEFAULT_PROJECT_SENTINEL:
                # STRING comparison, not bool coercion. The field is
                # "inherit" | "isolated"; only "isolated" excludes
                # user scope. The previous version assigned the raw
                # string to a bool variable, which is truthy for
                # BOTH values -- the classic silent-logic bug.
                include_user = (
                    self._settings.user_scope_in_projects != "isolated"
                )
            else:
                include_user = True

        return resolve_scope_refs(
            chat_id=chat_id,
            project_id=project_id,
            user_id=user_id,
            include_user=include_user,
            mode="context",
        )

    # ──────────────────────────────────────────────────────────
    # Internal: per-scope decisions
    # ──────────────────────────────────────────────────────────

    def _chat_decision(
        self,
        chat_id: str,
        suggested: SuggestedScope,
    ) -> WriteDecision:
        return WriteDecision(
            scope=MemoryScopeRef(
                scope_type=MemoryScope.CHAT,
                scope_id=chat_id,
            ),
            source_type=MemorySourceType.EXTRACTION,
            metadata={"suggested_scope": suggested.value},
            reason="chat_scope",
        )

    def _project_decision(
        self,
        project_id: Optional[str],
        suggested: SuggestedScope,
    ) -> WriteDecision:
        if not project_id or project_id == _DEFAULT_PROJECT_SENTINEL:
            return WriteDecision(
                scope=None,
                source_type=MemorySourceType.EXTRACTION,
                metadata={
                    "suggested_scope": suggested.value,
                    "reason": "no_real_project",
                },
                reason="project_scope_unavailable",
            )

        return WriteDecision(
            scope=MemoryScopeRef(
                scope_type=MemoryScope.PROJECT,
                scope_id=project_id,
            ),
            source_type=MemorySourceType.EXTRACTION,
            metadata={"suggested_scope": suggested.value},
            reason="project_scope",
        )

    def _personal_decision(
        self,
        *,
        candidate: MemoryCandidate,
        chat_id: str,
        project_id: Optional[str],
        chat_opt_out_personal: bool,
    ) -> WriteDecision:
        """The 5-gate check for PERSONAL scope.

        Gate 0 (new): inside a project, NEVER auto-promote.
        --------------------------------------------------
        A project is an ISOLATION boundary. Whatever the LLM
        classifies as "about the user" while the conversation
        happens inside a project is PROJECT-SPECIFIC context --
        a fact learned in project A must not surface in project
        B just because the extractor happened to tag it as
        PERSONAL.

        The right fix therefore sits ABOVE the
        ``allow_auto_personal_memory`` flag, not inside it. That
        flag remains the operator-facing switch for the
        STANDALONE-CHAT case (where cross-project promotion is
        exactly what the user wants), and stays at its
        permissive default. The check below enforces the
        project boundary unconditionally.

        Consequence: with this gate in place, the single-user
        default is:
          * ``allow_auto_personal_memory = True``       (default)
          * standalone chat -> auto-promote works
          * project chat    -> NEVER auto-promotes
        """

        # ---- Gate 0: project isolation ------------------------
        # Detect "inside a real project" via ``normalize_project_id``
        # semantics: ``None``, empty string, and the legacy
        # ``"default_project"`` sentinel all mean "no real project".
        # Only a real project id triggers the isolation gate.
        if project_id is not None:
            normalized_pid = project_id.strip()
            if normalized_pid and normalized_pid != _DEFAULT_PROJECT_SENTINEL:
                return self._fallback_to_context(
                    chat_id, project_id,
                    reason="project_context_never_auto_personal",
                )

        # ---- Gate 1: operator-level permission -----------------
        if not self._settings.allow_auto_personal_memory:
            return self._fallback_to_context(
                chat_id, project_id,
                reason="auto_personal_disabled",
            )

        if chat_opt_out_personal:
            return self._fallback_to_context(
                chat_id, project_id,
                reason="chat_opted_out_personal",
            )

        if candidate.scope_confidence < (
            self._settings.personal_confidence_threshold
        ):
            logger.info(
                "Personal candidate rejected: confidence %.3f < %.3f",
                candidate.scope_confidence,
                self._settings.personal_confidence_threshold,
            )
            return self._fallback_to_context(
                chat_id, project_id,
                reason=(
                    f"below_confidence_threshold_"
                    f"({candidate.scope_confidence:.2f})"
                ),
            )

        if self._settings.personal_extraction_pattern_check:
            validation: ValidationResult = (
                self._pattern_validator.validate(candidate)
            )
            if not validation.passed:
                logger.info(
                    "Personal candidate downgraded: %s",
                    validation.reason,
                )
                downgrade = validation.downgrade_to or SuggestedScope.CHAT
                if downgrade == SuggestedScope.PROJECT:
                    return self._project_decision(
                        project_id, downgrade,
                    )
                return self._chat_decision(chat_id, downgrade)

        return WriteDecision(
            scope=MemoryScopeRef(
                scope_type=MemoryScope.USER,
                scope_id="default",
            ),
            source_type=MemorySourceType.EXTRACTION_INFERRED_USER,
            metadata={
                "suggested_scope": "personal",
                "scope_confidence": candidate.scope_confidence,
                "is_about_user": candidate.is_about_user,
                "pattern_validated": True,
                "auto_saved": True,
                "reasoning": candidate.reasoning[:500],
            },
            reason="personal_auto_inferred",
        )

    def _fallback_to_context(
        self,
        chat_id: str,
        project_id: Optional[str],
        *,
        reason: str,
    ) -> WriteDecision:
        """Personal rejected -> fall back to context scope."""
        base = self.resolve_write_scope(
            chat_id=chat_id,
            project_id=project_id,
        )
        return WriteDecision(
            scope=base,
            source_type=MemorySourceType.EXTRACTION,
            metadata={
                "suggested_scope": "personal",
                "fallback_reason": reason,
            },
            reason=f"fallback_to_{base.scope_type.value}",
        )


__all__ = [
    "MemoryScopePolicy",
    "PolicySettings",
    "WriteDecision",
]