# backend/omweb/services/source_control_facade/mixins/tags_releases_mixin.py
"""
Local tag and GitHub release operations, plus their mappers.

Covers Sections 17, 18, and 19 of the pre-split
``source_control_facade.py``:

    - list_workspace_tags / create_workspace_tag /
      delete_workspace_tag  (local Git tags)
    - list_releases / get_release / create_release /
      delete_release        (GitHub releases)
    - _get_github_release_service
    - _to_tag_response
    - _to_release_response

Tags are local-only (no remote calls). Releases are GitHub-only;
non-GitHub providers raise ``UnsupportedCapabilityError``.

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.workspace_manager
    - self.tag_manager
    - self._release_service
    - self.registry
    - (uses _default_provider_id, _require_token, _resolve_repo,
       _audit)
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403


class TagsReleasesMixin:
    """Local tag and GitHub release operations."""

    # ------------------------------------------------------------------
    # 17. Local tags (workspace)
    # ------------------------------------------------------------------
    #
    # These operations act on the workspace's LOCAL Git repository.
    # They never touch the remote. Creating a LOCAL tag does not push
    # it; a separate "push tag" operation would be required to make
    # it visible upstream. That operation is intentionally out of
    # scope for this phase.

    async def list_workspace_tags(
        self,
        workspace_id: str,
        *,
        max_tags: int = 5000,
    ) -> TagListResponse:
        """List every local Git tag in the workspace.

        Returns an empty ``items`` sequence for a workspace with no
        tags. The list is sorted alphabetically by name (Git's
        native `for-each-ref` order), which is what the UI displays.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        tags = await self.tag_manager.list_tags(
            workspace_id,
            workspace_path=ws_ref.workspace_path,
            max_tags=max_tags,
        )
        return TagListResponse(
            items=tuple(self._to_tag_response(t) for t in tags),
            total=len(tags),
        )

    async def create_workspace_tag(
        self,
        workspace_id: str,
        payload: CreateTagRequest,
    ) -> TagResponse:
        """Create a local Git tag in the workspace.

        A tag with a non-empty ``message`` is created as an annotated
        tag; without one it is created as a lightweight tag.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        tag = await self.tag_manager.create_tag(
            workspace_id,
            workspace_path=ws_ref.workspace_path,
            name=payload.name,
            message=(
                redact_text(payload.message) if payload.message else None
            ),
            target_sha=payload.target_sha,
            force=payload.force,
        )

        self._audit(
            AuditEventType.OTHER,
            action="create_workspace_tag",
            message=f"Created tag '{payload.name}'.",
            payload={
                "name": payload.name,
                "sha": tag.sha,
                "is_annotated": tag.is_annotated,
                "force": payload.force,
            },
            workspace_id=workspace_id,
            repository_id=ws_ref.repository_id,
            actor="user",
        )

        return self._to_tag_response(tag)

    async def delete_workspace_tag(
        self,
        workspace_id: str,
        name: str,
    ) -> ActionSuccessResponse:
        """Delete a local Git tag from the workspace.

        Only the LOCAL tag is deleted. If the tag was previously
        pushed to the remote, the remote copy remains until a
        separate remote-delete operation runs (out of scope for
        this phase).
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        await self.tag_manager.delete_tag(
            workspace_id,
            workspace_path=ws_ref.workspace_path,
            name=name,
        )

        self._audit(
            AuditEventType.OTHER,
            action="delete_workspace_tag",
            message=f"Deleted tag '{name}'.",
            payload={"name": name},
            workspace_id=workspace_id,
            repository_id=ws_ref.repository_id,
            actor="user",
        )

        return ActionSuccessResponse(
            message=f"Tag '{name}' deleted."
        )

    # ------------------------------------------------------------------
    # 18. GitHub releases (remote)
    # ------------------------------------------------------------------
    #
    # A GitHub release bundles a tag, a title, release notes, and
    # optional assets. This class manages the release lifecycle
    # (list, get, create, delete). It does NOT manage asset uploads;
    # that is a separate flow that requires the uploads.github.com
    # host. It also does NOT delete the underlying tag on delete.

    async def list_releases(
        self,
        repository_id: str,
        *,
        provider: Optional[str] = None,
        include_drafts: bool = False,
        page: int = 1,
        page_size: int = 30,
    ) -> ReleaseListResponse:
        """List releases for a repository.

        Drafts are excluded by default. Pass ``include_drafts=True``
        to include them.
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_release_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        releases = await service.list_releases(
            repo=repo,
            token=token,
            include_drafts=include_drafts,
            page=page,
            page_size=page_size,
        )
        return ReleaseListResponse(
            items=tuple(self._to_release_response(r) for r in releases),
            total=len(releases),
        )

    async def get_release(
        self,
        repository_id: str,
        release_id: str,
        *,
        provider: Optional[str] = None,
    ) -> ReleaseResponse:
        """Fetch a single release by its numeric GitHub ID."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_release_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            numeric_id = int(str(release_id).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "release_id must be an integer string.",
                details={"release_id": release_id},
            )

        release = await service.get_release(
            repo=repo, release_id=numeric_id, token=token
        )
        return self._to_release_response(release)

    async def create_release(
        self,
        payload: CreateReleaseRequest,
    ) -> ReleaseResponse:
        """Create a GitHub release.

        The release body and name are redacted before being sent,
        so a token accidentally pasted into release notes never
        leaves the process in cleartext.
        """
        provider_id = (
            ProviderId(payload.provider.strip().lower())
            if payload.provider
            else self._default_provider_id()
        )
        service = self._get_github_release_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, payload.repository_id, provider_id, token
        )

        release = await service.create_release(
            repo=repo,
            tag_name=payload.tag_name,
            name=redact_text(payload.name) if payload.name else "",
            body=redact_text(payload.body) if payload.body else "",
            target_commitish=payload.target_commitish,
            draft=payload.draft,
            prerelease=payload.prerelease,
            token=token,
        )

        self._audit(
            AuditEventType.OTHER,
            action="create_release",
            message=(
                f"Created release for tag '{payload.tag_name}' "
                f"(draft={payload.draft}, "
                f"prerelease={payload.prerelease})."
            ),
            payload={
                "tag_name": payload.tag_name,
                "release_id": release.release_id,
                "draft": payload.draft,
                "prerelease": payload.prerelease,
                "html_url": redact_url(release.html_url),
            },
            repository_id=payload.repository_id,
            provider=provider_id.value,
            actor="user",
        )

        return self._to_release_response(release)

    async def delete_release(
        self,
        repository_id: str,
        release_id: str,
        *,
        provider: Optional[str] = None,
    ) -> ActionSuccessResponse:
        """Delete a GitHub release.

        Only the release object is deleted. The underlying Git tag
        on the remote is NOT deleted; it remains in the repository.
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_release_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            numeric_id = int(str(release_id).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "release_id must be an integer string.",
                details={"release_id": release_id},
            )

        await service.delete_release(
            repo=repo, release_id=numeric_id, token=token
        )

        self._audit(
            AuditEventType.OTHER,
            action="delete_release",
            message=f"Deleted release {numeric_id}.",
            payload={"release_id": numeric_id},
            repository_id=repository_id,
            provider=provider_id.value,
            actor="user",
        )

        return ActionSuccessResponse(
            message=(
                f"Release {numeric_id} deleted. "
                "The underlying Git tag was not removed."
            )
        )

    # ------------------------------------------------------------------
    # 19. Internal helpers for tags and releases
    # ------------------------------------------------------------------

    def _get_github_release_service(
        self, provider_id: ProviderId
    ) -> GitHubReleaseService:
        """Return the release service for a provider, or raise.

        Only GitHub is wired today. Other providers raise
        `UnsupportedCapabilityError` so the UI can present a clear
        message instead of a raw 500.
        """
        if provider_id != ProviderId.GITHUB:
            raise UnsupportedCapabilityError(
                "Release operations are only supported for GitHub.",
                details={"provider": provider_id.value},
            )
        if self._release_service is None:
            self._release_service = GitHubReleaseService()
        return self._release_service

    @staticmethod
    def _to_tag_response(tag: Any) -> TagResponse:
        """Map a `TagRef` to a `TagResponse`."""
        return TagResponse(
            name=tag.name,
            sha=tag.sha,
            is_annotated=bool(tag.is_annotated),
            message=tag.message,
            tagger_name=tag.tagger_name,
            tagger_email=tag.tagger_email,
            tagged_at=tag.tagged_at,
        )

    @staticmethod
    def _to_release_response(release: Any) -> ReleaseResponse:
        """Map a `ReleaseRef` to a `ReleaseResponse`."""
        return ReleaseResponse(
            release_id=str(release.release_id),
            tag_name=release.tag_name,
            name=release.name,
            body=release.body,
            html_url=redact_url(release.html_url) or "",
            is_draft=bool(release.is_draft),
            is_prerelease=bool(release.is_prerelease),
            author_login=release.author_login,
            target_commitish=release.target_commitish,
            created_at=release.created_at,
            published_at=release.published_at,
        )
