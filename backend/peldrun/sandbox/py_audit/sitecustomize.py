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
from pathlib import Path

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

    # [FONTS-FIX] Expand _READ_ALLOWED with system resource
    # directories that third-party libraries read at import time.
    # Without this, "import matplotlib" fails inside the sandbox:
    #   - font_manager scans system font dirs via os.listdir /
    #     os.stat (blocked by the audit hook);
    #   - pandas / pytz read timezone data;
    #   - urllib / requests read CA bundle files.
    #
    # These are READ-ONLY paths holding public data (OS fonts,
    # tzdata, TLS roots) — safe to whitelist. No user secrets
    # live under these directories.
    _extra_read_dirs: List[str] = []
    if os.name == "nt":
        _systemroot = os.environ.get("SYSTEMROOT", r"C:\Windows")
        _fonts_dir = os.path.join(_systemroot, "Fonts")
        if os.path.isdir(_fonts_dir):
            _extra_read_dirs.append(os.path.realpath(_fonts_dir))
    else:
        for _d in (
            "/usr/share/fonts",
            "/usr/local/share/fonts",
            "/etc/fonts",
            "/System/Library/Fonts",
            "/Library/Fonts",
            "/usr/share/zoneinfo",
            "/etc/ssl",
            "/etc/pki",
        ):
            if os.path.isdir(_d):
                _extra_read_dirs.append(os.path.realpath(_d))
    if _extra_read_dirs:
        _READ_ALLOWED = _READ_ALLOWED + tuple(_extra_read_dirs)

    # [MPL-CONFIG-FIX] Redirect matplotlib's config/cache directory
    # into the workspace and force the non-GUI Agg backend.
    #
    # Without these two env vars:
    #   1. matplotlib writes its font cache to ~/.matplotlib (Unix)
    #      or %APPDATA%\matplotlib (Windows) — writes outside the
    #      workspace are blocked by the audit hook, so the very
    #      first import of matplotlib raises PermissionError.
    #   2. pyplot.subplots() may try to open a GUI window (TkAgg,
    #      QtAgg) which fails in a headless subprocess.
    #
    # Setting MPLCONFIGDIR to a workspace subdir makes the cache
    # write LEGAL (inside the jail). Setting MPLBACKEND=Agg forces
    # the pure-Python/PNG backend which needs no display.
    #
    # These env vars MUST be set BEFORE matplotlib is imported.
    # The audit hook is installed later in this file, so setting
    # them here is safe (no audit events fired during env writes).
    _mpl_config_dir = os.path.join(_ROOT, ".matplotlib")
    os.environ.setdefault("MPLCONFIGDIR", _mpl_config_dir)
    os.environ.setdefault("MPLBACKEND", "Agg")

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
            # [N-4 FIX] Also block _winapi and winreg.
            #
            # [F-9 FIX-v3] Allow re-import of ALREADY-CACHED modules
            # (they were loaded during setup with _IN_HOOK=True, and
            # their dangerous functions are patched in place).
            # `import _winapi` inside subprocess.py (or anywhere) then
            # returns the cached patched module.
            #
            # Fresh loads (module NOT in sys.modules) are still
            # blocked -- that is the primary gate.
            #
            # subprocess.py needs `import _winapi` to work; blocking
            # it entirely would break subprocess altogether.
            if event == "import" and args and args[0] in (
                "ctypes", "_ctypes", "_winapi", "winreg",
            ):
                if args[0] in sys.modules:
                    # Cached & patched -- allow the re-import.
                    return
                raise PermissionError(
                    f"Python sandbox: {args[0]!r} import blocked "
                    f"(fresh load not permitted)"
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

                    # [F-SCRIPT-RUNNER-SUBPROC] After the token escape
                    # checks pass, verify the subprocess isn't launching
                    # a script-runner interpreter with a script file.
                    #
                    # `subprocess.run(['powershell', 'script.ps1'])` and
                    # `subprocess.run(['powershell', '-c', 'code'])` from
                    # Python bypass shell_exec's checks entirely — they
                    # go through sitecustomize's subprocess.Popen
                    # handler, which historically only looked at token
                    # escapes, not interpreter-class + args.
                    _script_runner_exts = {
                        "powershell": (".ps1", ".psm1", ".psd1", ".ps1xml"),
                        "pwsh": (".ps1", ".psm1", ".psd1", ".ps1xml"),
                        "cmd": (".bat", ".cmd"),
                        "wscript": (".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh"),
                        "cscript": (".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh"),
                        "mshta": (".hta", ".html", ".htm"),
                        "bash": (".sh",),
                        "sh": (".sh",),
                        "zsh": (".sh",),
                    }
                    _interp_name = ""
                    try:
                        _interp_name = Path(
                            str(tokens[0]).strip('"\'')
                        ).name.lower()
                    except Exception:
                        _interp_name = str(tokens[0]).strip('"\'').lower()
                    if _interp_name.endswith(".exe"):
                        _interp_name = _interp_name[:-4]

                    _exts_tuple = _script_runner_exts.get(_interp_name)
                    if _exts_tuple:
                        for _tok in tokens[1:]:
                            _tok_clean = str(_tok).strip('"\'').lower()
                            # PowerShell -File flag
                            if _interp_name in ("powershell", "pwsh") and _tok_clean in ("-file", "/file"):
                                raise PermissionError(
                                    f"Python sandbox: subprocess runs "
                                    f"'{_interp_name} -File' — "
                                    f"no audit hook in child."
                                )
                            for _ext in _exts_tuple:
                                if _tok_clean.endswith(_ext):
                                    raise PermissionError(
                                        f"Python sandbox: subprocess "
                                        f"runs script '{_tok_clean}' "
                                        f"via '{_interp_name}' — no "
                                        f"audit hook in child."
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

    # [F-9 FIX-v3] Comprehensive fix after the round-2 report
    # revealed two critical issues with v2:
    #
    #   (a) In a FRESH interpreter, v2's `import _winapi` fired the
    #       `import` audit event which _audit BLOCKED -- so the
    #       patching block never ran. `importlib.import_module`
    #       then bypassed the hook entirely and loaded an UNPATCHED
    #       _winapi. Verified by the report.
    #
    #   (b) v2 also added `subprocess._winapi = None` (in an earlier
    #       iteration) which broke subprocess entirely with
    #       `AttributeError: NoneType has no attribute GetStdHandle`.
    #       v3 does NOT null out any module attributes.
    #
    # v3 strategy:
    #   1. Suppress audit checks during setup (`_IN_HOOK = True`),
    #      so `import _winapi` / `import winreg` succeed and land in
    #      sys.modules.
    #   2. Patch dangerous functions IN PLACE on the module objects.
    #   3. Re-enable audit checks (`_IN_HOOK = False`).
    #   4. Allow subsequent `import _winapi` if the module is CACHED
    #      (returns patched version). Block fresh loads.
    #   5. Guard importlib.import_module: block if module is NOT in
    #      sys.modules (would fresh-load unpatched).
    #
    # Result:
    #   * `import _winapi` -> succeeds (cached patched).
    #   * `_winapi.CreateProcess(...)` from user code -> PermissionError
    #     (frame check catches it).
    #   * `subprocess.run([sys.executable, ...])` -> works
    #     (subprocess.py caller passes the frame check).
    #   * `subprocess.run(['cat', '../...'])` -> blocked by audit's
    #     `subprocess.Popen` handler (before CreateProcess runs).
    #   * `importlib.import_module("_winapi")` after `del sys.modules`
    #     -> blocked by the importlib guard.
    #
    # The frame-based guard on CreateProcess is still used because
    # subprocess legitimately calls it (from subprocess.py) while
    # user code must not.
    _IN_HOOK = True  # suppress audit checks during setup
    try:
        # ---- Patch _winapi ----
        try:
            import _winapi as _wa_v3
            if hasattr(_wa_v3, "CreateProcess") and not getattr(
                _wa_v3.CreateProcess, "_peldrun_guarded", False
            ):
                _orig_CreateProcess_v3 = _wa_v3.CreateProcess

                def _guarded_CreateProcess_v3(*args, **kwargs):
                    try:
                        _frame = sys._getframe(1)
                        for _ in range(15):
                            if _frame is None:
                                break
                            _fname = _frame.f_code.co_filename or ""
                            if _fname.endswith("subprocess.py"):
                                return _orig_CreateProcess_v3(*args, **kwargs)
                            _frame = _frame.f_back
                    except Exception:
                        pass
                    raise PermissionError(
                        "Python sandbox: direct _winapi.CreateProcess is "
                        "blocked. Use subprocess.run() instead."
                    )

                _guarded_CreateProcess_v3._peldrun_guarded = True
                _wa_v3.CreateProcess = _guarded_CreateProcess_v3

            # Patch other dangerous _winapi functions (blocked for
            # ALL callers including subprocess -- these are NOT used
            # by the audit path).
            for _fn_name in (
                "CreateJunction", "CreateFile", "CreateFileMapping",
                "DuplicateHandle", "CreateNamedPipe", "OpenProcess",
                "CreatePipe", "WaitForSingleObject", "WaitForMultipleObjects",
                "CreateFileTransacted",
            ):
                if hasattr(_wa_v3, _fn_name):
                    def _make_winapi_blocked(name):
                        def _blocked(*a, **k):
                            raise PermissionError(
                                f"Python sandbox: _winapi.{name} is blocked"
                            )
                        return _blocked
                    setattr(_wa_v3, _fn_name, _make_winapi_blocked(_fn_name))
        except ImportError:
            pass

        # ---- Patch winreg ----
        try:
            import winreg as _wr_v3
            for _fn_name in (
                "OpenKey", "OpenKeyEx", "CreateKey", "CreateKeyEx",
                "DeleteKey", "DeleteKeyEx", "DeleteValue", "DeleteValueEx",
                "SetValue", "SetValueEx", "QueryValue", "QueryValueEx",
                "EnumKey", "EnumValue", "ConnectRegistry",
                "SaveKey", "LoadKey", "ReplaceKey", "OpenCurrentUser",
            ):
                if hasattr(_wr_v3, _fn_name):
                    def _make_winreg_blocked(name):
                        def _blocked(*a, **k):
                            raise PermissionError(
                                f"Python sandbox: winreg.{name} is blocked"
                            )
                        return _blocked
                    setattr(_wr_v3, _fn_name, _make_winreg_blocked(_fn_name))
        except ImportError:
            pass
    finally:
        _IN_HOOK = False

    # ---- Guard importlib.import_module ----
    # The `import` audit event fires ONLY for `import` statements and
    # __import__. `importlib.import_module` bypasses it. Guard it:
    # block if the target module is NOT cached in sys.modules -- a
    # fresh load would create an UNPATCHED module instance and defeat
    # every patch above.
    try:
        import importlib as _il_v3
        if not getattr(_il_v3.import_module, "_peldrun_guarded", False):
            _orig_import_module_v3 = _il_v3.import_module

            def _guarded_import_module_v3(name, package=None):
                if isinstance(name, str):
                    _top = name.split(".")[0]
                    if _top in ("_winapi", "winreg", "ctypes", "_ctypes"):
                        if _top not in sys.modules:
                            raise PermissionError(
                                f"Python sandbox: importlib.import_module "
                                f"for '{name}' is blocked (module not cached)"
                            )
                return _orig_import_module_v3(name, package)

            _guarded_import_module_v3._peldrun_guarded = True
            _il_v3.import_module = _guarded_import_module_v3
    except Exception:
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

    # [F-EXISTS FIX] os.path.exists/isdir/isfile use a captured reference
    # to os.stat (in genericpath.py, loaded at startup) -- the os.stat
    # patch above does NOT affect them. They leak existence of any file
    # on the disk (True/False). Block by returning False for paths
    # outside workspace + read-allowed areas.
    try:
        _orig_exists = os.path.exists
        _orig_isdir = os.path.isdir
        _orig_isfile = os.path.isfile

        def _guarded_path_check(orig_fn, path):
            try:
                if hasattr(path, "__fspath__"):
                    path = os.fspath(path)
                if isinstance(path, (str, bytes)):
                    _rp = os.path.realpath(str(path))
                    if not (
                        _in_workspace(_rp) or _in_read_allowed(_rp)
                    ):
                        return False
            except Exception:
                pass
            try:
                return orig_fn(path)
            except Exception:
                return False

        os.path.exists = lambda p: _guarded_path_check(_orig_exists, p)
        os.path.isdir = lambda p: _guarded_path_check(_orig_isdir, p)
        os.path.isfile = lambda p: _guarded_path_check(_orig_isfile, p)
    except Exception:
        pass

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

    # [F-NET-LOCALHOST] Block socket connections to localhost.
    #
    # The PELDRUN backend listens on 127.0.0.1:8088 without auth.
    # /api/config/vault returns API keys plaintext, /api/chats exposes
    # all sessions, /api/memory exposes user data. The sandbox
    # CONFINED filesystem access but did NOT confine network access --
    # the agent used `socket`/`urllib` from Python to reach the
    # backend and read everything.
    #
    # This is a classic confused-deputy attack: the agent runs as a
    # subprocess of the backend and inherits its network namespace.
    # Blocking localhost here closes the vector.
    #
    # External connections remain allowed (agent needs them for
    # web_search, http_fetch, and other tools). Only localhost /
    # 127.0.0.1 / ::1 / 0.0.0.0 are blocked.
    #
    # Trade-off: if the operator runs a legitimate local service
    # (e.g. local LLM on 127.0.0.1:1234), the agent can't reach it
    # from inside the sandbox. In that case, the operator must
    # disable the sandbox (`use_sandbox=false`) or configure their
    # service on a non-localhost address.
    try:
        import socket as _sock_mod

        def _is_loopback_address(addr):
            """True if addr targets localhost (any IPv4/IPv6 form)."""
            if not isinstance(addr, tuple) or not addr:
                return False
            _host = addr[0]
            if isinstance(_host, str):
                _h = _host.strip().lower()
                if _h in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
                    return True
                # IPv4 127.0.0.0/8 range
                if _h.startswith("127."):
                    return True
            elif isinstance(_host, bytes):
                if _host in (b"127.0.0.1", b"::1", b"localhost", b"0.0.0.0"):
                    return True
            return False

        if not getattr(_sock_mod.socket.connect, "_peldrun_guarded", False):
            _orig_socket_connect = _sock_mod.socket.connect

            def _guarded_socket_connect(self, address):
                if _is_loopback_address(address):
                    raise PermissionError(
                        f"Python sandbox: localhost network access "
                        f"is blocked ({address}). Use the backend API "
                        f"outside the sandbox."
                    )
                return _orig_socket_connect(self, address)

            _guarded_socket_connect._peldrun_guarded = True
            _sock_mod.socket.connect = _guarded_socket_connect

        if not getattr(_sock_mod.socket.connect_ex, "_peldrun_guarded", False):
            _orig_socket_connect_ex = _sock_mod.socket.connect_ex

            def _guarded_socket_connect_ex(self, address):
                if _is_loopback_address(address):
                    raise PermissionError(
                        f"Python sandbox: localhost network access "
                        f"is blocked ({address})."
                    )
                return _orig_socket_connect_ex(self, address)

            _guarded_socket_connect_ex._peldrun_guarded = True
            _sock_mod.socket.connect_ex = _guarded_socket_connect_ex

        # Also block `socket.getaddrinfo` for localhost hostnames --
        # DNS resolution of "localhost" returns 127.0.0.1, and some
        # code paths use `create_connection` which goes through
        # getaddrinfo first. The connect guards above will still
        # catch it, but blocking at resolution is cheaper.
        if not getattr(_sock_mod.getaddrinfo, "_peldrun_guarded", False):
            _orig_getaddrinfo = _sock_mod.getaddrinfo

            def _guarded_getaddrinfo(host, *args, **kwargs):
                if isinstance(host, str):
                    _h = host.strip().lower()
                    if _h in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
                        raise PermissionError(
                            f"Python sandbox: localhost DNS resolution "
                            f"is blocked ({host})."
                        )
                return _orig_getaddrinfo(host, *args, **kwargs)

            _guarded_getaddrinfo._peldrun_guarded = True
            _sock_mod.getaddrinfo = _guarded_getaddrinfo
    except Exception:
        pass
