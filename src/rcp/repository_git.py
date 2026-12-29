"""One checkout's Git panel: its changes, diffs, staging, commits, and its remote.

Stdlib only plus `repository_files` and the member's identity defaults: the same source
runs in process locally and shipped over SSH. Nothing here forces, discards, or switches.
"""

from __future__ import annotations

import hashlib
import os
import signal
import subprocess
from pathlib import Path

from rcp.git_identity import GitIdentity, write_git_identity
from rcp.repository_files import CodeRefused, code_path, contents, protected

_TOOL_PATHS = ("~/.local/bin", "/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin")


def dispatch(request: dict) -> dict:
    operations = {
        "changes": _changes,
        "diff": _diff,
        "stage": _stage,
        "unstage": _unstage,
        "commit": _commit,
        "fetch": _fetch,
        "pull": _pull,
        "push": _push,
    }
    try:
        root = Path(request["root"]).resolve()
        if not root.is_dir():
            raise CodeRefused("code_folder_missing", "This repository's folder is missing.")
        return operations[request["operation"]](root, request)
    except CodeRefused as error:
        return {"refused": error.code, "message": str(error)}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"refused": "code_unavailable", "message": str(error)}


def _environment(request: dict) -> dict[str, str]:
    paths = [os.environ.get("PATH", ""), *(os.path.expanduser(item) for item in _TOOL_PATHS)]
    environment = {
        **os.environ,
        "LC_ALL": "C",
        "PATH": os.pathsep.join(item for item in paths if item),
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "SSH_ASKPASS_REQUIRE": "never",
    }
    if identity := request.get("identity"):
        environment["GIT_CONFIG_SYSTEM"] = str(
            write_git_identity(
                Path(identity["data_dir"]).expanduser(),
                GitIdentity(identity["user_id"], identity["display_name"]),
            )
        )
    return environment


def _run(
    root: Path, request: dict, *arguments: str, data: bytes = b"", reads: bool = False
) -> tuple[int, bytes, str]:
    """A timed-out Git gets SIGTERM first, on which it removes its own lock files."""
    process = subprocess.Popen(
        [
            "git",
            *(["--no-optional-locks"] if reads else []),
            "--literal-pathspecs",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.quotePath=false",
            "-C",
            str(root),
            *arguments,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_environment({} if reads else request),
        start_new_session=True,
    )
    try:
        out, error = process.communicate(data, timeout=request["timeout"])
    except subprocess.TimeoutExpired as expired:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
        raise CodeRefused("code_git_timeout", "Git took too long to answer.") from expired
    return process.returncode, out, error.decode("utf-8", "replace").strip()


def _git(root: Path, request: dict, *arguments: str, data: bytes = b"", reads=False) -> bytes:
    code, out, error = _run(root, request, *arguments, data=data, reads=reads)
    if code:
        if error.startswith("fatal: not a git repository"):
            raise CodeRefused("code_git_missing", "This folder isn't a Git repository.")
        detail = error or out.decode("utf-8", "replace").strip()
        raise CodeRefused("code_git_failed", detail[-2000:] or "Git refused this.")
    return out


def _changes(root: Path, request: dict) -> dict:
    """`index` names exactly what a commit would hold, over the commit it would follow."""
    listed = _git(
        root,
        request,
        "status",
        "--porcelain=v2",
        "--branch",
        "-z",
        "--untracked-files=all",
        "--no-renames",
        reads=True,
    )
    facts: dict = {"branch": None, "upstream": None, "ahead": 0, "behind": 0}
    staged: list[dict] = []
    unstaged: list[dict] = []
    index = hashlib.sha256()
    for raw in listed.split(b"\0"):
        kind, _, rest = raw.partition(b" ")
        if kind == b"#":
            name, _, value = rest.decode("utf-8", "replace").partition(" ")
            if name == "branch.oid":
                index.update(raw)
            elif name == "branch.head" and value != "(detached)":
                facts["branch"] = value
            elif name == "branch.upstream":
                facts["upstream"] = value
            elif name == "branch.ab":
                ahead, behind = value.split()
                facts.update(ahead=int(ahead), behind=-int(behind))
            continue
        if kind == b"?":
            state, name = b".U", rest
        elif kind == b"1":
            fields = rest.split(b" ", 7)
            state, name = fields[0], fields[7]
            if state[:1] != b".":
                index.update(b"\0".join((state[:1], fields[3], fields[6], name)) + b"\0")
        elif kind == b"u":
            index.update(raw)
            state, name = b".!", rest.split(b" ", 9)[9]
        else:
            continue
        try:
            path = name.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if path.endswith("/"):
            continue
        before, after = state.decode("ascii")
        if before != ".":
            staged.append({"path": path, "change": before})
        if after != "." and not protected(path):
            unstaged.append({"path": path, "change": after})
    limit = request["max_changes"]
    return {
        **facts,
        "index": index.hexdigest(),
        "staged": sorted(staged, key=lambda item: item["path"])[:limit],
        "unstaged": sorted(unstaged, key=lambda item: item["path"])[:limit],
        "staged_count": len(staged),
        "unstaged_count": len(unstaged),
    }


def _diff(root: Path, request: dict) -> dict:
    path = code_path(request["path"])
    side = ["--cached"] if request["staged"] else ["--ours"]
    shown = _git(
        root,
        request,
        "diff",
        *side,
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--unified=3",
        "--",
        path,
        reads=True,
    )
    if not shown and not request["staged"]:
        tracked = _git(root, request, "ls-files", "-z", "--", path, reads=True)
        if not tracked:
            return _untracked(root, path, request)
    head, _, body = shown[: request["max_bytes"]].partition(b"\n@@ ")
    if not body:
        return {"binary": b"\nBinary files " in head, "lines": [], "more": 0}
    lines = [
        line
        for line in ("@@ " + body.decode("utf-8", "replace")).removesuffix("\n").split("\n")
        if not line.startswith("\\")
    ]
    limit = request["max_lines"]
    more = max(0, len(lines) - limit) + shown[request["max_bytes"] :].count(b"\n")
    return {"binary": False, "lines": lines[:limit], "more": more}


def _untracked(root: Path, path: str, request: dict) -> dict:
    data = contents(root, path, request["max_bytes"])
    if data is None:
        return {"binary": False, "lines": [], "more": 0}
    if b"\0" in data:
        return {"binary": True, "lines": [], "more": 0}
    text = data.decode("utf-8", "replace").removesuffix("\n").split("\n") if data else []
    limit = request["max_lines"]
    head = [f"@@ -0,0 +1,{len(text)} @@"] if text else []
    return {
        "binary": False,
        "lines": [*head, *("+" + line for line in text[:limit])],
        "more": max(0, len(text) - limit),
    }


_LISTED = ("--pathspec-from-file=-", "--pathspec-file-nul")


def _stage(root: Path, request: dict) -> dict:
    paths = [code_path(path) for path in request["paths"]]
    _git(root, request, "add", "--all", *_LISTED, data="\0".join(paths).encode())
    return _changes(root, request)


def _unstage(root: Path, request: dict) -> dict:
    if any("\0" in path for path in request["paths"]):
        raise CodeRefused("code_path_invalid", "This path can't be unstaged.")
    data = "\0".join(request["paths"]).encode()
    _git(root, request, "reset", "--quiet", *_LISTED, data=data)
    return _changes(root, request)


def _commit(root: Path, request: dict) -> dict:
    """Commit the index only while it is still the one the member was shown."""
    now = _changes(root, request)
    if now["index"] != request["index"]:
        return {"conflict": True, **now}
    _git(root, request, "commit", "--quiet", "--file=-", data=request["message"].encode())
    return {"conflict": False, **_changes(root, request)}


def _setting(root: Path, request: dict, name: str) -> str:
    code, out, _ = _run(root, request, "config", "--get", name, reads=True)
    return "" if code else out.decode("utf-8", "replace").strip()


def _remote(root: Path, request: dict, branch: str) -> str:
    """The branch's remote, else origin, else the only one there is."""
    names = _git(root, request, "remote", reads=True).decode("utf-8", "replace").split("\n")
    remotes = [name for name in names if name]
    own = _setting(root, request, f"branch.{branch}.remote")
    for name in (own, "origin", *(remotes if len(remotes) == 1 else ())):
        if name in remotes:
            return name
    raise CodeRefused("code_git_no_remote", "This repository has no remote to use.")


def _branch(root: Path, request: dict) -> str:
    code, out, _ = _run(root, request, "symbolic-ref", "--quiet", "--short", "HEAD", reads=True)
    if code:
        raise CodeRefused("code_git_detached", "This checkout isn't on a branch.")
    return out.decode("utf-8", "replace").strip()


def _fetch(root: Path, request: dict) -> dict:
    before = _changes(root, request)
    if not before["upstream"]:
        return before
    _git(root, request, "fetch", "--quiet", _remote(root, request, _branch(root, request)))
    return _changes(root, request)


def _diverged() -> CodeRefused:
    return CodeRefused(
        "code_git_diverged", "This branch and its remote both have commits the other lacks."
    )


def _pull(root: Path, request: dict) -> dict:
    """Fast-forward only. Git itself refuses to replace an uncommitted edit."""
    _branch(root, request)
    now = _fetch(root, request)
    if not now["upstream"]:
        raise CodeRefused("code_git_no_upstream", "This branch isn't on the remote yet.")
    if not now["behind"]:
        return now
    if now["ahead"]:
        raise _diverged()
    listed = ("diff", "--name-only", "--no-renames", "-z", "HEAD", "@{upstream}")
    coming = _git(root, request, *listed, reads=True)
    if any(protected(path) for path in coming.decode("utf-8", "replace").split("\0")):
        raise CodeRefused(
            "code_path_protected", "This pull changes RCP's own .research folder, so it stopped."
        )
    _git(root, request, "merge", "--ff-only", "--quiet", "@{upstream}")
    return _changes(root, request)


def _push(root: Path, request: dict) -> dict:
    """Push to the branch of the same name, so a branch cut from main never lands on main."""
    branch = _branch(root, request)
    remote = _remote(root, request, branch)
    reference = f"refs/heads/{branch}"
    code, out, error = _run(
        root, request, "push", "--porcelain", "--set-upstream", remote, f"{reference}:{reference}"
    )
    if code:
        report = out.decode("utf-8", "replace")
        if "[rejected]" in report:
            _run(root, request, "fetch", "--quiet", remote)
            raise _diverged()
        reasons = [line for line in report.split("\n") if line.startswith("!")]
        detail = "\n".join([*reasons, error]).strip()
        raise CodeRefused("code_git_failed", detail[-2000:] or "The remote refused this push.")
    return _changes(root, request)
