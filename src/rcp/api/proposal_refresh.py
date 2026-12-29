"""Refresh a stale pending Proposal on main or a branch, or an outcome edge on main,
through a light agent on the same graph, and park a pending Proposal for later.

Parking writes only the local park mark, never the graph, so the Proposal stays pending.

The light agent is an ordinary node Work chat. It runs the node-chat provider
and model at the lowest effort that model's probed catalog lists; with no
cached catalog it keeps the configured effort. Project Settings keep deciding
which skills are enabled; a refresh skill the project disabled is left out.
The request key is per Proposal, or per edge and Evidence revision, so a
repeated click or a second member reuses the first chat instead of starting
another, even after the agent moved the Proposal or edge on.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from rcp.api.dependencies import (
    get_graph_service,
    require_project_membership,
    require_project_write_admission,
)
from rcp.api.tasks import (
    AttachmentStoreDependency,
    BackgroundTasksDependency,
    CatalogDependency,
    IdentityDependency,
    StoreDependency,
    start_ordinary_task,
)
from rcp.attachments import ChatAttachmentStore
from rcp.background import BackgroundAgentTasks
from rcp.core.models import AuthorizedHuman, GraphState
from rcp.core.transition_models import GraphTargetRef
from rcp.core.validation.outcome_edges import edge_is_stale
from rcp.core.validation.proposals import proposal_refresh_refusal, proposal_subject_node
from rcp.keyed_locks import KeyedLocks
from rcp.machine_cards import LoginKey
from rcp.projects import ProjectCatalog
from rcp.runs.proposal_refresh import (
    EDGE_REFRESH_SKILL_IDS,
    edge_refresh_key,
    edge_refresh_message,
    proposal_refresh_key,
    proposal_refresh_message,
    proposal_refresh_skill_ids,
)
from rcp.service import ProjectService
from rcp.storage import AppStore
from rcp.storage.models import MACHINE_LOGIN_ID, AgentTaskRecord

router = APIRouter(dependencies=[Depends(require_project_membership)])

# One process owns the database (invariant 8), so an in-process lock serializes
# every member's lookup and admission for one refresh key.
_LOCKS = KeyedLocks()

_REFUSALS = {
    "proposal_not_pending": "The Proposal is not pending on {target}.",
    "proposal_not_stale": "The Proposal's dependencies have not moved.",
    "proposal_not_refileable": "Ordinary Work cannot file this Proposal's form.",
    "proposal_target_unavailable": "Every node the Proposal names is gone.",
    "edge_not_stale": "The relation's Evidence has not moved since it was judged.",
    "edge_evidence_moved": "The relation's Evidence moved again; reload before refreshing.",
}

# The node the chat opens on, its message, and the skills it asks for.
LightChat = tuple[str | None, str, list[str]]


def _refused(code: str, branch_id: str | None = None) -> HTTPException:
    target = "main" if branch_id is None else f"branch {branch_id}"
    return HTTPException(
        status_code=409,
        detail={"code": code, "message": _REFUSALS[code].format(target=target)},
    )


# ``{proposal_id:path}`` because Proposal ids contain slashes.
@router.post(
    "/api/projects/{project_id}/proposals/{proposal_id:path}/refresh",
    dependencies=[Depends(require_project_write_admission)],
)
def refresh_proposal(
    project_id: str,
    proposal_id: str,
    request: Request,
    branch_id: str | None = None,
    *,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
    attachment_store: AttachmentStoreDependency,
    background_tasks: BackgroundTasksDependency,
) -> dict[str, str]:
    """Return the Proposal's refresh chat on main or `branch_id`, starting it only when the
    card offers Refresh."""

    return _light_refresh(
        project_id,
        request,
        proposal_refresh_key(proposal_id, branch_id),
        lambda state: proposal_refresh_chat(state, proposal_id, branch_id),
        branch_id=branch_id,
        store=store,
        catalog=catalog,
        identity_access=identity_access,
        attachment_store=attachment_store,
        background_tasks=background_tasks,
    )


class ProposalParkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    parked: bool
    branch_id: str | None = None


@router.post(
    "/api/projects/{project_id}/proposals/{proposal_id:path}/park",
    dependencies=[Depends(require_project_write_admission)],
)
def park_proposal(
    project_id: str,
    proposal_id: str,
    payload: ProposalParkRequest,
    request: Request,
    *,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
) -> dict[str, bool]:
    """Park a pending Proposal of main or `branch_id` for the whole project, or unpark it."""
    user = identity_access.require_patch_capable_identity(request)
    project_id = catalog.resolve_project_id(project_id)
    if payload.parked:
        service = get_graph_service(
            catalog, project_id, payload.branch_id, initialize=False, write=True
        )
        proposal = service.history.state().proposals.get(proposal_id)
        if proposal is None or proposal.status != "pending":
            raise _refused("proposal_not_pending", payload.branch_id)
    target = (
        GraphTargetRef()
        if payload.branch_id is None
        else GraphTargetRef(kind="branch", branch_id=payload.branch_id)
    )
    store.set_proposal_parked(
        project_id, target, proposal_id, parked=payload.parked, user_id=user.user_id
    )
    return {"parked": payload.parked}


class EdgeRefreshRequest(BaseModel):
    """The Evidence revision the caller saw the edge stale at."""

    model_config = ConfigDict(extra="forbid")

    # It names the judgment, so a retry finds its chat even after the agent
    # removed the edge, and a later reword is a new chat.
    evidence_rev: int


# ``{edge_id:path}`` because edge ids contain node ids, which contain slashes.
@router.post(
    "/api/projects/{project_id}/edges/{edge_id:path}/refresh",
    dependencies=[Depends(require_project_write_admission)],
)
def refresh_edge(
    project_id: str,
    edge_id: str,
    payload: EdgeRefreshRequest,
    request: Request,
    *,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
    attachment_store: AttachmentStoreDependency,
    background_tasks: BackgroundTasksDependency,
) -> dict[str, str]:
    """Return the stale edge's re-judging chat, one per Evidence revision."""

    def chat(state: GraphState) -> LightChat:
        edge = state.edges.get(edge_id)
        if edge is None or not edge_is_stale(state, edge):
            raise _refused("edge_not_stale")
        if state.nodes[edge.source].updated_rev != payload.evidence_rev:
            raise _refused("edge_evidence_moved")
        return edge.source, edge_refresh_message(state, edge), list(EDGE_REFRESH_SKILL_IDS)

    return _light_refresh(
        project_id,
        request,
        edge_refresh_key(edge_id, payload.evidence_rev),
        chat,
        store=store,
        catalog=catalog,
        identity_access=identity_access,
        attachment_store=attachment_store,
        background_tasks=background_tasks,
    )


def _light_refresh(
    project_id: str,
    request: Request,
    key: uuid.UUID,
    chat: Callable[[GraphState], LightChat],
    *,
    branch_id: str | None = None,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
    attachment_store: AttachmentStoreDependency,
    background_tasks: BackgroundTasksDependency,
) -> dict[str, str]:
    authorized_by = identity_access.require_patch_capable_identity(request)
    record = admit_light_refresh(
        catalog.resolve_project_id(project_id),
        key,
        chat,
        authorized_by=authorized_by,
        branch_id=branch_id,
        store=store,
        catalog=catalog,
        attachment_store=attachment_store,
        background_tasks=background_tasks,
    )
    return {"operation_id": record.operation_id, "chat_id": str(record.request["chat_id"])}


def admit_light_refresh(
    project_id: str,
    key: uuid.UUID,
    chat: Callable[[GraphState], LightChat],
    *,
    authorized_by: AuthorizedHuman,
    branch_id: str | None,
    store: AppStore,
    catalog: ProjectCatalog,
    attachment_store: ChatAttachmentStore,
    background_tasks: BackgroundAgentTasks,
) -> AgentTaskRecord:
    """The key's refresh chat turn, started as `authorized_by` unless one already exists."""
    service = get_graph_service(catalog, project_id, branch_id, initialize=False, write=True)
    with (
        _LOCKS(f"{store.path.resolve()}:{project_id}:{key}"),
        store.client_request_admission(
            project_id, authorized_by.user_id, str(key), "tasks/node_chat", any_member=True
        ) as existing,
    ):
        if existing is not None:
            # A retry after the agent moved the subject on returns that chat.
            record = store.agent_task(existing.operation_id or "")
        else:
            node_id, message, skills = chat(service.history.state())
            enabled = set(service.manifest.agent.skill_defaults.skill_ids)
            body: dict[str, object] = {
                "node_id": node_id,
                "chat_id": str(uuid.uuid4()),
                "mode": "work",
                "message": message,
                "invoked_skill_ids": [skill for skill in skills if skill in enabled],
            }
            effort = _lowest_effort(service)
            if effort is not None:
                body["reasoning"] = effort
            record = start_ordinary_task(
                project_id,
                "node_chat",
                body,
                catalog=catalog,
                store=store,
                attachment_store=attachment_store,
                background_tasks=background_tasks,
                authorized_by=authorized_by,
                branch_id=branch_id,
            )
    if record is None:
        raise RuntimeError(f"Refresh task for {key} is missing.")
    return record


def proposal_refresh_chat(
    state: GraphState, proposal_id: str, branch_id: str | None = None
) -> LightChat:
    """The refresh chat's node, message and skills, or a refusal when the card offers no
    Refresh."""
    proposal = state.proposals.get(proposal_id)
    refusal = proposal_refresh_refusal(state, proposal)
    if refusal is not None:
        raise _refused(refusal, branch_id)
    assert proposal is not None
    return (
        proposal_subject_node(state, proposal),
        proposal_refresh_message(state, proposal),
        proposal_refresh_skill_ids(proposal),
    )


def _lowest_effort(service: ProjectService) -> str | None:
    """The first effort the node-chat model's probed catalog lists, if one is cached."""
    profile = service.resolve_agent_profile("node_chat")
    machine_id = service.manifest.base_machine
    readiness = service.launcher.cached_readiness(
        LoginKey(profile.provider, machine_id, MACHINE_LOGIN_ID),
        binary=service.launcher.provider_binary(profile.provider, machine_id),
    )
    efforts = next(
        (
            model.reasoning
            for model in (readiness.models if readiness else [])
            if model.id == profile.model
        ),
        [],
    )
    return efforts[0] if efforts else None
