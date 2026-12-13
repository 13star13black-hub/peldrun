# backend/tests/integration/test_chat_memory_lifecycle.py
"""
Integration tests for the complete chat-memory lifecycle.

These tests are the EXECUTABLE ACCEPTANCE CRITERIA for the
session-wide fix that closed three pre-existing bugs:

  1. Standalone-chat writes were landing in ``user:default``
     instead of ``chat:<id>`` -- the "user profile pollution"
     bug where every chat's extracted memory became a permanent
     fact about the user.

  2. Project-chat reads included their own ``chat:<id>`` scope
     -- the "project leak" bug where a project chat could see
     memories written by its own session under the chat scope,
     widening the result set beyond what the project owns.

  3. Deleting a chat left its memories orphaned -- the "ghost
     memory" bug where a purged chat's memories survived
     indefinitely in ``chat:<id>`` scope.

Every test uses a REAL ``SqliteFtsProvider`` on a temp DB (no
mocks), so the full stack -- repository -> provider -> domain
scope resolution -- is exercised end-to-end.

Run with:

    pytest backend/tests/integration/test_chat_memory_lifecycle.py -v
"""

from __future__ import annotations

import pytest
from pathlib import Path

from peldrun.memory.domain import (
    MemoryEntry,
    MemoryProvenance,
    MemorySourceType,
    MemoryScope,
    MemoryType,
    MemoryUnavailableError,
    resolve_scope_refs,
)
from peldrun.memory.domain.contracts import (
    NullMemoryPort,
    NullMemoryProvider,
)
from peldrun.memory.policies.scope_policy import MemoryScopePolicy
from peldrun.memory.providers.sqlite_fts import SqliteFtsProvider

from omweb.memory.extraction.trigger_router import _derive_scope
from omweb.memory.storage.repository import SqliteMemoryRepository


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_entry(
    *,
    scope_type: MemoryScope,
    scope_id: str,
    content: str,
    memory_type: MemoryType = MemoryType.SEMANTIC,
) -> MemoryEntry:
    """Build a minimal valid ``MemoryEntry`` for these tests.

    Uses ``EXPLICIT_USER`` as the source so no ``extraction_meta``
    is required (extraction-sourced entries must carry an audit
    trail, which is not what these lifecycle tests exercise).
    """
    return MemoryEntry.create(
        content=content,
        memory_type=memory_type,
        scope_type=scope_type,
        scope_id=scope_id,
        provenance=MemoryProvenance(
            source_type=MemorySourceType.EXPLICIT_USER,
        ),
    )


@pytest.fixture
async def repo(tmp_path: Path):
    """A bare ``SqliteMemoryRepository`` on a fresh temp DB."""
    r = SqliteMemoryRepository(db_path=tmp_path / "memory.db")
    try:
        yield r
    finally:
        r.close_all()


@pytest.fixture
async def provider(tmp_path: Path):
    """A fully-opened ``SqliteFtsProvider`` on a fresh temp DB."""
    p = SqliteFtsProvider(db_path=tmp_path / "memory.db")
    await p.open()
    try:
        yield p
    finally:
        await p.close()


# ---------------------------------------------------------------------------
# Section 1 -- Write-scope resolution (the core bug fix)
#
# ``_derive_scope`` is imported by name because it is the EXACT
# function whose body was fixed. Pre-fix, a standalone chat was
# mapped to ``(USER, "default")``; post-fix it maps to
# ``(CHAT, chat_id)``. Every test here corresponds to one scenario
# that used to leak into ``user:default``.
# ---------------------------------------------------------------------------


def test_derive_scope_standalone_chat_returns_chat_scope():
    """A standalone chat MUST write to ``chat:<id>``, never ``user:default``."""
    scope_type, scope_id = _derive_scope(chat_id="c1", project_id=None)
    assert scope_type is MemoryScope.CHAT
    assert scope_id == "c1"


def test_derive_scope_project_chat_returns_project_scope():
    """A project chat MUST write to ``project:<id>``, never ``chat:<id>``."""
    scope_type, scope_id = _derive_scope(chat_id="c1", project_id="proj_A")
    assert scope_type is MemoryScope.PROJECT
    assert scope_id == "proj_A"


@pytest.mark.parametrize(
    "sentinel_project_id",
    [None, "", "   ", "default_project"],
    ids=["none", "empty", "whitespace", "default_project_sentinel"],
)
def test_derive_scope_treats_no_project_as_chat(sentinel_project_id):
    """All four 'no real project' forms MUST fall through to chat scope."""
    scope_type, scope_id = _derive_scope(
        chat_id="c1", project_id=sentinel_project_id
    )
    assert scope_type is MemoryScope.CHAT
    assert scope_id == "c1"


# ---------------------------------------------------------------------------
# Section 2 -- Read-scope resolution (the leak fix)
#
# ``resolve_scope_refs`` with its default ``mode="context"`` is the
# function that closed the project-chat leak: a project chat used
# to return BOTH ``project:proj_A`` and ``chat:c1``, giving it
# visibility into its own chat-scope memories. Post-fix it returns
# EXACTLY ONE of PROJECT or CHAT (never both).
# ---------------------------------------------------------------------------


def test_resolve_read_scopes_standalone_chat_includes_user_and_chat():
    """A standalone chat reads ``user`` + its own ``chat``, nothing else."""
    refs = resolve_scope_refs(chat_id="c1", project_id=None)
    assert refs == ["user:default", "chat:c1"]


def test_resolve_read_scopes_project_chat_excludes_chat_scope():
    """A project chat reads ``user`` + ``project`` -- and NEVER its own chat."""
    refs = resolve_scope_refs(chat_id="c1", project_id="proj_A")
    assert refs == ["user:default", "project:proj_A"]
    assert all(not ref.startswith("chat:") for ref in refs), (
        f"project chat leaked chat scope: {refs}"
    )


def test_resolve_read_scopes_all_mode_includes_chat():
    """``mode='all'`` is the admin escape hatch that DOES include chat."""
    refs = resolve_scope_refs(
        chat_id="c1", project_id="proj_A", mode="all"
    )
    assert "user:default" in refs
    assert "project:proj_A" in refs
    assert "chat:c1" in refs


# ---------------------------------------------------------------------------
# Section 3 -- Policy consistency
#
# ``MemoryScopePolicy`` is the application-layer wrapper that hard-
# codes ``mode='context'`` and forbids implicit USER writes. Its
# decisions MUST match the raw domain functions, otherwise the two
# paths could silently disagree (and the fix would only work for
# callers that happen to use the right one).
# ---------------------------------------------------------------------------


def test_policy_write_scope_matches_derive_scope_for_standalone():
    policy = MemoryScopePolicy()
    policy_ref = policy.resolve_write_scope(chat_id="c1", project_id=None)
    domain_type, domain_id = _derive_scope(chat_id="c1", project_id=None)
    assert policy_ref.scope_type is domain_type
    assert policy_ref.scope_id == domain_id


def test_policy_write_scope_matches_derive_scope_for_project():
    policy = MemoryScopePolicy()
    policy_ref = policy.resolve_write_scope(
        chat_id="c1", project_id="proj_A"
    )
    domain_type, domain_id = _derive_scope(
        chat_id="c1", project_id="proj_A"
    )
    assert policy_ref.scope_type is domain_type
    assert policy_ref.scope_id == domain_id


def test_policy_read_scopes_match_domain_resolve_for_standalone():
    policy = MemoryScopePolicy()
    policy_refs = tuple(
        str(r) for r in policy.resolve_read_scopes(
            chat_id="c1", project_id=None
        )
    )
    domain_refs = tuple(resolve_scope_refs(chat_id="c1", project_id=None))
    assert policy_refs == domain_refs


def test_policy_read_scopes_match_domain_resolve_for_project():
    policy = MemoryScopePolicy()
    policy_refs = tuple(
        str(r) for r in policy.resolve_read_scopes(
            chat_id="c1", project_id="proj_A"
        )
    )
    domain_refs = tuple(
        resolve_scope_refs(chat_id="c1", project_id="proj_A")
    )
    assert policy_refs == domain_refs


# ---------------------------------------------------------------------------
# Section 4 -- Repository purge
#
# ``SqliteMemoryRepository.purge_scope`` is the HARD delete that
# removes every row in a ``(scope_type, scope_id)``. These tests
# prove it removes ONLY the target scope, never neighbours.
# ---------------------------------------------------------------------------


async def _seed_three_scopes(repo: SqliteMemoryRepository) -> None:
    """Insert one entry in each of three scopes: chat_A, chat_B, user."""
    await repo.create(_make_entry(
        scope_type=MemoryScope.CHAT,
        scope_id="chat_A",
        content="memory of chat A",
    ))
    await repo.create(_make_entry(
        scope_type=MemoryScope.CHAT,
        scope_id="chat_B",
        content="memory of chat B",
    ))
    await repo.create(_make_entry(
        scope_type=MemoryScope.USER,
        scope_id="default",
        content="fact about the user",
    ))


async def test_repository_purge_scope_removes_only_target_chat(repo):
    """Purging ``chat_A`` MUST remove only ``chat_A``'s entry."""
    await _seed_three_scopes(repo)

    removed = await repo.purge_scope(MemoryScope.CHAT, "chat_A")
    assert removed == 1

    assert await repo.list_by_scope("chat:chat_A") == []
    assert len(await repo.list_by_scope("chat:chat_B")) == 1
    assert len(await repo.list_by_scope("user:default")) == 1


async def test_repository_purge_scope_removes_only_target_project(repo):
    """Purging ``proj_A`` MUST remove only ``proj_A``'s entries."""
    await repo.create(_make_entry(
        scope_type=MemoryScope.PROJECT,
        scope_id="proj_A",
        content="decision for project A",
    ))
    await repo.create(_make_entry(
        scope_type=MemoryScope.PROJECT,
        scope_id="proj_B",
        content="decision for project B",
    ))
    await repo.create(_make_entry(
        scope_type=MemoryScope.USER,
        scope_id="default",
        content="user fact",
    ))

    removed = await repo.purge_scope(MemoryScope.PROJECT, "proj_A")
    assert removed == 1

    assert await repo.list_by_scope("project:proj_A") == []
    assert len(await repo.list_by_scope("project:proj_B")) == 1
    assert len(await repo.list_by_scope("user:default")) == 1


async def test_repository_purge_scope_is_idempotent(repo):
    """Purging an empty scope returns 0 and does not raise."""
    removed_first = await repo.purge_scope(MemoryScope.CHAT, "never_existed")
    removed_second = await repo.purge_scope(MemoryScope.CHAT, "never_existed")
    assert removed_first == 0
    assert removed_second == 0


# ---------------------------------------------------------------------------
# Section 5 -- Provider purge (the layer above repository)
#
# ``SqliteFtsProvider.purge_scope`` is what ``MemoryService.purge_scope``
# -- and therefore ``_purge_chat_memory`` in ``routers/chats.py`` --
# calls. These tests prove the delegation is correct end-to-end.
# ---------------------------------------------------------------------------


async def test_provider_purge_scope_delegates_to_repository(provider):
    """Provider purge removes the same rows repository purge would."""
    await provider.create(_make_entry(
        scope_type=MemoryScope.CHAT,
        scope_id="c1",
        content="chat c1 memory",
    ))
    await provider.create(_make_entry(
        scope_type=MemoryScope.CHAT,
        scope_id="c2",
        content="chat c2 memory",
    ))

    removed = await provider.purge_scope(MemoryScope.CHAT, "c1")
    assert removed == 1

    assert await provider.list_by_scope("chat:c1") == []
    assert len(await provider.list_by_scope("chat:c2")) == 1


async def test_provider_purge_scope_on_empty_returns_zero(provider):
    """Purging an empty scope returns 0 (a success, not an error)."""
    removed = await provider.purge_scope(MemoryScope.CHAT, "empty_chat")
    assert removed == 0


# ---------------------------------------------------------------------------
# Section 6 -- Null provider fail-closed
#
# The Null implementations MUST raise on ``purge_scope`` (never
# silently return 0). This is the fail-closed contract that
# prevents the deletion coordinator from marking a chat deleted
# while its memories are actually still there.
# ---------------------------------------------------------------------------


async def test_null_memory_port_purge_scope_raises():
    """``NullMemoryPort.purge_scope`` MUST raise, not return 0."""
    port = NullMemoryPort()
    with pytest.raises(MemoryUnavailableError):
        await port.purge_scope(MemoryScope.CHAT, "c1")


async def test_null_memory_provider_purge_scope_raises():
    """``NullMemoryProvider.purge_scope`` MUST raise, not return 0."""
    p = NullMemoryProvider()
    with pytest.raises(MemoryUnavailableError):
        await p.purge_scope(MemoryScope.CHAT, "c1")


# ---------------------------------------------------------------------------
# Section 7 -- End-to-end lifecycle
#
# The full story: save -> read -> delete, on a real provider.
# Each test proves the WHOLE fix works when the pieces are combined.
# ---------------------------------------------------------------------------


async def test_full_lifecycle_standalone_chat(provider):
    """Standalone chat: save -> read -> purge -> verify gone."""
    # --- 1. Write: simulate the extraction pipeline ---
    scope_type, scope_id = _derive_scope(chat_id="c1", project_id=None)
    assert scope_type is MemoryScope.CHAT
    await provider.create(_make_entry(
        scope_type=scope_type,
        scope_id=scope_id,
        content="the user prefers concise answers",
    ))

    # --- 2. Read: standalone chat sees user + own chat ---
    read_scopes = resolve_scope_refs(chat_id="c1", project_id=None)
    hits = await provider.search(
        query="concise", scope_refs=read_scopes, limit=10
    )
    assert len(hits) == 1
    assert "concise" in hits[0].content

    # --- 3. Delete: purge the chat scope ---
    removed = await provider.purge_scope(scope_type, scope_id)
    assert removed == 1

    # --- 4. Verify gone ---
    hits_after = await provider.search(
        query="concise", scope_refs=read_scopes, limit=10
    )
    assert hits_after == []


async def test_full_lifecycle_project_chat(provider):
    """Project chat sees project memory but NOT its own chat scope."""
    # --- 1. Write to project scope (via _derive_scope) ---
    scope_type, scope_id = _derive_scope(
        chat_id="c1", project_id="proj_A"
    )
    assert scope_type is MemoryScope.PROJECT
    await provider.create(_make_entry(
        scope_type=scope_type,
        scope_id=scope_id,
        content="the project uses PostgreSQL 16",
    ))

    # --- 2. Also write a stray chat-scoped memory ---
    # Simulate leaked data from BEFORE the fix: a chat-scoped
    # entry for the same chat id. A project chat MUST NOT see it.
    await provider.create(_make_entry(
        scope_type=MemoryScope.CHAT,
        scope_id="c1",
        content="stray chat-scoped memory",
    ))

    # --- 3. Read from project context ---
    read_scopes = resolve_scope_refs(chat_id="c1", project_id="proj_A")
    assert "chat:c1" not in read_scopes, (
        f"project read-scopes must not include chat scope: {read_scopes}"
    )

    # Project memory IS visible.
    hits = await provider.search(
        query="PostgreSQL", scope_refs=read_scopes, limit=10
    )
    assert len(hits) == 1
    assert "PostgreSQL" in hits[0].content

    # The stray chat-scoped memory is NOT visible.
    hits_stray = await provider.search(
        query="stray", scope_refs=read_scopes, limit=10
    )
    assert hits_stray == [], (
        f"project chat must not read its own chat scope; got: "
        f"{[h.content for h in hits_stray]}"
    )


async def test_deleting_chat_does_not_touch_user_or_other_chats(provider):
    """Deleting one chat MUST leave ``user:default`` and other chats intact."""
    await provider.create(_make_entry(
        scope_type=MemoryScope.CHAT,
        scope_id="chat_A",
        content="memory of chat A",
    ))
    await provider.create(_make_entry(
        scope_type=MemoryScope.CHAT,
        scope_id="chat_B",
        content="memory of chat B",
    ))
    await provider.create(_make_entry(
        scope_type=MemoryScope.USER,
        scope_id="default",
        content="fact about the user",
    ))

    # Delete chat_A
    removed = await provider.purge_scope(MemoryScope.CHAT, "chat_A")
    assert removed == 1

    # chat_A is gone
    assert await provider.list_by_scope("chat:chat_A") == []

    # chat_B survives
    chat_b_entries = await provider.list_by_scope("chat:chat_B")
    assert len(chat_b_entries) == 1
    assert chat_b_entries[0].content == "memory of chat B"

    # user:default survives (the user profile must never be
    # destroyed by deleting a chat)
    user_entries = await provider.list_by_scope("user:default")
    assert len(user_entries) == 1
    assert user_entries[0].content == "fact about the user"