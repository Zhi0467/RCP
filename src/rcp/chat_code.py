"""The repository files a chat or project shows: which folders, and the calls into them.

A folder is always resolved here from a repository alias, and a chat when there is one. `repository_files`
does the work, in process or shipped to the repository's machine.
"""

from __future__ import annotations

import base64
import json
import shlex
import subprocess
from dataclasses import dataclass
from importlib import resources
from typing import TYPE_CHECKING

from rcp import limits, repository_files
from rcp.machine_cards import host_of
from rcp.transport.ssh import ssh_arguments
from rcp.transport.state import StateUnavailable

if TYPE_CHECKING:
    from rcp.config import Manifest
    from rcp.core.models import WorktreeBinding
    from rcp.storage import AppStore


@dataclass(frozen=True)
class CodeCheckout:
    alias: str
    machine_id: str
    root: str
    worktree: bool = False


@dataclass(frozen=True)
class CodeFile:
    """`sha` is None for a missing file; `text` is None when it equals the known hash."""

    sha: str | None
    text: str | None


class CodeConflict(Exception):
    def __init__(self, current: CodeFile):
        self.current = current
        super().__init__("This file changed since you opened it.")


def bound_worktree(store: AppStore, project_id: str, chat_id: str) -> WorktreeBinding | None:
    """The worktree this chat's agent works in, while it is ready."""
    chat = store.conversation_worktree(project_id, chat_id)
    if chat is not None:
        return chat if chat.status == "ready" else None
    isolation = store.episode_isolation(project_id, chat_id)
    state = store.episode_isolation_state(project_id, chat_id)
    if isolation is None or state is None or state.status not in {"ready", "merging"}:
        return None
    return isolation.worktree


def shared_checkouts(manifest: Manifest) -> list[CodeCheckout]:
    """The project's own checkouts, whichever worktree a chat uses."""
    return [
        CodeCheckout(repository.alias, repository.machine, repository.path)
        for repository in manifest.repositories
        if repository.machine
    ]


def chat_checkouts(
    store: AppStore, manifest: Manifest, project_id: str, chat_id: str
) -> list[CodeCheckout]:
    """The project's repositories as this chat's agent sees them, its worktree's first."""
    binding = bound_worktree(store, project_id, chat_id)
    checkouts = shared_checkouts(manifest)
    if binding is None:
        return checkouts
    return [
        CodeCheckout(binding.repository_alias, binding.machine_id, binding.worktree_path, True),
        *(item for item in checkouts if item.alias != binding.repository_alias),
    ]


def list_files(store: AppStore, checkout: CodeCheckout) -> dict:
    return _run(store, checkout, "files", max_files=limits.CODE_TREE_MAX_FILES)


def search_files(store: AppStore, checkout: CodeCheckout, query: str) -> dict:
    return _run(
        store,
        checkout,
        "search",
        query=query,
        max_matches=limits.CODE_SEARCH_MAX_MATCHES,
        line_chars=limits.CODE_SEARCH_LINE_CHARS,
    )


def read_file(
    store: AppStore, checkout: CodeCheckout, path: str, known_sha: str | None = None
) -> CodeFile:
    return _file(
        _run(
            store,
            checkout,
            "read",
            path=path,
            known_sha=known_sha,
            max_bytes=limits.CODE_FILE_MAX_BYTES,
        )
    )


def read_bytes(store: AppStore, checkout: CodeCheckout, path: str) -> bytes | None:
    """A file's bytes to render, None when it is missing."""
    found = _run(store, checkout, "read", path=path, max_bytes=limits.CODE_VIEW_MAX_BYTES)
    return None if found["data"] is None else base64.b64decode(found["data"])


def save_file(
    store: AppStore, checkout: CodeCheckout, path: str, text: str, expect_sha: str | None
) -> str:
    """The saved file's hash; raises `CodeConflict` when it no longer holds `expect_sha`."""
    data = text.encode("utf-8")
    if len(data) > limits.CODE_FILE_MAX_BYTES:
        raise repository_files.CodeRefused(
            "code_file_too_large", "This file is too large to save here."
        )
    saved = _run(
        store,
        checkout,
        "save",
        path=path,
        data=base64.b64encode(data).decode("ascii"),
        expect_sha=expect_sha,
        max_bytes=limits.CODE_FILE_MAX_BYTES,
    )
    if saved["conflict"]:
        raise CodeConflict(_file(saved))
    return saved["sha"]


def _file(payload: dict) -> CodeFile:
    if payload["data"] is None:
        return CodeFile(payload["sha"], None)
    data = base64.b64decode(payload["data"])
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text:
        raise repository_files.CodeRefused("code_file_binary", "This file isn't text.")
    return CodeFile(payload["sha"], text)


def _run(store: AppStore, checkout: CodeCheckout, operation: str, **fields: object) -> dict:
    request = {
        "operation": operation,
        "root": checkout.root,
        "timeout": limits.CODE_GIT_TIMEOUT_SECONDS,
        **fields,
    }
    host = host_of(store, checkout.machine_id)
    result = _on_host(host, request) if host else repository_files.dispatch(request)
    if "refused" in result:
        raise repository_files.CodeRefused(result["refused"], result["message"])
    return result


def _on_host(host: str, request: dict) -> dict:
    package = resources.files("rcp")
    payload = {
        "sources": {
            "rcp.paper.folder_io": package.joinpath("paper", "folder_io.py").read_text("utf-8"),
            "rcp.repository_files": package.joinpath("repository_files.py").read_text("utf-8"),
        },
        "entry": "rcp.repository_files",
        "request": request,
    }
    loader = package.joinpath("browser", "worker.py").read_text("utf-8")
    try:
        result = subprocess.run(
            ssh_arguments(host, shlex.join(["python3", "-I", "-c", loader])),
            input=json.dumps(payload).encode(),
            capture_output=True,
            timeout=limits.CODE_HOST_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise StateUnavailable("This repository's machine is unreachable.") from error
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise StateUnavailable(detail[-500:] or "This repository's machine is unreachable.")
    return json.loads(result.stdout)
