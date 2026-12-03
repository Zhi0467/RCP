"""Common episode isolation admission and immutable binding resolution."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rcp.agents.write_scope import ProjectWriteScope, _ExecutionPathSemantics
from rcp.config import load_manifest
from rcp.conversation_worktrees import (
    _require_episode_git,
    ensure_episode_worktree,
    plan_episode_worktree,
    worktree_command,
)
from rcp.core.models import EpisodeIsolation
from rcp.core.transition_models import GraphTargetRef
from rcp.keyed_locks import KeyedLocks
from rcp.machine_cards import card, host_of
from rcp.storage import AppStore

if TYPE_CHECKING:
    from rcp.runs.auto_research import AutoResearchRunRequest, AutoResearchStartRequest
    from rcp.service import ProjectService, RunRequest

isolation_locks = KeyedLocks()

EPISODE_ISOLATION_REFUSALS = {
    "episode_isolation_requires_one_repository": (
        "A code worktree needs exactly one repository in the run scope."
    ),
    "episode_isolation_host_mismatch": (
        "A code worktree must run on the machine that holds its repository."
    ),
    "episode_isolation_grant_overlap": (
        "A writable path on this machine covers the repository, so a code worktree "
        "cannot isolate it. Turn the worktree off or remove that path."
    ),
    "episode_isolation_repository_moved": "The repository moved since its worktree was made.",
    "episode_isolation_unavailable": "This episode's code worktree is no longer available.",
    "episode_isolation_owner_missing": "This episode's worktree owner no longer exists.",
    "episode_isolation_git_version": (
        "Git on the repository's machine is too old for a code worktree. Update Git."
    ),
}


def _check_grants(store: AppStore, machine_id: str, shared_path: str) -> None:
    machine = card(store, machine_id)
    grants = list(machine.writable_paths)
    if not grants:
        return
    host = machine.host
    facts = worktree_command(
        store,
        host=host,
        operation="canonicalize",
        paths=[shared_path, *grants],
        shared_path=shared_path,
    )
    canonical = facts["canonical"]
    semantics = _ExecutionPathSemantics.for_execution(remote=bool(host))
    if any(semantics.overlaps(canonical[path], canonical[shared_path]) for path in grants):
        raise ValueError("episode_isolation_grant_overlap")


def validate_episode_admission(
    store: AppStore,
    project_id: str,
    request: RunRequest | AutoResearchRunRequest | AutoResearchStartRequest,
    *,
    episode_id: str | None = None,
    graph_target: GraphTargetRef | None = None,
) -> None:
    """Refuse a changed binding or unsupported new Run before allocation."""
    episode_id = (
        episode_id
        or getattr(request, "episode_id", None)
        or getattr(request, "control_episode_id", None)
    )
    episode = store.episode(episode_id) if episode_id else None
    owner = episode
    if episode and episode.isolation_owner_episode_id:
        owner = store.episode(episode.isolation_owner_episode_id)
        if owner is None or owner.project_id != project_id:
            raise ValueError("episode_isolation_owner_missing")
    if owner is None and graph_target is not None and graph_target.kind == "branch":
        owner_id = store.branch_owner(project_id, graph_target.branch_id or "")
        branch = store.episode(owner_id) if owner_id else None
        if branch is not None:
            owner = store.episode(branch.isolation_owner_episode_id or branch.episode_id)
    if episode is not None and episode.project_id != project_id:
        raise ValueError("episode_isolation_project_mismatch")
    isolation = store.episode_isolation(project_id, owner.episode_id) if owner else None
    if owner is not None:
        with store.connection() as connection:
            store.require_episode_binding_admission_open(
                connection,
                project_id,
                owner_episode_id=owner.episode_id,
            )
    code = owner.code_worktree if owner else request.code_worktree
    owns_request = (
        getattr(request, "episode_id", None) == episode_id
        or getattr(request, "control_episode_id", None) == episode_id
    )
    if (
        owner is not None
        and episode is not None
        and owner.episode_id == episode.episode_id
        and owns_request
        and episode.isolation_owner_episode_id is not None
        and (
            request.code_worktree != episode.code_worktree
            or request.graph_isolation != episode.graph_isolation
        )
    ):
        raise ValueError("episode_isolation_choices_changed")
    if not code:
        return
    project = store.project(project_id)
    if project is None:
        raise KeyError(project_id)
    manifest = load_manifest(project.locator)
    aliases = request.run_truth_scope or []
    if len(aliases) != 1:
        raise ValueError("episode_isolation_requires_one_repository")
    repository = manifest.repository_map[aliases[0]]
    # Graph-writing profiles default to the canonical state machine.
    machine_id = request.run_on or manifest.base_machine
    if repository.machine != machine_id:
        raise ValueError("episode_isolation_host_mismatch")
    host = host_of(store, machine_id)
    if isolation and isolation.worktree:
        binding = isolation.worktree
        if machine_id != binding.machine_id or repository.alias != binding.repository_alias:
            raise ValueError("episode_isolation_host_mismatch")
        canonical = worktree_command(
            store,
            host=host,
            operation="canonicalize",
            paths=[repository.path],
            shared_path=repository.path,
        )["canonical"][repository.path]
        if canonical != binding.shared_path:
            raise ValueError("episode_isolation_repository_moved")
        state = store.episode_isolation_state(project_id, isolation.owner_episode_id)
        if state is None or state.status not in {"creating", "ready"}:
            raise ValueError("episode_isolation_unavailable")
        if state.status == "ready":
            worktree_command(store, host=host, operation="inspect", binding=binding)
    elif owner is not None and owner.episode_id != episode_id:
        raise ValueError("episode_isolation_owner_missing")
    _require_episode_git(store, host)
    _check_grants(store, machine_id, repository.path)


def auto_research_code_worktree_eligible(
    store: AppStore, project_id: str, request: AutoResearchStartRequest
) -> bool:
    """Check the API's omitted toggle before persisting the owner's choices."""
    try:
        validate_episode_admission(
            store, project_id, request.model_copy(update={"code_worktree": True})
        )
    except ValueError as exc:
        if getattr(exc, "code", str(exc)) not in {
            "episode_isolation_requires_one_repository",
            "episode_isolation_host_mismatch",
            "episode_isolation_git_version",
            "episode_isolation_grant_overlap",
        }:
            raise
        return False
    return True


def ensure_episode_isolation(
    service: ProjectService,
    store: AppStore,
    episode_id: str,
    request: RunRequest | AutoResearchRunRequest,
) -> EpisodeIsolation:
    """Persist one owner identity before creation and every provider launch."""
    episode = store.episode(episode_id)
    if episode is None:
        raise ValueError("episode_isolation_episode_missing")
    owner_id = episode.isolation_owner_episode_id or episode.episode_id
    validate_episode_admission(store, episode.project_id, request, episode_id=episode_id)
    with isolation_locks(f"{store.path}:{episode.project_id}:{owner_id}"):
        isolation = store.episode_isolation(episode.project_id, owner_id)
        if isolation is None:
            if owner_id != episode_id:
                legacy_owner = store.episode(owner_id)
                if (
                    legacy_owner is None
                    or legacy_owner.isolation_owner_episode_id is not None
                    or legacy_owner.code_worktree
                ):
                    raise ValueError("episode_isolation_owner_missing")
            isolation = EpisodeIsolation(
                owner_episode_id=owner_id,
                graph_branch_id=episode.graph_target.branch_id,
                worktree=(
                    plan_episode_worktree(service, store, episode.project_id, request, owner_id)
                    if episode.code_worktree
                    else None
                ),
            )
            store.create_episode_isolation(episode.project_id, isolation)
        if isolation.worktree:
            _check_grants(store, isolation.worktree.machine_id, isolation.worktree.shared_path)
        ensure_episode_worktree(service, store, episode.project_id, request, isolation)
        return isolation


def validate_episode_launch(
    store: AppStore, episode_id: str, scope: ProjectWriteScope, *, operation_id: str | None = None
) -> None:
    """Recheck live binding proofs and machine grants for correction launches too."""
    episode = store.episode(episode_id)
    if episode is None:
        raise ValueError("episode_isolation_episode_missing")
    owner_id = episode.isolation_owner_episode_id or episode_id
    isolation = store.episode_isolation(episode.project_id, owner_id)
    if isolation is None:
        if episode.code_worktree or episode.isolation_owner_episode_id:
            raise ValueError("episode_isolation_owner_missing")
        return
    state = store.episode_isolation_state(episode.project_id, owner_id)
    merge_launch = False
    if state is not None and state.merge_reservation is not None:
        task = store.agent_task(operation_id) if operation_id else None
        merge_launch = bool(
            task is not None
            and task.kind == "branch_merge"
            and task.operation_id == state.merge_reservation
            and task.episode_id == owner_id
            and task.project_id == episode.project_id
        )
        if not merge_launch:
            raise ValueError("episode_merge_reserved")
    # A launch with no repository roots (a report in its own stage) needs no worktree.
    if state is not None and state.status == "removed" and not scope.repository_roots:
        return
    if state is None or (
        state.status != "ready" and not (merge_launch and state.status in {"merging", "removed"})
    ):
        raise ValueError("episode_isolation_unavailable")
    binding = isolation.worktree
    # A graph-only merge writes no repository, including after a recorded removal.
    if binding is None or state.status == "removed":
        if merge_launch and scope.repository_roots:
            raise ValueError("episode_isolation_scope_mismatch")
        return
    # A merge task that lands code gets chat Integrate's roots; any other launch gets
    # the worktree alone, or no repository.
    roots = (
        [binding.worktree_path, binding.shared_path] if merge_launch else [binding.worktree_path]
    )
    if scope.machine_id != binding.machine_id or sorted(scope.repository_roots) not in (
        [],
        sorted(roots),
    ):
        raise ValueError("episode_isolation_scope_mismatch")
    _check_grants(store, binding.machine_id, binding.shared_path)
    worktree_command(
        store, host=host_of(store, binding.machine_id), operation="inspect", binding=binding
    )
