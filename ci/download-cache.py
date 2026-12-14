#!/usr/bin/env python3
"""Expire old distfiles and detect changes in the download cache."""
import hashlib
import os
from pathlib import Path
import sys
import time

MAX_SOURCE_AGE = 30 * 24 * 60 * 60


def files(directory):
    if directory.is_symlink() or not directory.is_dir():
        return
    for parent, dirs, names in os.walk(directory, followlinks=False):
        dirs.sort()
        for name in sorted(names):
            path = Path(parent) / name
            if not path.is_symlink() and path.is_file():
                yield path


def cached_files(root):
    hostdir = root / "hostdir"
    dirs = [root / "xbps", hostdir / "sources"]
    if not hostdir.is_symlink():
        dirs.extend(sorted(hostdir.glob("repocache-*")))
    for directory in dirs:
        yield from files(directory)


def fingerprint(root):
    digest = hashlib.sha256()
    for path in sorted(cached_files(root)):
        with path.open("rb") as stream:
            content = hashlib.file_digest(stream, "sha256").digest()
        digest.update(os.fsencode(str(path.relative_to(root))) + b"\0")
        digest.update(content)
    return digest.hexdigest()


def prune_sources(root, now=None):
    if now is None:
        now = time.time()
    sources = root / "hostdir" / "sources"
    if (root / "hostdir").is_symlink() or sources.is_symlink():
        return
    for path in files(sources):
        if path.stat().st_mtime < now - MAX_SOURCE_AGE:
            print(f"Expiring source: {path}")
            path.unlink()
    if sources.is_dir():
        for parent, _, _ in os.walk(sources, topdown=False, followlinks=False):
            path = Path(parent)
            if path != sources and not any(path.iterdir()):
                path.rmdir()


def main():
    root = Path(".cache/downloads")
    mode = sys.argv[1]
    if mode == "before":
        outputs = {"digest": fingerprint(root)}
    elif mode == "after":
        prune_sources(root)
        before = os.environ.get("CACHE_BEFORE", "")
        digest = fingerprint(root)
        outputs = {"changed": str(bool(before) and before != digest).lower()}
    else:
        raise ValueError(f"Unknown mode: {mode}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        for key, value in outputs.items():
            stream.write(f"{key}={value}\n")


if __name__ == "__main__":
    main()
