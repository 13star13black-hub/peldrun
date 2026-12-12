# backend/omweb/services/source_control_facade/mixins/workspace_lifecycle_mixin.py
"""
Workspace lifecycle — listing, creation, and lookup.

Covers the following methods from the pre-split
``source_control_facade.py``:

    - list_workspaces_by_chat
    - list_workspaces_by_project
    - create_workspace
    - get_workspace
    - get_workspace_by_chat  (three-strategy resolution)

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.workspace_manager
    - self.registry
    - self.policy_engine
    - (uses _default_provider_id, _require_token, _resolve_repo,
       _resolve_workspace_base_dir, _list_workspace_refs_in_container)
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403

from .._helpers import _utc_now


class WorkspaceLifecycleMixin:
    """Workspace listing, creation, and lookup."""

    # ------------------------------------------------------------------
    # 5. Workspaces, Diffs & CI Checks (listing + creation)
    # ------------------------------------------------------------------

    async def list_workspaces_by_chat(
        self, chat_id: str
    ) -> list[WorkspaceResponse]:
        """
        Return every workspace visible to a chat, newest first.

        The "visible" set is the set of repositories inside the
        CONTAINER the chat resolves to, not the set of
        repositories bound to the chat. This distinction is
        deliberate: workspace ownership follows the PROJECT, not
        the chat, so a chat inside a project sees every
        repository the project hosts. A standalone chat sees only
        the repositories inside its own `files/` directory.

        Returns an empty list when:
            - the chat's container does not exist yet,
            - the container exists but is empty, or
            - the chat_id cannot be resolved to a container.

        The caller (UI) uses an empty list to decide whether to
        prompt the user to create a first workspace.
        """
        if not chat_id:
            return []
        try:
            container = await self._resolve_workspace_base_dir(
                chat_id
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "list_workspaces_by_chat: could not resolve "
                "container for chat %r: %s",
                chat_id,
                type(exc).__name__,
            )
            return []

        refs = await self._list_workspace_refs_in_container(
            container
        )
        return [
            WorkspaceResponse(
                workspace_id=ws.workspace_id,
                repository_id=ws.repository_id,
                current_branch=ws.current_branch,
                base_sha=ws.base_sha,
                head_sha=ws.head_sha,
                is_dirty=not ws.is_clean,
                created_at=ws.created_at,
            )
            for ws in refs
        ]

    async def list_workspaces_by_project(
        self, project_id: str
    ) -> list[WorkspaceResponse]:
        """
        Return every workspace hosted by a project, newest first.

        Unlike `list_workspaces_by_chat`, this method does not
        need a chat: it addresses the project directly, which is
        what the standalone `SourceControlWorkspacePanel` uses
        when it is opened from a project dashboard (without a
        specific chat context).

        The container resolution mirrors
        `_workspace_dir_from_project`: internal projects use the
        canonical `storage/projects/<pid>/workspace/` directory;
        external projects use their configured absolute path. An
        unknown project, a project without a workspace directory,
        or a project whose external path no longer exists yields
        an empty list.
        """
        if not project_id:
            return []
        try:
            from omweb.project_manager import project_manager
        except ImportError:
            return []
        try:
            project = project_manager.get_project(project_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "list_workspaces_by_project: get_project(%r) "
                "failed: %s",
                project_id,
                type(exc).__name__,
            )
            return []
        if not isinstance(project, dict):
            return []

        container = self._workspace_dir_from_project(project)
        if container is None:
            return []

        refs = await self._list_workspace_refs_in_container(
            container
        )
        return [
            WorkspaceResponse(
                workspace_id=ws.workspace_id,
                repository_id=ws.repository_id,
                current_branch=ws.current_branch,
                base_sha=ws.base_sha,
                head_sha=ws.head_sha,
                is_dirty=not ws.is_clean,
                created_at=ws.created_at,
            )
            for ws in refs
        ]

    async def create_workspace(
        self, payload: CreateWorkspaceRequest, chat_id: Optional[str] = None
    ) -> WorkspaceResponse:
        """Create an isolated local workspace bound to a real repository."""
        # Use the provider explicitly requested by the caller, falling
        # back to the default provider when the request does not name
        # one. The previous implementation always used the default
        # provider, silently ignoring `payload.provider`.
        provider_name = getattr(payload, "provider", None) or ""
        provider_id = (
            ProviderId(provider_name.strip().lower())
            if provider_name
            else self._default_provider_id()
        )
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)

        # NOTE: `repository_id` is a string, but the current adapter
        # expects a `RepositoryRef`. See the module docstring.
        repo = await self._resolve_repo(
            adapter, payload.repository_id, provider_id, token
        )

        policy_ctx = PolicyResolutionContext(
            operation="create_workspace",
            provider=provider_id,
            repository=repo,
            target_branch=getattr(payload, "branch_name", None),
            actor="agent",
        )
        self.policy_engine.require(policy_ctx)

        # Resolve the CONTAINER inside which the repository
        # subfolder will be created. The container depends on the
        # chat's owner:
        #
        #   - Project chat (internal) -> storage/projects/<pid>/workspace/
        #   - Project chat (external) -> <project.workspace_path>/
        #   - Standalone chat        -> storage/chats/<cid>/files/
        #   - No chat_id             -> self._workspace_root
        #
        # `_resolve_workspace_base_dir` is the single source of
        # truth for this decision; `get_workspace_by_chat` and
        # `delete_workspace` route through the same helper, which
        # is what guarantees that all three methods agree on where
        # a given chat's repository lives.
        target_path: Optional[Path] = None
        repo_folder_name: str = ""
        if chat_id:
            target_path = await self._resolve_workspace_base_dir(
                chat_id
            )

            # Derive the subfolder name the workspace manager will
            # create. The same derivation runs inside the manager
            # (see `_derive_repository_folder_name` in
            # `git/workspace.py`); duplicating it here is what lets
            # the pre-check below test the exact path the manager
            # will materialize.
            for _attr in ("name", "repository_name"):
                _val = getattr(repo, _attr, None)
                if _val:
                    repo_folder_name = str(_val)
                    break
            if not repo_folder_name:
                _full = getattr(repo, "full_name", None) or ""
                if "/" in _full:
                    repo_folder_name = _full.rsplit("/", 1)[-1]
            if not repo_folder_name:
                repo_folder_name = (
                    getattr(repo, "repository_id", "") or "repo"
                )

            # Pre-check: block only when THIS specific repository
            # is already present in the container.
            #
            # The previous version blocked on any `.git` anywhere
            # under `files/`, which was correct for the
            # one-workspace-per-chat design but is now actively
            # wrong: with the Project Workspace integration, a
            # project's workspace directory is a CONTAINER for
            # multiple repositories, and the second `create_workspace`
            # call (for a different repo, in the same project)
            # would be rejected even though the target subfolder is
            # clean. Checking `<container>/<repo_folder>/.git`
            # keeps the "don't create duplicate entries for the
            # same repo" protection while allowing different repos
            # to coexist inside one project workspace.
            candidate_path = target_path / repo_folder_name
            if (
                candidate_path.exists()
                and (candidate_path / ".git").exists()
            ):
                raise ValidationError(
                    f"The repository '{repo_folder_name}' already "
                    f"has a workspace at '{candidate_path}'. Delete "
                    f"the existing workspace first if you want to "
                    f"re-create it, or select a different "
                    f"repository.",
                    details={
                        "chat_id": chat_id,
                        "repository_folder": repo_folder_name,
                        "workspace_path": str(candidate_path),
                    },
                )

        # Pass `auth_token` so that private repositories can be
        # cloned. The previous implementation dropped the token
        # before this call, which made every private-repo clone via
        # the UI fail with an authentication error from the provider
        # even though the token was already resolved above.
        #
        # `metadata={"chat_id": chat_id}` is threaded through to the
        # workspace marker. It is what allows `get_workspace_by_chat`
        # to disambiguate which workspace inside a shared project
        # workspace belongs to a specific chat when the project has
        # multiple repositories.
        ws_ref = await self.workspace_manager.create_workspace(
            repo=repo,
            base_sha=getattr(payload, "base_sha", None),
            source_branch=getattr(payload, "branch_name", None),
            use_worktree=True,
            target_path=target_path,
            auth_token=token,
            metadata=({"chat_id": chat_id} if chat_id else None),
        )

        self._audit(
            AuditEventType.WORKSPACE_CREATE,
            action="create_workspace",
            message=f"Created workspace '{ws_ref.workspace_id}'.",
            payload={
                "workspace_id": ws_ref.workspace_id,
                "repository_id": ws_ref.repository_id,
                "current_branch": ws_ref.current_branch,
            },
            repository_id=ws_ref.repository_id,
            provider=provider_id.value,
            workspace_id=ws_ref.workspace_id,
            actor="agent",
        )

        return WorkspaceResponse(
            workspace_id=ws_ref.workspace_id,
            repository_id=ws_ref.repository_id,
            current_branch=ws_ref.current_branch,
            base_sha=ws_ref.base_sha,
            head_sha=ws_ref.head_sha,
            is_dirty=not ws_ref.is_clean,
            created_at=ws_ref.created_at,
        )

    async def get_workspace(self, workspace_id: str) -> WorkspaceResponse:
        """Retrieve a workspace."""
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )
        return WorkspaceResponse(
            workspace_id=ws_ref.workspace_id,
            repository_id=ws_ref.repository_id,
            current_branch=ws_ref.current_branch,
            base_sha=ws_ref.base_sha,
            head_sha=ws_ref.head_sha,
            is_dirty=not ws_ref.is_clean,
            created_at=ws_ref.created_at,
        )

    async def get_workspace_by_chat(self, chat_id: str) -> Optional[WorkspaceResponse]:
        """
        Return the workspace bound to a chat, if one exists.

        Resolution order:

            1. If ``storage/chats/<chat_id>/files/.peldrun/workspace.json``
               exists, use it as the authoritative source. This file is
               written by the workspace manager at clone time and
               survives server restarts. It is the only source that
               works when the in-memory registry was lost (e.g. after
               a process restart or a hot reload).

            2. Search the in-memory workspace registry for an entry
               whose path matches the chat's files folder.

            3. Search the durable operation journal for a completed
               operation bound to that folder.

        Returns ``None`` when none of the three sources can resolve a
        workspace, which tells the caller that the chat is empty and a
        fresh ``create_workspace`` call is appropriate.
        """
        from pathlib import Path
        import json as _json

        # Resolve the CONTAINER inside which this chat's workspace
        # lives. This is the same helper `create_workspace` uses,
        # so the two methods can never disagree about the layout.
        # Handles three cases:
        #
        #   - Project chat (internal) -> storage/projects/<pid>/workspace/
        #   - Project chat (external) -> <project.workspace_path>/
        #   - Standalone chat        -> storage/chats/<cid>/files/
        #
        # The previous implementation hardcoded the standalone-chat
        # path and therefore could not find any workspace whose
        # owning chat belonged to a project: after a server restart
        # (which clears the in-memory registry) the chat was
        # reported as empty even though its Git repository was
        # sitting under `storage/projects/<pid>/workspace/<repo>/`.
        try:
            expected_path = await self._resolve_workspace_base_dir(
                chat_id
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "get_workspace_by_chat: could not resolve base "
                "dir for %r: %s",
                chat_id,
                type(exc).__name__,
            )
            return None

        # ---- Strategy 1: .peldrun/workspace.json on disk ----
        #
        # Two physical layouts are supported:
        #
        #   1. Legacy: `<container>/.peldrun/workspace.json` — the
        #      repository was cloned directly into the container
        #      (historical one-workspace-per-chat design).
        #   2. Modern: `<container>/<repo>/.peldrun/workspace.json`
        #      — the repository lives in a per-repository
        #      subfolder. In a PROJECT workspace, the container is
        #      the project's `workspace/` directory, so several
        #      repositories can coexist side by side.
        #
        # DISAMBIGUATION RULES:
        #
        #   - When the container holds exactly ONE marker, that
        #     marker wins unconditionally. This preserves backward
        #     compatibility with workspaces created before the
        #     `metadata.chat_id` field existed.
        #   - When the container holds MULTIPLE markers, the one
        #     whose `metadata.chat_id` matches the requested chat
        #     wins. If NONE matches, the method refuses to guess
        #     and returns None: guessing would silently attach
        #     this chat to another chat's repository, which is
        #     strictly worse than showing "no workspace".
        candidate_markers: list[Path] = []
        try:
            legacy_marker = (
                expected_path / ".peldrun" / "workspace.json"
            )
            if legacy_marker.exists():
                candidate_markers.append(legacy_marker)
            for child in expected_path.iterdir():
                if not child.is_dir() or child.name.startswith("."):
                    continue
                sub_marker = (
                    child / ".peldrun" / "workspace.json"
                )
                if sub_marker.exists():
                    candidate_markers.append(sub_marker)
        except OSError:
            pass

        marker_path: Optional[Path] = None
        if len(candidate_markers) == 1:
            marker_path = candidate_markers[0]
        elif len(candidate_markers) > 1:
            for _candidate in candidate_markers:
                try:
                    _data = _json.loads(
                        _candidate.read_text(encoding="utf-8")
                    )
                except (OSError, _json.JSONDecodeError):
                    continue
                if not isinstance(_data, dict):
                    continue
                _meta = _data.get("metadata") or {}
                if (
                    isinstance(_meta, dict)
                    and _meta.get("chat_id") == chat_id
                ):
                    marker_path = _candidate
                    break

        if marker_path is not None:
            # The directory that actually contains `.git` is the
            # marker's grandparent: `<container>/<repo>/` for the
            # modern layout, `<container>/` for the legacy one.
            actual_workspace_path = marker_path.parent.parent
            try:
                # `utf-8-sig` tolerates the BOM that Windows
                # PowerShell 5.1 (and some editors) prepend to
                # JSON files it writes. Without it, a BOM-prefixed
                # marker raises JSONDecodeError and the workspace
                # is silently invisible to this endpoint — the
                # same class of bug already documented in
                # `workspace.py::_read_workspace_marker`.
                raw = marker_path.read_text(encoding="utf-8-sig")
                data = _json.loads(raw)
                ws_id = data.get("workspace_id")

                # Determine the ACTUAL branch from git. The marker
                # file records the branch at clone time, but the
                # agent (or the user) may have switched branches
                # since then (e.g. `git checkout -b docs/...`). We
                # always ask git for the truth so the frontend
                # creates the push operation against the right
                # branch and the policy engine does not refuse the
                # request because it thinks we are on `main`.
                #
                # `git rev-parse` MUST run in the directory that
                # actually contains `.git`. With the subfolder
                # layout, that directory is `actual_workspace_path`
                # (e.g. `files/peldrun/`), NOT `files/`. Running
                # the command from `files/` would fail with a
                # "not a git repository" error and the fallback
                # value from the marker would be used instead.
                actual_branch = str(data.get("current_branch") or "main")
                try:
                    import asyncio as _asyncio
                    import subprocess as _subprocess
                    res = await _asyncio.to_thread(
                        _subprocess.run,
                        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                        cwd=str(actual_workspace_path),
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if (
                        res.returncode == 0
                        and res.stdout.strip()
                        and res.stdout.strip() != "HEAD"
                    ):
                        actual_branch = res.stdout.strip()
                except Exception:
                    pass

                if ws_id:
                    # Try the live registry first so is_dirty/head_sha
                    # reflect the current state.
                    live = self.workspace_manager.get_workspace(ws_id)
                    if live is not None:
                        return WorkspaceResponse(
                            workspace_id=live.workspace_id,
                            repository_id=live.repository_id,
                            current_branch=actual_branch,
                            base_sha=live.base_sha,
                            head_sha=live.head_sha,
                            is_dirty=not live.is_clean,
                            created_at=live.created_at,
                        )
                    # Otherwise return the values captured in the
                    # marker file at clone time. The caller only needs
                    # workspace_id, repository_id, and current_branch
                    # to skip step 1; a slightly stale head_sha is
                    # harmless because the next approval request
                    # recomputes the diff from disk anyway.
                    created_at_raw = data.get("created_at")
                    try:
                        created_at = (
                            datetime.fromisoformat(created_at_raw)
                            if isinstance(created_at_raw, str)
                            else _utc_now()
                        )
                    except (ValueError, TypeError):
                        created_at = _utc_now()
                    return WorkspaceResponse(
                        workspace_id=ws_id,
                        repository_id=str(data.get("repository_id") or ""),
                        current_branch=actual_branch,
                        base_sha=str(data.get("base_sha") or "HEAD"),
                        head_sha=data.get("head_sha"),
                        is_dirty=bool(data.get("is_dirty", False)),
                        created_at=created_at,
                    )
            except (OSError, _json.JSONDecodeError, ValueError):
                # Marker is corrupt or unreadable; fall through to
                # the registry and journal strategies.
                pass

        # ---- Strategy 2: in-memory workspace registry ----
        #
        # Mirrors Strategy 1's disambiguation rules: a workspace
        # matches when its path equals the container (legacy) or
        # is a direct child of it (modern). When more than one
        # workspace matches, the one whose `metadata.chat_id`
        # names this chat is preferred. When no matching workspace
        # carries a `chat_id` and more than one match exists, the
        # method refuses to guess.
        all_workspaces = []
        if hasattr(self.workspace_manager, "list_workspaces"):
            try:
                all_workspaces = self.workspace_manager.list_workspaces()
            except Exception:
                pass
        elif hasattr(self.workspace_manager, "_workspaces"):
            all_workspaces = list(self.workspace_manager._workspaces.values())

        try:
            expected_resolved = expected_path.resolve()
        except (OSError, ValueError):
            expected_resolved = expected_path

        path_matches: list[Any] = []
        for ws in all_workspaces:
            ws_path = getattr(ws, "workspace_path", "") or ""
            try:
                ws_resolved = Path(ws_path).resolve()
            except (OSError, ValueError):
                continue
            if (
                ws_resolved == expected_resolved
                or ws_resolved.parent == expected_resolved
            ):
                path_matches.append(ws)

        selected_ws: Optional[Any] = None
        if len(path_matches) == 1:
            selected_ws = path_matches[0]
        elif len(path_matches) > 1:
            for ws in path_matches:
                meta = getattr(ws, "metadata", None) or {}
                if (
                    isinstance(meta, dict)
                    and meta.get("chat_id") == chat_id
                ):
                    selected_ws = ws
                    break

        if selected_ws is not None:
            return WorkspaceResponse(
                workspace_id=selected_ws.workspace_id,
                repository_id=selected_ws.repository_id,
                current_branch=selected_ws.current_branch,
                base_sha=selected_ws.base_sha,
                head_sha=selected_ws.head_sha,
                is_dirty=not selected_ws.is_clean,
                created_at=selected_ws.created_at,
            )

        # ---- Strategy 3: durable operation journal ----
        #
        # Same disambiguation rules as Strategies 1 and 2. The
        # journal rarely holds more than one workspace for a
        # single chat, but the filter is uniform across all three
        # strategies so a future call-site cannot accidentally
        # observe a different result depending on which strategy
        # matched first.
        journal_matches: list[Any] = []
        try:
            operations = await self.operation_service.list_operations()
            for op in operations or ():
                if not op.workspace_id:
                    continue
                ws_ref = self.workspace_manager.get_workspace(
                    op.workspace_id
                )
                if ws_ref is None:
                    continue
                try:
                    ws_resolved = Path(
                        ws_ref.workspace_path
                    ).resolve()
                except (OSError, ValueError):
                    continue
                if (
                    ws_resolved == expected_resolved
                    or ws_resolved.parent == expected_resolved
                ):
                    journal_matches.append(ws_ref)
        except Exception:
            pass

        selected_journal_ws: Optional[Any] = None
        if len(journal_matches) == 1:
            selected_journal_ws = journal_matches[0]
        elif len(journal_matches) > 1:
            for ws in journal_matches:
                meta = getattr(ws, "metadata", None) or {}
                if (
                    isinstance(meta, dict)
                    and meta.get("chat_id") == chat_id
                ):
                    selected_journal_ws = ws
                    break

        if selected_journal_ws is not None:
            return WorkspaceResponse(
                workspace_id=selected_journal_ws.workspace_id,
                repository_id=selected_journal_ws.repository_id,
                current_branch=selected_journal_ws.current_branch,
                base_sha=selected_journal_ws.base_sha,
                head_sha=selected_journal_ws.head_sha,
                is_dirty=not selected_journal_ws.is_clean,
                created_at=selected_journal_ws.created_at,
            )

        return None
