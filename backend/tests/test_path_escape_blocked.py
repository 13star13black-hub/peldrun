# backend/tests/test_path_escape_blocked.py
"""
Regression tests for workspace sandbox containment (PR 6 hardening).

Verifies that SecurityPolicy.check_command rejects every command that
references filesystem paths outside the workspace boundary -- the
exact attack vectors documented in the workspace-escape report.

Run with:
    pytest tests/test_path_escape_blocked.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Allow running from repo root without editable install.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from peldrun.security.policy import SecurityPolicy, SecurityViolationError


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def policy(tmp_path: Path) -> SecurityPolicy:
    """SecurityPolicy rooted at a real temp workspace directory."""
    return SecurityPolicy(workspace_root=tmp_path.resolve())


# ---------------------------------------------------------------------------
# Tests: '..' path traversal must be blocked
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "ls ..",
        "cat ../secret",
        "cat ../session.json",
        "dir ..",
        "type ..\\secret",
        "python -c \"open('../secret')\"",
        "python -c \"open('..')\"",
        "python -c \"print(open('../session.json').read())\"",
        "dir/../secret",
        "cd .. && ls",
        "cat ../chat.log",
        "cp ../a.txt .",
    ],
)
def test_dotdot_traversal_blocked(policy: SecurityPolicy, command: str) -> None:
    """Every form of '..' path traversal must raise SecurityViolationError."""
    with pytest.raises(SecurityViolationError, match="path traversal"):
        policy.check_command(command)


# ---------------------------------------------------------------------------
# Tests: Windows absolute drive paths outside workspace must be blocked
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "type D:\\secret.txt",
        "dir C:\\Windows",
        "cat D:/AI/peldrun/storage/sessions/other.json",
        "copy C:\\Users\\user\\.env .",
        "notepad D:\\_escape_test.txt",
    ],
)
def test_windows_absolute_path_blocked(policy: SecurityPolicy, command: str) -> None:
    """Absolute Windows paths outside the workspace must be rejected."""
    with pytest.raises(SecurityViolationError, match="absolute path"):
        policy.check_command(command)


# ---------------------------------------------------------------------------
# Tests: POSIX absolute paths outside workspace must be blocked
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "cat /etc/passwd",
        "ls /home/user",
        "tail /var/log/syslog",
        "head /root/.bashrc",
    ],
)
def test_posix_absolute_path_blocked(policy: SecurityPolicy, command: str) -> None:
    """POSIX absolute paths outside the workspace must be rejected."""
    with pytest.raises(SecurityViolationError, match="absolute path"):
        policy.check_command(command)


# ---------------------------------------------------------------------------
# Tests: legitimate commands MUST still pass
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "ls",
        "ls .",
        "cat index.html",
        "dir",
        "type app.js",
        "echo hello",
        "python script.py",
        "python -c \"print(1+1)\"",
        "node build.js",
        "npm install",
        "git status",
        "git add .",
        "mkdir subdir",
        "cp a.txt b.txt",
        "mv a.txt subdir/a.txt",
        "ls subdir",
        # Filenames containing '..' as a non-component substring
        "cat a..b.txt",
        "cat ..file.txt",
        "type file..txt",
        # Windows-style flags (single-letter, must not be mistaken for '/')
        "dir /s /q subdir",
        "rd /s /q old_dir",
    ],
)
def test_legitimate_commands_allowed(policy: SecurityPolicy, command: str) -> None:
    """Ordinary workspace commands must NOT be blocked."""
    # Must not raise
    policy.check_command(command)


# ---------------------------------------------------------------------------
# Tests: destructive patterns still blocked (regression)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /",
        "rm -rf /*",
        "rmdir /s /q C:\\",
        "mkfs.ext4 /dev/sda",
        "format C:",
        "shutdown /s",
    ],
)
def test_destructive_patterns_still_blocked(
    policy: SecurityPolicy, command: str
) -> None:
    """Original BLOCKED_COMMAND_PATTERNS must remain effective."""
    with pytest.raises(SecurityViolationError):
        policy.check_command(command)


# ---------------------------------------------------------------------------
# Tests: the exact escape scenarios from the incident report
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        # Scenario 1: '..' (parent of chat directory)
        "ls ..",
        "dir ..",
        # Scenario 2: '..\\..' (all chats directory)
        "ls ..\\..",
        "dir ..\\..",
        # Scenario 3: root drive
        "dir D:\\",
        "ls /",
        # Scenario 5: read session.json from parent
        "cat ..\\session.json",
        "type ..\\session.json",
        # Scenario 6: write to parent
        "echo x > ..\\_escape_test.txt",
        # Scenario 7: write to root drive
        "echo x > D:\\_escape_test.txt",
    ],
)
def test_incident_scenarios_blocked(policy: SecurityPolicy, command: str) -> None:
    """
    Every scenario from the workspace-escape incident report must be
    blocked by check_command_paths.
    """
    with pytest.raises(SecurityViolationError):
        policy.check_command(command)


# ---------------------------------------------------------------------------
# Tests: allow_shell_exec=False is enforced
# ---------------------------------------------------------------------------

def test_shell_exec_disabled_blocks_all_commands() -> None:
    """When allow_shell_exec is False, every command is rejected."""
    policy = SecurityPolicy(allow_shell_exec=False)
    with pytest.raises(SecurityViolationError, match="Shell execution is disabled"):
        policy.check_command("ls")
