"""List, search, read, and save one checkout's files on the machine that holds it.

Stdlib only, plus Paper's folder module for its no-follow walk and atomic swap: the
same source runs in process locally and shipped over SSH.
"""

from __future__ import annotations

import base64
import hashlib
import os
import stat
import subprocess
import threading
from pathlib import Path

from rcp.paper.folder_io import UnsupportedPath, paper_path, read, write

_PROTECTED = {".git", ".research"}


class CodeRefused(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def dispatch(request: dict) -> dict:
    operations = {"files": _files, "search": _search, "read": _read, "save": _save}
    try:
        root = Path(request["root"]).resolve()
        if not root.is_dir():
            raise CodeRefused("code_folder_missing", "This repository's folder is missing.")
        return operations[request["operation"]](root, request)
    except CodeRefused as error:
        return {"refused": error.code, "message": str(error)}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"refused": "code_unavailable", "message": str(error)}


def protected(path: str) -> bool:
    return any(part.casefold() in _PROTECTED for part in path.split("/"))


def _code_path(value: str) -> str:
    try:
        path = paper_path(value)
    except ValueError as error:
        raise CodeRefused("code_path_invalid", "This path can't be opened.") from error
    if protected(path):
        raise CodeRefused("code_path_protected", "RCP keeps this folder closed.")
    return path


def _git_command(root: Path, *arguments: str) -> list[str]:
    return [
        "git",
        "--no-optional-locks",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "grep.column=false",
        "-c",
        "grep.fullName=false",
        "-C",
        str(root),
        *arguments,
    ]


def _git(root: Path, timeout: float, *arguments: str) -> bytes:
    try:
        done = subprocess.run(
            _git_command(root, *arguments), capture_output=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as error:
        raise CodeRefused("code_git_timeout", "Git took too long to answer.") from error
    if done.returncode:
        detail = done.stderr.decode("utf-8", "replace").strip()
        raise CodeRefused("code_git_failed", detail or "Git could not read this folder.")
    return done.stdout


def _files(root: Path, request: dict) -> dict:
    timeout = request["timeout"]
    listed = _git(
        root, timeout, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
    ).split(b"\0")
    files: list[str] = []
    truncated = False
    for raw in sorted(set(listed)):
        try:
            path = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if not path or protected(path):
            continue
        try:
            status = os.lstat(os.path.join(str(root), path))
        except OSError:
            continue
        if not stat.S_ISREG(status.st_mode):
            continue
        if len(files) >= request["max_files"]:
            truncated = True
            break
        files.append(path)
    branch = subprocess.run(
        _git_command(root, "symbolic-ref", "--quiet", "--short", "HEAD"),
        capture_output=True,
        timeout=timeout,
        check=False,
    ).stdout.decode("utf-8", "replace")
    return {"branch": branch.strip() or None, "files": files, "truncated": truncated}


def _search(root: Path, request: dict) -> dict:
    query = request["query"]
    process = subprocess.Popen(
        _git_command(
            root,
            "grep",
            "-z",
            "-n",
            "-I",
            "-i",
            "-F",
            "--untracked",
            "--no-color",
            "-e",
            query,
        ),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    timer = threading.Timer(request["timeout"], process.kill)
    timer.start()
    matches: list[dict] = []
    truncated = False
    try:
        for raw in process.stdout:
            path, _, rest = raw.partition(b"\0")
            number, _, text = rest.partition(b"\0")
            try:
                name = path.decode("utf-8")
                line = int(number)
            except ValueError:
                continue
            if protected(name):
                continue
            if len(matches) >= request["max_matches"]:
                truncated = True
                break
            matches.append(
                {
                    "path": name,
                    "line": line,
                    "text": _around(text.decode("utf-8", "replace"), query, request["line_chars"]),
                }
            )
    finally:
        timer.cancel()
        process.kill()
        process.stdout.close()
        process.wait()
    return {"matches": matches, "truncated": truncated}


def _around(line: str, query: str, limit: int) -> str:
    text = line.strip()
    if len(text) <= limit:
        return text
    at = max(0, text.casefold().find(query.casefold()))
    start = max(0, min(at - limit // 4, len(text) - limit))
    return text[start : start + limit]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _contents(root: Path, path: str, max_bytes: int) -> bytes | None:
    """The file's bytes, None when it is absent; anything else that can't be read refuses."""
    data = read(root, [path], max_bytes=max_bytes)[path]
    if data is not None:
        return data
    try:
        status = os.lstat(os.path.join(str(root), path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISREG(status.st_mode) and status.st_size > max_bytes:
        raise CodeRefused("code_file_too_large", "This file is too large to open here.")
    raise CodeRefused("code_file_unsupported", "This file can't be opened here.")


def _shown(data: bytes | None) -> dict:
    if data is None:
        return {"sha": None, "data": None}
    return {"sha": _sha(data), "data": base64.b64encode(data).decode("ascii")}


def _read(root: Path, request: dict) -> dict:
    data = _contents(root, _code_path(request["path"]), request["max_bytes"])
    if data is not None and _sha(data) == request.get("known_sha"):
        return {"sha": _sha(data), "data": None}
    return _shown(data)


def _save(root: Path, request: dict) -> dict:
    """Replace the file only while it still holds `expect_sha`, or create it for None."""
    path = _code_path(request["path"])
    expected = request["expect_sha"]
    data = base64.b64decode(request["data"])
    current = _contents(root, path, request["max_bytes"])
    if (None if current is None else _sha(current)) != expected:
        return {"conflict": True, **_shown(current)}
    try:
        result = write(root, path, data, expected)
    except UnsupportedPath as error:
        raise CodeRefused("code_file_unsupported", "This file can't be saved here.") from error
    if result.conflict and result.displaced is not None:
        write(root, path, result.displaced, result.sha)
        return {"conflict": True, **_shown(result.displaced)}
    return {"conflict": False, "sha": result.sha}
