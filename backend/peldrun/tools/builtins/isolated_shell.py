from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Dict, Optional
from pydantic import BaseModel, Field

from peldrun.tools.base import BaseTool, ToolResult
from peldrun.tools.contract import ToolExecutionContext


class ShellParameters(BaseModel):
    command: str = Field(
        ...,
        description="The shell command line string to execute.",
    )
    timeout: Optional[int] = Field(
        default=None,
        description=(
            "Optional command timeout in seconds. Omit to use the "
            "operator-configured timeout from the bash manifest "
            "(recommended for long-running commands such as "
            "'npm install' or 'cargo build'). Set explicitly only "
            "when you need a tighter deadline than the configured "
            "default."
        ),
    )


class IsolatedShellTool(BaseTool):
    """Executes shell commands strictly scoped to the designated workspace directory."""

    name: str = "isolated_shell"
    description: str = "Executes command line instructions strictly within the workspace directory boundaries."
    parameters: Dict[str, Any] = ShellParameters.model_json_schema()

    def __init__(
        self,
        workspace_root: Optional[str] = None,
        settings: Optional[Dict[str, Any]] = None,
        default_timeout: float = 60.0,
        security_policy: Optional[Any] = None,
        **kwargs: Any,
    ):
        """
        Initialize the isolated shell tool with optional settings (M7.9).

        ``python_execute`` is the primary consumer: it forwards
        ``timeout_seconds`` and ``max_output_chars`` from the manifest.
        Other tools (or direct callers) may construct the tool without
        settings; in that case the classic behavior (60s timeout, no
        output truncation) is preserved.
        """
        super().__init__()
        self.workspace_root = os.path.abspath(workspace_root or os.getcwd())

        # Bind a SecurityPolicy so command path validation can run
        # before every spawn. cwd alone is not a security boundary.
        if security_policy is not None:
            self.security_policy = security_policy
        else:
            from peldrun.security.policy import SecurityPolicy as _SP
            self.security_policy = _SP(
                workspace_root=Path(self.workspace_root).resolve()
            )

        s: Dict[str, Any] = settings or {}

        def _as_float(v: Any, d: float) -> float:
            try:
                return float(v)
            except (TypeError, ValueError):
                return d

        def _as_int(v: Any, d: int) -> int:
            try:
                return int(v)
            except (TypeError, ValueError):
                return d

        self._settings_timeout: float = _as_float(
            s.get("timeout_seconds"), default_timeout
        )
        self._settings_max_output: int = _as_int(
            s.get("max_output_chars"), 20000
        )

    async def _arun(
        self,
        command: str,
        timeout: Optional[float] = None,
        context: Optional[ToolExecutionContext] = None,
        **kwargs: Any,
    ) -> ToolResult:
        """
        Satisfies BaseTool abstract contract by delegating to execute().

        M7.9: ``timeout=None`` (the new default) causes ``execute()`` to
        fall back to ``settings.timeout_seconds``; explicit callers keep
        full control.
        """
        return await self.execute(command=command, timeout=timeout, **kwargs)

    async def execute(
        self,
        command: str,
        timeout: Optional[float] = None,
        context: Optional[ToolExecutionContext] = None,
        **kwargs: Any,
    ) -> ToolResult:
        # M7.9: explicit timeout wins; otherwise fall back to settings.
        if timeout is not None:
            timeout_val = float(timeout)
        else:
            timeout_val = float(self._settings_timeout)

        if not os.path.isdir(self.workspace_root):
            return ToolResult(
                output="",
                error=f"Workspace root directory does not exist: {self.workspace_root}",
                exit_code=1,
            )

        # ── Sandbox delegation ────────────────────────────────────
        # If a sandbox is registered for this workspace, route the
        # command through it (kernel-level isolation).
        _sandbox = None
        try:
            from peldrun.sandbox.registry import lookup as _sb_lookup
            _sandbox = _sb_lookup(self.workspace_root)
        except Exception:
            _sandbox = None

        if _sandbox is not None:
            timeout_val = (
                float(timeout) if timeout is not None
                else float(self._settings_timeout)
            )
            try:
                sr = await _sandbox.aexecute(
                    command=command, timeout=timeout_val
                )
            except Exception as exc:
                return ToolResult(
                    output="",
                    error=f"Sandbox execution error: {exc}",
                    exit_code=1,
                    is_error=True,
                    metadata={
                        "error_code": "SANDBOX_EXECUTION_ERROR",
                        "sandbox_type": type(_sandbox).__name__,
                    },
                )

            output = sr.combined_output or ""
            if not output:
                if sr.exit_code == 0 and not sr.is_timeout:
                    output = (
                        f"Command executed successfully with no "
                        f"output (exit code 0, sandbox="
                        f"{type(_sandbox).__name__})."
                    )
                else:
                    output = (
                        f"Command exited with code {sr.exit_code} "
                        f"and produced no output (sandbox="
                        f"{type(_sandbox).__name__})."
                    )

            if (
                self._settings_max_output > 0
                and len(output) > self._settings_max_output
            ):
                output = (
                    output[: self._settings_max_output]
                    + f"\n... [output truncated to "
                    f"{self._settings_max_output} chars]"
                )

            return ToolResult(
                output=output,
                exit_code=sr.exit_code,
                is_error=(sr.exit_code != 0 or sr.is_timeout),
                metadata={
                    "command": command,
                    "sandbox_type": type(_sandbox).__name__,
                    "duration_seconds": sr.duration_seconds,
                    "is_timeout": sr.is_timeout,
                },
            )

        # Validate that the command does not reference paths outside
        # the workspace. Runs BEFORE spawn so no child is created for
        # a rejected command.
        try:
            self.security_policy.check_command(command)
        except Exception as sec_err:
            return ToolResult(
                output=str(sec_err),
                error=str(sec_err),
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "PATH_ESCAPE_BLOCKED",
                    "command": command,
                },
            )

        # [F-ENV-LEAK] Build a SCRUBBED environment. The historical
        # `dict(os.environ)` inherited every env var -- including
        # HOMEPATH, USERNAME, USERPROFILE, APPDATA, etc. The pentest
        # report proved `os.environ["HOMEPATH"]` leaks the username
        # (`Taman`) even though the sandbox blocks filesystem access.
        #
        # Match shell_exec.py's allow-list: only toolchain-critical
        # vars pass through. Secrets (API keys, tokens) and identity
        # vars (HOMEPATH, USERNAME, COMPUTERNAME) are dropped by
        # construction.
        _allow_keys = {
            "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
            "TMP", "TEMP", "TMPDIR",
            "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT",
            "PYTHONPATH", "PYTHONHOME",
            # HOME is needed by some toolchains; but it contains
            # the username on Windows too. Trade-off: keep `HOME`
            # for cross-platform tools, accept minor leak; or drop
            # and let tools fall back to TEMP. Here we keep PATH-family
            # and drop HOME/USERNAME/USERPROFILE/USER.
        }
        child_env = {k: v for k, v in os.environ.items() if k in _allow_keys}
        try:
            import peldrun as _peldrun_pkg
            _audit_dir = str(
                Path(_peldrun_pkg.__file__).parent / "sandbox" / "py_audit"
            )
        except Exception:
            _audit_dir = str(
                Path(__file__).resolve().parents[2] / "sandbox" / "py_audit"
            )
        if os.path.isdir(_audit_dir):
            existing = child_env.get("PYTHONPATH", "")
            if _audit_dir not in existing.split(os.pathsep):
                child_env["PYTHONPATH"] = (
                    _audit_dir + (os.pathsep + existing if existing else "")
                )
            child_env["PELDRUN_WORKSPACE_ROOT"] = str(self.workspace_root)

        # [F-3-PARITY] Inject Node.js sandbox guard via NODE_OPTIONS
        # for parity with shell_exec.py. Without this, `python_execute`
        # → `subprocess.run(['node', 'script.js'])` runs Node WITHOUT
        # guard.js, giving the child full filesystem/network access.
        _node_guard = os.path.join(
            os.path.dirname(_audit_dir), "node_audit", "guard.js"
        )
        if os.path.isfile(_node_guard):
            existing_node_opts = child_env.get("NODE_OPTIONS", "")
            require_flag = f"--require {_node_guard}"
            if "--require" not in existing_node_opts:
                child_env["NODE_OPTIONS"] = (
                    (existing_node_opts + " " + require_flag).strip()
                )

        try:
            process = await asyncio.create_subprocess_shell(
                command,
                cwd=self.workspace_root,
                env=child_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            if context is not None:
                stdout_chunks = []
                stderr_chunks = []

                async def _read_stream(stream, chunks, stream_name):
                    while True:
                        chunk = await stream.read(4096)
                        if not chunk:
                            break
                        text = chunk.decode("utf-8", errors="replace")
                        chunks.append(text)
                        await context.emit_output(text, stream=stream_name)

                try:
                    await asyncio.wait_for(
                        asyncio.gather(
                            _read_stream(process.stdout, stdout_chunks, "stdout"),
                            _read_stream(process.stderr, stderr_chunks, "stderr"),
                            process.wait()
                        ),
                        timeout=timeout_val
                    )
                    stdout_str = "".join(stdout_chunks).strip()
                    stderr_str = "".join(stderr_chunks).strip()
                except asyncio.TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    return ToolResult(
                        output="",
                        error=f"Command execution timed out after {timeout_val} seconds.",
                        exit_code=124,
                    )
            else:
                try:
                    stdout, stderr = await asyncio.wait_for(
                        process.communicate(),
                        timeout=timeout_val,
                    )
                except asyncio.TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    return ToolResult(
                        output="",
                        error=f"Command execution timed out after {timeout_val} seconds.",
                        exit_code=124,
                    )

                stdout_str = stdout.decode("utf-8", errors="replace").strip()
                stderr_str = stderr.decode("utf-8", errors="replace").strip()

            # M7.9: truncate to settings.max_output_chars when configured.
            # Applied per stream so a large stdout does not hide the tail
            # of a diagnostic stderr (and vice versa).
            if self._settings_max_output > 0:
                limit = self._settings_max_output
                if len(stdout_str) > limit:
                    stdout_str = (
                        stdout_str[:limit]
                        + f"\n... [stdout truncated to {limit} chars]"
                    )
                if len(stderr_str) > limit:
                    stderr_str = (
                        stderr_str[:limit]
                        + f"\n... [stderr truncated to {limit} chars]"
                    )

            # [FIX-EMPTY-OUTPUT-SUCCESS] Mirror of the fix in
            # ``shell_exec.py``: emit a descriptive message when the
            # command produced neither stdout nor stderr.
            #
            # Silently-successful commands (``mkdir``, ``rm -f``, ``mv``,
            # ``cp``, ``touch``, ``chmod``, ``git add``, ``git checkout``,
            # and many others) return exit code 0 with empty streams.
            # Pre-fix, the caller received ``output=""`` which small
            # models frequently misread as "the command failed" or
            # "nothing happened" — the same observation-driven failure
            # mode this fix set out to eliminate for ``bash``.
            #
            # Failure side is covered symmetrically so a bare non-zero
            # exit (e.g. the ``false`` builtin, or ``grep`` with no
            # match) is self-explanatory in the trace.
            effective_exit = (
                process.returncode if process.returncode is not None else 0
            )
            if not stdout_str and not stderr_str:
                if effective_exit == 0:
                    stdout_str = (
                        f"Command executed successfully with no "
                        f"output (exit code {effective_exit})."
                    )
                else:
                    stderr_str = (
                        f"Command exited with code {effective_exit} "
                        f"and produced no output."
                    )

            return ToolResult(
                output=stdout_str,
                error=stderr_str,
                exit_code=effective_exit,
            )

        except Exception as exc:
            return ToolResult(
                output="",
                error=f"Shell execution failure: {str(exc)}",
                exit_code=1,
            )
