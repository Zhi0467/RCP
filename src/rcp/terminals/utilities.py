from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from rcp.agents import grant_paths
from rcp.agents.write_scope import (
    RegisteredRepositoryRoot,
    default_temporary_roots,
    protected_repository_paths,
    rcp_owned_paths,
)
from rcp.config import Manifest
from rcp.terminals import profile
from rcp.terminals.models import TerminalSession, TerminalUnavailable
from rcp.transport.run_stage import RemoteRunStage

if TYPE_CHECKING:
    from rcp.core.models import WorktreeBinding


def resolve_repository(
    *,
    manifest: Manifest,
    project_id: str,
    repository_id: str,
    inventory: list[RegisteredRepositoryRoot],
    data_dir: Path,
    remote_stage: RemoteRunStage | None = None,
) -> tuple[Path, list[str]]:
    repository = manifest.repository_map.get(repository_id)
    if repository is None:
        raise ValueError("Repository is not registered to this project.")
    if remote_stage is not None:
        return _resolve_remote_repository(
            manifest, project_id, repository_id, inventory, remote_stage
        )
    root = Path(repository.path).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise TerminalUnavailable("The registered repository is not a directory.")
    forbidden = [Path("/"), Path.home().resolve(), Path(tempfile.gettempdir()).resolve()]
    if root in forbidden or _overlap(root, data_dir.resolve()):
        raise TerminalUnavailable(
            "The registered repository overlaps an application or account root."
        )
    local = [item for item in inventory if item.machine == repository.machine]
    owners = [
        item
        for item in local
        if item.project_id == project_id
        and item.alias == repository_id
        and item.machine == repository.machine
        and item.path == repository.path
    ]
    if len(owners) != 1:
        raise TerminalUnavailable("Repository ownership is missing from the project inventory.")
    roots = []
    for item in local:
        try:
            candidate = Path(item.path).expanduser().resolve(strict=True)
        except OSError as exc:
            raise TerminalUnavailable("A registered local repository is unavailable.") from exc
        if not candidate.is_dir():
            raise TerminalUnavailable("A registered local repository is unavailable.")
        if item not in owners and _overlap(root, candidate):
            raise TerminalUnavailable("The repository overlaps another registered repository.")
        roots.append(str(candidate))
    protected = protected_repository_paths(manifest=manifest, repository_roots=roots)
    if any(root == Path(path) or Path(path) in root.parents for path in protected):
        raise TerminalUnavailable("Canonical state cannot be a terminal repository.")
    return root, protected


def resolve_worktree(
    *,
    manifest: Manifest,
    worktree: WorktreeBinding,
    inventory: list[RegisteredRepositoryRoot],
    data_dir: Path,
    protected: list[str],
    remote_stage: RemoteRunStage | None = None,
) -> tuple[Path, list[str]]:
    """A chat worktree's folder, and `protected` with its canonical-state denies added."""
    registered = [item.path for item in inventory if item.machine == worktree.machine_id]
    if remote_stage is not None:
        canonical, home = remote_stage.canonical_directories(
            [worktree.worktree_path, *registered], require_writable=False
        )
        root = Path(canonical[worktree.worktree_path])
        others = [Path(canonical[path]) for path in registered]
        forbidden = {Path("/"), Path(home), Path("/tmp"), Path("/private/tmp")}
    else:
        root = Path(worktree.worktree_path).resolve(strict=True)
        others = [Path(path).expanduser().resolve() for path in registered]
        forbidden = {Path("/"), Path.home().resolve(), Path(tempfile.gettempdir()).resolve()}
        if not root.is_dir() or _overlap(root, data_dir.resolve()):
            raise TerminalUnavailable("This chat's worktree is unavailable.")
    if root in forbidden or any(_overlap(root, other) for other in others):
        raise TerminalUnavailable("This chat's worktree overlaps another registered folder.")
    return root, sorted(
        {
            *protected,
            *protected_repository_paths(
                manifest=manifest, repository_roots=[str(root)], remote_stage=remote_stage
            ),
        }
    )


def local_grants(
    writable_paths: list[str], data_dir: Path, protected: list[str]
) -> tuple[list[str], list[str]]:
    """This machine's canonical grants and the extra paths to keep read-only.

    No grant may reopen RCP's storage or the terminal's `protected` denies.
    """

    owned = [
        *rcp_owned_paths(
            account_home=str(Path.home().resolve()), app_data_dir=data_dir, remote=False
        ),
        *protected,
    ]
    try:
        return profile.resolve_grants(
            [*writable_paths, *default_temporary_roots(remote=False)],
            owned,
            vars(grant_paths),
        )
    except (OSError, ValueError) as exc:
        raise TerminalUnavailable(f"A writable path cannot be granted: {exc}") from exc


def remote_grant_request(writable_paths: list[str]) -> tuple[list[str], list[str]]:
    """Declared grants and home-relative owned paths for the far side to resolve.

    Only the execution machine knows its account home, so owned paths travel
    under `~` and the shipped launcher expands them.
    """

    return (
        [*writable_paths, *default_temporary_roots(remote=True)],
        rcp_owned_paths(account_home="~", app_data_dir=None, remote=True),
    )


def _resolve_remote_repository(
    manifest: Manifest,
    project_id: str,
    repository_id: str,
    inventory: list[RegisteredRepositoryRoot],
    remote_stage: RemoteRunStage,
) -> tuple[Path, list[str]]:
    repository = manifest.repository_map[repository_id]
    same_host = [item for item in inventory if item.machine == repository.machine]
    owners = [
        item
        for item in same_host
        if (item.project_id, item.alias, item.machine, item.path)
        == (project_id, repository_id, repository.machine, repository.path)
    ]
    if len(owners) != 1:
        raise TerminalUnavailable("Repository ownership is missing from the project inventory.")
    canonical, home = remote_stage.canonical_directories(
        [item.path for item in same_host], require_writable=False
    )
    root = Path(canonical[repository.path])
    if root in {Path("/"), Path(home), Path("/tmp"), Path("/private/tmp")}:
        raise TerminalUnavailable("The registered repository overlaps an account root.")
    for item in same_host:
        if item not in owners and _overlap(root, Path(canonical[item.path])):
            raise TerminalUnavailable("The repository overlaps another registered repository.")
    protected = protected_repository_paths(
        manifest=manifest,
        repository_roots=list(dict.fromkeys([*canonical, *canonical.values()])),
        remote_stage=remote_stage,
    )
    if any(root == Path(path) or Path(path) in root.parents for path in protected):
        raise TerminalUnavailable("Canonical state cannot be a terminal repository.")
    return root, protected


def record_path(directory: Path, session_id: str) -> Path:
    """This session's record, refusing an identifier that names somewhere else.

    A record read back from disk carries whatever `session_id` was written
    into it, and reconciliation writes some of them back. An identifier that
    is absolute or climbs out turns that write into a write over an unrelated
    file: `../rcp-server` is this data directory's own server metadata.
    """
    destination = directory / f"{session_id}.json"
    if not session_id or destination.parent != directory:
        raise TerminalUnavailable(
            f"Terminal record identifier {session_id!r} does not name a record in this directory."
        )
    return destination


def save_metadata(directory: Path, session: TerminalSession) -> None:
    destination = record_path(directory, session.session_id)
    fd, temporary = tempfile.mkstemp(prefix=".terminal-", dir=directory)
    try:
        with os.fdopen(fd, "w") as stream:
            record = asdict(session)
            if not session.worktree_chat:
                del record["worktree_chat"]
            json.dump(record, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


def _overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents
