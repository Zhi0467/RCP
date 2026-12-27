"""Project-owned repository and running Work projections for member terminals."""

from __future__ import annotations

from pathlib import Path

from rcp.config import Manifest
from rcp.machine_cards import host_of
from rcp.storage import AppStore
from rcp.terminals import TerminalSession
from rcp.terminals.backends import COOPERATIVE_NOTICE


def running_repository_work(
    store: AppStore, project_id: str, manifest: Manifest, viewer_id: str
) -> dict[str, list[dict[str, str]]]:
    """Work running in each repository, and under each chat id, as `viewer_id` may see it.

    Another member's private thread turn still warns of the collision, but
    without its id or status, which the thread reserves for its owner.
    """
    work: dict[str, list[dict[str, str]]] = {repo.alias: [] for repo in manifest.repositories}
    hidden = store.private_chat_ids_except(viewer_id)
    for task in store.all_project_agent_tasks(project_id):
        if not task.active or task.queued:
            continue
        request = task.request
        if request.get("mode") != "work" and not (
            task.kind == "auto_research" and request.get("role") == "worker"
        ):
            continue
        private = request.get("chat_id") in hidden
        row = {
            "operation_id": "" if private else task.operation_id,
            "title": (None if private else task.status_message) or "Work turn",
        }
        for owner in {request.get("chat_id"), task.episode_id} - {None}:
            work.setdefault(owner, []).append(row)
        # Launch receipts name the actual checkout, including worktree binding.
        launches = [
            receipt
            for receipt in store.agent_task_receipts(task.operation_id)
            if "canonical_repository_roots" in receipt.payload
        ]
        roots = launches[-1].payload["canonical_repository_roots"] if launches else None
        for repository in manifest.repositories:
            if repository.machine != request.get("run_on"):
                continue
            declared = (
                repository.alias in (request.get("run_truth_scope") or [])
                and repository.machine == request.get("run_on")
                and (not request.get("worktree") or bool(request.get("worktree_integration")))
            )
            if roots is None:
                matches = declared
            elif host_of(store, repository.machine):
                # A remote path cannot be canonicalized from here, and the
                # receipt carries the far side's canonical root, so a symlinked
                # repository never matches by path. Losing the match would drop
                # the collision warning silently, so the declared scope stays a
                # second chance rather than a fallback only for old receipts.
                matches = repository.path in roots or declared
            else:
                matches = str(Path(repository.path).resolve()) in roots
            if matches:
                work[repository.alias].append(row)
    return work


def terminal_session_payload(
    session: TerminalSession, work: dict[str, list[dict[str, str]]]
) -> dict[str, object]:
    return {
        "session_id": session.session_id,
        "repository_id": session.repository_id,
        "worktree_chat": session.worktree_chat or None,
        "path": session.path,
        "member_id": session.member_id,
        "started_at": session.started_at,
        "state": session.state,
        "containment": session.containment,
        "protection_notice": COOPERATIVE_NOTICE if session.containment == "cooperative" else None,
        "running_work": work.get(session.worktree_chat or session.repository_id, []),
    }
