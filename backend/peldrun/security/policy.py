#backend\peldrun\security\policy.py
"""
PELDRUN Core Security Policy and Governance Engine.
Enforces strict boundaries around filesystem access, terminal execution,
network communications, and dangerous operations.
"""


from __future__ import annotations

import os
import re
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from pydantic import BaseModel, ConfigDict, Field


class SecurityViolationError(PermissionError):
    """Raised when an operation breaches runtime security constraints."""
    pass


class ActionRiskLevel(str, Enum):
    """Classification of action risk profiles."""
    READ_ONLY = "read_only"
    WORKSPACE_WRITE = "workspace_write"
    NETWORK_ACCESS = "network_access"
    SYSTEM_EXEC = "system_exec"
    CRITICAL_DESTRUCTIVE = "critical_destructive"


# Critical destructive patterns that are strictly prohibited by default
BLOCKED_COMMAND_PATTERNS: List[re.Pattern] = [
    re.compile(r"\brm\s+-[rRfF\s]*\s+(/|/\*|\*)(\s+|$)", re.IGNORECASE),  # rm -rf / or rm -rf /*
    re.compile(r"\brmdir\s+/[sS]\s+/[qQ]\s+[a-zA-Z]:\\?", re.IGNORECASE), # Windows rmdir /s /q C:\
    re.compile(r"\bmkfs\b", re.IGNORECASE),                               # Format filesystem
    re.compile(r"\bformat\s+[a-zA-Z]:", re.IGNORECASE),                   # format C:
    re.compile(r":\(\)\{\s*:\s*\|\s*:\s*&\s*\};\s*:", re.IGNORECASE),    # Fork bomb
    re.compile(r"\bdd\s+if=.*\s+of=/dev/", re.IGNORECASE),               # Overwriting raw block devices
    re.compile(r"\b(shutdown|reboot|poweroff|init\s+0)\b", re.IGNORECASE),# System disruption
    # Symlink / junction creation — could point outside the workspace
    # and cause disk-wide traversal on subsequent file scans.
    # mklink /J (junction), /D (dir symlink), /H (hard link)
    re.compile(r"\bmklink\s+/[JjDdHh]", re.IGNORECASE),
    # PowerShell equivalents
    re.compile(
        r"New-Item\s+[^|;\n]*-ItemType\s+(?:Junction|SymbolicLink)",
        re.IGNORECASE,
    ),
    # [N-2 FIX] Block modification/clearing of sandbox-protective
    # environment variables. `set NODE_OPTIONS=& node script.js`
    # disables the Node.js audit guard; `set PYTHONPATH=` disables
    # sitecustomize injection.
    # [N-2 FIX-QUOTED] Handle both `set NODE_OPTIONS=x` and the
    # quoted cmd.exe idiom `set "NODE_OPTIONS=x"`. Also allow
    # optional whitespace around `=`.
    re.compile(
        r"\bset\s+\"?\s*(?:NODE_OPTIONS|PYTHONPATH|PELDRUN_WORKSPACE_ROOT)\s*\"?\s*=",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bsetx\s+(?:NODE_OPTIONS|PYTHONPATH|PELDRUN_WORKSPACE_ROOT)\b",
        re.IGNORECASE,
    ),
    # PowerShell: $env:NODE_OPTIONS = ""
    re.compile(
        r"\$env:(?:NODE_OPTIONS|PYTHONPATH|PELDRUN_WORKSPACE_ROOT)\s*=",
        re.IGNORECASE,
    ),
    # POSIX: export NODE_OPTIONS=...
    re.compile(
        r"\bexport\s+(?:NODE_OPTIONS|PYTHONPATH|PELDRUN_WORKSPACE_ROOT)\s*=",
        re.IGNORECASE,
    ),
    # [F-NET-LOCALHOST-BASH] Block URLs that target localhost from
    # bash. The Python audit hook (sitecustomize) blocks socket
    # connections to localhost, but bash tools (curl, wget,
    # Invoke-WebRequest) do not go through Python -- they need a
    # text-level block. The PELDRUN backend on 127.0.0.1:8088 is
    # unauthenticated, so any tool that can reach it can read API
    # keys and cross-chat data.
    re.compile(
        r"\bhttps?://(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\])",
        re.IGNORECASE,
    ),
    # Also block bare host references in curl/wget without scheme:
    re.compile(
        r"\b(?:curl|wget|Invoke-WebRequest|iwr)\b[^\n]*\b(?:127\.0\.0\.1|localhost)\b",
        re.IGNORECASE,
    ),
    # Block raw socket tools (nc, netcat) targeting localhost
    re.compile(
        r"\b(?:nc|netcat|telnet)\b[^\n]*\b(?:127\.0\.0\.1|localhost)\b",
        re.IGNORECASE,
    ),
]

# [F-4 FIX] Expand env vars for path-checking only.
# cmd.exe and bash expand %VAR% / $VAR AFTER the static text check
# runs. Without expansion, `dir %USERPROFILE%` escapes the policy.
def _expand_env_vars_for_check(command: str) -> str:
    """Return a copy of ``command`` with env vars expanded (for check only)."""
    import os as _os

    def _sub_pct(m):
        return _os.environ.get(m.group(1), m.group(0))

    result = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%", _sub_pct, command)
    result = re.sub(
        r"\$env:([A-Za-z_][A-Za-z0-9_]*)",
        lambda m: _os.environ.get(m.group(1), m.group(0)),
        result,
        flags=re.IGNORECASE,
    )
    result = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", _sub_pct, result)
    result = re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)", _sub_pct, result)
    return result


# Sensitive files that should never be read or written without explicit authorization
SENSITIVE_FILENAME_PATTERNS: List[str] = [
    ".env",
    "id_rsa",
    "id_ed25519",
    ".aws/credentials",
    ".git/config",
]


def validate_workspace_path(target_path: Path | str, workspace_root: Path | str) -> Path:
    """
    Validate that target_path resolves strictly within workspace_root.
    Prevents path traversal attacks (e.g., ../../../etc/passwd).
    """
    workspace_resolved = Path(workspace_root).resolve()
    target_resolved = Path(target_path).resolve()

    # Verify if target starts with workspace root
    try:
        target_resolved.relative_to(workspace_resolved)
    except ValueError as exc:
        raise SecurityViolationError(
            f"Access denied: Path traversal detected: '{target_path}' resolves outside workspace boundary '{workspace_root}'."
        ) from exc

    # Check for sensitive files
    for sensitive in SENSITIVE_FILENAME_PATTERNS:
        if sensitive in target_resolved.name or target_resolved.name == sensitive:
            raise SecurityViolationError(
                f"Access denied to sensitive file pattern: '{target_resolved.name}'."
            )

    return target_resolved


class SecurityPolicy(BaseModel):
    """
    Declarative runtime security governance configuration.
    Defines capabilities, limits, and human-in-the-loop triggers.
    """
    model_config = ConfigDict(extra="forbid")

    workspace_root: Path = Field(
        default_factory=lambda: Path(os.getcwd()).resolve(),
        description="Jailed root directory for all filesystem operations."
    )
    allow_network: bool = Field(
        default=True,
        description="Whether external outbound network calls are authorized."
    )
    allowed_hosts: Set[str] = Field(
        default_factory=set,
        description="Whitelisted hostnames when network access is constrained (empty allows all if allow_network=True)."
    )
    allow_shell_exec: bool = Field(
        default=True,
        description="Whether terminal shell execution is permitted."
    )
    require_human_approval_for_destructive: bool = Field(
        default=True,
        description="Prompt human confirmation before executing high-risk commands or writes."
    )
    max_file_size_bytes: int = Field(
        default=10 * 1024 * 1024,  # 10 MB
        description="Maximum allowed file size for reading/writing."
    )
    execution_timeout_seconds: float = Field(
        default=60.0,
        description="Hard deadline for sandboxed execution invocations."
    )

    def check_path_access(self, path: Path | str) -> Path:
        """Enforce workspace jailing on filesystem paths."""
        return validate_workspace_path(path, self.workspace_root)

    def check_command(self, command: str) -> None:
        """Inspect shell commands for blocked malicious signatures."""
        if not self.allow_shell_exec:
            raise SecurityViolationError("Access denied: Shell execution is disabled by security policy.")

        normalized = command.strip()
        for pattern in BLOCKED_COMMAND_PATTERNS:
            if pattern.search(normalized):
                raise SecurityViolationError(
                    f"Access denied: Command execution blocked due to destructive security signature: '{command}'."
                )

        # Path containment validation (defense-in-depth).
        # cwd is NOT a security boundary: commands can reference
        # absolute paths or '..' to escape the workspace. Reject
        # such attempts before spawn.
        self.check_command_paths(normalized)

    def check_command_paths(self, command: str) -> None:
        """
        Reject shell commands that explicitly reference filesystem
        paths outside the workspace boundary.

        This is a best-effort defense against the classic
        'cwd-is-not-a-jail' bypass. It catches:
          * Windows absolute drive paths (C:\\..., D:/...)
          * POSIX-style absolute paths (/etc/...)
          * '..' path traversal components (../, ..\\, /..)

        It cannot inspect paths embedded inside interpreted code
        (e.g. python -c "open('../../../etc/passwd')") because those
        are data, not shell tokens. True isolation requires an
        OS-level jail (Job Object / AppContainer / chroot).
        """
        root = Path(self.workspace_root).resolve()

        # [F-1 FIX] Interpreter allowlist -- MUST be defined BEFORE the
        # Windows drive-path loop, otherwise section 1 throws NameError
        # (or has an empty set) and the fix has no effect.
        #
        # python_execute needs to run sys.executable which lives in
        # .venv outside the workspace. Without this exception the tool
        # is 100% broken.
        import sys as _sys
        _safe_interp_paths: set = set()
        if _sys.executable:
            try:
                _exe = Path(_sys.executable).resolve()
                # Lowercase on Windows for case-insensitive comparison
                _safe_interp_paths.add(str(_exe).lower())
                _safe_interp_paths.add(str(_exe.parent).lower())
                _safe_interp_paths.add(str(_exe.parent.parent).lower())
            except OSError:
                pass

        # 1. Windows absolute drive paths (C:\\..., D:/...)
        # [F-4 FIX] Expand env vars BEFORE the checks. cmd.exe and
        # bash expand %VAR% / $VAR / $env:VAR AFTER this static text
        # check runs. Without expansion, `dir %USERPROFILE%` escapes.
        command = _expand_env_vars_for_check(command)

        # Block compact CMD parent-directory navigation.
        # CMD accepts `cd..` and `chdir..` without a space.
        # Check each command in a chain, including commands after & or |.
        if re.search(
            r"(?:^|[&|]\s*)(?:cd|chdir)\s*\.\.(?:[\\/]|(?=\s|[&|]|$))",
            command,
            re.IGNORECASE,
        ):
            raise SecurityViolationError(
                "Access denied: CMD parent-directory navigation is not permitted."
            )

        # Reject unresolved environment variables in directory-change commands.
        # They may be expanded by CMD after this policy check.
        if re.search(
            r"(?:^|[&|]\s*)(?:cd|chdir)\b[^\r\n&|]*"
            r"(?:%[A-Za-z_][A-Za-z0-9_]*%|\$env:[A-Za-z_][A-Za-z0-9_]*"
            r"|\$\{[A-Za-z_][A-Za-z0-9_]*\})",
            command,
            re.IGNORECASE,
        ):
            raise SecurityViolationError(
                "Access denied: Unresolved environment variable in directory-change command."
            )

        # [F-6 FIX] Require word boundary before a Windows drive
        # path. Without the boundary, `https://` matches `s:/` and
        # legitimate URLs get false-positive blocked.
        for match in re.finditer(
            r"(?:^|[\s\"'])([A-Za-z]:[\\/][^\s\"'<>|&;]*)", command
        ):
            raw = match.group(1)
            try:
                resolved = Path(raw).resolve()
            except (ValueError, OSError):
                # Can't resolve -- check the raw string against the
                # allowlist anyway (in case of weird path forms)
                if raw.lower() in _safe_interp_paths:
                    continue
                raise SecurityViolationError(
                    f"Access denied: Command references absolute path "
                    f"outside workspace: '{raw}'."
                )
            try:
                resolved.relative_to(root)
                continue  # under workspace -- fine
            except ValueError:
                pass  # not under root
            if str(resolved).lower() in _safe_interp_paths:
                continue  # interpreter -- allowed
            raise SecurityViolationError(
                f"Access denied: Command references absolute path "
                f"outside workspace: '{raw}'."
            )

        # (interpreter allowlist already defined above -- no duplicate)

        # 2. POSIX-style absolute paths. Use '*' so a bare '/'
        #    (drive root on Windows, '/' on POSIX) also matches.
        #    Single-letter Windows flags (/s, /q, /f) are skipped
        #    below because raw[1:].isalpha() is True for them.
        for match in re.finditer(r"(?:^|\s)(/[^\s\"'<>|&;]*)", command):
            raw = match.group(1)
            # Windows built-in flags: /s, /q, /f, etc. (1-2 chars)
            if len(raw) <= 2 and raw[1:].isalpha():
                continue
            try:
                resolved = Path(raw).resolve()
                try:
                    resolved.relative_to(root)
                except ValueError:
                    # Not under root -- check interpreter allowlist
                    if str(resolved).lower() in _safe_interp_paths:
                        continue
                    raise
            except (ValueError, OSError):
                # Check interpreter allowlist even for unresolvable paths
                try:
                    _r = Path(raw).resolve()
                    if str(_r).lower() in _safe_interp_paths:
                        continue
                except OSError:
                    pass
                raise SecurityViolationError(
                    f"Access denied: Command references absolute path "
                    f"outside workspace: '{raw}'."
                )

        # 3. '..' as a path component. Matches when '..' is bounded by
        #    start/end of string, path separators, quotes, or
        #    whitespace. Catches:
        #      - cat ../secret          (space before '..')
        #      - open('../secret')      (quote before, slash after)
        #      - open('..')             (quote before and after)
        #      - dir/../secret          (slash before)
        #      - dir\\..\\secret          (backslash before)
        #    Does NOT match filenames like 'a..b' or '..file' where
        #    '..' is embedded without a path boundary.
        # [F-DRIVE-REL] Drive-relative paths on Windows.
        #
        # `\AI\peldrun\...` starts with `\` but has NO drive letter.
        # On Windows, it resolves to `<current_drive>:\AI\peldrun\...`
        # which is `D:\AI\peldrun\...` -- OUTSIDE the workspace. The
        # historical check only caught `C:\...` (absolute drive letter)
        # and `..` (traversal). `\AI\...` slipped through -- proven by
        # the bash test report (test 16-20).
        #
        # Also catches:
        #   * `\\server\share` -- UNC paths (always outside)
        #   * `\\?\C:\...`    -- extended syntax (always outside)
        #
        # Only applies on Windows: on POSIX, `\` is an escape char,
        # not a path separator.
        if os.name == "nt":
            for _dr_match in re.finditer(
                r"(?:^|[\s\"'])(\\+[^\s\"'<>|&;]*)", command
            ):
                _dr_raw = _dr_match.group(1)

                if _dr_raw.startswith("\\\\"):
                    # UNC (\\server\share) or extended (\\?\C:\...)
                    raise SecurityViolationError(
                        f"Access denied: UNC or extended path "
                        f"'{_dr_raw}' is outside workspace."
                    )

                # Drive-relative: `\path` resolves against the current
                # drive. Use the workspace's drive as reference.
                _drive = root.drive  # e.g., "D:"
                if not _drive:
                    continue  # no drive (shouldn't happen on Windows)
                try:
                    _dr_resolved = Path(_drive + _dr_raw).resolve()
                except (ValueError, OSError):
                    raise SecurityViolationError(
                        f"Access denied: cannot resolve drive-relative "
                        f"path '{_dr_raw}'."
                    )
                try:
                    _dr_resolved.relative_to(root)
                    continue  # inside workspace -- OK
                except ValueError:
                    pass
                # Check interpreter allowlist
                if str(_dr_resolved).lower() in _safe_interp_paths:
                    continue
                raise SecurityViolationError(
                    f"Access denied: drive-relative path '{_dr_raw}' "
                    f"resolves to '{_dr_resolved}', outside workspace "
                    f"'{root}'."
                )

        if re.search(r"(?:^|[\\/\"'\s])\.\.(?:$|[\\/\"'\s])", command):
            raise SecurityViolationError(
                "Access denied: Command contains '..' path traversal "
                "sequence. Use paths relative to the workspace root."
            )

        # [F-8 FIX-v2] cmd.exe `for %f in (...)` puts paths inside parens
        # which our boundary regex `(?:^|[\s\"'])` does not match. The
        # report proved this bypasses the guard for both read AND
        # write.
        #
        # v1 only matched `for %X in (...)`. The report proved
        # `for /d %f in (C:\Windows)` bypasses because the `/d`
        # switch between `for` and `%f` breaks the match.
        #
        # v2 allows arbitrary content between `for` and `%X`:
        #   - `for %f in (...)`           -- 0 flags
        #   - `for /d %f in (...)`         -- /d
        #   - `for /r C:\ %f in (...)`     -- /r + root path
        #   - `for /f "delims=" %f in (..)` -- /f + options
        #
        # `[^\n]*?` is lazy (non-greedy) so it matches up to the first
        # `%X in (...)` on the same line. Newlines stop the match to
        # avoid spanning across multiple `for` statements.
        for _for_match in re.finditer(
            r"\bfor\s+[^\n]*?%[A-Za-z]\s+in\s*\(([^)]*)\)",
            command,
            re.IGNORECASE,
        ):
            _inner = _for_match.group(1)

            # 1. Windows drive paths inside parens
            for _pm in re.finditer(
                r"[A-Za-z]:[\\/][^\s\"'<>|&;,)]*", _inner
            ):
                _raw = _pm.group(0)
                try:
                    _res = Path(_raw).resolve()
                except (ValueError, OSError):
                    if _raw.lower() in _safe_interp_paths:
                        continue
                    raise SecurityViolationError(
                        f"Access denied: for-loop contains absolute path "
                        f"outside workspace: '{_raw}'."
                    )
                try:
                    _res.relative_to(root)
                    continue
                except ValueError:
                    pass
                if str(_res).lower() in _safe_interp_paths:
                    continue
                raise SecurityViolationError(
                    f"Access denied: for-loop contains absolute path "
                    f"outside workspace: '{_raw}'."
                )

            # 2. POSIX-style paths inside parens
            for _pm in re.finditer(
                r"(?:^|[\s,])/[^\s\"'<>|&;,)]+", _inner
            ):
                _raw = _pm.group(0).strip().lstrip(", ")
                if len(_raw) <= 2 and _raw[1:].isalpha():
                    continue
                try:
                    _res = Path(_raw).resolve()
                except (ValueError, OSError):
                    raise SecurityViolationError(
                        f"Access denied: for-loop contains absolute path "
                        f"outside workspace: '{_raw}'."
                    )
                try:
                    _res.relative_to(root)
                    continue
                except ValueError:
                    pass
                if str(_res).lower() in _safe_interp_paths:
                    continue
                raise SecurityViolationError(
                    f"Access denied: for-loop contains absolute path "
                    f"outside workspace: '{_raw}'."
                )

            # 3. '..' traversal inside parens
            if re.search(r"(?:^|[\\/\"'\s,])\.\.(?:$|[\\/\"'\s,])", _inner):
                raise SecurityViolationError(
                    "Access denied: for-loop contains '..' path traversal "
                    "sequence."
                )

        # [F-SCRIPT-RUNNER] Block `powershell script.ps1` / `cmd script.bat`
        # / `wscript script.vbs` / `bash script.sh` — running a script
        # file via an interpreter with NO audit hook.
        #
        # Root cause: the workspace ALLOWS creating files (needed for
        # legitimate deliverables). `_detect_inline_interpreter`
        # (in shell_exec.py) blocks `powershell -c "inline code"`
        # but NOT `powershell script.ps1` (file execution).
        #
        # The pentest report proved: writing a `.ps1` in the workspace
        # and running it gives full user privileges — no audit hook,
        # no guard. Same for cmd/.bat, wscript/.vbs, mshta/.hta.
        #
        # Python and Node are safe: they inherit PYTHONPATH (sitecustomize)
        # and NODE_OPTIONS (guard.js). Do NOT block those.
        self._check_script_runner(command)

    def _check_script_runner(self, command: str) -> None:
        """
        Block script-file execution via interpreters with NO audit hook.

        [F-SCRIPT-RUNNER] The pentest report proved:
            powershell probe.ps1  → FULL ESCAPE

        While `_detect_inline_interpreter` (shell_exec.py) blocks
        `powershell -c "code"` (inline), it does NOT block `powershell
        script.ps1` (file execution). The workspace ALLOWS creating
        .ps1 files (legitimate deliverable), so the file can exist.
        Running it via PowerShell has no audit hook.

        This method blocks that class of vector:
          * powershell/pwsh running .ps1/.psm1/.psd1 (or `-File` flag)
          * cmd running .bat/.cmd
          * wscript/cscript running .vbs/.js/.wsf/.wsh
          * mshta running .hta
          * POSIX shells running .sh (when applicable)

        Python and Node are NOT blocked — they inherit
        PYTHONPATH/NODE_OPTIONS with their respective audit hooks.

        Nested: `cmd /c "powershell script.ps1"` → recurses via
        `_NESTED_SHELLS` handling (see shell_exec.py).
        """
        # Map: interpreter → set of script-file extensions it executes
        _SCRIPT_RUNNER_EXTS = {
            "powershell": {".ps1", ".psm1", ".psd1", ".ps1xml"},
            "pwsh": {".ps1", ".psm1", ".psd1", ".ps1xml"},
            "cmd": {".bat", ".cmd"},
            "wscript": {".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh"},
            "cscript": {".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh"},
            "mshta": {".hta", ".html", ".htm"},
            "bash": {".sh"},
            "sh": {".sh"},
            "zsh": {".sh"},
            "dash": {".sh"},
            "ksh": {".sh"},
        }

        # PowerShell `-File` flag (explicit file execution mode)
        _PS_FILE_FLAGS = {"-file", "/file"}

        # Tokenize: shlex posix=False preserves Windows backslashes
        import shlex as _shlex
        try:
            tokens = _shlex.split(command, posix=False)
        except ValueError:
            tokens = command.split()
        if not tokens:
            return

        # Extract interpreter name from token 0
        _first = tokens[0].strip('"\'')
        try:
            from pathlib import Path as _Path
            _interp = _Path(_first).name.lower()
        except Exception:
            _interp = _first.lower()
        if _interp.endswith(".exe"):
            _interp = _interp[:-4]

        _exts = _SCRIPT_RUNNER_EXTS.get(_interp)
        if not _exts:
            return  # interpreter not in the script-runner class

        # Scan arguments for a script file OR `-File` flag
        for _idx, _tok in enumerate(tokens[1:], start=1):
            _clean = _tok.strip('"\'')
            _lower = _clean.lower()

            # PowerShell -File flag
            if _interp in ("powershell", "pwsh") and _lower in _PS_FILE_FLAGS:
                _target = (
                    tokens[_idx + 1].strip('"\'')
                    if _idx + 1 < len(tokens)
                    else "-File"
                )
                raise SecurityViolationError(
                    f"Access denied: '{_interp} {_tok}' runs a script "
                    f"file via an interpreter with NO audit hook. "
                    f"Use 'python_execute' or run commands directly "
                    f"(not via PowerShell/cmd script files)."
                )

            # Script extension match
            for _ext in _exts:
                if _lower.endswith(_ext):
                    raise SecurityViolationError(
                        f"Access denied: '{_interp}' running script "
                        f"file '{_clean}' is not permitted. "
                        f"'{_interp}' has no sandbox audit hook — "
                        f"script files would execute with full user "
                        f"privileges. Use 'python_execute' or run "
                        f"commands directly."
                    )

    def check_destructive_only(self, command: str) -> None:
        """Check only BLOCKED_COMMAND_PATTERNS (skip path-escape regex).

        Used by DockerSandbox: the container's kernel-level isolation
        already prevents path escapes from reaching the host, so the
        path-escape regex is redundant and would false-positive on
        legitimate container operations like ``cat /etc/passwd``
        (which reads the container's own file, not the host's).

        Still blocks fork bombs, rm -rf /, mkfs, shutdown, etc.
        """
        normalized = command.strip()
        for pattern in BLOCKED_COMMAND_PATTERNS:
            if pattern.search(normalized):
                raise SecurityViolationError(
                    f"Access denied: Command execution blocked due to "
                    f"destructive security signature: '{command}'."
                )

    def classify_action(self, tool_name: str, arguments: Dict[str, Any]) -> ActionRiskLevel:
        """Classify tool action into an ActionRiskLevel tier."""
        name_lower = tool_name.lower()

        if any(term in name_lower for term in ["bash", "shell", "exec", "terminal", "cmd"]):
            cmd = str(arguments.get("command", ""))
            # Check for high-risk write or deletion commands
            if any(term in cmd for term in ["rm ", "del ", "erase ", "drop ", "truncate"]):
                return ActionRiskLevel.CRITICAL_DESTRUCTIVE
            return ActionRiskLevel.SYSTEM_EXEC

        if any(term in name_lower for term in ["write", "save", "delete", "create", "append", "edit"]):
            return ActionRiskLevel.WORKSPACE_WRITE

        if any(term in name_lower for term in ["search", "web", "fetch", "http", "curl", "browser"]):
            return ActionRiskLevel.NETWORK_ACCESS

        return ActionRiskLevel.READ_ONLY

    def is_approval_required(self, risk: ActionRiskLevel) -> bool:
        """Determine if an action requires operator elevation/approval."""
        if self.require_human_approval_for_destructive and risk == ActionRiskLevel.CRITICAL_DESTRUCTIVE:
            return True
        return False
