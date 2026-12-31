"""Local directory boundaries for the CLI and release builder."""

import os
import stat
import tempfile
from pathlib import Path


def directory(value, *, absolute=False):
    """Resolve symlinks and parent components before testing directory boundaries."""
    raw = os.fspath(value)
    if not raw or any(ord(c) < 32 for c in raw):
        raise ValueError(
            "Expected a nonempty directory path without control characters"
        )
    if raw == "~" or raw.startswith("~/"):
        raw = str(Path.home()) + raw[1:]
    if raw.startswith("~") or (absolute and not os.path.isabs(raw)):
        raise ValueError("Use an absolute path or ~/ for a settings directory")
    resolved = os.path.normpath(os.path.realpath(raw))
    if any(part.casefold() == ".git" for part in Path(resolved).parts):
        raise ValueError("Choose a directory outside Git metadata")
    roots = (
        Path.home(),
        Path.cwd(),
        Path(tempfile.gettempdir()),
        Path("/tmp"),
        Path("/var/tmp"),
    )
    for root in roots:
        base = os.path.realpath(root)
        if base == os.sep:
            continue
        if resolved == base:
            return Path(base)
        # Check the separator too: a sibling with a shared prefix is outside.
        prefix = base + os.sep
        if resolved.startswith(prefix):
            return Path(resolved)
    raise ValueError(
        "Choose a location under your home, current directory or temporary directory"
    )


def writable_directory(value):
    """Use an owned parent or a sticky temporary folder for new folders."""
    path = directory(value)
    existing = next(p for p in (path, *path.parents) if p.exists())
    info = existing.stat()
    shared = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    if not stat.S_ISDIR(info.st_mode) or (
        (info.st_uid != os.geteuid() or shared) and not info.st_mode & stat.S_ISVTX
    ):
        raise ValueError("Use a directory you own without shared write access")
    return path
