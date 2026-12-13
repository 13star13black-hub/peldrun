# backend/peldrun/memory/policies/scope_policy.py
"""
PELDRUN Memory Platform - Scope Policy (Application Layer).

The single, tested entry point every APPLICATION-layer consumer
(``MemoryService``, deletion coordinator, API routers) uses to
decide "where does a read go?" and "where does a write go?".

Why this module exists
----------------------

The pure-domain functions in ``peldrun.memory.domain.scope`` are
correct in isolation:

  * ``resolve_scope``         -- answers "what is THIS context?"
  * ``resolve_scope_refs``    -- answers "which scopes can this
                                 context read from?"
  * ``normalize_project_id``  -- collapses "default_project" to None

But two security-relevant contracts must be enforced ABOVE those
functions:

  1. Per-turn retrieval MUST use ``mode="context"`` so a project
     chat NEVER reads its own ``chat:`` scope. The domain function
     supports ``mode="all"`` for admin/diagnostics, and it is too
     easy for a caller to accidentally pass it.

  2. A WRITE never targets ``user:default`` implicitly -- user-scope
     entries are written only through an explicit save / promotion
     path, and never inferred from a chat context.

``MemoryScopePolicy`` centralizes those two contracts and exposes
two methods that every caller should use instead of the underlying
domain functions:

  * ``resolve_write_scope``   -- the ONE scope a write goes to.
  * ``resolve_read_scopes``   -- the tuple of scopes a read covers,
                                  already ordered by precedence.

Plus two convenience helpers used by the write pipeline:

  * ``explicit_user_scope``   -- the user-scope ref for an explicit
                                  save, never derived implicitly.

Design invariants
-----------------

1. **Thin wrapper, no hidden behaviour.**
   Every method delegates to the domain functions. The policy
   adds validation, mode enforcement, and typed return values
   (``MemoryScopeRef`` instead of raw strings), but never
   re-implements the resolution rules. If the domain rules change,
   the policy follows automatically.

2. **Fail-closed by default.**
   ``resolve_read_scopes`` hard-codes ``mode="context"``. Admin
   callers that need the union must use ``resolve_scope_refs``
   directly (from the API layer where the authorization check
   is explicit), NOT this method. This prevents accidental
   escalation via a stray ``mode="all"``.

3. **Write scope is never USER.**
   ``resolve_write_scope`` returns PROJECT or CHAT only. USER
   scope is a cross-cutting READ scope, not a write target of
   the extraction/chat pipeline. Explicit USER writes go through
   ``explicit_user_scope`` and require the caller to have
   confirmed the intent (the "Save to memory" button, the
   promotion endpoint, etc.).

4. **Typed return values.**
   ``resolve_read_scopes`` returns ``Tuple[MemoryScopeRef, ...]``
   (not raw strings). This catches type errors at the boundary
   and lets downstream code use the refs as immutable, hashable
   values -- which the deletion coordinator and the audit log
   both rely on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

from peldrun.memory.domain.enums import MemoryScope
from peldrun.memory.domain.scope import (
    MemoryScopeRef,
    normalize_project_id,
    resolve_scope,
    resolve_scope_refs,
)


# ---------------------------------------------------------------------------
# ScopeResolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScopeResolution:
    """The complete scope decision for one request.

    Bundles together the TWO decisions the application layer needs:

      * ``write_scope`` -- where a write from THIS context goes.
        PROJECT for a project chat, CHAT for a standalone chat,
        NEVER USER.
      * ``read_scopes`` -- which scopes a read from THIS context
        covers, ordered by ``MemoryScope.precedence`` descending
        (USER first when included, then PROJECT or CHAT).

    The two are deliberately separate fields: a project chat
    WRITES to ``project:proj_A`` and READS from
    ``("user:default", "project:proj_A")`` -- the write target is
    a member of the read set, but the read set may include USER
    scope that the write never touches.
    """

    write_scope: MemoryScopeRef
    """Where a write from this context goes. PROJECT or CHAT."""

    read_scopes: Tuple[MemoryScopeRef, ...]
    """Which scopes a read from this context covers, ordered by
    ``MemoryScope.precedence`` descending. May be empty ONLY when
    the context had no chat_id, no project_id, and
    ``include_user=False`` -- an invalid combination that callers
    should not produce."""


# ---------------------------------------------------------------------------
# MemoryScopePolicy
# ---------------------------------------------------------------------------


class MemoryScopePolicy:
    """Centralized policy for scope resolution.

    Instantiate once (the class is stateless and thread-safe) and
    inject it into ``MemoryService``, the deletion coordinator, and
    the API routers. See the module docstring for the rationale.
    """

    # ------------------------------------------------------------------
    # Write scope
    # ------------------------------------------------------------------

    def resolve_write_scope(
        self,
        *,
        chat_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> MemoryScopeRef:
        """Resolve the SINGLE scope a write from this context goes to.

        Rules
        -----
          * If ``project_id`` is a real project (after normalizing
            ``"default_project"`` to None): ``(PROJECT, project_id)``.
          * Otherwise, if ``chat_id`` is non-empty:
            ``(CHAT, chat_id)``.
          * Otherwise: raises ``ValueError`` -- a caller with
            neither a chat nor a project has no valid write target.

        The return value is NEVER ``(USER, ...)``. User-scope writes
        must go through ``explicit_user_scope`` and require an
        explicit user action. Deriving USER implicitly from a chat
        is precisely the bug this class exists to prevent.

        Raises
        ------
        ValueError
            When neither ``chat_id`` nor ``project_id`` produces a
            valid scope id.
        """
        return resolve_scope(
            chat_id=chat_id,
            project_id=project_id,
        )

    # ------------------------------------------------------------------
    # Read scopes
    # ------------------------------------------------------------------

    def resolve_read_scopes(
        self,
        *,
        chat_id: Optional[str] = None,
        project_id: Optional[str] = None,
        user_id: Optional[str] = None,
        include_user: bool = True,
    ) -> Tuple[MemoryScopeRef, ...]:
        """Resolve the tuple of scopes a read from this context covers.

        Enforces ``mode="context"`` (the fail-closed default): a
        project chat reads ``(USER?, PROJECT)`` and NEVER its own
        ``chat:`` scope. A standalone chat reads ``(USER?, CHAT)``.
        USER scope is included by default and skipped when the
        caller passes ``include_user=False`` (the ``isolated``
        project mode).

        Returns
        -------
        Tuple[MemoryScopeRef, ...]
            Ordered by ``MemoryScope.precedence`` descending. Two
            refs are never duplicated. Empty only when the caller
            passed no context IDs and ``include_user=False`` --
            a programming error the caller should not produce.

        Raises
        ------
        ValueError
            When any input id is malformed (contains ``:``, control
            chars, exceeds the length cap). The error message names
            the offending parameter.
        """
        refs_as_strings = resolve_scope_refs(
            chat_id=chat_id,
            project_id=project_id,
            user_id=user_id,
            include_user=include_user,
            mode="context",
        )
        return tuple(
            MemoryScopeRef.from_string(s) for s in refs_as_strings
        )

    # ------------------------------------------------------------------
    # Full context resolution (read + write)
    # ------------------------------------------------------------------

    def resolve_context(
        self,
        *,
        chat_id: str,
        project_id: Optional[str] = None,
        user_id: Optional[str] = None,
        include_user: bool = True,
    ) -> ScopeResolution:
        """Resolve BOTH the write scope and the read scopes at once.

        Convenience for callers that need both (the write pipeline
        and the deletion coordinator are the two main ones). The
        single call guarantees that the write scope is always a
        member of the read scopes -- a check the caller would
        otherwise have to perform.

        Parameters
        ----------
        chat_id
            Required, even for a project chat: the caller always
            has a current chat context. A project chat's chat_id
            is used only by ``resolve_write_scope`` when no
            project is present; the read scopes never include it.
        project_id
            Optional project. When present (after normalization),
            the write scope is PROJECT and the read scopes exclude
            CHAT.
        user_id
            Optional explicit user id. Defaults to the single-user
            fallback ``"default"`` in the underlying resolver.
        include_user
            Whether USER scope participates in the read set. Pass
            ``False`` for an isolated project.

        Returns
        -------
        ScopeResolution
            The bundle of write + read decisions.
        """
        read_scopes = self.resolve_read_scopes(
            chat_id=chat_id,
            project_id=project_id,
            user_id=user_id,
            include_user=include_user,
        )
        write_scope = self.resolve_write_scope(
            chat_id=chat_id,
            project_id=project_id,
        )
        return ScopeResolution(
            write_scope=write_scope,
            read_scopes=read_scopes,
        )

    # ------------------------------------------------------------------
    # Explicit user scope
    # ------------------------------------------------------------------

    def explicit_user_scope(
        self,
        user_id: Optional[str] = None,
    ) -> MemoryScopeRef:
        """Return the USER scope ref for an EXPLICIT user-scope write.

        This is the ONLY sanctioned way to produce a
        ``(USER, ...)`` scope reference for a write. Callers must
        have confirmed the intent through a user-facing action:
        the "Save to memory" button, the promotion endpoint, the
        explicit ``memory_save`` tool invocation with
        ``target="user"``.

        Passing ``None`` (or whitespace) falls back to
        ``"default"`` -- matching ``resolve_scope_refs``'s
        single-user behaviour, so a "Save to memory" button on a
        single-user deployment produces the same ``user:default``
        the read path already looks for.

        Raises
        ------
        ValueError
            When ``user_id`` contains a ``:`` separator, control
            characters, or exceeds the length cap. Uses
            ``MemoryScopeRef``'s field validator, so the rules are
            identical to every other scope-id validation.
        """
        uid = (user_id or "").strip() or "default"
        return MemoryScopeRef(
            scope_type=MemoryScope.USER,
            scope_id=uid,
        )

    # ------------------------------------------------------------------
    # Convenience: normalize (delegate, so callers do not import the
    # domain function directly)
    # ------------------------------------------------------------------

    @staticmethod
    def normalize_project_id(
        project_id: Optional[str],
    ) -> Optional[str]:
        """Normalize a raw project id, collapsing the sentinel to None.

        Thin pass-through to ``domain.scope.normalize_project_id``
        so callers that hold only a ``MemoryScopePolicy`` reference
        do not have to import the domain function directly. The
        rules are identical -- there is no second normalization
        implementation to drift.
        """
        return normalize_project_id(project_id)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


__all__ = [
    "MemoryScopePolicy",
    "ScopeResolution",
]
