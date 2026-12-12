from __future__ import annotations

import logging
import uuid
from collections.abc import Collection
from functools import partial
from typing import Annotated, Any, Literal, NamedTuple, cast
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import UUID4, BaseModel, ConfigDict

from rcp.agents.project_repositories import admitted_write_repositories
from rcp.api.dependencies import (
    get_background_tasks,
    get_catalog,
    get_experiment_operation_lock,
    get_identity_access,
    get_project_service,
    get_project_writer,
    get_store,
    project_write_admission,
    require_project_membership,
    require_project_write_admission,
    require_registered_project,
)
from rcp.api.episode_timeline import build_episode_timeline, episode_timeline_text
from rcp.api.episode_timeline_models import EpisodeTimelineResponse, EpisodeTimelineText
from rcp.api.episodes import (
    ContinueEpisodeBody,
    EpisodeMessageBody,
    EpisodeResponse,
    StartEpisodeBody,
    _episode_for_http,
    auto_research_message_refusal,
    serialize_episode,
    serialize_episodes,
)
from rcp.api.experiments import continue_experiment_episode, stop_bound_experiment_episode
from rcp.api.identity import IdentityAccess
from rcp.api.index import with_experiment_presentations
from rcp.api.tasks import _agent_task_response
from rcp.artifact_comments import comment_panel, selection_frame_addon
from rcp.artifact_views import artifact_viewer_document, combined_addon
from rcp.artifacts import AgentArtifactDescriptor, html_preview_document
from rcp.background import BackgroundAgentTasks
from rcp.comments.models import COMMENT_MEDIA_TYPES
from rcp.core.models import AuthorizedHuman
from rcp.core.transition_models import GraphHeadRef, GraphTargetRef
from rcp.history.queries import parse_head
from rcp.keyed_locks import KeyedLocks
from rcp.limits import (
    REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS,
    REMOTE_STATE_RECONCILE_WINDOW_SECONDS,
)
from rcp.projects import ProjectCatalog
from rcp.report_reader import report_view
from rcp.runs.auto_research import AutoResearchStartRequest, settle_auto_research_stop
from rcp.runs.auto_research_admission import (
    continue_auto_research,
    start_auto_research,
    stop_auto_research,
)
from rcp.runs.auto_research_delivery import (
    deliver_pending_auto_research_lifecycle,
    deliver_pending_auto_research_mail,
    record_auto_research_message,
)
from rcp.runs.branch_merge_admission import (
    settle_agentless_merge,
    start_branch_merge,
    start_human_branch_merge,
)
from rcp.runs.branch_merge_request import BranchMergeRunRequest
from rcp.runs.episodes.isolation import auto_research_code_worktree_eligible
from rcp.runs.episodes.merge import (
    CleanupEpisodeBody,
    MergeEpisodeBody,
    MergePreview,
    branch_merge_preview,
    cleanup_episode,
    episode_merge_request_receipt,
    merge_episode,
    merge_owner,
    merge_preview,
    reconcile_episode_merge,
)
from rcp.runs.experiment_loop import wake_experiment_for_mail
from rcp.runs.graph_forks import create_graph_fork
from rcp.service import ProjectService, RunRequest
from rcp.storage import AppStore, AutoResearchMessageRecord, EpisodeNotRunning
from rcp.storage.branch_names import (
    BranchNameInvalid,
    BranchNameTaken,
    normalize_branch_name,
    validate_branch_name,
)
from rcp.storage.client_requests import ClientRequestConflict
from rcp.storage.conversation_worktrees import UnfinishedEpisodeJobs
from rcp.storage.models import EpisodeRecord
from rcp.transport import StateUnavailable

from .episode_branches import (
    GraphRefResponse,
    ensure_episode_graph_target,
    graph_branch_summaries,
    graph_branch_summary,
    project_graph_refs,
)

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(require_project_membership)])

CatalogDependency = Annotated[ProjectCatalog, Depends(get_catalog)]
IdentityDependency = Annotated[IdentityAccess, Depends(get_identity_access)]
StoreDependency = Annotated[AppStore, Depends(get_store)]
BackgroundTasksDependency = Annotated[BackgroundAgentTasks, Depends(get_background_tasks)]
ExperimentOperationLockDependency = Annotated[
    KeyedLocks,
    Depends(get_experiment_operation_lock),
]


class ArchiveEpisodeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    archived: bool


def _branch_summaries(
    store: AppStore,
    catalog: ProjectCatalog,
    refresh_max_age_seconds: float = REMOTE_STATE_RECONCILE_WINDOW_SECONDS,
) -> partial:
    return partial(
        graph_branch_summaries,
        store=store,
        catalog=catalog,
        refresh_max_age_seconds=refresh_max_age_seconds,
    )


def _branch_summary(
    store: AppStore,
    catalog: ProjectCatalog,
    refresh_max_age_seconds: float = REMOTE_STATE_RECONCILE_WINDOW_SECONDS,
) -> partial:
    return partial(
        graph_branch_summary,
        store=store,
        catalog=catalog,
        refresh_max_age_seconds=refresh_max_age_seconds,
    )


def _serialize_accepted(
    store: AppStore,
    project_id: str,
    episode: EpisodeRecord,
    *,
    catalog: ProjectCatalog,
    **kwargs: Any,
) -> EpisodeResponse:
    """Answer an admitted command even while no display generation can be read.

    The branch summary comes from display state; without it the accepted
    episode is returned without one, and the client's next read fills it.
    """
    try:
        return serialize_episode(
            store, project_id, episode, branch_summary=_branch_summary(store, catalog), **kwargs
        )
    except StateUnavailable as exc:
        reason = str(exc)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        reason = str(exc.detail)
    logger.warning("Episode %s answered without its branch summary: %s", episode.episode_id, reason)
    return serialize_episode(store, project_id, episode, include_graph_branch=False, **kwargs)


@router.get(
    "/api/projects/{project_id}/graph-refs",
    response_model=list[GraphRefResponse],
)
def graph_refs(
    project_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> list[GraphRefResponse]:
    require_registered_project(catalog, project_id)
    return project_graph_refs(
        project_id,
        store=store,
        catalog=catalog,
        refresh_max_age_seconds=REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS,
    )


class ForkBranchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID4
    at: str
    name: str | None = None


@router.post(
    "/api/projects/{project_id}/graph-refs",
    response_model=GraphRefResponse,
    status_code=201,
    dependencies=[Depends(require_project_write_admission)],
)
def fork_graph_branch(
    project_id: str,
    body: ForkBranchBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> GraphRefResponse:
    actor = identity_access.require_patch_capable_identity(request)
    branch_id = str(body.request_id)
    try:
        name = normalize_branch_name(body.name)
        source = parse_head(body.at)
        if source.target is None or source.revision == "head":
            raise ValueError("Fork creation requires an explicit target and numeric revision.")
        service = get_project_writer(catalog, project_id)
        parent_head = service.history.history_engine.resolve(
            source, default_target=GraphTargetRef()
        )
        create_graph_fork(
            service.history,
            store,
            project_id=project_id,
            branch_id=branch_id,
            parent_head=parent_head,
            authorized_by=actor,
            created_by=f"human:{body.request_id}",
            name=name,
        )
        return _branch_ref_for_http(project_id, branch_id, store=store, catalog=catalog)
    except StateUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except BranchNameInvalid as exc:
        raise HTTPException(status_code=422, detail={"code": "branch_name_invalid"}) from exc
    except BranchNameTaken as exc:
        raise HTTPException(status_code=409, detail={"code": "branch_name_taken"}) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "branch_source_not_found"}) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail={"code": "branch_fork_invalid", "message": str(exc)}
        ) from exc


@router.get(
    "/api/projects/{project_id}/graph-refs/{branch_id}/merge-preview",
    response_model=MergePreview,
)
def graph_branch_merge_preview(
    project_id: str,
    branch_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> MergePreview:
    actor = identity_access.require_patch_capable_identity(request)
    try:
        return branch_merge_preview(
            get_project_service(catalog, project_id),
            store,
            branch_id,
            authorized_by=actor,
        )
    except StateUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "branch_source_not_found"}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=_merge_refusal(exc)) from exc


class MergeBranchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID4


@router.post(
    "/api/projects/{project_id}/graph-refs/{branch_id}/merge",
    dependencies=[Depends(require_project_write_admission)],
)
def merge_graph_branch(
    project_id: str,
    branch_id: str,
    body: MergeBranchBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
) -> dict[str, object]:
    actor = identity_access.require_patch_capable_identity(request)
    try:
        service = get_project_writer(catalog, project_id)
        return start_human_branch_merge(
            background_tasks,
            service,
            branch_id=branch_id,
            request_id=str(body.request_id),
            authorized_by=actor,
        )
    except StateUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "branch_not_found"}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=_merge_refusal(exc)) from exc


class RenameBranchBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str


def _branch_ref_for_http(
    project_id: str, branch_id: str, *, store: AppStore, catalog: ProjectCatalog
) -> GraphRefResponse:
    ref = next(
        (
            ref
            for ref in project_graph_refs(
                project_id,
                store=store,
                catalog=catalog,
                refresh_max_age_seconds=REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS,
            )
            if ref.branch_id == branch_id
        ),
        None,
    )
    if ref is None:
        raise HTTPException(status_code=404, detail="Branch not found")
    return ref


@router.put(
    "/api/projects/{project_id}/graph-refs/{branch_id}/name",
    response_model=GraphRefResponse,
    dependencies=[Depends(require_project_write_admission)],
)
def rename_graph_branch(
    project_id: str,
    branch_id: str,
    body: RenameBranchBody,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> GraphRefResponse:
    require_registered_project(catalog, project_id)
    try:
        if branch_id == "main":
            raise BranchNameInvalid("main cannot be renamed.")
        validate_branch_name(body.name)
    except BranchNameInvalid as exc:
        raise HTTPException(status_code=422, detail={"code": "branch_name_invalid"}) from exc
    # Read the ref before committing, so no remote read can fail after the label changed.
    before = _branch_ref_for_http(project_id, branch_id, store=store, catalog=catalog)
    try:
        name = store.rename_branch(project_id, branch_id, body.name)
    except BranchNameInvalid as exc:
        raise HTTPException(status_code=422, detail={"code": "branch_name_invalid"}) from exc
    except BranchNameTaken as exc:
        raise HTTPException(status_code=409, detail={"code": "branch_name_taken"}) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Branch not found") from exc
    return before.model_copy(update={"name": name})


@router.put(
    "/api/projects/{project_id}/graph-refs/{branch_id}/archived",
    response_model=GraphRefResponse,
    dependencies=[Depends(require_project_write_admission)],
)
def archive_graph_branch(
    project_id: str,
    branch_id: str,
    body: ArchiveEpisodeBody,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> GraphRefResponse:
    require_registered_project(catalog, project_id)
    if branch_id == "main":
        raise HTTPException(status_code=422, detail={"code": "branch_archive_invalid"})
    before = _branch_ref_for_http(project_id, branch_id, store=store, catalog=catalog)
    try:
        state = store.set_branch_archived(project_id, branch_id, archived=body.archived)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Branch not found") from exc
    return before.model_copy(update={"archived": state.graph_archived})


@router.get(
    "/api/projects/{project_id}/episodes",
    response_model=list[EpisodeResponse],
)
def episodes(
    project_id: str,
    mode: Literal["auto_research", "experiment_loop"] | None = None,
    episode_id: str | None = None,
    include_archived_branches: bool = False,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> list[EpisodeResponse]:
    require_registered_project(catalog, project_id)
    if episode_id is not None:
        episode = _episode_for_http(store, catalog, project_id, episode_id)
        if mode is not None and episode.mode != mode:
            raise HTTPException(status_code=404, detail="Episode not found")
        listed = [
            serialize_episode(
                store,
                project_id,
                episode,
                branch_summary=_branch_summary(
                    store, catalog, REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS
                ),
            )
        ]
    else:
        listed = serialize_episodes(
            store,
            project_id,
            mode=mode,
            include_archived_branches=include_archived_branches,
            branch_summaries=_branch_summaries(
                store, catalog, REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS
            ),
        )
    return with_experiment_presentations(store, catalog, project_id, listed)


@router.get(
    "/api/projects/{project_id}/episodes/{episode_id}/timeline",
    response_model=EpisodeTimelineResponse,
)
def episode_timeline(
    project_id: str,
    episode_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> EpisodeTimelineResponse:
    episode = _episode_for_http(store, catalog, project_id, episode_id)
    return build_episode_timeline(store, episode)


@router.get(
    "/api/projects/{project_id}/episodes/{episode_id}/timeline/text/{text_ref}",
    response_model=EpisodeTimelineText,
)
def episode_timeline_body(
    project_id: str,
    episode_id: str,
    text_ref: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> EpisodeTimelineText:
    episode = _episode_for_http(store, catalog, project_id, episode_id)
    result = episode_timeline_text(store, episode, text_ref)
    if result is None:
        raise HTTPException(status_code=404, detail="Timeline text not found")
    return result


@router.post(
    "/api/projects/{project_id}/episodes",
    response_model=EpisodeResponse,
    status_code=202,
    dependencies=[Depends(require_project_write_admission)],
)
def start_episode(
    project_id: str,
    body: StartEpisodeBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
    idempotency_key: Annotated[UUID4 | None, Header()] = None,
) -> EpisodeResponse:
    authorized_by = identity_access.require_patch_capable_identity(request)
    if idempotency_key is not None:
        project_id = catalog.resolve_project_id(project_id)
    try:
        with store.client_request_admission(
            project_id,
            authorized_by.user_id,
            str(idempotency_key) if idempotency_key is not None else None,
            "episodes",
            result_kind="episode",
        ) as existing:
            if existing is not None:
                episode = store.episode(existing.episode_id or "")
                assert episode is not None
                return _serialize_accepted(store, project_id, episode, catalog=catalog)
            service = get_project_writer(catalog, project_id)
            try:
                episode = start_auto_research_episode(
                    project_id,
                    _resolved_auto_research_start_request(
                        service, body, store=store, project_id=project_id
                    ),
                    authorized_by=authorized_by,
                    catalog=catalog,
                    background_tasks=background_tasks,
                )
                return _serialize_accepted(
                    store,
                    project_id,
                    episode,
                    catalog=catalog,
                )
            except BranchNameInvalid as exc:
                raise HTTPException(
                    status_code=422, detail={"code": "branch_name_invalid", "message": str(exc)}
                ) from exc
            except BranchNameTaken as exc:
                raise HTTPException(
                    status_code=409, detail={"code": "branch_name_taken", "message": str(exc)}
                ) from exc
            except ClientRequestConflict:
                raise
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ClientRequestConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def start_auto_research_episode(
    project_id: str,
    start_request: AutoResearchStartRequest,
    *,
    authorized_by: AuthorizedHuman,
    catalog: ProjectCatalog,
    background_tasks: BackgroundAgentTasks,
    episode_id: str | None = None,
) -> EpisodeRecord:
    """Start one resolved Auto-research episode on a new branch from main's head.

    The human Start, its approval card, and a member's Work chat all start here.
    The caller holds the project's write admission.
    """

    service = get_project_writer(catalog, project_id)
    service.history.require_writable()
    episode, _ = start_auto_research(
        background_tasks,
        project_id,
        start_request,
        authorized_by=authorized_by,
        graph_base_head=service.history.head_ref(),
        ensure_graph_target=partial(ensure_episode_graph_target, catalog=catalog),
        episode_id=episode_id,
    )
    return episode


@router.post(
    "/api/projects/{project_id}/episodes/{episode_id}/archive",
    response_model=EpisodeResponse,
    dependencies=[Depends(require_project_write_admission)],
)
def archive_episode(
    project_id: str,
    episode_id: str,
    body: ArchiveEpisodeBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> EpisodeResponse:
    actor = identity_access.require_patch_capable_identity(request)
    episode = _episode_for_http(store, catalog, project_id, episode_id)
    try:
        archive_state = store.set_episode_archived(
            episode.project_id, episode_id, actor.user_id, archived=body.archived
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Episode not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _serialize_accepted(
        store,
        episode.project_id,
        episode,
        archive_state=archive_state,
        catalog=catalog,
    )


@router.post(
    "/api/projects/{project_id}/episodes/{episode_id}/stop",
    response_model=EpisodeResponse,
)
def stop_episode(
    project_id: str,
    episode_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
    experiment_operation_lock: ExperimentOperationLockDependency,
) -> EpisodeResponse:
    actor = identity_access.require_patch_capable_identity(request)
    episode = _episode_for_http(store, catalog, project_id, episode_id)
    stop_episode_as(
        episode,
        initiated_by=f"human:{actor.user_id}",
        catalog=catalog,
        background_tasks=background_tasks,
        operation_lock=experiment_operation_lock,
    )
    current = store.episode(episode.episode_id)
    if current is None:
        raise RuntimeError("The stopped episode could not be reloaded.")
    return _serialize_accepted(
        store,
        project_id,
        current,
        catalog=catalog,
    )


def stop_episode_as(
    episode: EpisodeRecord,
    *,
    initiated_by: str,
    catalog: ProjectCatalog,
    background_tasks: BackgroundAgentTasks,
    operation_lock: KeyedLocks,
) -> None:
    """Stop one episode gracefully, as its mode's Stop does; raises the HTTP refusal."""

    store = background_tasks.store
    if episode.mode == "auto_research":
        try:
            stop_auto_research(background_tasks, episode.episode_id, initiated_by=initiated_by)
            settle_auto_research_stop(store, episode.episode_id)
        except EpisodeNotRunning as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    elif episode.mode == "experiment_loop":
        with operation_lock(episode.project_id):
            stop_bound_experiment_episode(
                episode.project_id,
                episode,
                store=store,
                catalog=catalog,
                initiated_by=initiated_by,
            )
    else:
        raise HTTPException(status_code=409, detail="This episode cannot be stopped.")


def _merge_refusal(exc: ValueError) -> dict:
    detail = {"code": getattr(exc, "code", str(exc).split(":", 1)[0]), "message": str(exc)}
    # A pause, not a refusal: the Web lists the jobs and the human can merge anyway.
    if isinstance(exc, UnfinishedEpisodeJobs):
        detail["jobs"] = [job.model_dump(mode="json") for job in exc.jobs]
    return detail


@router.post(
    "/api/projects/{project_id}/episodes/{episode_id}/merge",
    response_model=EpisodeResponse,
    status_code=202,
)
def merge_episode_branch(
    project_id: str,
    episode_id: str,
    request: Request,
    body: MergeEpisodeBody | None = None,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
) -> EpisodeResponse:
    return _merge_episode_branch(
        project_id,
        episode_id,
        request,
        body,
        catalog=catalog,
        store=store,
        identity_access=identity_access,
        background_tasks=background_tasks,
    )


def _merge_episode_branch(
    project_id: str,
    episode_id: str,
    request: Request,
    body: MergeEpisodeBody | None,
    *,
    catalog: ProjectCatalog,
    store: AppStore,
    identity_access: IdentityAccess,
    background_tasks: BackgroundAgentTasks,
    expected_source_head: GraphHeadRef | None = None,
    expected_main_head: GraphHeadRef | None = None,
) -> EpisodeResponse:
    """Enter merge admission, checking card heads before reconciliation can write."""
    authorized_by = identity_access.require_patch_capable_identity(request)
    member = _episode_for_http(store, catalog, project_id, episode_id)
    episode = merge_owner(store, member)
    service = get_project_writer(catalog, project_id)
    body = body or MergeEpisodeBody()
    try:
        with project_write_admission(project_id, request):
            service.history.require_writable()
            if expected_source_head is not None or expected_main_head is not None:
                from rcp.runs.branch_merge_context import merge_history

                if (
                    merge_history(service, episode.graph_target).head_ref() != expected_source_head
                    or service.history.head_ref() != expected_main_head
                ):
                    raise HTTPException(status_code=409, detail={"code": "merge_heads_changed"})
            replay = episode_merge_request_receipt(
                store, episode, body, authorized_by, reconcile_with=service
            )
            reconciled = (
                None if replay is not None else reconcile_episode_merge(service, store, episode)
            )
            if replay is None and reconciled is not None and body.request_id is not None:
                raise ValueError("episode_merge_previous_attempt_settled")
            if replay is None and reconciled is None:
                merge_episode(
                    service,
                    store,
                    episode,
                    body,
                    authorized_by=authorized_by,
                    dispatch_graph=lambda operation_id, launch=True: start_branch_merge(
                        background_tasks,
                        project_id,
                        _resolved_branch_merge_request(
                            service,
                            episode.episode_id,
                            run_on=(
                                isolation.worktree.machine_id
                                if (
                                    isolation := store.episode_isolation(
                                        project_id, episode.episode_id
                                    )
                                )
                                and isolation.worktree
                                else None
                            ),
                        ),
                        authorized_by=authorized_by,
                        operation_id=operation_id,
                        launch=launch,
                        merge_effects={
                            "source": episode.graph_target.model_dump(mode="json"),
                            "source_head": service.history.branch(
                                episode.graph_target.branch_id or ""
                            )
                            .head_ref()
                            .model_dump(mode="json"),
                            "destination": (
                                episode.graph_base_head.target
                                if episode.graph_base_head
                                else GraphTargetRef()
                            ).model_dump(mode="json"),
                        }
                        if episode.graph_target.kind == "branch"
                        else None,
                    ),
                )
        state = store.episode_isolation_state(project_id, episode.episode_id)
        receipt = episode_merge_request_receipt(store, episode, body, authorized_by)
        accepted_id = (
            receipt["accepted_task_id"]
            if receipt
            else (state.merge_attempt.attempt_id if state and state.merge_attempt else None)
        )
        if accepted_id:
            settle_agentless_merge(background_tasks, service, accepted_id)
        accepted = store.agent_task(accepted_id) if accepted_id else None
        current = store.episode(member.episode_id)
        if current is None:
            raise RuntimeError("The branch merge episode could not be reloaded.")
        return _serialize_accepted(
            store,
            project_id,
            current,
            catalog=catalog,
        ).model_copy(
            update={
                "accepted_merge_task": _agent_task_response(store, accepted, background_tasks)
                if accepted
                else None
            }
        )
    except ValueError as exc:
        state = store.episode_isolation_state(project_id, episode.episode_id)
        if state and state.merge_attempt:
            settle_agentless_merge(background_tasks, service, state.merge_attempt.attempt_id)
        raise HTTPException(status_code=409, detail=_merge_refusal(exc)) from exc


@router.post(
    "/api/projects/{project_id}/episodes/{episode_id}/cleanup",
    response_model=EpisodeResponse,
    dependencies=[Depends(require_project_write_admission)],
)
def cleanup_episode_branch(
    project_id: str,
    episode_id: str,
    body: CleanupEpisodeBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> EpisodeResponse:
    actor = identity_access.require_patch_capable_identity(request)
    member = _episode_for_http(store, catalog, project_id, episode_id)
    owner = merge_owner(store, member)
    try:
        cleanup_episode(
            get_project_writer(catalog, project_id), store, owner, body, authorized_by=actor
        )
        return _serialize_accepted(store, project_id, member, catalog=catalog)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=_merge_refusal(exc)) from exc


@router.get(
    "/api/projects/{project_id}/episodes/{episode_id}/merge-preview", response_model=MergePreview
)
def episode_merge_preview(
    project_id: str,
    episode_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    target_branch: str | None = None,
) -> MergePreview:
    actor = identity_access.require_patch_capable_identity(request)
    owner = merge_owner(store, _episode_for_http(store, catalog, project_id, episode_id))
    try:
        return merge_preview(
            get_project_service(catalog, project_id),
            store,
            owner,
            authorized_by=actor,
            target_branch=target_branch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=_merge_refusal(exc)) from exc


@router.post(
    "/api/projects/{project_id}/episodes/{episode_id}/continue",
    response_model=EpisodeResponse,
    status_code=202,
    dependencies=[Depends(require_project_write_admission)],
)
def continue_episode(
    project_id: str,
    episode_id: str,
    body: ContinueEpisodeBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
) -> EpisodeResponse | JSONResponse:
    """Add turns to an ended episode as a continuation on its branch and session.

    One control for both modes. Storage refuses a source that is live, already
    continued, merging, or occupied by a newer live episode; a repeated request
    id returns the continuation it already created with status 200.
    """

    authorized_by = identity_access.require_patch_capable_identity(request)
    source = _episode_for_http(store, catalog, project_id, episode_id)
    continuation, replayed = continue_episode_once(
        source,
        body,
        authorized_by=authorized_by,
        catalog=catalog,
        background_tasks=background_tasks,
    )
    accepted = _serialize_accepted(store, project_id, continuation, catalog=catalog)
    if replayed:
        return JSONResponse(status_code=200, content=accepted.model_dump(mode="json"))
    return accepted


def continue_episode_once(
    source: EpisodeRecord,
    body: ContinueEpisodeBody,
    *,
    authorized_by: AuthorizedHuman,
    catalog: ProjectCatalog,
    background_tasks: BackgroundAgentTasks,
) -> tuple[EpisodeRecord, bool]:
    """Continue an ended episode, or replay the continuation this request id made.

    The body's optional note is the human's word to the continued agent, read
    before its first turn. A replay with a different note is refused.

    Returns the continuation and whether it was a replay. Raises the HTTP refusal.
    """

    store = background_tasks.store
    if source.status not in _ENDED_EPISODE_STATUSES:
        raise HTTPException(status_code=409, detail="Only an ended episode can be continued.")
    existing = store.episode_continuation(source.episode_id)
    if existing is not None:
        if existing.continuation_request_id != body.request_id:
            raise HTTPException(status_code=409, detail="This episode has already been continued.")
        require_replayed_note(store, existing, body.note)
        return existing, True
    continuation = continue_ended_episode(
        source,
        invocation_ceiling=body.invocation_ceiling,
        request_id=body.request_id,
        authorized_by=authorized_by,
        catalog=catalog,
        store=store,
        background_tasks=background_tasks,
        note=body.note,
        override_blocker_ids=body.override_blocker_ids,
    )
    return continuation, False


def require_replayed_note(store: AppStore, continuation: EpisodeRecord, note: str | None) -> None:
    """Refuse a replay that names a different note than its continuation carried."""

    if _continuation_note(store, continuation) != note:
        raise HTTPException(
            status_code=409,
            detail="This request id already continued the episode with a different note.",
        )


def _continuation_note(store: AppStore, continuation: EpisodeRecord) -> str | None:
    """The note a continuation carried: its first turn's message or its first mail."""

    if continuation.control_node_id is None:
        if continuation.continuation_request_id is None:
            return None
        message_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"rcp:{continuation.project_id}:{continuation.continuation_request_id}",
            )
        )
        saved = store.auto_research_message(message_id)
        return saved.body if saved is not None else None
    root = (
        store.agent_task(continuation.root_operation_id) if continuation.root_operation_id else None
    )
    message = str(root.request.get("message") or "") if root is not None else ""
    _, separator, note = message.partition("\n\n")
    return note if separator else None


def continue_ended_episode(
    source: EpisodeRecord,
    *,
    invocation_ceiling: int,
    request_id: str,
    authorized_by: AuthorizedHuman,
    catalog: ProjectCatalog,
    store: AppStore,
    background_tasks: BackgroundAgentTasks,
    note: str | None = None,
    override_blocker_ids: Collection[str] = (),
) -> EpisodeRecord:
    """Create one continuation of an ended episode, in either mode.

    The caller holds the project's write admission, which is also the
    Experiment operation lock this request needs. Only an Experiment has
    Blocker gates for ``override_blocker_ids`` to skip.
    """

    try:
        get_project_writer(catalog, source.project_id).history.require_writable()
        if source.mode == "auto_research":
            mail = (
                {}
                if note is None
                else {
                    "message_body": note,
                    "message_id": str(
                        uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:{source.project_id}:{request_id}")
                    ),
                }
            )
            continuation, _ = continue_auto_research(
                background_tasks,
                source,
                invocation_ceiling=invocation_ceiling,
                request_id=request_id,
                authorized_by=authorized_by,
                **mail,
            )
            return continuation
        return continue_experiment_episode(
            source.project_id,
            source,
            invocation_ceiling=invocation_ceiling,
            request_id=request_id,
            authorized_by=authorized_by,
            catalog=catalog,
            store=store,
            background_tasks=background_tasks,
            note=note,
            override_blocker_ids=override_blocker_ids,
        )
    except (EpisodeNotRunning, StateUnavailable, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


_ENDED_EPISODE_STATUSES = frozenset({"completed", "failed", "needs_action", "stopped"})


def _newest_chain_member(store: AppStore, episode: EpisodeRecord) -> EpisodeRecord:
    while (newer := store.episode_continuation(episode.episode_id)) is not None:
        episode = newer
    return episode


def _episode_accepts_mail(episode: EpisodeRecord) -> bool:
    return (
        episode.status == "running"
        and episode.ending is None
        and episode.root_operation_id is not None
    )


def _message_refusal(
    store: AppStore,
    episode: EpisodeRecord,
    invocation_ceiling: int | None,
    exc: Exception | None,
) -> HTTPException:
    """A coded refusal for a message the newest orchestrator cannot take now."""

    refusal = auto_research_message_refusal(store, episode)
    if refusal is not None:
        detail = {"code": refusal["code"], "message": refusal["detail"]}
    elif invocation_ceiling is None and not _episode_accepts_mail(
        _newest_chain_member(store, episode)
    ):
        detail = {
            "code": "auto_research_continuation_required",
            "message": "The orchestrator has ended. Choose how many turns to authorize before sending.",
        }
    elif exc is not None and str(exc) == "message_request_conflict":
        detail = {
            "code": "message_request_conflict",
            "message": "This request id already carries a different message or turn allowance.",
        }
    else:
        detail = {"code": "auto_research_message_unavailable", "message": str(exc)}
    return HTTPException(status_code=409, detail=detail)


@router.get(
    "/api/projects/{project_id}/episodes/{episode_id}/messages",
    response_model=list[AutoResearchMessageRecord],
)
def episode_messages(
    project_id: str,
    episode_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> list[AutoResearchMessageRecord]:
    episode = _episode_for_http(store, catalog, project_id, episode_id)
    # Every Runs card reads its episode with its mail; an Experiment loop has none.
    if episode.mode != "auto_research":
        return []
    return store.auto_research_messages(episode.episode_id)


@router.post(
    "/api/projects/{project_id}/episodes/{episode_id}/messages",
    response_model=AutoResearchMessageRecord,
    status_code=201,
    dependencies=[Depends(require_project_write_admission)],
)
def send_episode_message(
    project_id: str,
    episode_id: str,
    body: EpisodeMessageBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
) -> AutoResearchMessageRecord:
    authorized_by = identity_access.require_patch_capable_identity(request)
    episode = _episode_for_http(store, catalog, project_id, episode_id)
    return send_episode_message_as(
        episode,
        body,
        authorized_by=authorized_by,
        catalog=catalog,
        background_tasks=background_tasks,
    ).record


def send_episode_message_as(
    episode: EpisodeRecord,
    body: EpisodeMessageBody,
    *,
    authorized_by: AuthorizedHuman,
    catalog: ProjectCatalog,
    background_tasks: BackgroundAgentTasks,
) -> EpisodeMessageSent:
    """Mail the newest member of a chain: a running Experiment or the orchestrator of an
    Auto-research chain, continuing an ended one. An idle recipient wakes unless the
    body opts out.

    The caller holds the project's write admission. Raises the HTTP refusal.
    """

    store = background_tasks.store
    message_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:{episode.project_id}:{body.request_id}"))
    saved = store.auto_research_message(message_id)
    if saved is not None:
        owner = store.episode(saved.episode_id)
        if (
            saved.body != body.body
            or not authorized_by.is_same_member(saved.authorized_by)
            or owner is None
            or owner.graph_target != episode.graph_target
            or (
                owner.continuation_request_id == body.request_id
                and owner.invocation_ceiling != body.invocation_ceiling
            )
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "message_request_conflict",
                    "message": "This request id already carries a different message or turn allowance.",
                },
            )
        return EpisodeMessageSent(saved, woke=False)
    episode = _newest_chain_member(store, episode)
    if episode.mode == "experiment_loop":
        try:
            saved = store.record_episode_message(
                AutoResearchMessageRecord(
                    message_id=message_id,
                    episode_id=episode.episode_id,
                    sender_role="human",
                    authorized_by=authorized_by,
                    recipient_kind="episode",
                    body=body.body,
                    created_at=store.now(),
                )
            )
        except EpisodeNotRunning as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "episode_not_running",
                    "message": "This Experiment has ended. Add turns, with a note, to continue it.",
                },
            ) from exc
        read_at = (
            wake_experiment_for_mail(background_tasks, saved.episode_id, cause="mail")
            if body.wake
            else "next_turn"
        )
        if read_at == "steered":
            saved = store.auto_research_message(saved.message_id) or saved
        return EpisodeMessageSent(saved, woke=read_at == "now")
    refusal = auto_research_message_refusal(store, episode)
    if refusal is not None:
        raise HTTPException(
            status_code=409, detail={"code": refusal["code"], "message": refusal["detail"]}
        )

    def mail(recipient: EpisodeRecord) -> AutoResearchMessageRecord:
        assert recipient.root_operation_id is not None
        return record_auto_research_message(
            store,
            message_id=message_id,
            episode_id=recipient.episode_id,
            sender_role="human",
            sender_task_id=None,
            authorized_by=authorized_by,
            recipient_task_id=recipient.root_operation_id,
            body=body.body,
        )

    try:
        if episode.status in _ENDED_EPISODE_STATUSES:
            if body.invocation_ceiling is None:
                raise _message_refusal(store, episode, body.invocation_ceiling, None)
            get_project_writer(catalog, episode.project_id).history.require_writable()
            episode, _ = continue_auto_research(
                background_tasks,
                episode,
                invocation_ceiling=body.invocation_ceiling,
                request_id=body.request_id,
                authorized_by=authorized_by,
                message_body=body.body,
                message_id=message_id,
            )
            saved = store.auto_research_message(message_id)
            assert saved is not None
        else:
            saved = mail(episode)
    except (EpisodeNotRunning, StateUnavailable, ValueError) as exc:
        # Another request continued this orchestrator first; its continuation now
        # receives this message as ordinary mail, never a second continuation.
        raced = store.episode_continuation(episode.episode_id)
        if raced is None or raced.continuation_request_id == body.request_id:
            raise _message_refusal(store, episode, body.invocation_ceiling, exc) from exc
        episode = _newest_chain_member(store, raced)
        if not _episode_accepts_mail(episode):
            raise _message_refusal(store, episode, None, exc) from exc
        try:
            saved = mail(episode)
        except (EpisodeNotRunning, StateUnavailable, ValueError) as mail_exc:
            raise _message_refusal(store, episode, None, mail_exc) from mail_exc
    started: str | None = None
    try:
        if body.wake:
            started = deliver_pending_auto_research_lifecycle(
                background_tasks,
                episode_id=episode.episode_id,
            )
        if body.wake and started is None and saved.recipient_task_id is not None:
            started = deliver_pending_auto_research_mail(
                background_tasks,
                episode_id=episode.episode_id,
                recipient_task_id=saved.recipient_task_id,
            )
    except Exception as exc:
        logger.warning(
            "Could not deliver durable Auto-research message %s immediately: %s",
            saved.message_id,
            exc,
        )
    current = store.auto_research_message(saved.message_id)
    if current is None:
        raise RuntimeError("The durable episode message could not be reloaded.")
    return EpisodeMessageSent(current, woke=started is not None)


class EpisodeMessageSent(NamedTuple):
    record: AutoResearchMessageRecord
    woke: bool


@router.get("/api/projects/{project_id}/episodes/{episode_id}/report/content")
@router.head("/api/projects/{project_id}/episodes/{episode_id}/report/content")
def content_episode_report(
    project_id: str,
    episode_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> Response:
    episode = _episode_for_http(store, catalog, project_id, episode_id)
    report = None if episode.ending == "stopped" else store.episode_report(episode.episode_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Episode report not found")
    try:
        data, reader = report_view(store.read_artifact_bytes(report.artifact_id))
        document, csp = html_preview_document(
            data, frame_addon=combined_addon(selection_frame_addon(), reader)
        )
    except (UnicodeError, ValueError, KeyError, OSError) as exc:
        raise HTTPException(status_code=410, detail="Episode report unavailable") from exc
    encoded = document.encode("utf-8")
    return Response(
        b"" if request.method == "HEAD" else encoded,
        media_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "Content-Length": str(len(encoded)),
            "Content-Security-Policy": csp,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/api/projects/{project_id}/episodes/{episode_id}/report/preview")
@router.head("/api/projects/{project_id}/episodes/{episode_id}/report/preview")
def preview_episode_report(
    project_id: str,
    episode_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> Response:
    """Keep the old desktop route on the unified shell after source updates."""

    return _episode_report_viewer_response(
        project_id,
        episode_id,
        catalog=catalog,
        store=store,
        head=request.method == "HEAD",
    )


@router.get("/api/projects/{project_id}/episodes/{episode_id}/report/viewer")
def view_episode_report(
    project_id: str,
    episode_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> Response:
    return _episode_report_viewer_response(
        project_id,
        episode_id,
        catalog=catalog,
        store=store,
    )


def _episode_report_viewer_response(
    project_id: str,
    episode_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    head: bool = False,
) -> Response:
    episode = _episode_for_http(store, catalog, project_id, episode_id)
    report = None if episode.ending == "stopped" else store.episode_report(episode.episode_id)
    wrapup = store.episode_wrapup(episode.episode_id)
    if report is None or wrapup is None or wrapup.concluding_operation_id is None:
        raise HTTPException(status_code=404, detail="Episode report not found")
    artifact = store.artifact(report.artifact_id)
    versions = {
        version.version_id: version for version in store.artifact_versions(report.artifact_id)
    }
    if artifact is None or artifact.current_version not in versions:
        raise HTTPException(status_code=410, detail="Episode report unavailable")
    descriptor = AgentArtifactDescriptor(
        artifact_id=report.artifact_id,
        name="episode-report.html",
        media_type="text/html",
        size_bytes=versions[artifact.current_version].size_bytes,
    )
    content_url = (
        f"/api/projects/{quote(project_id, safe='')}/episodes/"
        f"{quote(episode_id, safe='')}/report/content"
    )
    panel = comment_panel(
        {
            "projectId": project_id,
            "artifactId": report.artifact_id,
            "mediaType": descriptor.media_type,
        }
    )
    document, csp = artifact_viewer_document(
        descriptor,
        content_url=content_url,
        state="report",
        panel=panel,
        selectable=descriptor.media_type in COMMENT_MEDIA_TYPES["whole"],
    )
    return Response(
        b"" if head else document,
        media_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": csp,
            "X-Content-Type-Options": "nosniff",
        },
    )


def _resolved_auto_research_start_request(
    service: ProjectService,
    body: StartEpisodeBody,
    *,
    store: AppStore,
    project_id: str,
) -> AutoResearchStartRequest:
    body = body.model_copy(update={"branch_name": normalize_branch_name(body.branch_name)})
    profile = service.resolve_agent_profile(
        "orchestrator",
        provider=body.provider,
        model=body.model,
        reasoning=body.reasoning,
    )
    worktree = body.worktree_repository is not None
    if worktree and body.code_worktree is False:
        raise ValueError("A worktree repository needs the code worktree.")
    request = AutoResearchStartRequest(
        invocation_ceiling=body.invocation_ceiling,
        bulletin_enabled=body.bulletin_enabled,
        browser_requested=body.browser_requested,
        code_worktree=body.code_worktree if body.code_worktree is not None else worktree,
        graph_isolation=body.graph_isolation,
        branch_name=body.branch_name,
        starting_instruction=body.starting_instruction,
        provider=profile.provider,
        model=profile.model,
        reasoning=profile.reasoning,
        run_on=service.manifest.base_machine,
        # A code worktree narrows the run to its repository, as a chat worktree does.
        run_truth_scope=admitted_write_repositories(
            service.history.state(),
            [body.worktree_repository] if body.worktree_repository is not None else None,
            worktree=worktree,
        ),
    )
    resolved = service.resolve_skill_request(cast(RunRequest, request))
    if not isinstance(resolved, AutoResearchStartRequest):
        raise TypeError("Auto-research skill resolution changed the start request type.")
    if body.code_worktree is None and body.worktree_repository is None:
        resolved = resolved.model_copy(
            update={
                "code_worktree": auto_research_code_worktree_eligible(store, project_id, resolved)
            }
        )
    return resolved


def _resolved_branch_merge_request(
    service: ProjectService,
    episode_id: str,
    *,
    run_on: str | None = None,
) -> BranchMergeRunRequest:
    profile = service.resolve_agent_profile("orchestrator")
    return BranchMergeRunRequest(
        episode_id=episode_id,
        provider=profile.provider,
        model=profile.model,
        reasoning=profile.reasoning,
        # A code-isolated merge runs where its worktree is.
        run_on=run_on or service.manifest.base_machine,
        run_truth_scope=sorted(set(service.history.state().project_truth_scope)),
        chat_scope="project",
        mode="work",
        trigger="human",
        patch_kind="work",
    )


__all__ = [
    "archive_episode",
    "content_episode_report",
    "episode_messages",
    "episodes",
    "merge_episode_branch",
    "continue_episode",
    "preview_episode_report",
    "router",
    "send_episode_message",
    "start_episode",
    "stop_episode",
    "view_episode_report",
]
