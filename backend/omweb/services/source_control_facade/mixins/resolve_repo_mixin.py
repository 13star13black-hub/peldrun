# backend/omweb/services/source_control_facade/mixins/resolve_repo_mixin.py
"""
Repository identifier resolution.

The provider adapters (``GitHubProviderAdapter``, and future
GitLab/Bitbucket adapters) operate on ``RepositoryRef`` objects,
while the HTTP layer identifies repositories by an opaque string
``repository_id``. ``_resolve_repo`` converts the string to a fully
populated ``RepositoryRef`` by asking the adapter to refresh a
placeholder and, if that fails, by listing the caller's repositories
and matching by id.

Every method in the pre-split ``source_control_facade.py`` that
touched a provider adapter routed through this helper rather than
passing the raw string directly. That invariant is preserved by
keeping the method in its own mixin, so it can be looked up from
the exact same call sites without any change.

Body is copied verbatim from the pre-split module.
"""

from __future__ import annotations

# Re-export the entire import surface of the package. This mirrors
# the exact set of names the pre-split monolithic module had at its
# top level (both ``backend.integrations...`` and
# ``integrations...`` fallbacks), so no mixin has to duplicate the
# try/except import blocks that ``.._imports`` already centralises.
from .._imports import *  # noqa: F401,F403


class ResolveRepoMixin:
    """Resolve caller-supplied repository identifiers to ``RepositoryRef``."""

    async def _resolve_repo(
        self,
        adapter: Any,
        repository_id: str,
        provider_id: ProviderId,
        token: str,
    ) -> RepositoryRef:
        """
        Resolve a caller-supplied repository identifier to a fully
        populated `RepositoryRef`.

        The HTTP layer identifies repositories by an opaque string
        (either the provider's stable ID, or a slug like
        ``"owner/repo"``), but the provider adapter contract expects a
        complete `RepositoryRef`. This helper performs the conversion
        that the module docstring previously listed as an outstanding
        integration gap.

        Resolution strategy:

            1. Try the adapter's ``get_repository(repo=..., token=...)``
               with a minimal placeholder ref. This is the fast path
               when the adapter resolves by ID directly, and it also
               works when the adapter accepts a
               ``namespace/name`` slug (the adapter refreshes the
               remaining fields from the provider API).
            2. Fall back to ``list_repositories`` and match by
               ``repository_id``. This is the correct path when the
               adapter cannot resolve by ID alone, but it requires the
               target repository to appear within the first page of
               the listing.

        Raises:
            NotFoundError: When the adapter cannot resolve the ID by
                either path. The message names both the repository
                and the provider so that the UI and the agent can
                surface an actionable diagnostic.
        """
        if not repository_id:
            raise NotFoundError(
                "A non-empty repository_id is required."
            )
        if not token:
            raise NotFoundError(
                f"Cannot resolve repository '{repository_id}': "
                "no access token is available."
            )

        # Normalize the caller's input. The agent sometimes supplies
        # a git clone URL (`git@github.com:owner/repo.git` or
        # `https://github.com/owner/repo.git`) instead of the
        # canonical `owner/repo` slug. Extract the slug so that the
        # rest of the resolution logic sees a consistent form.
        normalized_id = repository_id.strip()
        if normalized_id.startswith("git@"):
            # git@github.com:owner/repo.git -> owner/repo
            _, _, path = normalized_id.partition(":")
            normalized_id = path
        elif normalized_id.startswith(("http://", "https://")):
            # https://github.com/owner/repo(.git) -> owner/repo
            parsed = normalized_id.split("://", 1)[-1]
            _, _, path = parsed.partition("/")
            normalized_id = path
        if normalized_id.endswith(".git"):
            normalized_id = normalized_id[:-4]
        normalized_id = normalized_id.strip("/")

        # Build a minimal placeholder. The adapter is expected to
        # refresh the remaining fields from the provider API. When it
        # cannot, the fallback below fills in the real values.
        conn = self._get_connection(provider_id)
        account_id = conn.account_id if conn is not None else ""
        base_url = conn.base_url if conn is not None else "default"

        placeholder = RepositoryRef(
            provider=provider_id,
            account_id=account_id,
            repository_id=normalized_id,
            namespace="",
            name=normalized_id,
            clone_url="",
            web_url="",
            default_branch="",
            is_private=False,
            base_url=base_url or None,
        )

        # Fast path: ask the adapter to refresh the placeholder. Some
        # adapters accept a string id directly; try that shape first
        # so that a future adapter contract change does not silently
        # regress here. The `repo=` keyword is used because that is
        # what the current adapters declare.
        try:
            refreshed = await adapter.get_repository(
                repo=placeholder, token=token
            )
            if isinstance(refreshed, RepositoryRef):
                return refreshed
        except NotFoundError:
            pass
        except TypeError:
            # Adapter does not accept a ``repo=`` keyword; try the
            # string form (some test doubles do).
            try:
                refreshed = await adapter.get_repository(
                    repository_id, token=token
                )
                if isinstance(refreshed, RepositoryRef):
                    return refreshed
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            # The adapter rejected the placeholder for any reason; the
            # fallback below is the authoritative path.
            pass

        # Fallback: list and filter, PAGINATED.
        #
        # Bug fix (numeric-ID resolution):
        #
        # The previous implementation checked only page 1 of the
        # repository listing (`page_size=30`). This was sufficient
        # for the FIRST resolution of a repository by slug or bare
        # name — the adapter can resolve those without pagination
        # because they match server-side filters.
        #
        # It was NOT sufficient for the SECOND call, which the
        # frontend issues with the numeric GitHub repository ID
        # that the FIRST response exposed. Numeric IDs are
        # server-side exact matches that appear anywhere in the
        # account's repository list, so a repository that lives on
        # page 2 or later (very common once the account has more
        # than 30 repositories) could never be resolved by ID.
        # The symptom is a hard `NOT_FOUND` on every subsequent
        # operation against a repository that the user just
        # selected from the list one screen earlier.
        #
        # The corrected logic:
        #
        #   1. Walk pages until either a match is found, an empty
        #      page is returned (the standard end-of-list signal),
        #      or a page returns fewer than `_PAGE_SIZE` items
        #      (also end-of-list).
        #
        #   2. On each page, try three match strategies in order
        #      of precision:
        #
        #        a. Exact numeric/string ID.
        #        b. Full slug (`owner/repo`).
        #        c. Bare name (last resort — ambiguous on shared
        #           accounts, kept for backward compatibility with
        #           callers that pass a bare name on purpose).
        #
        #   3. Bound the walk at `_MAX_PAGES` (20 pages, 600
        #      repositories) to protect against unbounded loops
        #      on very large accounts. A caller with more
        #      repositories than that should pass `owner/repo` to
        #      hit the exact-ID path without pagination.
        _MAX_PAGES = 20
        _PAGE_SIZE = 30

        for page_num in range(1, _MAX_PAGES + 1):
            try:
                page = await adapter.list_repositories(
                    page=page_num,
                    page_size=_PAGE_SIZE,
                    token=token,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "_resolve_repo: list_repositories(page=%d) "
                    "failed for '%s': %s: %s",
                    page_num,
                    repository_id,
                    type(exc).__name__,
                    exc,
                )
                break

            page_list = list(page) if page else []
            if not page_list:
                # Empty page means "no more repositories".
                break

            # (a) Exact numeric/string ID.
            for candidate in page_list:
                if not isinstance(candidate, RepositoryRef):
                    continue
                if candidate.repository_id == normalized_id:
                    return candidate

            # (b) Full slug (`owner/repo`).
            for candidate in page_list:
                if not isinstance(candidate, RepositoryRef):
                    continue
                if (
                    f"{candidate.namespace}/{candidate.name}"
                    == normalized_id
                ):
                    return candidate

            # (c) Bare name (last resort).
            for candidate in page_list:
                if not isinstance(candidate, RepositoryRef):
                    continue
                if candidate.name == normalized_id:
                    return candidate

            # A page shorter than `_PAGE_SIZE` means we have
            # reached the last page.
            if len(page_list) < _PAGE_SIZE:
                break

        raise NotFoundError(
            f"Repository '{repository_id}' could not be resolved for "
            f"provider '{provider_id.value}'."
        )
