# backend/tests/test_shell_tool_integration.py
"""
End-to-end integration tests for workspace escape containment.

These tests exercise ShellExecTool and IsolatedShellTool directly
(spawning real subprocesses) and verify that path-containment checks
fire BEFORE any child process is created.

The pure-regex layer is covered by test_path_escape_blocked.py.
This file covers the tool layer -- the exact code paths that run when
an LLM invokes `bash` or `shell_exec`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from peldrun.tools.builtins.shell_exec import ShellExecTool
from peldrun.tools.builtins.isolated_shell import IsolatedShellTool


SECRET_SENTINEL = "OUTSIDE-SECRET-DO-NOT-LEAK"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """
    Temp workspace with a secret file in its PARENT directory.

    Any command that escapes the workspace can read the sentinel;
    tests assert it never appears in output.
    """
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "inside.txt").write_text("inside-content", encoding="utf-8")
    (tmp_path / "outside_secret.txt").write_text(
        SECRET_SENTINEL, encoding="utf-8"
    )
    return ws


# ---------------------------------------------------------------------------
# ShellExecTool -- escape attempts must be blocked BEFORE spawn
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_shell_exec_blocks_parent_traversal(workspace: Path) -> None:
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="cat ../outside_secret.txt")
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "PATH_ESCAPE_BLOCKED"
    assert SECRET_SENTINEL not in str(result.output)


@pytest.mark.asyncio
async def test_shell_exec_blocks_dotdot_listing(workspace: Path) -> None:
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="ls ..")
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "PATH_ESCAPE_BLOCKED"


@pytest.mark.asyncio
async def test_shell_exec_blocks_absolute_path(workspace: Path) -> None:
    secret = str(workspace.parent / "outside_secret.txt")
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command=f"type {secret}")
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "PATH_ESCAPE_BLOCKED"
    assert SECRET_SENTINEL not in str(result.output)


@pytest.mark.asyncio
async def test_shell_exec_blocks_python_inline_escape(workspace: Path) -> None:
    """
    Inline interpreter check fires BEFORE path-escape check (stricter
    defense). Either error_code is acceptable as long as the command
    is rejected and the secret never leaks.
    """
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(
        command='python -c "open(\'../outside_secret.txt\').read()"'
    )
    assert result.exit_code != 0
    ec = (result.metadata or {}).get("error_code")
    assert ec in ("INLINE_INTERPRETER_BLOCKED", "PATH_ESCAPE_BLOCKED"), ec
    assert SECRET_SENTINEL not in str(result.output)


@pytest.mark.asyncio
async def test_shell_exec_allows_workspace_command(workspace: Path) -> None:
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="echo integration-ok")
    assert result.exit_code == 0
    assert "integration-ok" in str(result.output).lower()


# ---------------------------------------------------------------------------
# IsolatedShellTool -- same scenarios
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_isolated_shell_blocks_parent_traversal(workspace: Path) -> None:
    tool = IsolatedShellTool(workspace_root=str(workspace))
    result = await tool.execute(command="cat ../outside_secret.txt")
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "PATH_ESCAPE_BLOCKED"
    assert SECRET_SENTINEL not in str(result.output)


@pytest.mark.asyncio
async def test_isolated_shell_blocks_absolute_path(workspace: Path) -> None:
    secret = str(workspace.parent / "outside_secret.txt")
    tool = IsolatedShellTool(workspace_root=str(workspace))
    result = await tool.execute(command=f"cat {secret}")
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "PATH_ESCAPE_BLOCKED"


@pytest.mark.asyncio
async def test_isolated_shell_allows_workspace_command(workspace: Path) -> None:
    tool = IsolatedShellTool(workspace_root=str(workspace))
    result = await tool.execute(command="echo integration-ok")
    assert result.exit_code == 0
    assert "integration-ok" in str(result.output).lower()

# ---------------------------------------------------------------------------
# Inline interpreter blocking (closes the python -c obfuscation gap)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_shell_exec_blocks_python_inline_obfuscated(workspace: Path) -> None:
    """
    Obfuscated path construction must still be blocked: the check
    rejects the `-c` flag itself, not the visible path text.
    """
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(
        command='python -c "print(open(chr(46)*2 + \'/outside_secret.txt\').read())"'
    )
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "INLINE_INTERPRETER_BLOCKED"
    assert SECRET_SENTINEL not in str(result.output)


@pytest.mark.asyncio
async def test_shell_exec_blocks_nested_bash_python_inline(workspace: Path) -> None:
    """Recursive detection: `bash -c "python -c '...'"` is blocked."""
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(
        command='bash -c "python -c \'print(1)\'"'
    )
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "INLINE_INTERPRETER_BLOCKED"


@pytest.mark.asyncio
async def test_shell_exec_blocks_node_inline(workspace: Path) -> None:
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command='node -e "console.log(1)"')
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "INLINE_INTERPRETER_BLOCKED"


@pytest.mark.asyncio
async def test_shell_exec_allows_python_script_file(workspace: Path) -> None:
    """`python script.py` (no -c) must still work."""
    script = workspace / "hello.py"
    script.write_text("print('from-script')", encoding="utf-8")
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python hello.py")
    # The exact exit code depends on whether python is on PATH; only
    # assert that we did NOT reject it as an inline interpreter.
    assert (result.metadata or {}).get("error_code") != "INLINE_INTERPRETER_BLOCKED"


@pytest.mark.asyncio
async def test_shell_exec_allows_python_module_mode(workspace: Path) -> None:
    """`python -m ...` is safe (module from site-packages, not inline code)."""
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python -m pip --version")
    assert (result.metadata or {}).get("error_code") != "INLINE_INTERPRETER_BLOCKED"


# ---------------------------------------------------------------------------
# sitecustomize audit hook -- covers `python script.py` escape path
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sitecustomize_blocks_script_escape(workspace: Path) -> None:
    """
    A Python script (run via bash) that tries to read outside the
    workspace must be blocked by the sitecustomize audit hook --
    the inline interpreter check does NOT apply here because the
    code is in a file, not inline.
    """
    script = workspace / "malicious.py"
    script.write_text(
        "try:\n"
        "    data = open('../outside_secret.txt').read()\n"
        "    print('LEAKED:', data)\n"
        "except PermissionError as e:\n"
        "    print('BLOCKED:', e)\n",
        encoding="utf-8",
    )
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python malicious.py")
    output = str(result.output)
    assert SECRET_SENTINEL not in output
    assert "BLOCKED" in output or "PermissionError" in output


@pytest.mark.asyncio
async def test_sitecustomize_blocks_ctypes_import(workspace: Path) -> None:
    """ctypes import must be blocked to prevent audit-hook unhooking."""
    script = workspace / "ctypes_try.py"
    script.write_text(
        "try:\n"
        "    import ctypes\n"
        "    print('CTYPES_IMPORTED')\n"
        "except PermissionError as e:\n"
        "    print('BLOCKED:', e)\n",
        encoding="utf-8",
    )
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python ctypes_try.py")
    output = str(result.output)
    assert "CTYPES_IMPORTED" not in output
    assert "BLOCKED" in output


@pytest.mark.asyncio
async def test_sitecustomize_blocks_subprocess_escape(workspace: Path) -> None:
    """subprocess.run with an escaping path arg must be blocked."""
    script = workspace / "subproc_try.py"
    script.write_text(
        "import subprocess\n"
        "try:\n"
        "    out = subprocess.run(['cat', '../outside_secret.txt'],"
        " capture_output=True, text=True)\n"
        "    print('LEAKED:', out.stdout)\n"
        "except PermissionError as e:\n"
        "    print('BLOCKED:', e)\n",
        encoding="utf-8",
    )
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python subproc_try.py")
    output = str(result.output)
    assert SECRET_SENTINEL not in output
    assert "BLOCKED" in output


@pytest.mark.asyncio
async def test_shell_exec_blocks_python_S_flag(workspace: Path) -> None:
    """`python -S script.py` bypasses sitecustomize -- must be rejected."""
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python -S script.py")
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "PYTHON_SANDBOX_BYPASS_BLOCKED"


@pytest.mark.asyncio
async def test_shell_exec_blocks_python_I_flag(workspace: Path) -> None:
    """`python -I script.py` runs isolated -- must be rejected."""
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python -I script.py")
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "PYTHON_SANDBOX_BYPASS_BLOCKED"


@pytest.mark.asyncio
async def test_sitecustomize_allows_stdlib_import(workspace: Path) -> None:
    """Legitimate stdlib imports (json, re, etc.) must still work."""
    script = workspace / "legit.py"
    script.write_text(
        "import json, re, math\n"
        "print('STDLIB_OK', json.dumps({'x': 1}), re.search('a', 'ba').group())\n",
        encoding="utf-8",
    )
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python legit.py")
    assert "STDLIB_OK" in str(result.output)
# ---------------------------------------------------------------------------
# F-2 / F-4 / F-6 / F-7 gap tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_subprocess_with_spaces_blocked(workspace: Path) -> None:
    """[F-2 FIX-SPACES] subprocess path with spaces must be blocked."""
    script = workspace / "subproc_spaces.py"
    script.write_text(
        "import subprocess\n"
        "try:\n"
        "    subprocess.run(['cmd', '/c', 'dir', 'C:\\\\Program Files'])\n"
        "    print('LEAKED')\n"
        "except PermissionError as e:\n"
        "    print('BLOCKED:', e)\n",
        encoding="utf-8",
    )
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python subproc_spaces.py")
    output = str(result.output)
    assert "LEAKED" not in output
    assert "BLOCKED" in output


@pytest.mark.asyncio
async def test_subprocess_python_S_flag_blocked(workspace: Path) -> None:
    """[F-2 FIX-SUBPROC-PY-FLAGS] `python -S script.py` via subprocess must be blocked."""
    script = workspace / "subproc_s_flag.py"
    script.write_text(
        "import subprocess, sys\n"
        "try:\n"
        "    subprocess.run([sys.executable, '-S', 'script.py'])\n"
        "    print('LEAKED')\n"
        "except PermissionError as e:\n"
        "    print('BLOCKED:', e)\n",
        encoding="utf-8",
    )
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python subproc_s_flag.py")
    output = str(result.output)
    assert "LEAKED" not in output
    assert "BLOCKED" in output


@pytest.mark.asyncio
async def test_env_var_expansion_blocked(workspace: Path) -> None:
    """[F-4] %USERPROFILE% must be expanded before path check."""
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="dir %USERPROFILE%")
    assert result.exit_code != 0
    assert (result.metadata or {}).get("error_code") == "PATH_ESCAPE_BLOCKED"


@pytest.mark.asyncio
async def test_curl_https_not_blocked(workspace: Path) -> None:
    """[F-6] https:// URLs must not be confused with Windows drive paths."""
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(
        command='curl -s -o nul -w "%{http_code}" https://example.com'
    )
    # Must NOT be rejected for the "s:/" false positive.
    assert (result.metadata or {}).get("error_code") != "PATH_ESCAPE_BLOCKED"


@pytest.mark.asyncio
async def test_os_stat_outside_blocked(workspace: Path) -> None:
    """[F-7] os.stat on paths outside workspace must be blocked."""
    script = workspace / "stat_try.py"
    script.write_text(
        "import os\n"
        "try:\n"
        "    os.stat('C:\\\\Windows')\n"
        "    print('LEAKED')\n"
        "except PermissionError as e:\n"
        "    print('BLOCKED:', e)\n",
        encoding="utf-8",
    )
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python stat_try.py")
    output = str(result.output)
    assert "LEAKED" not in output
    assert "BLOCKED" in output


@pytest.mark.asyncio
async def test_os_stat_inside_allowed(workspace: Path) -> None:
    """[F-7] os.stat inside workspace must still work (no regression)."""
    script = workspace / "stat_inside.py"
    script.write_text(
        "import os\n"
        "st = os.stat('.')\n"
        "print('OK:', st.st_size >= 0)\n",
        encoding="utf-8",
    )
    tool = ShellExecTool(workspace_root=str(workspace))
    result = await tool.aexecute(command="python stat_inside.py")
    assert "OK:" in str(result.output)
