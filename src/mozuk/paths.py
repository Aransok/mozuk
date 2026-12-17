# SPDX-License-Identifier: AGPL-3.0-or-later
"""One spelling per project folder. Windows can name the same folder two ways (C:\\Users\\LONGNA~1\\x and
C:\\Users\\long name\\x, or through a junction); a project key built from the raw string then never matches.
Nothing here raises: a path that is missing, or a failed call, falls back to the old lower-case and slash key."""
import os


def _key(path):
    return str(path or "").replace("\\", "/").rstrip("/").lower()


def long_path(path):
    """The long form of an existing path: links resolved and, on Windows, 8.3 short names expanded. The input comes
    back unchanged when the path does not exist or the call fails."""
    raw = str(path or "")
    try:
        if not raw or not os.path.isabs(raw) or not os.path.exists(raw):  # a chat title is not a path
            return raw
        real = os.path.realpath(raw)
        if os.name == "nt":
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            n = ctypes.windll.kernel32.GetLongPathNameW(real, buf, len(buf))
            if 0 < n < len(buf):
                real = buf.value
        return real
    except Exception:  # noqa: BLE001 - a project key is never worth a crash
        return raw


def norm_project(path):
    """The project key of a folder: long form, '/' separators, no trailing slash, lower case."""
    try:
        return _key(long_path(path))
    except Exception:  # noqa: BLE001
        return _key(path)


def canon(path):
    """What to store for a project: the path as written when it is already the long form (case and separators kept,
    so nothing churns), else the long form."""
    raw = str(path or "")
    return raw if norm_project(raw) == _key(raw) else long_path(raw)
