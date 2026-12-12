# backend/omweb/services/source_control_facade/_helpers.py
"""
Small, dependency-free helper functions shared across the package.

Both helpers were originally defined at module scope inside the
monolithic ``source_control_facade.py``. They are extracted here so
that the mixins that need them (audit, workspace, operations, push)
can import them without pulling the whole facade class. Bodies are
copied verbatim, including all docstrings and inline comments.
"""

from __future__ import annotations

from datetime import datetime, timezone


def _utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def _truncate_to_byte_budget(
    text: str, max_bytes: int
) -> tuple[str, bool]:
    """
    Truncate ``text`` so that its UTF-8 encoding fits within
    ``max_bytes`` bytes.

    The naive ``text[:N]`` slice counts characters, not bytes, and
    therefore lets a multi-byte string exceed the intended budget by
    up to a factor of four (the maximum length of a UTF-8 sequence).
    This helper computes the correct character boundary by encoding
    to UTF-8, slicing on the byte boundary, and then decoding back.

    A suffix is appended when truncation occurs so that the caller
    can distinguish a truncated read from a complete one.

    Returns:
        ``(possibly_truncated_text, was_truncated)``.
    """
    suffix = "\n\n... [Truncated for context size] ..."
    suffix_bytes = len(suffix.encode("utf-8"))

    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text, False

    budget = max(0, max_bytes - suffix_bytes)
    # Slice on the byte boundary. ``decode(..., errors="ignore")`` is
    # safe here because we are intentionally truncating; we do not
    # want to keep a partial multi-byte character.
    truncated = raw[:budget].decode("utf-8", errors="ignore")
    return truncated + suffix, True
