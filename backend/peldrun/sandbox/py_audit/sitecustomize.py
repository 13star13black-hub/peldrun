# backend/peldrun/sandbox/py_audit/sitecustomize.py
"""
Auto-imported by Python on startup when this directory is on PYTHONPATH.

Installs a sys.audit hook that blocks filesystem access outside
PELDRUN_WORKSPACE_ROOT. Applies to EVERY Python subprocess spawned by
PELDRUN tools (bash, shell_exec, isolated_shell, python_execute).

Closes the "bash python script.py" escape path: even if the script
was written with malicious intent, its attempts to read or write
files outside the workspace raise PermissionError at the syscall
boundary.

Installation: injected automatically via PYTHONPATH by
ShellExecTool._arun and IsolatedShellTool.execute. Operators never
need to set PYTHONPATH manually.

Defense layers (in order):
  1. -S/-I flags blocked by shell_exec (they bypass sitecustomize).
  2. ctypes/_ctypes import blocked (they can unhook this hook).
  3. subprocess args validated for path escapes before spawn.
  4. open/os.* checks enforce workspace containment.

Limitation: this is application-level defense. Kernel-level
isolation (Docker, seccomp, AppContainer) is the real guarantee
and is recommended for production deployments.
"""
import shlex
import os
import re
import sys

_WORKSPACE = os.environ.get("PELDRUN_WORKSPACE_ROOT")
if _WORKSPACE:
    _ROOT = os.path.realpath(_WORKSPACE)
    _SEP = os.sep
    # Stdlib + site-packages paths. Reading from these is required for
    # Python itself to function (import machinery, io, encodings).
    # [F-5 FIX] Narrow _READ_ALLOWED to stdlib + site-packages only.
    # The historical implementation included ALL of sys.path, which
    # meant PYTHONPATH-injected entries (like the entire backend
    # project root) became readable inside the sandbox. That leaked
    # secrets files (.env, memory.db, project data).
    import site as _site
    _read_candidates = [
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        sys.base_exec_prefix,
    ]
    try:
        _read_candidates.extend(_site.getsitepackages())
    except AttributeError:
        pass
    try:
        _usp = _site.getusersitepackages()
        if _usp:
            _read_candidates.append(_usp)
    except AttributeError:
        pass
    _READ_ALLOWED = tuple(
        p for p in _read_candidates
        if p and os.path.isdir(p)
    )

    _IN_HOOK = False
    # Match '..' bounded by start/end, path separators, quotes, or
    # whitespace. Whitespace is essential because on Windows,
    # subprocess args are joined by list2cmdline() BEFORE the
    # audit event fires, so '../secret' becomes ' ../secret'.
    # Mirrors the pattern in SecurityPolicy.check_command_paths.
    _PATH_TRAVERSAL_RE = re.compile(r"(?:^|[\\/\"'\s])\.\.(?:$|[\\/\"'\s])")

    def _is_windows_flag(tok: str) -> bool:
        """True if tok is a Windows-style flag like /c, /q, /b."""
        if not tok.startswith("/"):
            return False
        rest = tok[1:]
        return len(rest) <= 2 and rest.isalpha()

    def _contains_escape(arg: str) -> bool:
        """True if arg contains a path-traversal or absolute-path escape."""
        if not arg:
            return False
        # [F-2 FIX-SPACES] shlex.split(posix=False) preserves the quote
        # characters on tokens that had spaces inside. Without stripping
        # them, '"C:\\Program Files"' fails the drive-letter check
        # because arg[0] is '"' instead of a letter. Strip both kinds
        # of quote markers before every check below.
        stripped = arg.strip('"\'')
        if not stripped:
            return False
        if stripped.startswith("-") and not stripped.startswith("-/"):
            return False
        if _PATH_TRAVERSAL_RE.search(stripped):
            return True
        # [F-2 FIX] Skip Windows flags like /c, /b, /s -- they look
        # like POSIX absolute paths but are single-letter switches.
        if stripped.startswith("/") and not _is_windows_flag(stripped):
            return True
        if len(stripped) >= 2 and stripped[0].isalpha() and stripped[1] == ":":
            return True
        return False

    def _in_workspace(path: str) -> bool:
        return path == _ROOT or path.startswith(_ROOT + _SEP)

    def _in_read_allowed(path: str) -> bool:
        return any(path.startswith(p) for p in _READ_ALLOWED)

    def _expand_env_vars(s: str) -> str:
        """Expand %VAR% / $env:VAR / $VAR for path checking.

        [N-3 FIX] On Windows, subprocess args arrive via list2cmdline
        with %VAR% NOT expanded -- cmd.exe expands them AFTER we check.
        So `subprocess.run(['cmd','/c','dir','%USERPROFILE%'])` passes
        our token check but reads outside workspace.

        Expand all env-var forms BEFORE checking tokens.
        """
        if "%" not in s and "$" not in s:
            return s

        def _sub(m):
            return os.environ.get(m.group(1), m.group(0))

        r = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%", _sub, s)
        r = re.sub(
            r"\$env:([A-Za-z_][A-Za-z0-9_]*)",
            lambda m: os.environ.get(m.group(1), m.group(0)),
            r,
            flags=re.IGNORECASE,
        )
        r = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", _sub, r)
        r = re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)", _sub, r)
        return r

    def _audit(event: str, args) -> None:
        global _IN_HOOK
        if _IN_HOOK:
            return
        _IN_HOOK = True
        try:
            # Block ctypes -- it can unhook this very audit hook.
            # [N-4 FIX] Also block _winapi (provides CreateProcess,
            # CreateJunction, CreateFile -- same capability as ctypes)
            # and winreg (registry access).
            if event == "import" and args and args[0] in (
                "ctypes", "_ctypes", "_winapi", "winreg",
            ):
                raise PermissionError(
                    f"Python sandbox: {args[0]!r} import blocked"
                )

            # [N-1 FIX] Block direct process-spawn APIs that bypass
            # the subprocess.Popen event handler. These are the
            # remaining escape vectors after F-2.
            #
            # os.system(cmd)         -> spawns shell, runs cmd
            # os.exec*(path, ...)    -> replaces current process
            # os.spawn*(mode, path)  -> spawns child
            # os.posix_spawn         -> POSIX spawn
            # os.startfile(path)     -> opens file with default app
            #   (Windows: "calc.exe", "evil.bat" etc.)
            if event == "os.system":
                raise PermissionError(
                    "Python sandbox: os.system is blocked. "
                    "Use subprocess.run() instead (which is audited)."
                )
            # [F-2 FIX-OS.SPAWN] CPython 3.12 fires a SINGLE event named
            # `os.spawn` (not `os.spawnl`, `os.spawnv`, etc.). The
            # individual function names below are NEVER emitted by the
            # interpreter -- the historical block was effectively a
            # no-op. Verified against CPython source. Keep both so a
            # future interpreter that fires per-function names is also
            # covered.
            if event in (
                "os.spawn",  # [F-2 FIX-OS.SPAWN] actual event name
                "os.exec", "os.execv", "os.execl",
                "os.execve", "os.execvp", "os.execvpe",
                "os.spawnl", "os.spawnle", "os.spawnlp",
                "os.spawnlpe", "os.spawnv", "os.spawnve",
                "os.spawnvp", "os.spawnvpe",
                "os.posix_spawn", "os.posix_spawnp",
            ):
                raise PermissionError(
                    f"Python sandbox: {event} is blocked"
                )
            if event == "os.startfile":
                raise PermissionError(
                    "Python sandbox: os.startfile is blocked"
                )

            # Block subprocess commands that reference paths outside
            # the workspace. The child process is NOT sandboxed
            # (sitecustomize only applies to Python), so the parent
            # must refuse to spawn it.
            # [F-2 FIX] On Windows, subprocess.Popen joins the args
            # list into a single string BEFORE the audit event fires
            # (in _execute_child / list2cmdline). The historical code
            # only looked at the START of that string, missing escapes
            # mid-string like 'cmd /c dir C:\'. Re-tokenize string
            # args and check every token individually.
            if event == "subprocess.Popen":
                raw_args = args[1] if len(args) > 1 else None
                if raw_args:
                    if isinstance(raw_args, (list, tuple)):
                        _cmdline_str = " ".join(str(a) for a in raw_args)
                    elif isinstance(raw_args, (bytes, bytearray)):
                        _cmdline_str = raw_args.decode("utf-8", "replace")
                    else:
                        _cmdline_str = str(raw_args)

                    # [N-3 FIX] Expand env vars BEFORE all checks.
                    # `cmd /c dir %USERPROFILE%` would otherwise pass
                    # token check but read outside workspace when
                    # cmd.exe expands it.
                    _cmdline_str = _expand_env_vars(_cmdline_str)

                    if re.search(
                        r"\b(?:python|py)\d*(?:\.\d+)?(?:\.exe)?\s+"
                        r"-(?:S|I)\b",
                        _cmdline_str,
                        re.IGNORECASE,
                    ):
                        raise PermissionError(
                            f"Python sandbox: subprocess contains "
                            f"sandbox-bypass flag (-S/-I): "
                            f"{_cmdline_str!r}"
                        )
                    if isinstance(raw_args, (list, tuple)):
                        tokens = list(raw_args)
                    elif isinstance(raw_args, (bytes, bytearray)):
                        _s = raw_args.decode("utf-8", "replace")
                        try:
                            tokens = shlex.split(_s, posix=False)
                        except ValueError:
                            tokens = _s.split()
                    elif isinstance(raw_args, str):
                        try:
                            tokens = shlex.split(raw_args, posix=False)
                        except ValueError:
                            tokens = raw_args.split()
                    else:
                        tokens = [str(raw_args)]

                    # [F-OVER-BLOCK] `sys.executable` is the Python
                    # interpreter that RUNS our audit hook. Allowing it
                    # as the FIRST token lets legitimate
                    # `subprocess.run([sys.executable, "script.py"])`
                    # work again (the previous fix broke this). The
                    # child inherits PYTHONPATH -> loads sitecustomize
                    # -> its own audit hook is active, so nested
                    # escapes are still blocked. `-S`/`-I` are blocked
                    # separately (before this loop) so a child cannot
                    # skip the hook.
                    _sys_exe_lower = None
                    _sys_exe_real = None
                    try:
                        if sys.executable:
                            _sys_exe_lower = sys.executable.lower()
                            _sys_exe_real = os.path.realpath(
                                sys.executable
                            ).lower()
                    except Exception:
                        pass

                    for _tok_idx, tok in enumerate(tokens):
                        if isinstance(tok, (bytes, bytearray)):
                            try:
                                tok_str = tok.decode(
                                    "utf-8", "replace"
                                )
                            except Exception:
                                continue
                        else:
                            tok_str = str(tok)
                        # [N-3 FIX-TOKENS] Expand env vars on EACH token
                        tok_expanded = _expand_env_vars(tok_str)

                        # [F-OVER-BLOCK] Allow sys.executable as token 0
                        if _tok_idx == 0 and _sys_exe_lower:
                            try:
                                _tok_real = os.path.realpath(
                                    tok_expanded
                                ).lower()
                                if (
                                    tok_expanded.lower() == _sys_exe_lower
                                    or _tok_real == _sys_exe_real
                                ):
                                    continue
                            except Exception:
                                pass

                        if _contains_escape(tok_expanded):
                            raise PermissionError(
                                f"Python sandbox: subprocess arg "
                                f"escapes workspace: {tok_expanded!r}"
                            )

            # Filesystem access.
            if event in (
                "open", "os.stat", "os.lstat", "os.scandir", "os.listdir",
                "os.chdir", "os.remove", "os.rmdir", "os.unlink",
                "os.mkdir", "os.chmod", "os.chown", "os.truncate",
            ):
                if not args:
                    return
                # [F-7 FIX] Handle PathLike objects (pathlib.Path,
                # etc). The historical check `isinstance(args[0], (str, bytes))`
                # silently allowed Path('C:\\Windows') calls through.
                _raw = args[0]
                if hasattr(_raw, "__fspath__"):
                    try:
                        _raw = os.fspath(_raw)
                    except Exception:
                        return
                if not isinstance(_raw, (str, bytes)):
                    return
                try:
                    path = os.path.realpath(str(_raw))
                except (OSError, ValueError):
                    return
                if _in_workspace(path):
                    return
                # Read-only access to stdlib is allowed (Python needs it).
                if event in ("open", "os.stat", "os.lstat", "os.scandir", "os.listdir"):
                    if event == "open":
                        mode = (
                            str(args[1]) if len(args) > 1 and args[1] is not None
                            else "r"
                        )
                        is_ro = (
                            "r" in mode and "w" not in mode
                            and "a" not in mode and "+" not in mode
                        )
                        if is_ro and _in_read_allowed(path):
                            return
                    elif _in_read_allowed(path):
                        return
                raise PermissionError(
                    f"Python sandbox: {event} outside workspace blocked: {path}"
                )

            # Rename/symlink: both endpoints must be in workspace.
            if event in ("os.rename", "os.link", "os.symlink"):
                if len(args) < 2:
                    return
                for arg in args[:2]:
                    if not isinstance(arg, (str, bytes)):
                        continue
                    try:
                        path = os.path.realpath(str(arg))
                    except (OSError, ValueError):
                        continue
                    if _in_workspace(path):
                        continue
                    raise PermissionError(
                        f"Python sandbox: {event} outside workspace blocked: {path}"
                    )
        finally:
            _IN_HOOK = False

    sys.addaudithook(_audit)

    # [F-9 FIX] _winapi and winreg are preloaded by CPython at
    # interpreter startup (subprocess imports _winapi; various stdlib
    # modules import winreg). The `import` audit event only fires when
    # a module is NOT already in sys.modules, so the import guard in
    # _audit was a no-op for these two. Three-part fix:
    #   1. Patch dangerous _winapi functions IN PLACE (blocks any
    #      existing reference, e.g. subprocess._winapi.CreateProcess).
    #   2. Clear subprocess's cached _winapi reference.
    #   3. Pop both from sys.modules so future `import _winapi` /
    #      `import winreg` re-trigger the import event (blocked by
    #      _audit) OR, if something caches a fresh reference, it gets
    #      the patched version.
    try:
        # Step 1: patch _winapi functions in place
        _winapi_mod = sys.modules.get("_winapi")
        if _winapi_mod is not None:
            def _winapi_blocked(*args, **kwargs):
                raise PermissionError(
                    "Python sandbox: _winapi function is blocked"
                )

            _dangerous_winapi_fns = (
                "CreateProcess", "CreateProcessAsUser",
                "CreateJunction", "CreateFile", "CreateFileMapping",
                "DuplicateHandle", "CreateNamedPipe", "CreatePipe",
                "OpenProcess", "OpenThread",
                "SetNamedPipeHandleState",
                "WaitForSingleObject", "WaitForMultipleObjects",
                "CreateFileTransacted",
            )
            for _fn in _dangerous_winapi_fns:
                if hasattr(_winapi_mod, _fn):
                    setattr(_winapi_mod, _fn, _winapi_blocked)

        # Step 2: clear subprocess's and os's cached _winapi refs
        try:
            import subprocess as _sp_9
            if getattr(_sp_9, "_winapi", None) is not None:
                _sp_9._winapi = None
        except Exception:
            pass
        try:
            import os as _os_9
            if getattr(_os_9, "_winapi", None) is not None:
                _os_9._winapi = None
        except Exception:
            pass

        # Step 3: pop from sys.modules so future imports hit _audit
        sys.modules.pop("_winapi", None)
        sys.modules.pop("winreg", None)
    except Exception:
        # Best-effort. If any step fails, the audit hook still guards
        # new imports.
        pass

    # [F-7 FIX] CPython 3.12 has no `os.stat` audit event, so the
    # `_audit` hook above CANNOT intercept stat calls -- the branch
    # `if event in (..., "os.stat", "os.lstat", ...)` is a no-op.
    # Monkey-patch os.stat and os.lstat to enforce the same path
    # check. Read of stdlib/site-packages is allowed (needed for
    # Python imports to function).
    _orig_stat = os.stat
    _orig_lstat = os.lstat

    def _safe_stat_impl(orig_fn):
        def _wrapped(path, *args, **kwargs):
            # IMPORTANT: only catch exceptions from PATH RESOLUTION.
            # Do NOT wrap the raise below in try/except -- PermissionError
            # is a subclass of OSError (stdlib), so a broad `except OSError`
            # would swallow our own deny decision and fall through to the
            # original os.stat call (silent bypass -- F-7 gap).
            _p = None
            try:
                if hasattr(path, "__fspath__"):
                    path = os.fspath(path)
                if isinstance(path, (str, bytes)):
                    _p = os.path.realpath(str(path))
            except (OSError, ValueError, TypeError):
                _p = None

            if _p is not None and not (
                _p == _ROOT
                or _p.startswith(_ROOT + _SEP)
                or _in_read_allowed(_p)
            ):
                raise PermissionError(
                    f"Python sandbox: os.stat outside "
                    f"workspace blocked: {_p}"
                )
            return orig_fn(path, *args, **kwargs)
        return _wrapped

    os.stat = _safe_stat_impl(_orig_stat)
    os.lstat = _safe_stat_impl(_orig_lstat)

    # [F-7 FIX-NT] On Windows, os.stat delegates to the raw CPython
    # `nt` module. Patching `os.stat` alone leaves `nt.stat` accessible
    # via `import nt; nt.stat(...)` -- the report proved this bypass.
    # Patch both so any access path goes through our wrapper.
    try:
        import nt as _nt_mod
        if hasattr(_nt_mod, "stat"):
            _nt_mod.stat = _safe_stat_impl(_orig_stat)
        if hasattr(_nt_mod, "lstat"):
            _nt_mod.lstat = _safe_stat_impl(_orig_lstat)
    except ImportError:
        # Non-Windows platform -- `nt` module doesn't exist.
        pass
