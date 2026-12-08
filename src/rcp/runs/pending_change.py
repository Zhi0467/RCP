"""What a running Work turn has staged so far, read for display only.

The summary grants nothing: RCP still collects the Patch from the stage only when
the turn ends (invariant 4b). A missing, partial, oversized or invalid file gives
no summary.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from rcp.agents.schema import (
    AgentPatch,
    CreateNodesOperation,
    CreateProposalsOperation,
    MergeNodesOperation,
    ProposalDecisionChoiceUpdate,
    ProposalUpdateNodesOperation,
    RemoveNodesOperation,
    SupersedeNodesOperation,
    UpdateNodesOperation,
    parse_agent_patch_json,
)
from rcp.limits import PENDING_CHANGE_CACHE_ENTRIES, PENDING_CHANGE_MAX_PATCH_BYTES
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.storage import AppStore
from rcp.storage.models import AgentTaskRecord

_WORK_KINDS = frozenset({"node_chat", "project_chat", "space_chat"})


class PendingNode(BaseModel):
    type: str
    title: str
    action: Literal["create", "change"]


class PendingChange(BaseModel):
    nodes: list[PendingNode]
    decisions: int
    proposals: int


_summaries: dict[Path, tuple[int, int, list[PendingNode]]] = {}


def pending_change(store: AppStore, task: AgentTaskRecord) -> PendingChange | None:
    if not task.active or task.kind not in _WORK_KINDS or not task.stage_root:
        return None
    if (task.stage_machine_id or BACKEND_MACHINE_ID) != BACKEND_MACHINE_ID:
        return None
    try:
        paths = _patch_paths(store, task)
    except (OSError, ValueError):
        return None
    nodes = [node for path in paths for node in _summary(path)]
    if not nodes:
        return None
    return PendingChange(
        nodes=nodes,
        decisions=sum(node.type == "decision" for node in nodes),
        proposals=sum(node.type == "proposal" for node in nodes),
    )


def _patch_paths(store: AppStore, task: AgentTaskRecord) -> list[Path]:
    from rcp.runs.agent_threads import _source_workspace

    workspace = _source_workspace(store, task)
    if task.kind != "space_chat":
        return [workspace / "patch.json"]
    projects = workspace / "projects"
    if not projects.is_dir() or projects.is_symlink():
        return []
    return sorted(
        entry / "patch.json"
        for entry in projects.iterdir()
        if entry.is_dir() and not entry.is_symlink()
    )


def _summary(path: Path) -> list[PendingNode]:
    try:
        status = path.lstat()
    except OSError:
        _summaries.pop(path, None)
        return []
    if not stat.S_ISREG(status.st_mode) or status.st_size > PENDING_CHANGE_MAX_PATCH_BYTES:
        return []
    cached = _summaries.get(path)
    if cached is not None and cached[:2] == (status.st_mtime_ns, status.st_size):
        return cached[2]
    nodes = _read_nodes(path)
    _summaries.pop(path, None)
    if len(_summaries) >= PENDING_CHANGE_CACHE_ENTRIES:
        del _summaries[next(iter(_summaries))]
    _summaries[path] = (status.st_mtime_ns, status.st_size, nodes)
    return nodes


def _read_nodes(path: Path) -> list[PendingNode]:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as handle:
            raw = handle.read(PENDING_CHANGE_MAX_PATCH_BYTES + 1)
        if len(raw) > PENDING_CHANGE_MAX_PATCH_BYTES:
            return []
        patch = parse_agent_patch_json(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    assert isinstance(patch, AgentPatch)
    return [node for operation in patch.ops for node in _operation_nodes(operation)]


def _operation_nodes(operation: object) -> list[PendingNode]:
    if isinstance(operation, CreateNodesOperation):
        return [
            PendingNode(type=node.type, title=node.title, action="create")
            for node in operation.nodes
        ]
    if isinstance(operation, CreateProposalsOperation):
        return [
            PendingNode(
                type="decision" if _is_decision_choice(proposal.ops[0]) else "proposal",
                title=proposal.title,
                action="change",
            )
            for proposal in operation.proposals
        ]
    if isinstance(operation, UpdateNodesOperation | SupersedeNodesOperation):
        ids = [node.id for node in operation.nodes]
    elif isinstance(operation, RemoveNodesOperation):
        ids = operation.node_ids
    elif isinstance(operation, MergeNodesOperation):
        ids = [merge.duplicate for merge in operation.merges]
    else:
        return []
    return [PendingNode(type="node", title=node_id, action="change") for node_id in ids]


def _is_decision_choice(operation: object) -> bool:
    return isinstance(operation, ProposalUpdateNodesOperation) and isinstance(
        operation.nodes[0], ProposalDecisionChoiceUpdate
    )
