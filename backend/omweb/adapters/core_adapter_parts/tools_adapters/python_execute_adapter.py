# backend/omweb/adapters/core_adapter_parts/tools_adapters/python_execute_adapter.py
"""
Python Execution Adapter for PELDRUN Web-to-Core Layer.

Bridges the Web-layer ``python_execute`` tool to the canonical
peldrun-core ``IsolatedShellTool`` by transparently materializing the
Python source into a hidden workspace file and invoking it via the
current interpreter.

Served tool names:
  * ``python_execute``

Factory signature:
  ``create_python_executor(workspace_dir=None, timeout=60.0, **kwargs)``
  returns an async callable ``(code, timeout_seconds=None, **kwargs)
  -> ToolResult``.

Design notes (preserved verbatim from the original inline adapter):
  * A temp file is used instead of ``python -c "..."`` because inline
    code is subject to cross-platform shell escaping hazards
    (Windows cmd.exe and POSIX sh have incompatible quoting rules).
  * The temp file is named with a leading dot
    (``.peldrun_py_exec_<rand>.py``) so it is automatically excluded
    from artifact detection, which skips any path component starting
    with a dot.
  * ``sys.executable`` guarantees the same interpreter that runs the
    backend is used, so all installed packages are available.
  * The generated command is ``"<python_exe>" "<script_name>"`` without
    an extra outer pair of quotes on Windows — cmd.exe misparses the
    executable name otherwise.
"""

from __future__ import annotations

import logging
import sys
import uuid
from typing import Any, Awaitable, Callable, Dict, Optional

from peldrun.tools.builtins.isolated_shell import (
    IsolatedShellTool as IsolatedPythonTool,
)
from peldrun.tools.contract import ToolExecutionPolicy, ToolResult

from ..terminal_utils import sanitize_terminal_output
from ._contract import AdapterSpec
from ._helpers import WorkspacePathType, _ensure_tool_result, _resolve_workspace_path

logger = logging.getLogger("omweb.adapters.tools_adapters.python_execute")


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def create_python_executor(
    workspace_dir: WorkspacePathType = None,
    timeout: float = 60.0,
    *,
    settings: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Callable[..., Awaitable[ToolResult]]:
    """
    Create an async executor for ``python_execute`` bound to
    ``workspace_dir``.

    The returned callable accepts ``code`` (Python source) and optional
    ``timeout_seconds``, and returns a canonical ``ToolResult``.

    M7.8: ``settings`` is provided by ``resolve_tool_runtime`` when the
    adapter declares ``requires_context={"settings"}``. It carries the
    ``timeout_seconds`` and ``max_output_chars`` values from the
    ``python_execute`` manifest and is forwarded to ``IsolatedShellTool``.
    """
    ws_path = _resolve_workspace_path(workspace_dir)
    py_tool = IsolatedPythonTool(
        workspace_root=str(ws_path),
        settings=settings or {},
        default_timeout=timeout,
    )
    python_exe = sys.executable or "python"

    # Pre-compute the settings-level timeout so the execution policy's
    # outer budget can be sized correctly even when the caller does not
    # pass an explicit ``timeout_seconds``.
    _settings_timeout: float = timeout
    if settings and "timeout_seconds" in settings:
        try:
            _settings_timeout = float(settings["timeout_seconds"])
        except (TypeError, ValueError):
            pass

    async def _execute_python(
        code: str = "",
        timeout_seconds: Optional[float] = None,
        **call_kwargs: Any,
    ) -> ToolResult:
        # Accept ``script`` as an alias for ``code``.
        if not code and "script" in call_kwargs:
            code = str(call_kwargs.pop("script") or "")

        if not code.strip():
            return ToolResult(
                output="Python Execution Error: empty code payload.",
                exit_code=1,
                is_error=True,
                metadata={"error_code": "PYTHON_EMPTY_CODE"},
            )

        # Check for an active Docker sandbox. If present, SKIP the
        # audit-hook prelude: kernel-level isolation supersedes it,
        # and the hook would false-positive on legitimate container
        # operations (tempfiles, cache writes in /tmp which is
        # mounted as tmpfs).
        _sandbox_active = False
        try:
            from peldrun.sandbox.registry import lookup as _sb_lookup
            _sandbox_active = _sb_lookup(ws_path) is not None
        except Exception:
            _sandbox_active = False

        # Defense-in-depth: prepend an audit-hook prelude that blocks
        # filesystem access outside the workspace. SKIPPED when a
        # Docker sandbox is active (kernel isolation supersedes).
        #
        # Trade-off: a determined attacker could still evade via
        # ctypes unhooking. The hook blocks os.system, subprocess,
        # and all fs-write operations outside workspace, raising the
        # bar from "trivially possible" to "requires deliberate
        # evasion". Kernel-level isolation (Windows Job Object or
        # AppContainer) is deferred to a follow-up PR.
        sandbox_root = str(ws_path.resolve())
        if _sandbox_active:
            # Docker isolation is in effect; skip prelude.
            _skip_prelude = True
        else:
            _skip_prelude = False
        hook_prelude = (
            "import sys as _peldrun_sys\n"
            "import os as _peldrun_os\n"
            f"_PELDRUN_ROOT = {sandbox_root!r}\n"
            "_PELDRUN_READ_OK = tuple(\n"
            "    p for p in (\n"
            "        _peldrun_sys.prefix, _peldrun_sys.base_prefix,\n"
            "        _peldrun_sys.exec_prefix, _peldrun_sys.base_exec_prefix,\n"
            "        *(_peldrun_sys.path or []),\n"
            "    )\n"
            "    if p and _peldrun_os.path.isdir(p)\n"
            ")\n"
            "_PELDRUN_IN_HOOK = False\n"
            "def _peldrun_audit(event, args):\n"
            "    global _PELDRUN_IN_HOOK\n"
            "    if _PELDRUN_IN_HOOK:\n"
            "        return\n"
            "    _PELDRUN_IN_HOOK = True\n"
            "    try:\n"
            "        if event in (\n"
            "            'os.system', 'os.popen', 'subprocess.Popen',\n"
            "            'os.exec', 'os.execv', 'os.execl',\n"
            "            'os.execve', 'os.execvp', 'os.execvpe',\n"
            "        ):\n"
            "            raise PermissionError(\n"
            "                f'Python sandbox: shell execution blocked: {event}'\n"
            "            )\n"
            "        if event in ('open', 'os.stat', 'os.lstat', 'os.scandir', 'os.listdir',\n"
            "                     'os.chdir', 'os.remove', 'os.rmdir', 'os.unlink',\n"
            "                     'os.mkdir', 'os.chmod', 'os.chown', 'os.truncate'):\n"
            "            if not args or not isinstance(args[0], (str, bytes)):\n"
            "                return\n"
            "            try:\n"
            "                p = _peldrun_os.path.realpath(str(args[0]))\n"
            "            except (OSError, ValueError):\n"
            "                return\n"
            "            if p == _PELDRUN_ROOT or p.startswith(_PELDRUN_ROOT + _peldrun_os.sep):\n"
            "                return\n"
            "            if event in ('open', 'os.stat', 'os.lstat', 'os.scandir', 'os.listdir'):\n"
            "                if event == 'open':\n"
            "                    m = str(args[1]) if len(args) > 1 and args[1] is not None else 'r'\n"
            "                    is_ro = 'r' in m and 'w' not in m and 'a' not in m and '+' not in m\n"
            "                    if not is_ro:\n"
            "                        raise PermissionError(\n"
            "                            f'Python sandbox: {event} outside workspace blocked: {p}'\n"
            "                        )\n"
            "                if any(p.startswith(x) for x in _PELDRUN_READ_OK):\n"
            "                    return\n"
            "            raise PermissionError(\n"
            "                f'Python sandbox: {event} outside workspace blocked: {p}'\n"
            "            )\n"
            "        if event in ('os.rename', 'os.link', 'os.symlink'):\n"
            "            if len(args) < 2:\n"
            "                return\n"
            "            for path in args[:2]:\n"
            "                if not isinstance(path, (str, bytes)):\n"
            "                    continue\n"
            "                try:\n"
            "                    p = _peldrun_os.path.realpath(str(path))\n"
            "                except (OSError, ValueError):\n"
            "                    continue\n"
            "                if p == _PELDRUN_ROOT or p.startswith(_PELDRUN_ROOT + _peldrun_os.sep):\n"
            "                    continue\n"
            "                raise PermissionError(\n"
            "                    f'Python sandbox: {event} outside workspace blocked: {p}'\n"
            "                )\n"
            "    finally:\n"
            "        _PELDRUN_IN_HOOK = False\n"
            "_peldrun_sys.addaudithook(_peldrun_audit)\n"
        )
        if not _skip_prelude:
            code = hook_prelude + code

        # M7.9: compute the effective timeout used for the execution
        # policy's outer budget. The inner subprocess timeout is
        # resolved by IsolatedShellTool via the settings, so we only
        # need a value >= that for the wrapper's wait_for.
        if timeout_seconds is not None:
            policy_timeout = float(timeout_seconds)
        else:
            policy_timeout = _settings_timeout

        # Give the shell tool a slightly larger budget than the effective
        # timeout so its own outer wait_for does not fire first.
        try:
            py_tool.set_execution_policy(
                ToolExecutionPolicy(
                    max_attempts=1,
                    timeout_seconds=policy_timeout + 5.0,
                    retryable=False,
                    idempotent=False,
                    side_effects=True,
                )
            )
        except Exception:
            # Non-fatal: if policy mutation fails, fall back to defaults.
            pass

        # Hidden filename → skipped by artifact detection (leading dot).
        script_name = f".peldrun_py_exec_{uuid.uuid4().hex[:8]}.py"
        script_path = ws_path / script_name

        try:
            script_path.write_text(code, encoding="utf-8")
        except Exception as write_err:
            return ToolResult(
                output=(
                    f"Python Execution Error: failed to write script: "
                    f"{write_err}"
                ),
                exit_code=1,
                is_error=True,
                metadata={"error_code": "PYTHON_WRITE_FAILED"},
            )

        try:
            # Both cmd.exe and POSIX sh handle ``"<exe>" "<script>"``
            # natively. An additional outer pair of quotes makes
            # cmd.exe misparse the executable name and return
            # exit_code=1 without running anything.
            command = f'"{python_exe}" "{script_name}"'

            # M7.9: pass ``timeout_seconds`` as-is (including None) so
            # IsolatedShellTool can resolve the effective timeout from
            # its settings. Substituting the factory default here would
            # silently override user settings on every call.
            res = await py_tool.aexecute(
                command=command,
                timeout=timeout_seconds,
                **call_kwargs,
            )
            tool_res = _ensure_tool_result(
                res, default_error_code="PYTHON_EXECUTION_ERROR"
            )
            if tool_res.output:
                tool_res.output = sanitize_terminal_output(str(tool_res.output))
            return tool_res
        except Exception as exc:
            logger.warning(
                "Python tool execution exception in %s: %s", ws_path, exc
            )
            return ToolResult(
                output=f"Python Execution Error: {exc}",
                exit_code=1,
                is_error=True,
                metadata={"error_code": "PYTHON_EXECUTION_EXCEPTION"},
            )
        finally:
            # Best-effort cleanup — never let this mask the real result.
            try:
                script_path.unlink(missing_ok=True)
            except Exception:
                pass

    return _execute_python


# ---------------------------------------------------------------------------
# Adapter declaration
# ---------------------------------------------------------------------------

ADAPTER_SPEC = AdapterSpec(
    tool_names=("python_execute",),
    factory=create_python_executor,
    # M7.7: forward user settings (timeout, output cap) at construction.
    requires_context=frozenset({"settings"}),
)


__all__ = ["create_python_executor", "ADAPTER_SPEC"]
