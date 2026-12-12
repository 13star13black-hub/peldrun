# backend/omweb/services/source_control_facade/mixins/workspace_discovery_refs_mixin.py
"""
Workspace discovery — container enumeration and auto-registration.

Covers the following methods from the pre-split
``source_control_facade.py``:

    - _list_workspace_refs_in_container
    - _auto_register_git_repo

Together they implement the three-phase container scan (registered
workspaces → auto-register existing git repos → dedupe + sort).
``_auto_register_git_repo`` is the helper that materialises a
``WorkspaceRef`` for a directory that carries ``.git`` but no
``.peldrun/workspace.json`` marker.

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.workspace_manager
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403

from .._helpers import _utc_now


class WorkspaceDiscoveryRefsMixin:
    """Workspace container enumeration and auto-registration."""

    async def _list_workspace_refs_in_container(
        self, container: Path
    ) -> list[Any]:
        """
        Enumerate every Git workspace inside a container directory.

        Three discovery phases, in order:

        Phase 1 — REGISTERED WORKSPACES.
            Each immediate child (or the container itself, for the
            legacy one-repo layout) that carries both a `.git`
            directory and a `.peldrun/workspace.json` marker is
            resolved through `workspace_manager.get_workspace`. If
            the manager cannot resolve the ID (registry drift,
            multi-process deployment, or a corrupt registry), the
            marker data is used to reconstruct a `WorkspaceRef`
            and re-register it, so the caller never sees a valid
            on-disk workspace as "missing".

        Phase 2 — AUTO-REGISTRATION OF EXISTING GIT REPOS.
            Any immediate child (or the container itself) that
            carries a `.git` directory but NO marker is treated
            as an existing repository the user created before
            PELDRUN (the common case for external projects whose
            `workspace_path` points at a live working tree). It is
            auto-registered with a deterministic workspace_id
            derived from the absolute path, a marker file is
            written, and the resulting `WorkspaceRef` is returned.
            Users can opt out per-repo by creating
            `<repo>/.peldrun/IGNORE`.

        Phase 3 — FILTER AND SORT.
            Duplicates are dropped by workspace_id, and the final
            list is sorted by `created_at` ascending so the UI
            receives a stable ordering across re-renders.

        Encoding note:
            Markers are read with `utf-8-sig`. Some editors (and
            Windows PowerShell 5.1's `Set-Content -Encoding UTF8`)
            prepend a UTF-8 BOM; reading with plain `utf-8` raises
            `JSONDecodeError`, which previously caused the marker
            to be silently skipped. `workspace.py::_read_workspace_marker`
            already uses `utf-8-sig` for the same reason; this
            method now matches that behavior.
        """
        results: list[Any] = []
        if not container.exists() or not container.is_dir():
            return results

        # ---- Phase 1: registered workspaces -----------------------
        candidate_dirs: list[Path] = []
        try:
            for child in container.iterdir():
                if not child.is_dir():
                    continue
                if child.name.startswith("."):
                    continue
                if not (child / ".git").exists():
                    continue
                if not (
                    child / ".peldrun" / "workspace.json"
                ).exists():
                    continue
                candidate_dirs.append(child)
        except OSError as exc:
            logger.warning(
                "_list_workspace_refs_in_container: could not "
                "iterate container %r: %s",
                str(container),
                type(exc).__name__,
            )
            return results

        legacy_git = container / ".git"
        legacy_marker = container / ".peldrun" / "workspace.json"
        if legacy_git.exists() and legacy_marker.exists():
            candidate_dirs.append(container)

        for candidate in candidate_dirs:
            try:
                import json as _json
                marker_data = _json.loads(
                    (
                        candidate / ".peldrun" / "workspace.json"
                    ).read_text(encoding="utf-8-sig")
                )
            except (OSError, _json.JSONDecodeError) as exc:
                logger.warning(
                    "_list_workspace_refs_in_container: could not "
                    "parse marker at %r: %s: %s",
                    str(candidate),
                    type(exc).__name__,
                    exc,
                )
                continue
            if not isinstance(marker_data, dict):
                logger.warning(
                    "_list_workspace_refs_in_container: marker at "
                    "%r is not a JSON object; skipping.",
                    str(candidate),
                )
                continue
            ws_id = marker_data.get("workspace_id")
            if not isinstance(ws_id, str) or not ws_id:
                logger.warning(
                    "_list_workspace_refs_in_container: marker at "
                    "%r has no 'workspace_id' field; skipping.",
                    str(candidate),
                )
                continue
            try:
                ws_ref = self.workspace_manager.get_workspace(ws_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "_list_workspace_refs_in_container: could not "
                    "resolve workspace %r: %s",
                    ws_id,
                    type(exc).__name__,
                )
                ws_ref = None

            if ws_ref is None:
                # Fallback: reconstruct the WorkspaceRef from the
                # marker data and re-register it so this and every
                # subsequent call sees the same state. The marker
                # file on disk is authoritative for workspaces that
                # survive a restart or were created by another
                # process.
                try:
                    recovered = (
                        self.workspace_manager._deserialize_workspace(
                            marker_data
                        )
                    )
                except Exception:  # noqa: BLE001
                    recovered = None

                if recovered is not None:
                    try:
                        recovered = replace(
                            recovered,
                            workspace_path=str(candidate.resolve()),
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        self.workspace_manager.register_workspace(
                            recovered
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    ws_ref = recovered
                    logger.info(
                        "_list_workspace_refs_in_container: "
                        "recovered workspace %r from marker at %r "
                        "(workspace_manager.get_workspace returned "
                        "None).",
                        ws_id,
                        str(candidate),
                    )

            if ws_ref is not None:
                results.append(ws_ref)
            else:
                logger.warning(
                    "_list_workspace_refs_in_container: workspace "
                    "%r present in marker at %r but could not be "
                    "resolved or reconstructed.",
                    ws_id,
                    str(candidate),
                )

        # ---- Phase 2: auto-register existing git repos -----------
        #
        # Any direct child (or the container itself) that has a
        # `.git` directory but NO `.peldrun/workspace.json` marker
        # is treated as an existing repository the user created
        # outside of PELDRUN. This is the normal state for an
        # external project whose `workspace_path` points at a live
        # working tree: the user chose that directory because it
        # already contained their repository, and expects the
        # source-control panel to operate on it. Without
        # auto-registration such a repository is invisible to
        # every source-control endpoint, and the UI loops forever
        # on an empty list.
        auto_candidates: list[Path] = []
        if (container / ".git").exists() and not (
            container / ".peldrun" / "workspace.json"
        ).exists():
            auto_candidates.append(container)
        try:
            for child in container.iterdir():
                if not child.is_dir():
                    continue
                if child.name.startswith("."):
                    continue
                if not (child / ".git").exists():
                    continue
                if (child / ".peldrun" / "workspace.json").exists():
                    continue  # handled in Phase 1
                auto_candidates.append(child)
        except OSError:
            pass

        for candidate in auto_candidates:
            # Users can opt out per-repo with a zero-byte marker.
            if (candidate / ".peldrun" / "IGNORE").exists():
                logger.info(
                    "_list_workspace_refs_in_container: skipping "
                    "auto-registration of %r (IGNORE marker).",
                    str(candidate),
                )
                continue
            auto_ws = await self._auto_register_git_repo(candidate)
            if auto_ws is not None:
                results.append(auto_ws)

        # ---- Phase 3: dedupe and sort ----------------------------
        seen_ids: set[str] = set()
        unique_results: list[Any] = []
        for ws in results:
            if ws.workspace_id in seen_ids:
                continue
            seen_ids.add(ws.workspace_id)
            unique_results.append(ws)

        unique_results.sort(
            key=lambda w: w.created_at or _utc_now()
        )
        return unique_results

    async def _auto_register_git_repo(
        self, path: Path
    ) -> Optional[Any]:
        """
        Auto-register an existing Git repository as a workspace.

        Called from `_list_workspace_refs_in_container` for any
        repository that has a `.git` directory but no
        `.peldrun/workspace.json` marker. The workspace_id is
        derived deterministically from the absolute path, so the
        same repository always maps to the same ID across process
        restarts. The workspace is persisted to the registry and a
        marker file is written, so subsequent scans take the
        Phase 1 path and skip this method entirely.

        The Git branch and HEAD SHA are read from the repository
        itself so the returned WorkspaceRef is accurate on the
        first call (a lazy refresh would return empty fields that
        break the approval flow).

        Returns None when registration fails (permissions, path
        inaccessible, missing domain imports). The caller logs the
        failure and continues.
        """
        import asyncio as _asyncio
        import hashlib
        import subprocess as _subprocess

        try:
            resolved = path.resolve()
        except OSError:
            return None

        stable_hash = hashlib.sha256(
            str(resolved).encode("utf-8")
        ).hexdigest()[:16]
        workspace_id = f"ws_auto_{stable_hash}"

        # Already registered? Return it as-is.
        try:
            existing = self.workspace_manager.get_workspace(
                workspace_id
            )
        except Exception:  # noqa: BLE001
            existing = None
        if existing is not None:
            return existing

        # Read Git state (non-blocking).
        async def _git(*args: str):
            try:
                return await _asyncio.to_thread(
                    _subprocess.run,
                    ["git", *args],
                    cwd=str(resolved),
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            except Exception:  # noqa: BLE001
                return None

        branch_res = await _git(
            "rev-parse", "--abbrev-ref", "HEAD"
        )
        branch = "main"
        if branch_res is not None and branch_res.returncode == 0:
            candidate_branch = branch_res.stdout.strip()
            if candidate_branch and candidate_branch != "HEAD":
                branch = candidate_branch

        head_res = await _git("rev-parse", "HEAD")
        head_sha = ""
        if head_res is not None and head_res.returncode == 0:
            candidate_sha = head_res.stdout.strip().lower()
            if len(candidate_sha) in (40, 64) and all(
                c in "0123456789abcdef" for c in candidate_sha
            ):
                head_sha = candidate_sha

        remote_res = await _git("config", "--get", "remote.origin.url")
        repository_id = resolved.name
        if remote_res is not None and remote_res.returncode == 0:
            url = remote_res.stdout.strip()
            if url:
                url = url.rstrip("/")
                if url.endswith(".git"):
                    url = url[:-4]
                for sep in ("/", ":"):
                    if sep in url:
                        url = url.rsplit(sep, 1)[-1]
                if url:
                    repository_id = url

        # Local import: the domain models are not imported at
        # module scope in the facade, to keep the import graph
        # flat. The try/except covers both package layouts.
        try:
            from integrations.source_control.domain.models import (
                WorkspaceRef,
                WorkspaceStatus,
            )
            from integrations.source_control.domain.enums import (
                ProviderId,
            )
        except ImportError:
            try:
                from backend.integrations.source_control.domain.models import (  # type: ignore[no-redef]
                    WorkspaceRef,
                    WorkspaceStatus,
                )
                from backend.integrations.source_control.domain.enums import (  # type: ignore[no-redef]
                    ProviderId,
                )
            except ImportError:
                logger.warning(
                    "_auto_register_git_repo: domain models are "
                    "unavailable; skipping auto-registration of "
                    "%r.",
                    str(resolved),
                )
                return None

        now = _utc_now()
        try:
            created_at = datetime.fromtimestamp(
                resolved.stat().st_ctime, tz=timezone.utc
            )
        except Exception:  # noqa: BLE001
            created_at = now

        ws = WorkspaceRef(
            workspace_id=workspace_id,
            repository_id=repository_id,
            provider=ProviderId.GITHUB,
            workspace_path=str(resolved),
            current_branch=branch,
            base_sha=head_sha,
            head_sha=head_sha,
            is_worktree=False,
            is_clean=True,
            status=WorkspaceStatus.READY,
            created_at=created_at,
            updated_at=now,
            metadata={
                "auto_registered": True,
                "source": "container_scan",
            },
        )

        try:
            self.workspace_manager.register_workspace(ws)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "_auto_register_git_repo: could not register "
                "%r: %s",
                str(resolved),
                type(exc).__name__,
            )
            return None

        logger.info(
            "_auto_register_git_repo: registered existing git "
            "repo at %r as workspace %r (repository_id=%r, "
            "branch=%r).",
            str(resolved),
            workspace_id,
            repository_id,
            branch,
        )
        return ws
