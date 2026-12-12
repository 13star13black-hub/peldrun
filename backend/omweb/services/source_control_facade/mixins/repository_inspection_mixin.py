# backend/omweb/services/source_control_facade/mixins/repository_inspection_mixin.py
"""
Repository and remote-inspection operations.

Read and branch-write operations against the provider adapter:

    - list_repositories       (paginated listing)
    - get_repository          (single repository metadata)
    - list_branches           (paginated branch listing)
    - create_branch           (policy-gated remote write)
    - read_file               (file content at a ref, truncated)

Every method body, docstring, and inline comment is copied
verbatim from the pre-split ``source_control_facade.py``.

Attributes consumed from the concrete facade's ``__init__``:

    - self.registry
    - self.policy_engine
    - (uses _default_provider_id, _require_token, _resolve_repo
       from their respective mixins)
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403

from .._constants import _MAX_FILE_CONTENT_BYTES
from .._helpers import _truncate_to_byte_budget


class RepositoryInspectionMixin:
    """Repository and remote-inspection operations."""

    # ------------------------------------------------------------------
    # 4. Repository & Remote Inspection
    # ------------------------------------------------------------------

    async def list_repositories(
        self,
        provider: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 30,
    ) -> Sequence[RepositoryResponse]:
        """List repositories accessible to the authenticated user."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)

        # The adapter's pagination parameter is `page_size`, not
        # `limit`. Passing `limit=` raised TypeError against the real
        # adapter; the mock-based tests did not catch this because
        # mocks accept any keyword.
        # We must pass page=1 explicitly; some adapter versions
        # require it as a positional argument.
        repos = await adapter.list_repositories(
            page=1, query=query, page_size=limit, token=token
        )

        return [
            RepositoryResponse(
                provider=(
                    r.provider.value
                    if isinstance(r.provider, ProviderId)
                    else r.provider
                ),
                repository_id=r.repository_id,
                namespace=r.namespace,
                name=r.name,
                full_name=f"{r.namespace}/{r.name}",
                default_branch=r.default_branch,
                web_url=redact_url(r.web_url),
                clone_url=redact_url(r.clone_url),
                is_private=r.is_private,
                description=getattr(r, "description", None),
                metadata=dict(getattr(r, "metadata", {}) or {}),
            )
            for r in repos
        ]

    async def get_repository(
        self,
        repository_id: str,
        provider: Optional[str] = None,
    ) -> RepositoryResponse:
        """Retrieve repository metadata."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)

        # NOTE: the current GitHub adapter expects a `RepositoryRef`,
        # not a string id. This call will raise `ValidationError`
        # against the real adapter. A resolution layer is tracked as
        # an outstanding integration gap; the current implementation
        # is exercised only against mock adapters in the test suite.
        r: RepositoryRef = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        return RepositoryResponse(
            provider=(
                r.provider.value
                if isinstance(r.provider, ProviderId)
                else r.provider
            ),
            repository_id=r.repository_id,
            namespace=r.namespace,
            name=r.name,
            full_name=f"{r.namespace}/{r.name}",
            default_branch=r.default_branch,
            web_url=redact_url(r.web_url),
            clone_url=redact_url(r.clone_url),
            is_private=r.is_private,
            description=getattr(r, "description", None),
            metadata=dict(getattr(r, "metadata", {}) or {}),
        )

    async def list_branches(
        self,
        repository_id: str,
        provider: Optional[str] = None,
        limit: int = 50,
    ) -> Sequence[BranchResponse]:
        """List branches for a repository."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)

        # NOTE: `repository_id` is a string, but the current adapter
        # expects a `RepositoryRef`. This call is only exercised
        # against mock adapters today. See the module docstring for
        # the outstanding integration gap.
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )
        # The adapter does not accept a `limit` keyword; it pages
        # internally up to `MAX_BRANCHES`. `limit` is applied below
        # on the client side.
        branches = await adapter.list_branches(
            repo=repo, token=token
        )

        return [
            BranchResponse(
                name=b.name,
                head_sha=b.head_sha,
                is_default=b.is_default,
                is_protected=is_protected_branch(b.name),
            )
            for b in branches[: max(0, limit)]
        ]

    async def create_branch(
        self,
        repository_id: str,
        payload: CreateBranchRequest,
        provider: Optional[str] = None,
    ) -> BranchResponse:
        """Create a new branch on the remote repository."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        clean_branch = validate_branch_name(payload.branch_name)

        policy_ctx = PolicyResolutionContext(
            operation="create_branch",
            provider=provider_id,
            target_branch=clean_branch,
            actor="user",
        )
        self.policy_engine.require(policy_ctx)

        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)

        # NOTE: `repository_id` is a string, but the current adapter
        # expects a `RepositoryRef`. This call is only exercised
        # against mock adapters today. See the module docstring for
        # the outstanding integration gap.
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        from_sha = getattr(payload, "from_sha", None)
        if not from_sha:
            branches = await adapter.list_branches(repo=repo, token=token)
            default_branch = next(
                (b for b in branches if b.is_default), None
            )
            if default_branch is not None:
                from_sha = default_branch.head_sha
        if not from_sha:
            raise ValidationError("Could not resolve starting commit SHA.")

        b: BranchRef = await adapter.create_branch(
            repo=repo,
            branch_name=clean_branch,
            from_sha=from_sha,
            token=token,
        )

        self._audit(
            AuditEventType.OTHER,
            action="branch_created",
            message=f"Created branch '{clean_branch}'.",
            payload={
                "provider": provider_id.value,
                "repository_id": repository_id,
                "branch_name": clean_branch,
                "from_sha": from_sha,
            },
            provider=provider_id.value,
            repository_id=repository_id,
            actor="user",
        )

        return BranchResponse(
            name=b.name,
            head_sha=b.head_sha,
            is_default=b.is_default,
            is_protected=is_protected_branch(b.name),
        )

    async def read_file(
        self,
        repository_id: str,
        file_path: str,
        ref: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> FileReadResponse:
        """
        Read a remote file at a given revision.

        The adapter contract is ambiguous today: `GitHubProviderAdapter`
        returns a `str` (already decoded), while a bytes-oriented
        adapter would return `bytes`. This method handles both shapes
        so that the facade works with either. A future cleanup should
        pin the adapter contract to a single type.
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)

        # NOTE: `repository_id` is a string, but the current adapter
        # expects a `RepositoryRef`. This call is only exercised
        # against mock adapters today. See the module docstring for
        # the outstanding integration gap.
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        # Bug 10: resolve the effective ref BEFORE calling the
        # adapter, so that the response's `ref` field is guaranteed
        # to describe exactly what was read.
        #
        # The previous implementation passed `ref` through to the
        # adapter, then computed the response's `ref` as
        # `ref or getattr(repo, "default_branch", "main")`. Three
        # independent problems resulted:
        #
        #   1. When `repo.default_branch` was an empty string (a
        #      real state, not just a mock issue), the response
        #      reported `ref=""` -- a value that passes Pydantic
        #      validation but violates the schema's non-empty
        #      contract and misleads the UI.
        #   2. When `repo.default_branch` was missing entirely, the
        #      code lied with "main" even if the adapter had used
        #      something else internally (for example the actual
        #      HEAD of the remote), so the response described a ref
        #      that was never read.
        #   3. When `repo.default_branch` was `None`, the response
        #      schema's `ref: str` field rejected the None with a
        #      Pydantic ValidationError -- surfacing as a 500
        #      instead of the intended 200/404.
        #
        # The fix resolves the ref up front and always passes it
        # explicitly to the adapter, so the two are consistent.
        effective_ref: Optional[str] = ref
        if not effective_ref:
            candidate = getattr(repo, "default_branch", None)
            if not isinstance(candidate, str) or not candidate.strip():
                # Refresh the repository metadata from the adapter
                # to obtain its authoritative default branch. This
                # is best-effort: a network failure here must not
                # mask the caller's intent, so the error is logged
                # and the flow continues to the validation below.
                fresh: Optional[RepositoryRef] = None
                try:
                    fresh_candidate = await adapter.get_repository(
                        repo=repo, token=token
                    )
                    if isinstance(fresh_candidate, RepositoryRef):
                        fresh = fresh_candidate
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "read_file: could not refresh repository "
                        "metadata to resolve default branch: %s",
                        type(exc).__name__,
                    )
                if (
                    fresh is not None
                    and isinstance(fresh.default_branch, str)
                    and fresh.default_branch.strip()
                ):
                    repo = fresh
                    candidate = fresh.default_branch
                else:
                    candidate = None
            if (
                not candidate
                or not isinstance(candidate, str)
                or not candidate.strip()
            ):
                raise ValidationError(
                    "Cannot determine which ref to read: no 'ref' "
                    "was supplied and the repository metadata does "
                    "not expose a usable default branch. Pass 'ref' "
                    "explicitly.",
                    details={
                        "repository_id": repository_id,
                        "file_path": file_path,
                    },
                )
            effective_ref = candidate.strip()

        raw_content = await adapter.read_file(
            repo=repo,
            file_path=file_path,
            ref=effective_ref,
            token=token,
        )

        # Normalize the adapter's return value to bytes for
        # consistent size accounting and binary detection.
        if isinstance(raw_content, (bytes, bytearray)):
            raw_bytes = bytes(raw_content)
            # Binary detection: NUL bytes do not appear in valid
            # UTF-8 text; their presence indicates a binary asset.
            if b"\x00" in raw_bytes:
                return FileReadResponse(
                    repository_id=repository_id,
                    file_path=file_path,
                    ref=effective_ref,
                    is_binary=True,
                    size_bytes=len(raw_bytes),
                    is_truncated=False,
                    content=None,
                )
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                text = raw_bytes.decode("latin-1", errors="replace")
            size_bytes = len(raw_bytes)
        elif isinstance(raw_content, str):
            # The adapter already decoded the payload; its reported
            # size is the UTF-8 byte count, NOT the character count.
            text = raw_content
            size_bytes = len(text.encode("utf-8"))
        else:
            raise SourceControlError(
                "Adapter returned an unsupported file payload type.",
                details={"type": type(raw_content).__name__},
            )

        # Truncate on a UTF-8 byte boundary, not on a character
        # boundary. Counting characters would let a multi-byte string
        # exceed the byte budget by up to 4x.
        truncated_text, was_truncated = _truncate_to_byte_budget(
            text, _MAX_FILE_CONTENT_BYTES
        )

        return FileReadResponse(
            repository_id=repository_id,
            file_path=file_path,
            ref=effective_ref,
            is_binary=False,
            size_bytes=size_bytes,
            is_truncated=was_truncated,
            content=truncated_text,
        )
