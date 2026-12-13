# backend/peldrun/memory/policies/tests/test_scope_policy.py
"""
Acceptance tests for ``MemoryScopePolicy``.

These tests are the EXECUTABLE SPECIFICATION of the scope-isolation
fix. Every test corresponds to one behaviour that MUST hold after
the chat-isolation refactor:

  1. Standalone-chat writes go to ``chat:<id>`` -- never
     ``user:default`` (the core bug).
  2. Project-chat writes go to ``project:<id>``.
  3. Project-chat READS never include the chat's own ``chat:``
     scope (the retrieval leak).
  4. Standalone-chat reads include ``user:default`` (or the
     explicit user id) and its own ``chat:`` scope, nothing else.
  5. USER writes only happen through ``explicit_user_scope``.
"""

from __future__ import annotations

import pytest

from peldrun.memory.domain.enums import MemoryScope
from peldrun.memory.domain.scope import MemoryScopeRef
from peldrun.memory.policies.scope_policy import (
    MemoryScopePolicy,
    ScopeResolution,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def policy() -> MemoryScopePolicy:
    """A fresh, stateless policy instance per test."""
    return MemoryScopePolicy()


# ---------------------------------------------------------------------------
# Write scope -- standalone chat (the core bug)
# ---------------------------------------------------------------------------


def test_standalone_chat_write_targets_chat_scope(policy):
    """A standalone chat MUST write to chat:<id>, never user:default."""
    ref = policy.resolve_write_scope(chat_id="abc", project_id=None)
    assert ref.scope_type is MemoryScope.CHAT
    assert ref.scope_id == "abc"


def test_standalone_chat_with_default_project_sentinel_targets_chat(policy):
    """'default_project' is not a real project; chat scope wins."""
    ref = policy.resolve_write_scope(
        chat_id="abc", project_id="default_project"
    )
    assert ref.scope_type is MemoryScope.CHAT
    assert ref.scope_id == "abc"


def test_standalone_chat_with_empty_project_string_targets_chat(policy):
    """An empty project_id is treated the same as None."""
    ref = policy.resolve_write_scope(chat_id="abc", project_id="")
    assert ref.scope_type is MemoryScope.CHAT
    assert ref.scope_id == "abc"


def test_standalone_chat_with_whitespace_project_targets_chat(policy):
    """A whitespace-only project_id is treated the same as None."""
    ref = policy.resolve_write_scope(chat_id="abc", project_id="   ")
    assert ref.scope_type is MemoryScope.CHAT
    assert ref.scope_id == "abc"


# ---------------------------------------------------------------------------
# Write scope -- project chat
# ---------------------------------------------------------------------------


def test_project_chat_write_targets_project_scope(policy):
    """A project chat writes to its project, never to chat scope."""
    ref = policy.resolve_write_scope(chat_id="abc", project_id="proj_A")
    assert ref.scope_type is MemoryScope.PROJECT
    assert ref.scope_id == "proj_A"


def test_write_scope_never_returns_user(policy):
    """No valid context may produce a USER write scope."""
    assert (
        policy.resolve_write_scope(chat_id="c1", project_id="p1").scope_type
        is MemoryScope.PROJECT
    )
    assert (
        policy.resolve_write_scope(chat_id="c1", project_id=None).scope_type
        is MemoryScope.CHAT
    )
    assert (
        policy.resolve_write_scope(chat_id=None, project_id="p1").scope_type
        is MemoryScope.PROJECT
    )


def test_write_scope_raises_when_no_context(policy):
    """Neither chat nor project -> fail-fast (no silent USER fallback)."""
    with pytest.raises(ValueError, match="resolve_scope"):
        policy.resolve_write_scope(chat_id=None, project_id=None)


def test_write_scope_raises_for_empty_chat_id(policy):
    """An empty chat_id with no project is an error."""
    with pytest.raises(ValueError, match="resolve_scope"):
        policy.resolve_write_scope(chat_id="", project_id=None)


# ---------------------------------------------------------------------------
# Read scopes -- standalone chat
# ---------------------------------------------------------------------------


def test_standalone_chat_read_includes_user_and_own_chat(policy):
    """A standalone chat reads its own chat + user scope, in order."""
    refs = policy.resolve_read_scopes(
        chat_id="abc", project_id=None, include_user=True
    )
    assert refs == (
        MemoryScopeRef(scope_type=MemoryScope.USER, scope_id="default"),
        MemoryScopeRef(scope_type=MemoryScope.CHAT, scope_id="abc"),
    )


def test_standalone_chat_read_without_user(policy):
    """Isolated mode: user scope excluded, only CHAT remains."""
    refs = policy.resolve_read_scopes(
        chat_id="abc", project_id=None, include_user=False
    )
    assert refs == (
        MemoryScopeRef(scope_type=MemoryScope.CHAT, scope_id="abc"),
    )


def test_standalone_chat_read_with_explicit_user_id(policy):
    """A multi-user deployment passes an explicit user_id."""
    refs = policy.resolve_read_scopes(
        chat_id="abc",
        project_id=None,
        user_id="alice",
        include_user=True,
    )
    assert refs == (
        MemoryScopeRef(scope_type=MemoryScope.USER, scope_id="alice"),
        MemoryScopeRef(scope_type=MemoryScope.CHAT, scope_id="abc"),
    )


# ---------------------------------------------------------------------------
# Read scopes -- project chat (the leak fix)
# ---------------------------------------------------------------------------


def test_project_chat_read_includes_user_and_project_only(policy):
    """A project chat reads project + user -- and NEVER its own chat."""
    refs = policy.resolve_read_scopes(
        chat_id="abc", project_id="proj_A", include_user=True
    )
    assert refs == (
        MemoryScopeRef(scope_type=MemoryScope.USER, scope_id="default"),
        MemoryScopeRef(scope_type=MemoryScope.PROJECT, scope_id="proj_A"),
    )
    assert all(
        r.scope_type is not MemoryScope.CHAT for r in refs
    ), "project chat must NOT read chat scope"


def test_project_chat_read_with_isolated_user_scope(policy):
    """Isolated project mode excludes USER, keeps only PROJECT."""
    refs = policy.resolve_read_scopes(
        chat_id="abc", project_id="proj_A", include_user=False
    )
    assert refs == (
        MemoryScopeRef(scope_type=MemoryScope.PROJECT, scope_id="proj_A"),
    )


def test_project_chat_with_default_project_sentinel_reads_chat(policy):
    """'default_project' is not a project; chat scope wins."""
    refs = policy.resolve_read_scopes(
        chat_id="abc",
        project_id="default_project",
        include_user=True,
    )
    assert refs == (
        MemoryScopeRef(scope_type=MemoryScope.USER, scope_id="default"),
        MemoryScopeRef(scope_type=MemoryScope.CHAT, scope_id="abc"),
    )


# ---------------------------------------------------------------------------
# Cross-scope isolation (the security guarantee)
# ---------------------------------------------------------------------------


def test_project_read_never_includes_chat_scope_regardless_of_user_flag(
    policy,
):
    """Both include_user settings keep CHAT out of project reads."""
    for include_user in (True, False):
        refs = policy.resolve_read_scopes(
            chat_id="c1", project_id="p1", include_user=include_user
        )
        assert all(
            r.scope_type is not MemoryScope.CHAT for r in refs
        ), (
            f"project chat with include_user={include_user} "
            f"leaked chat scope: {refs}"
        )


def test_standalone_chat_never_includes_project_scope(policy):
    """No project -> no PROJECT ref in the read set."""
    refs = policy.resolve_read_scopes(
        chat_id="abc", project_id=None, include_user=True
    )
    assert all(
        r.scope_type is not MemoryScope.PROJECT for r in refs
    )


# ---------------------------------------------------------------------------
# Full context resolution
# ---------------------------------------------------------------------------


def test_resolve_context_standalone_chat(policy):
    """Full resolution for a standalone chat."""
    res = policy.resolve_context(
        chat_id="abc", project_id=None, include_user=True
    )
    assert isinstance(res, ScopeResolution)
    assert res.write_scope == MemoryScopeRef(
        scope_type=MemoryScope.CHAT, scope_id="abc"
    )
    assert res.read_scopes == (
        MemoryScopeRef(scope_type=MemoryScope.USER, scope_id="default"),
        MemoryScopeRef(scope_type=MemoryScope.CHAT, scope_id="abc"),
    )


def test_resolve_context_project_chat(policy):
    """Full resolution for a project chat."""
    res = policy.resolve_context(
        chat_id="abc", project_id="proj_A", include_user=True
    )
    assert res.write_scope == MemoryScopeRef(
        scope_type=MemoryScope.PROJECT, scope_id="proj_A"
    )
    assert res.read_scopes == (
        MemoryScopeRef(scope_type=MemoryScope.USER, scope_id="default"),
        MemoryScopeRef(scope_type=MemoryScope.PROJECT, scope_id="proj_A"),
    )


def test_resolve_context_write_scope_is_in_read_scopes(policy):
    """The write scope must always be a member of the read scopes."""
    for chat_id, project_id in (
        ("c1", None),
        ("c1", "p1"),
        (None, "p1"),
    ):
        res = policy.resolve_context(
            chat_id=chat_id, project_id=project_id, include_user=True
        )
        assert res.write_scope in res.read_scopes, (
            f"write scope {res.write_scope} not in read scopes "
            f"{res.read_scopes} for chat={chat_id!r} "
            f"project={project_id!r}"
        )


# ---------------------------------------------------------------------------
# Explicit user scope
# ---------------------------------------------------------------------------


def test_explicit_user_scope_default(policy):
    """No user_id -> 'default' (matches single-user fallback)."""
    ref = policy.explicit_user_scope()
    assert ref.scope_type is MemoryScope.USER
    assert ref.scope_id == "default"


def test_explicit_user_scope_with_user_id(policy):
    """A multi-user deployment passes its concrete user id."""
    ref = policy.explicit_user_scope(user_id="alice")
    assert ref.scope_type is MemoryScope.USER
    assert ref.scope_id == "alice"


def test_explicit_user_scope_strips_whitespace(policy):
    """Whitespace-only input falls back to 'default'."""
    assert policy.explicit_user_scope(user_id="   ").scope_id == "default"


def test_explicit_user_scope_rejects_colon(policy):
    """A ':' inside a user_id is rejected (collision prevention)."""
    with pytest.raises(ValueError, match="separator"):
        policy.explicit_user_scope(user_id="al:ice")


# ---------------------------------------------------------------------------
# Normalization pass-through
# ---------------------------------------------------------------------------


def test_normalize_project_id_collapses_sentinel(policy):
    """The static helper delegates to the domain function verbatim."""
    assert policy.normalize_project_id("default_project") is None
    assert policy.normalize_project_id(None) is None
    assert policy.normalize_project_id("") is None
    assert policy.normalize_project_id("   ") is None
    assert policy.normalize_project_id("proj_A") == "proj_A"
    assert policy.normalize_project_id("  proj_A  ") == "proj_A"