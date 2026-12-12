# backend/omweb/services/source_control_facade/mixins/operations_push_mixin.py
"""
Durable operations — push execution.

Covers the ``push_approved_branch`` method (Section 6, part 2) of
the pre-split ``source_control_facade.py``. This is the single
largest method in the module and owns the whole push pipeline:

    - approval ticket consumption with diff-integrity verification
    - protected-branch policy (local + remote tri-state)
    - commit-before-push
    - actual branch detection (git rev-parse)
    - push via GitPushManager
    - false-success detection (local SHA vs remote SHA)
    - workspace base_sha advance after successful push

Every line of the method body, docstring, and inline comment is
copied verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.operation_service
    - self.workspace_manager
    - self.diff_engine
    - self.approval_gate
    - self.policy_engine
    - self.push_manager
    - self.registry
    - (uses read_settings, _load_branch_policy_from_settings,
       _check_remote_protection, _require_token, _audit)
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403


class OperationsPushMixin:
    """Durable operations — push execution."""

    async def push_approved_branch(
        self, operation_id: str, payload: PushBranchRequest
    ) -> PushBranchResponse:
        """Push a branch after validating the approval and diff integrity."""
        record = await self.operation_service.try_get_operation(operation_id)
        if record is None:
            raise NotFoundError(
                f"Operation '{operation_id}' was not found."
            )

        if not record.workspace_id:
            raise ValidationError(
                f"Operation '{operation_id}' has no bound workspace."
            )

        ws_ref = self.workspace_manager.get_workspace(record.workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Bound workspace '{record.workspace_id}' was not found."
            )

        # Recompute the current diff hash and verify it matches the
        # ticket before consuming.
        current_summary: DiffSummary = await self.diff_engine.compute_diff(
            workspace_id=record.workspace_id,
            base_sha=record.base_sha or None,
            include_patch=True,
            workspace_path=ws_ref.workspace_path,
        )
        current_hash = (
            current_summary.sha256()
            if hasattr(current_summary, "sha256")
            else ""
        )
        if not current_hash:
            raise ValidationError(
                "Cannot verify diff hash: DiffSummary has no sha256()."
            )

        # Resolve the provider identifier early. Both the policy
        # check and the token lookup need it, and the policy check
        # must run BEFORE the approval ticket is consumed.
        provider_id = (
            record.provider
            if isinstance(record.provider, ProviderId)
            else ProviderId(str(record.provider))
        )

        # Enforce the protected-branch rule before touching the remote.
        # This check is kept FIRST (before the policy check) so that a
        # push to a protected branch always yields PermissionDeniedError,
        # which is the specific error the UI shows for this case.
        ticket = self.approval_gate.get_ticket(payload.approval_id)
        if ticket is None and record.approval_id == payload.approval_id and hasattr(self.approval_gate, "restore_ticket"):
            ticket = self.approval_gate.restore_ticket(
                approval_id=record.approval_id,
                operation_id=record.operation_id,
                repository_id=record.repository_id,
                operation=record.kind,
                base_sha=record.base_sha or "HEAD",
                diff_sha256=record.diff_sha256 or "",
                target_branch=record.target_branch or "",
                approved_by_user=True,
                created_at=record.created_at,
            )
        if ticket is None:
            raise ValidationError(
                f"Approval ticket '{payload.approval_id}' is not known."
            )
        # Protected-branch decision — Task 1.2 integration.
        #
        # Historically, this block refused any push whose target
        # matched the hardcoded protected patterns, regardless of the
        # user's settings or GitHub's actual protection configuration.
        # The new logic respects THREE inputs, in priority order:
        #
        #   1. `user_override_protected` — branches the owner has
        #      explicitly exempted. Treated as unprotected UNLESS the
        #      remote itself reports them as protected (GitHub is
        #      still authoritative).
        #
        #   2. `remote_protection` — the tri-state answer from
        #      GitHub's branch-protection API (Task 1.2). When
        #      GitHub says the branch is NOT protected (404 on the
        #      protection endpoint), the push proceeds — GitHub is
        #      the authoritative source of truth for its own rules.
        #
        #   3. `allow_push_to_protected` — the user's fallback
        #      policy. Only consulted when the branch is protected
        #      locally AND `auto_create_feature_branch` is False
        #      (i.e. the push is actually reaching the original
        #      protected target, not a redirected feature branch):
        #
        #          "never"  — refuse the push (current behavior).
        #          "ask"    — refuse UNLESS the remote explicitly
        #                     reports the branch as unprotected.
        #          "always" — allow the push (owner override).
        #
        # Settings load failures degrade gracefully to the historical
        # "refuse protected branches" behavior so that a broken
        # settings file never makes a push less safe.
        _settings: Optional[Any] = None
        _branch_policy: Optional[Any] = None
        try:
            _settings = await self.read_settings()
            _branch_policy = await self._load_branch_policy_from_settings()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "push_approved_branch: settings read failed (%s); "
                "falling back to historical protection rules.",
                type(exc).__name__,
            )

        if _branch_policy is not None:
            _matches_patterns = _branch_policy.matches(ticket.target_branch)
            _locally_protected = _branch_policy.is_protected(
                ticket.target_branch
            )
            _is_overridden = _matches_patterns and not _locally_protected
        else:
            _matches_patterns = is_protected_branch(ticket.target_branch)
            _locally_protected = _matches_patterns
            _is_overridden = False

        _mode = (
            getattr(_settings, "allow_push_to_protected", "never")
            if _settings is not None
            else "never"
        )

        # Read the owner-override flag from the operation metadata
        # (Task 2.2). When the user checked "Push directly to this
        # branch" on the Review screen, `create_operation` stored
        # this flag; here we honour it by skipping the local
        # protected-branch refusal. The remote (GitHub) is still
        # consulted below, so a genuinely-protected branch on
        # GitHub will still be refused.
        _force_protected = bool(
            dict(getattr(record, "metadata", {}) or {}).get(
                "force_protected_push", False
            )
        )

        # Early refusal for "never" mode: no token, no remote check,
        # no consume. The user has configured this branch as
        # push-forbidden. Skipped when `_force_protected` is True —
        # the user has explicitly overridden the setting for this
        # single operation.
        if _locally_protected and _mode == "never" and not _force_protected:
            raise PermissionDeniedError(
                f"Pushing to protected branch '{ticket.target_branch}' "
                "is forbidden by policy (allow_push_to_protected='never')."
            )

        # Fetch the token here so the remote-protection check (below)
        # and the subsequent push can share it. A missing or expired
        # credential fails BEFORE the approval ticket is consumed, so
        # the user never has to re-approve an unchanged diff.
        token = await self._require_token(provider_id)

        # Determine whether we need to consult the remote.
        _needs_remote_check = _is_overridden or (
            _locally_protected and _mode == "ask"
        )
        _remote_protection_for_policy: Optional[bool] = None
        if _needs_remote_check:
            _remote_protection_for_policy = await self._check_remote_protection(
                adapter=self.registry.get(provider_id.value),
                repository_id=record.repository_id,
                provider_id=provider_id,
                branch_name=ticket.target_branch,
                token=token,
            )

        # Verify the ticket's approval_scope covers protected-target
        # pushes (Task 1.3). This check runs BEFORE the policy engine
        # so that a user who was NOT asked about the protected scope
        # receives a clear, actionable message instead of a generic
        # "policy denied" error.
        #
        # The rule: when the target is locally protected AND the
        # remote did not explicitly report it as unprotected, the
        # ticket MUST carry `approval_scope="push_to_protected"`.
        # Otherwise, the user is being asked to perform a push that
        # they were never told would hit a protected branch.
        if _locally_protected and _remote_protection_for_policy is not False:
            _ticket_scope = getattr(ticket, "approval_scope", "push_branch")
            if _ticket_scope != "push_to_protected":
                raise PermissionDeniedError(
                    f"Approval ticket '{payload.approval_id}' was issued "
                    f"for a normal push, but branch '{ticket.target_branch}' "
                    f"is protected. The ticket does not cover the extra "
                    f"risk of pushing to a protected branch. "
                    f"Re-request approval with "
                    f"allow_push_to_protected='ask' in settings to "
                    f"receive a ticket with scope 'push_to_protected', "
                    f"or add '{ticket.target_branch}' to "
                    f"user_override_protected if you are certain the "
                    f"remote will accept it."
                )

        # Decide the effective protection state. `_remote_protection_for_policy`
        # is what we pass to the policy engine: `False` tells it to
        # skip its own local check (we already decided above);
        # `None` leaves the decision to the policy engine's own
        # `BranchPolicy` (which uses the historical defaults and is
        # already what non-protected branches expect).
        if _is_overridden:
            # The owner explicitly exempted this branch. Only the
            # remote can override their decision.
            if _remote_protection_for_policy is True:
                raise PermissionDeniedError(
                    f"Branch '{ticket.target_branch}' is protected on "
                    f"the remote, even though you overrode it locally. "
                    f"Remove it from 'user_override_protected' or "
                    f"disable remote branch protection first."
                )
            _remote_protection_for_policy = False
        elif _locally_protected:
            if _force_protected or _mode == "always":
                # Owner override (either per-operation or per-setting):
                # allow regardless of local patterns. The remote check
                # below still applies.
                _remote_protection_for_policy = False
            elif _mode == "ask":
                if _remote_protection_for_policy is not False:
                    raise PermissionDeniedError(
                        f"Branch '{ticket.target_branch}' is protected. "
                        f"To push, either: "
                        f"(1) check 'Push directly to this branch' on "
                        f"the Review screen, "
                        f"(2) set allow_push_to_protected='always', "
                        f"(3) add '{ticket.target_branch}' to "
                        f"user_override_protected, "
                        f"(4) disable branch protection on GitHub, or "
                        f"(5) enable auto-branching "
                        f"(auto_create_feature_branch=True)."
                    )
                _remote_protection_for_policy = False

        # Re-evaluate the policy at execution time, not only at the
        # moment the ticket was created. The user may have approved the
        # operation while the repository was still writable; if the
        # policy has changed since then (repository made read-only, new
        # branch protection rule, org-level restriction), the execution
        # must be refused. The check MUST run BEFORE `consume` so that
        # a valid ticket is never burned by a policy denial — the user
        # can retry after the policy is relaxed without re-approving.
        #
        # `remote_protection` is threaded through so the policy engine
        # honours the local decision we just made (or defers to the
        # remote when we did not reach one).
        policy_ctx = PolicyResolutionContext(
            operation="push_branch",
            provider=provider_id,
            target_branch=ticket.target_branch,
            source_branch=ws_ref.current_branch,
            actor="system",
            remote_protection=_remote_protection_for_policy,
        )
        self.policy_engine.require(policy_ctx)

        # Consume the ticket only after every local and policy check
        # has passed.
        consumed = self.approval_gate.consume(
            approval_id=payload.approval_id,
            expected_operation_id=operation_id,
            expected_repository_id=record.repository_id,
            expected_operation=record.kind,
            expected_base_sha=record.base_sha or ticket.base_sha,
            expected_diff_sha256=current_hash,
            expected_target_branch=record.target_branch or ticket.target_branch,
            actor="system",
            action_scope="push_branch",
        )

        # Transition to PUSHING before the remote side effect so that
        # a crash mid-push leaves a recoverable state.
        await self.operation_service.transition(
            operation_id,
            OperationStatus.PUSHING,
            metadata={"remote": getattr(payload, "remote_name", "origin")},
            actor="system",
        )

        # Commit the worktree changes before pushing. Without this
        # commit the branch has no new commits, so `git push` would
        # report "Everything up-to-date" and the UI would show a
        # false success while nothing reached the remote.
        #
        # The message is taken from the operation metadata (the
        # "Describe your changes" card in Manual Mode) and falls
        # back to a deterministic default. `stage_all=True` stages
        # every modified, added, or deleted file. `allow_empty=False`
        # makes the commit manager raise `WorkspaceDirtyError` when
        # there is nothing to commit — which is the correct behavior:
        # we do not want an empty commit, and the subsequent push
        # will correctly report "up-to-date".
        try:
            from integrations.source_control.git.commit import (
                get_default_commit_manager,
                CommitOptions,
            )
            from integrations.source_control.errors import WorkspaceDirtyError
        except ImportError:
            from backend.integrations.source_control.git.commit import (  # type: ignore[no-redef]
                get_default_commit_manager,
                CommitOptions,
            )
            from backend.integrations.source_control.errors import WorkspaceDirtyError  # type: ignore[no-redef]

        commit_mgr = get_default_commit_manager()
        record_meta = dict(getattr(record, "metadata", {}) or {})
        commit_message = (
            str(record_meta.get("title") or "").strip()
            or f"PELDRUN manual change ({operation_id[:8]})"
        )
        try:
            commit_ref = await commit_mgr.create_commit(
                workspace_id=record.workspace_id,
                message=commit_message,
                workspace_path=ws_ref.workspace_path,
                options=CommitOptions(stage_all=True, allow_empty=False),
            )
            logger.info(
                "push_approved_branch: committed %s before push",
                commit_ref.sha[:12],
            )
        except WorkspaceDirtyError:
            # Nothing to commit; the branch is already up to date
            # locally. The push below will report "up-to-date".
            pass

        # Determine the ACTUAL local branch that contains the commit.
        #
        # Reading `ws_ref.current_branch` here is unreliable: `ws_ref`
        # was captured at the top of this method, BEFORE
        # `create_operation` may have called `ensure_editable_branch`
        # to redirect a protected-branch push onto a new feature
        # branch. In that case the registry's `current_branch` still
        # points at the OLD branch (`main`), while the worktree is
        # actually on the new branch (`peldrun/manual-...`).
        #
        # Pushing `main:peldrun/manual-...` sends the OLD branch
        # (without the new commits) to the remote feature branch,
        # which Git reports as "Everything up-to-date" — a false
        # success. This was the exact bug behind the UI reporting
        # "Push Successful" while GitHub received nothing.
        #
        # Reading the current branch from Git directly is the
        # authoritative source of truth: the commit manager ran
        # `git commit` on whatever HEAD was, and `git rev-parse
        # --abbrev-ref HEAD` returns exactly that branch.
        import asyncio as _asyncio
        import subprocess as _subprocess

        _local_branch = ws_ref.current_branch
        try:
            # Offload to a worker thread. Calling
            # `subprocess.run` directly inside this async
            # function blocks the FastAPI event loop for the
            # entire Git invocation, which delays every
            # concurrent request. The push path is already the
            # slowest endpoint in the subsystem, so freezing
            # the loop here compounds the impact on unrelated
            # API calls.
            _head_res = await _asyncio.to_thread(
                _subprocess.run,
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=ws_ref.workspace_path,
                capture_output=True,
                text=True,
                timeout=5,
            )
            _detected = (
                _head_res.stdout.strip()
                if _head_res.returncode == 0
                else ""
            )
            if _detected and _detected != "HEAD":
                _local_branch = _detected
                if _local_branch != ws_ref.current_branch:
                    logger.info(
                        "push_approved_branch: registry branch "
                        "('%s') differs from actual git HEAD "
                        "('%s'); using git HEAD for push.",
                        ws_ref.current_branch,
                        _local_branch,
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "push_approved_branch: could not read git HEAD "
                "(%s); falling back to ws_ref.current_branch.",
                type(exc).__name__,
            )

        # Safety net: `push_branch` is supposed to push exactly ONE
        # ref. Passing a local branch that does not match what the
        # remote branch name suggests would silently push the wrong
        # ref. Warn (but proceed) when the two disagree so an
        # operator can spot the mismatch in the logs.
        if _local_branch != consumed.target_branch:
            logger.info(
                "push_approved_branch: pushing local '%s' → "
                "remote '%s' (they differ; this is correct for "
                "auto-branch redirects).",
                _local_branch,
                consumed.target_branch,
            )

        try:
            push_result: PushResult = await self.push_manager.push_branch(
                workspace_id=record.workspace_id,
                local_branch=_local_branch,
                remote=getattr(payload, "remote_name", None) or "origin",
                remote_branch=consumed.target_branch,
                set_upstream=bool(
                    getattr(payload, "set_upstream", True)
                ),
                force_with_lease=False,
                token=token,
                workspace_path=ws_ref.workspace_path,
            )
        except Exception as exc:
            # Surface the real diagnostic. Without this block, the
            # router maps every uncaught exception to a generic 500
            # "Internal server error", which tells neither the agent
            # nor the operator *why* the push failed. The most common
            # causes are: a server-side hook rejection, an expired
            # token, a non-fast-forward update, or an invalid
            # argument passed to `git push`. The stderr captured by
            # `GitPushManager` is the only place these causes are
            # visible, so log it and propagate it into the operation
            # record's metadata and the raised SourceControlError.
            logger.exception(
                "Push failed for operation '%s' (workspace '%s', "
                "branch '%s'): %s",
                operation_id,
                record.workspace_id,
                consumed.target_branch,
                type(exc).__name__,
            )

            details = getattr(exc, "details", {}) or {}
            stderr_snippet = ""
            if isinstance(details, dict):
                stderr_snippet = str(details.get("stderr", ""))[:800]
            stderr_snippet = redact_text(stderr_snippet)

            reason_text = (
                f"Push failed: {type(exc).__name__}. "
                f"{str(exc)}"
            )
            if stderr_snippet:
                reason_text += f"\n\nstderr: {stderr_snippet}"

            await self.operation_service.transition(
                operation_id,
                OperationStatus.FAILED_RETRYABLE,
                reason=reason_text,
                metadata={
                    "error": type(exc).__name__,
                    "stderr": stderr_snippet,
                    "detail_message": str(exc)[:500],
                },
                actor="system",
            )
            # Re-raise as SourceControlError so the router maps it to
            # a specific HTTP status (not a generic 500) and includes
            # the stderr in the response body where the UI and the
            # agent can see it.
            raise SourceControlError(
                reason_text,
                details={
                    "underlying_error": type(exc).__name__,
                    "workspace_id": record.workspace_id,
                    "branch": consumed.target_branch,
                },
            ) from exc

        if not push_result.accepted:
            await self.operation_service.transition(
                operation_id,
                OperationStatus.FAILED_RETRYABLE,
                reason=push_result.rejected_reason
                or "Push rejected by remote.",
                metadata={"reason": push_result.rejected_reason},
                actor="system",
            )
            raise SourceControlError(
                f"Push was rejected: {push_result.rejected_reason or 'unknown'}."
            )

        # Verify the push actually landed the commits we expect.
        #
        # `git push` can legitimately return "Everything up-to-date"
        # (which `GitPushManager` classifies as `accepted=True`)
        # when the local branch it was told to push does not contain
        # the commits we just created. This was the exact bug behind
        # the "false success" UI: `push_approved_branch` was telling
        # Git to push the OLD branch while the new commits lived on
        # a DIFFERENT local branch. The push returned success, but
        # GitHub received nothing.
        #
        # The authoritative check is: does the remote branch now
        # point at the commit we just made? If not, the push is a
        # false success and we must fail loudly so the user knows
        # to investigate — silently reporting success would be
        # worse than reporting failure.
        _remote_sha = push_result.remote_sha or ""
        _local_sha = push_result.local_sha or ""
        if (
            _local_sha
            and _remote_sha
            and _local_sha != _remote_sha
        ):
            # The commit we created is NOT what the remote now
            # holds. This means the push was redirected to a
            # different branch, or the local branch did not
            # contain the commit we expected. Either way, the
            # operation MUST be marked as failed so the user
            # does not believe the push succeeded.
            logger.error(
                "push_approved_branch: SHA mismatch after push "
                "(local=%s remote=%s, local_branch=%s, "
                "target=%s). The remote does NOT contain the "
                "committed changes.",
                _local_sha[:12],
                _remote_sha[:12],
                _local_branch,
                consumed.target_branch,
            )
            await self.operation_service.transition(
                operation_id,
                OperationStatus.FAILED_RETRYABLE,
                reason=(
                    f"Push returned success but the remote "
                    f"branch '{consumed.target_branch}' does not "
                    f"contain the committed changes "
                    f"(local={_local_sha[:12]}, "
                    f"remote={_remote_sha[:12]}). "
                    f"The workspace may need to be re-checked-out "
                    f"or the branch name re-validated."
                ),
                metadata={
                    "local_sha": _local_sha,
                    "remote_sha": _remote_sha,
                    "local_branch": _local_branch,
                    "target_branch": consumed.target_branch,
                },
                actor="system",
            )
            raise SourceControlError(
                f"Push verification failed: the remote branch "
                f"'{consumed.target_branch}' does not contain the "
                f"committed changes. This usually means the local "
                f"branch did not match the target branch. Try "
                f"pushing again from the UI.",
                details={
                    "local_sha": _local_sha,
                    "remote_sha": _remote_sha,
                    "local_branch": _local_branch,
                    "target_branch": consumed.target_branch,
                },
            )

        await self.operation_service.transition(
            operation_id,
            OperationStatus.PUSHED,
            metadata={
                "local_sha": push_result.local_sha,
                "remote_sha": push_result.remote_sha,
            },
            actor="system",
        )

        # Update the workspace's base_sha (Bug 7 fix).
        #
        # `base_sha` is the commit the NEXT diff will compare against.
        # If we do not update it after a successful push, the next
        # diff will include the commits we just pushed (comparing
        # against the ORIGINAL base_sha from when the workspace was
        # created). By advancing base_sha to the pushed SHA, we ensure
        # that the next push only contains NEW changes.
        try:
            if push_result.local_sha:
                if hasattr(self.workspace_manager, "update_base_sha"):
                    self.workspace_manager.update_base_sha(record.workspace_id, push_result.local_sha)
                    logger.info(
                        "push_approved_branch: updated workspace base_sha to %s",
                        push_result.local_sha[:12],
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "push_approved_branch: failed to update workspace "
                "base_sha after push: %s",
                type(exc).__name__,
            )

        self._audit(
            AuditEventType.PUSH_SUCCESS,
            action="push_approved_branch",
            message=f"Pushed branch '{consumed.target_branch}'.",
            payload={
                "branch": consumed.target_branch,
                "local_sha": push_result.local_sha,
                "remote_sha": push_result.remote_sha,
            },
            operation_id=operation_id,
            repository_id=record.repository_id,
            approval_id=payload.approval_id,
            actor="system",
        )

        return PushBranchResponse(
            approval_id=payload.approval_id,
            operation_id=operation_id,
            branch_name=consumed.target_branch,
            pushed_sha=push_result.local_sha or "",
            remote_name=getattr(payload, "remote_name", None) or "origin",
            upstream_ref=f"{getattr(payload, 'remote_name', 'origin')}/{consumed.target_branch}",
            message=(
                f"Pushed branch '{consumed.target_branch}' successfully."
            ),
        )
