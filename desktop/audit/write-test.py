"""Phase 2 diagnostic: probe filesystem write access for a given interpreter.

Usage (run both interpreters and compare the output):
    desktop\\build\\env\\python\\python.exe desktop\\audit\\write-test.py
    backend\\.venv\\Scripts\\python.exe   desktop\\audit\\write-test.py

For each candidate data directory this creates and then removes a small
probe file. No application data is read, modified, or deleted.
"""

import getpass
import os
import pathlib
import sys

PROBE_NAME = "_peldrun_write_test.tmp"


def candidate_targets():
    """Directories that matter for the launcher's data layout."""
    appdata = os.environ.get("APPDATA", "")
    local = os.environ.get("LOCALAPPDATA", "")
    repo = pathlib.Path(__file__).resolve().parents[2]
    return [
        ("appdata-storage", pathlib.Path(appdata) / "PELDRUN" / "peldrun-home" / "storage"),
        ("appdata-peldrun", pathlib.Path(appdata) / "PELDRUN"),
        ("appdata-fresh", pathlib.Path(appdata) / "PELDRUN-write-probe"),
        ("local-temp", pathlib.Path(local) / "Temp"),
        ("repo-storage", repo / "storage"),
        ("launcher-dev-data", repo / "desktop" / "launcher" / ".dev-data" / "storage"),
        ("repo-root", repo),
    ]


def probe(directory):
    """Return a short status string describing write access to directory."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return "MKDIR-FAIL  {}: {}".format(type(exc).__name__, exc)

    target = directory / PROBE_NAME
    try:
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("ok")
    except Exception as exc:
        return "WRITE-FAIL  {}: {}".format(type(exc).__name__, exc)

    try:
        target.unlink()
    except Exception as exc:
        return "DELETE-FAIL {}: {}".format(type(exc).__name__, exc)

    return "WRITE-OK"


def main():
    print("interpreter :", sys.executable)
    print("user        :", getpass.getuser())
    print("pid         :", os.getpid())
    print("-" * 72)
    for label, directory in candidate_targets():
        print("{:18s} {}".format(label, probe(directory)))
        print("{:18s} {}".format("", directory))


if __name__ == "__main__":
    main()
