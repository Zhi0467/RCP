"""Print one digest of a canonical ``.research`` tree's file metadata.

RCP ships this module's *own source* to the execution machine and runs it with
``python -c``; nothing in RCP imports it. It reads metadata only and writes
nothing, so it needs no canonical lock.

Protocol. ``argv`` is ``(root, excluded names...)``. The digest covers every
entry's relative path, type, size, inode, and modification and change times,
skipping the excluded names at any depth. Exit 0 prints the digest; exit 3 means
the root has no ``manifest.toml``; exit 1 is any other failure.
"""

from __future__ import annotations

import hashlib
import os
import sys


def signature(root: str, excluded: frozenset[str]) -> str:
    digest = hashlib.sha256()
    for directory, directories, files in os.walk(root):
        directories[:] = sorted(name for name in directories if name not in excluded)
        relative = os.path.relpath(directory, root)
        for name in [*directories, *sorted(files)]:
            if name in excluded:
                continue
            metadata = os.lstat(os.path.join(directory, name))
            digest.update(
                (
                    f"{relative}/{name}\0{metadata.st_mode}\0{metadata.st_size}\0"
                    f"{metadata.st_ino}\0{metadata.st_mtime_ns}\0{metadata.st_ctime_ns}\n"
                ).encode("utf-8", "surrogateescape")
            )
    return digest.hexdigest()


def main(argv: list[str]) -> int:
    root = argv[1]
    if not os.path.isfile(os.path.join(root, "manifest.toml")):
        return 3
    print(signature(root, frozenset(argv[2:])))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except OSError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
