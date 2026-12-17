# SPDX-License-Identifier: AGPL-3.0-or-later
"""Free-RAM check and per-job floors for heavy runs.

Floors are the measured peak of each job (its Python process plus the Ollama runner, sampled every 0.5 s on
2026-12-08) plus a 0.7 GB margin: suite 1.48 GB, eval 1.88 GB, re-index 3.03 GB (+0.1 GB for a full rebuild's vectors).
MIN_FREE_BYTES stays for jobs not measured yet (the bench runner)."""
import ctypes
import os
import re
import subprocess
import sys

MIN_FREE_BYTES = 3 * 1024 ** 3
SUITE_FLOOR = int(2.2 * 1024 ** 3)
EVAL_FLOOR = int(2.6 * 1024 ** 3)
INDEX_FLOOR = int(3.8 * 1024 ** 3)  # embedding: the Python process plus the Ollama runner (bge-m3)
KEYWORD_FLOOR = int(1.0 * 1024 ** 3)  # keyword-only indexing, no model: peak 0.10 GB at 3,200 chunks and 0.11 GB at 16,000 (2026-12-15) + 0.7 GB margin


def free_ram():
    if os.name == "nt":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(n, ctypes.c_ulonglong) for n in (
                "total", "avail", "total_page", "avail_page", "total_virtual", "avail_virtual", "avail_extended")]

        s = Status(length=ctypes.sizeof(Status))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
            raise ctypes.WinError()
        return s.avail
    if sys.platform == "darwin":
        return darwin_free()
    try:
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError):
        return UNKNOWN_FREE


UNKNOWN_FREE = float("inf")  # free RAM unreadable: never refuse a job because of a missing reading


def darwin_free(run=None):
    """macOS has no SC_AVPHYS_PAGES. Read vm_stat and count free, inactive, speculative and purgeable pages,
    the memory macOS hands out without swapping."""
    try:
        out = (run or _vm_stat)()
        size = int(re.search(r"page size of (\d+) bytes", out).group(1))
        pages = 0
        for name in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"):
            m = re.search(rf"^{name}:\s+(\d+)", out, re.M)
            if m:
                pages += int(m.group(1))
        return pages * size if pages else UNKNOWN_FREE
    except (AttributeError, ValueError, OSError, subprocess.SubprocessError):
        return UNKNOWN_FREE


def _vm_stat():
    return subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5, check=True).stdout


def refusal(what, override_flag, free=None, floor=MIN_FREE_BYTES):
    """None when there is enough free RAM, else the message to print before refusing."""
    have = (free or free_ram)()
    if have >= floor:
        return None
    return (f"{what} refused: {have / 1024 ** 3:.2f} GB RAM free, {floor / 1024 ** 3:g} GB needed. "
            f"Close programs and run again, or pass {override_flag} to run anyway.")


def suite_refusal(args, rootdir, ignore, free=None):
    """The full-suite guard: a run of the whole tests folder (or the repo root) needs the floor. Runs of single files
    or test ids stay allowed, so light checks still work on a busy machine."""
    from pathlib import Path
    if ignore:
        return None
    root = Path(rootdir).resolve()
    full = {root, root / "tests"}
    if not any(Path(a.split("::")[0]).resolve() in full for a in (args or ["."])):
        return None
    return refusal("full test suite", "--ignore-ram", free, SUITE_FLOOR)
