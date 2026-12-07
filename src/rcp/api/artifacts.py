from __future__ import annotations

import json
import logging
import uuid
from typing import Annotated, Literal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import UUID4, BaseModel, Field

from rcp.api.agent_threads import QueuedMessageBody, accessible_agent, queue_message
from rcp.api.dependencies import (
    get_attachment_store,
    get_background_tasks,
    get_catalog,
    get_graph_service,
    get_identity_access,
    get_store,
    project_write_admission,
    require_project_membership,
    require_project_write_admission,
    require_registered_project,
)
from rcp.api.episode_timeline import worker_label
from rcp.api.episodes import child_experiment_on_owned_branch, episode_chain_records
from rcp.api.identity import IdentityAccess
from rcp.api.tasks import _agent_artifact_response, start_ordinary_task
from rcp.artifact_comments import (
    comment_panel,
    selection_frame_addon,
    supports_comments,
)
from rcp.artifact_renderer import ArtifactRendererUnavailable
from rcp.artifact_theme import artifact_color_mode, artifact_theme
from rcp.artifact_views import (
    InlineAppearance,
    ViewerPresentation,
    artifact_content,
    artifact_viewer_document,
)
from rcp.artifacts import (
    AgentArtifactDescriptor,
    ArtifactMediaType,
    ArtifactView,
    artifact_view,
    normalized_display_title,
)
from rcp.attachments import ChatAttachmentStore
from rcp.background import BackgroundAgentTasks
from rcp.comments.models import COMMENT_MEDIA_TYPES
from rcp.comments.send import artifact_thread_context
from rcp.core.models import AuthorizedHuman
from rcp.limits import ARTIFACT_CONTEXT_MAX_SELECTIONS
from rcp.projects import ProjectCatalog
from rcp.report_reader import html_download
from rcp.runs.agent_threads import agent_turn_busy
from rcp.runs.artifact_edit_admission import (
    ArtifactEditAvailability,
    ArtifactFreshSessionRequired,
    admit_artifact_edit,
    artifact_edit_availability,
    artifact_send_chat_turn,
    start_artifact_edit,
)
from rcp.service import RunRequest
from rcp.storage import (
    AgentTaskAdmissionConflict,
    AgentTaskRecord,
    AppStore,
    Artifact,
    EpisodeMode,
    EpisodeRecord,
)
from rcp.storage.agent_threads import private_artifact_owner
from rcp.storage.artifact_replies import artifact_chat_id, artifact_reply_origin
from rcp.storage.artifacts import ArtifactDeleteRefused
from rcp.storage.chat_names import chat_titles
from rcp.storage.client_requests import ClientRequestConflict
from rcp.storage.comments import CommentError
from rcp.storage.research_views import ResearchViewConflict
from rcp.transport import StateUnavailable

router = APIRouter(dependencies=[Depends(require_project_membership)])
agent_router = APIRouter()
logger = logging.getLogger(__name__)


class SavedArtifactResponse(BaseModel):
    id: str
    name: str
    kind: Literal["artifact", "report"]
    created_at: str
    path: str | None = None
    operation_id: str | None = None
    artifact_id: str | None = None
    episode_id: str | None = None
    episode_mode: EpisodeMode | None = None
    source_chat_href: str | None = None
    source_node_id: str | None = None
    # The member whose agent task produced the artifact.
    authorized_by: AuthorizedHuman | None = None
    viewer_url: str | None
    view: ArtifactView
    available: bool
    can_download: bool
    download_url: str | None
    download_name: str | None = None
    can_open: bool
    unavailable_reason: str | None = None
    # The owning branch, resolved here so the page never guesses from a link; None is main.
    graph_branch_id: str | None = None
    graph_branch_name: str = "main"
    graph_branch_archived: bool = False
    can_delete: bool = False


def _task_artifact_episode_id(task: AgentTaskRecord) -> str | None:
    edit = task.request.get("artifact_edit")
    return edit.get("episode_id") if isinstance(edit, dict) else task.episode_id


def _source_node_id(
    store: AppStore, project_id: str, task: AgentTaskRecord | None, episode_id: str | None
) -> str | None:
    """The graph node an artifact came from: its Experiment's node, else its node chat."""
    episode = store.episode(episode_id) if episode_id else None
    if episode is not None and episode.project_id == project_id and episode.control_node_id:
        return episode.control_node_id
    if task is None or task.project_id != project_id:
        return None
    node_id = task.request.get("node_id")
    return node_id if isinstance(node_id, str) and node_id else None


def _worker_on_owned_fork(store: AppStore, episode: EpisodeRecord, task: AgentTaskRecord) -> bool:
    """An Auto-research worker spawned onto a fork its lineage owns keeps its own target."""
    target = task.graph_target
    work = store.auto_research_child_work_for_operation(task.operation_id)
    return (
        episode.mode == "auto_research"
        and work is not None
        and work.episode_id == episode.episode_id
        and target.kind == "branch"
        and any(
            branch.branch_id == target.branch_id
            for branch in store.branches_owned_by(episode.project_id, episode.episode_id)
        )
    )


def _artifact_source_hrefs(
    catalog: ProjectCatalog,
    store: AppStore,
    project_id: str,
    sources: list[AgentTaskRecord | Artifact],
) -> dict[str, str]:
    """Resolve validated provenance for inventory and viewer, batching exact-target chats."""
    by_target: dict[str | None, list[tuple[str, str]]] = {}
    destinations: dict[str, str] = {}
    base = f"#/projects/{quote(project_id, safe='')}?"
    for source in sources:
        if source.project_id != project_id:
            continue
        key = source.artifact_id if isinstance(source, Artifact) else source.operation_id
        task = (
            store.agent_task(source.origin_operation_id or "")
            if isinstance(source, Artifact)
            else source
        )
        if task is None or task.project_id != project_id:
            continue
        episode_id = _task_artifact_episode_id(task)
        if isinstance(source, Artifact) and source.episode_id not in {None, episode_id}:
            continue
        target = task.graph_target
        chat_id = task.request.get("chat_id")
        visited: set[str] = set()
        while isinstance(task.request.get("artifact_edit"), dict) or task.kind == "episode_report":
            if task.operation_id in visited:
                break
            visited.add(task.operation_id)
            edit = task.request.get("artifact_edit")
            origin = store.agent_task(
                edit.get("origin_operation_id", "")
                if isinstance(edit, dict)
                else task.parent_operation_id or ""
            )
            if (
                origin is None
                or origin.project_id != project_id
                or origin.graph_target != target
                or _task_artifact_episode_id(origin) != episode_id
            ):
                break
            task = origin
            chat_id = chat_id or task.request.get("chat_id")
        else:
            if isinstance(source, Artifact) and source.supplier == "episode_ending" and episode_id:
                wrapup = store.episode_wrapup(episode_id)
                if wrapup is not None and wrapup.concluding_operation_id != task.operation_id:
                    continue
            episode = store.episode(episode_id) if episode_id else None
            if episode_id and (
                episode is None
                or episode.project_id != project_id
                or (
                    episode.graph_target != target
                    and not _worker_on_owned_fork(store, episode, task)
                )
            ):
                continue
            if episode is not None:
                if episode.mode == "auto_research":
                    if task.kind == "auto_research" and not chat_id:
                        root = store.agent_task(episode.root_operation_id or "")
                        if (
                            root is not None
                            and root.kind == "auto_research"
                            and root.project_id == project_id
                            and root.graph_target == target
                            and root.episode_id == episode_id
                        ):
                            # The orchestrator has no chat; its Runs card lists project-wide.
                            destinations[key] = base + urlencode(
                                {"view": "runs", "mode": "auto_research", "episode": episode_id}
                            )
                        continue
                    work = store.auto_research_child_work_for_operation(task.operation_id)
                    if (
                        work is None
                        or work.project_id != project_id
                        or work.episode_id != episode_id
                    ):
                        continue
                else:
                    child = store.auto_research_child_experiment(episode.episode_id)
                    if not episode.control_node_id or (
                        child is not None and not child_experiment_on_owned_branch(store, episode)
                    ):
                        continue
            if task.kind not in {"node_chat", "project_chat"} or not isinstance(chat_id, str):
                continue
            try:
                if str(uuid.UUID(chat_id)) != chat_id:
                    continue
            except ValueError:
                continue
            by_target.setdefault(target.branch_id, []).append((key, chat_id))

    for branch_id, group in by_target.items():
        try:
            service = get_graph_service(catalog, project_id, branch_id, initialize=False)
            transcripts = service.chat_transcripts(sorted({chat_id for _, chat_id in group}))
        except (HTTPException, OSError, StateUnavailable) as exc:
            logger.warning("Saved artifact source conversations unavailable: %s", exc)
            continue
        for key, chat_id in group:
            if chat_id not in transcripts:
                continue
            query = {"view": "chats", "chat": chat_id}
            if branch_id is not None:
                query["branch_id"] = branch_id
            destinations[key] = base + urlencode(query)
    return destinations


def _temporary(store: AppStore, artifact: Artifact) -> bool:
    """Unkept output the Artifacts page leaves out until a human keeps it.

    That is a turn's file or an Auto-research child Experiment's report, so a chain's
    many children do not crowd the page; its own report and an ordinary Experiment's
    are saved as they end.
    """
    if artifact.kept_at is not None:
        return False
    return artifact.supplier == "turn" or (
        artifact.episode_id is not None
        and store.auto_research_child_experiment(artifact.episode_id) is not None
    )


@router.get("/api/projects/{project_id}/artifacts", response_model=list[SavedArtifactResponse])
def saved_artifacts(
    project_id: str,
    request: Request,
    *,
    catalog: Annotated[ProjectCatalog, Depends(get_catalog)],
    store: Annotated[AppStore, Depends(get_store)],
    identity_access: Annotated[IdentityAccess, Depends(get_identity_access)],
) -> list[SavedArtifactResponse]:
    """Project saved output inventory, independent of recent task/episode windows."""
    # require_current_instance canonicalizes legacy project URLs before routing.
    require_registered_project(catalog, project_id)
    base = f"/api/projects/{quote(project_id, safe='')}"
    entries: list[SavedArtifactResponse] = []
    user_id = identity_access.acting_user(request).user_id
    excluded_chats = store.private_chat_ids_except(user_id)
    artifact_tasks = [
        task
        for task in store.project_tasks_with_kept_artifacts(project_id)
        if task.request.get("chat_id") not in excluded_chats
    ]
    reports = store.project_episode_report_summaries(project_id)
    report_origins: dict[str, AgentTaskRecord] = {}
    for report in reports:
        wrapup = store.episode_wrapup(report.episode_id)
        if wrapup is not None and wrapup.concluding_operation_id is not None:
            origin = store.agent_task(wrapup.concluding_operation_id)
            if origin is not None:
                report_origins[report.episode_id] = origin
    with store.connection() as connection:
        stored_artifacts = [
            artifact
            for artifact in store.artifacts(project_id)
            if private_artifact_owner(connection, artifact) in {None, user_id}
        ]
    stored_by_id = {artifact.artifact_id: artifact for artifact in stored_artifacts}
    holds = store.artifact_deletion_holds()
    chat_origins = _artifact_source_hrefs(
        catalog, store, project_id, [*artifact_tasks, *stored_artifacts]
    )
    for task in artifact_tasks:
        raw_artifacts = task.result.get("artifacts") if task.result else None
        if not isinstance(raw_artifacts, list):
            continue
        episode_id = _task_artifact_episode_id(task)
        episode = store.episode(episode_id) if episode_id else None
        episode_mode = episode.mode if episode and episode.project_id == project_id else None
        for raw in raw_artifacts:
            try:
                artifact = AgentArtifactDescriptor.model_validate(raw)
            except (TypeError, ValueError):
                continue
            if not artifact.is_kept():
                continue
            projected = _agent_artifact_response(store, task, artifact)
            stored = stored_by_id.get(artifact.artifact_id)
            artifact_url = (
                f"{base}/tasks/{quote(task.operation_id, safe='')}/artifacts/{artifact.artifact_id}"
            )
            entries.append(
                SavedArtifactResponse(
                    id=f"artifact:{task.operation_id}:{artifact.artifact_id}",
                    name=projected.display_name,
                    kind="artifact",
                    created_at=artifact.kept_at or task.created_at,
                    path=f"artifacts/{artifact.kept_filename}" if artifact.kept_filename else None,
                    operation_id=task.operation_id,
                    artifact_id=artifact.artifact_id,
                    episode_id=episode_id,
                    episode_mode=episode_mode,
                    source_chat_href=chat_origins.get(task.operation_id),
                    source_node_id=_source_node_id(store, project_id, task, episode_id),
                    authorized_by=task.authorized_by,
                    viewer_url=f"{artifact_url}/viewer" if projected.can_open else None,
                    view=projected.view,
                    available=projected.available,
                    can_open=projected.can_open,
                    can_download=projected.can_download,
                    download_url=f"{artifact_url}/download" if projected.can_download else None,
                    download_name=artifact.name,
                    can_delete=stored is not None
                    and store.artifact_delete_refusal(stored, holds) is None,
                )
            )
    # _validate_new_wrapup requires a concluding operation; finish_episode_report_ready
    # retains that wrap-up and forbids stopped endings. Captured reports therefore
    # satisfy _episode_report_viewer_response's availability prerequisites.
    for report in reports:
        origin = report_origins.get(report.episode_id)
        if origin is not None and origin.request.get("chat_id") in excluded_chats:
            continue
        stored_report = store.episode_report(report.episode_id)
        if stored_report is None:
            continue
        stored = stored_by_id.get(stored_report.artifact_id)
        if stored is not None and _temporary(store, stored):
            continue
        report_file = stored or store.artifact(stored_report.artifact_id)
        artifact_url = f"{base}/artifacts/{quote(stored_report.artifact_id, safe='')}"
        entries.append(
            SavedArtifactResponse(
                id=f"report:{report.report_id}",
                name=report.display_title or "Report",
                kind="report",
                view="html",
                available=True,
                can_open=True,
                can_download=True,
                download_url=f"{artifact_url}/download",
                download_name=report_file.source_name if report_file else None,
                created_at=report.created_at,
                artifact_id=stored_report.artifact_id,
                episode_id=report.episode_id,
                episode_mode=report.mode,
                source_chat_href=chat_origins.get(stored_report.artifact_id),
                source_node_id=_source_node_id(store, project_id, origin, report.episode_id),
                authorized_by=origin.authorized_by if origin else None,
                viewer_url=f"{artifact_url}/viewer",
                can_delete=stored is not None
                and store.artifact_delete_refusal(stored, holds) is None,
            )
        )
    represented = {entry.artifact_id for entry in entries if entry.artifact_id}
    represented.update(
        report.artifact_id
        for summary in reports
        if (report := store.episode_report(summary.episode_id)) is not None
    )
    for artifact in stored_artifacts:
        if artifact.artifact_id in represented or _temporary(store, artifact):
            continue
        view = artifact_view(artifact.media_type)
        artifact_url = f"{base}/artifacts/{quote(artifact.artifact_id, safe='')}"
        origin = (
            store.agent_task(artifact.origin_operation_id) if artifact.origin_operation_id else None
        )
        entries.append(
            SavedArtifactResponse(
                id=f"artifact:{artifact.artifact_id}",
                name=artifact.display_title or artifact.source_name,
                kind="artifact",
                created_at=artifact.created_at,
                artifact_id=artifact.artifact_id,
                operation_id=artifact.origin_operation_id,
                episode_id=artifact.episode_id,
                source_chat_href=chat_origins.get(artifact.artifact_id),
                source_node_id=_source_node_id(store, project_id, origin, artifact.episode_id),
                authorized_by=origin.authorized_by if origin else None,
                viewer_url=f"{artifact_url}/viewer" if view != "file" else None,
                view=view,
                available=True,
                can_download=True,
                download_url=f"{artifact_url}/download",
                download_name=artifact.source_name,
                can_open=view != "file",
                can_delete=store.artifact_delete_refusal(artifact, holds) is None,
            )
        )
    _name_artifact_branches(store, project_id, entries)
    return sorted(entries, key=lambda entry: (entry.created_at, entry.id), reverse=True)


def _name_artifact_branches(
    store: AppStore, project_id: str, entries: list[SavedArtifactResponse]
) -> None:
    """Name each entry's branch, and whether it is archived, from its producing task, else its episode.

    A worker spawned onto a fork shares its parent's episode but not its target.
    """
    names = store.branch_names(project_id)
    archived = {record.branch_id for record in store.graph_branches(project_id) if record.archived}
    for entry in entries:
        episode = store.episode(entry.episode_id) if entry.episode_id else None
        task = store.agent_task(entry.operation_id) if entry.operation_id else None
        if task is not None and task.project_id == project_id:
            target = task.graph_target
        elif episode is not None and episode.project_id == project_id:
            target = episode.graph_target
        else:
            continue
        if target.kind == "branch" and target.branch_id is not None:
            entry.graph_branch_id = target.branch_id
            entry.graph_branch_name = names.get(target.branch_id, target.branch_id[:8])
            entry.graph_branch_archived = target.branch_id in archived


class ArtifactMoved(Exception):
    """A folded report artifact id: the request is redirected to the artifact it now names."""

    def __init__(self, alias_id: str, artifact_id: str) -> None:
        super().__init__(alias_id)
        self.alias_id = alias_id
        self.artifact_id = artifact_id


def _stored_artifact(store: AppStore, project_id: str, artifact_id: str):
    artifact = store.artifact(artifact_id)
    if artifact is None and (merged := store.artifact_alias(artifact_id)) is not None:
        raise ArtifactMoved(artifact_id, merged)
    if artifact is None:
        status = store.artifact_import_status(artifact_id)
        if status is not None and status["project_id"] == project_id:
            raise HTTPException(
                status_code=410 if status["state"] in {"missing", "deleted"} else 409,
                detail=status["reason"] or "Artifact import is pending.",
            )
    if artifact is None or artifact.project_id != project_id:
        raise HTTPException(status_code=404, detail="Artifact not found")
    readable = store.readable_artifact(project_id, artifact_id)
    if readable is None:
        raise HTTPException(status_code=410, detail="Artifact expired")
    return readable


class ArtifactVersionEntry(BaseModel):
    version_id: str
    created_at: str


class ArtifactViewerState(BaseModel):
    artifact_id: str
    name: str
    media_type: ArtifactMediaType
    view: ArtifactView
    supplier: Literal["turn", "episode_ending"]
    current_version: str
    version_number: int
    versions: list[ArtifactVersionEntry]
    can_undo: bool
    live: Literal["live", "finished"] | None
    editing_operation_id: str | None
    edit_failure: str | None = None
    can_comment: bool
    comment_unavailable_reason: str | None
    fresh_session_required: bool
    thread_href: str | None
    viewer_url: str | None
    download_url: str
    download_name: str
    can_keep: bool
    can_delete: bool
    expires_at: str | None
    pin_branch_id: str | None
    pin_branch_name: str
    can_pin: bool
    pinned_branch_ids: list[str]


class RunArtifactEntry(BaseModel):
    artifact_id: str
    name: str
    download_name: str
    media_type: ArtifactMediaType
    view: ArtifactView
    supplier: Literal["turn", "episode_ending"]
    origin_operation_id: str | None
    worker_label: str | None
    created_at: str
    can_delete: bool = False


@router.get(
    "/api/projects/{project_id}/artifacts/{artifact_id}/state",
    response_model=ArtifactViewerState,
)
def stored_artifact_state(
    project_id: str,
    artifact_id: str,
    request: Request,
    *,
    identity_access: Annotated[IdentityAccess, Depends(get_identity_access)],
    catalog: Annotated[ProjectCatalog, Depends(get_catalog)],
    store: Annotated[AppStore, Depends(get_store)],
) -> ArtifactViewerState:
    with store.artifact_lock(artifact_id):
        artifact = _stored_artifact(store, project_id, artifact_id)
        versions = store.artifact_versions(artifact_id)
        current = next(v for v in versions if v.version_id == artifact.current_version)
        can_undo = bool(store._artifact_ancestors(current, versions))
    availability = ArtifactEditAvailability(False)
    origin = store.agent_task(artifact.origin_operation_id or "")
    if origin is None:
        availability = ArtifactEditAvailability(False, "The artifact's origin is unavailable.")
    else:
        try:
            service = get_graph_service(
                catalog, project_id, origin.graph_target.branch_id, initialize=False
            )
            availability = artifact_edit_availability(store, service, artifact)
        except (HTTPException, OSError, StateUnavailable, ValueError) as exc:
            reason = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
            availability = ArtifactEditAvailability(False, reason)
    editing = store.artifact_edit_operation_id(project_id, artifact_id)
    base = f"/api/projects/{quote(project_id, safe='')}/artifacts/{quote(artifact_id, safe='')}"
    live = None
    if artifact.live_data_allowed and current.live is not None and not current.live.invalid_reason:
        live = "finished" if current.live_snapshot else "live"
    try:
        offers = store.research_view_offers(artifact, identity_access.acting_user(request).user_id)
    except ResearchViewConflict as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from exc
    pin_branch = offers.pin_branch_id
    return ArtifactViewerState(
        pin_branch_id=pin_branch,
        pin_branch_name=store.branch_names(project_id).get(pin_branch, pin_branch[:8])
        if pin_branch
        else "main",
        can_pin=offers.can_pin,
        pinned_branch_ids=offers.pinned_branch_ids,
        artifact_id=artifact_id,
        name=artifact.display_title or artifact.source_name,
        media_type=artifact.media_type,
        view=artifact_view(artifact.media_type),
        supplier=artifact.supplier,
        current_version=current.version_id,
        version_number=versions.index(current) + 1,
        versions=[
            ArtifactVersionEntry(version_id=version.version_id, created_at=version.created_at)
            for version in versions
        ],
        can_undo=can_undo,
        live=live,
        editing_operation_id=editing,
        edit_failure=store.artifact_edit_failure(project_id, artifact_id),
        can_comment=availability.can_comment,
        comment_unavailable_reason=availability.comment_unavailable_reason,
        fresh_session_required=availability.fresh_session_required,
        thread_href=_artifact_source_hrefs(catalog, store, project_id, [artifact]).get(artifact_id),
        viewer_url=f"{base}/viewer" if artifact_view(artifact.media_type) != "file" else None,
        download_url=f"{base}/download",
        download_name=artifact.source_name,
        can_keep=_temporary(store, artifact),
        can_delete=store.artifact_delete_refusal(artifact, store.artifact_deletion_holds()) is None,
        expires_at=artifact.expires_at,
    )


@router.get(
    "/api/projects/{project_id}/episodes/{episode_id}/artifacts",
    response_model=list[RunArtifactEntry],
)
def run_artifacts(
    project_id: str,
    episode_id: str,
    *,
    store: Annotated[AppStore, Depends(get_store)],
) -> list[RunArtifactEntry]:
    episode = store.episode(episode_id)
    if episode is None or episode.project_id != project_id:
        raise HTTPException(status_code=404, detail="Episode not found")
    episode_ids = {episode_id}
    if episode.mode == "auto_research":
        episode_ids.update(
            child.child_episode_id
            for child in store.auto_research_child_experiments(episode_id)
            if child.project_id == project_id
        )
    now = store.now()
    own_report = store.episode_report(episode_id)
    report_ids = {
        report.artifact_id
        for member in episode_ids
        if (report := store.episode_report(member)) is not None
    }
    artifacts = [
        artifact
        for artifact in store.artifacts(project_id)
        if (artifact.episode_id in episode_ids or artifact.artifact_id in report_ids)
        and _unexpired(artifact, now)
    ]
    artifacts.sort(
        key=lambda artifact: (
            not (
                (own_report is not None and artifact.artifact_id == own_report.artifact_id)
                or (artifact.supplier == "episode_ending" and artifact.episode_id == episode_id)
            ),
            artifact.created_at,
            artifact.artifact_id,
        )
    )
    entries = []
    orchestrator_id = (
        episode_chain_records(store, episode)[0].episode_id
        if episode.mode == "auto_research"
        else None
    )
    with store.connection() as connection:
        works = {
            row["operation_id"]: row
            for row in connection.execute(
                "SELECT attempt.operation_id, route.worker_id, route.instruction "
                "FROM json_each(?) AS requested "
                "JOIN auto_research_child_work_attempts AS attempt ON attempt.operation_id=requested.value "
                "JOIN auto_research_child_work AS route ON route.worker_id=attempt.worker_id",
                (json.dumps([artifact.origin_operation_id for artifact in artifacts]),),
            )
        }
        actor_ids = [work["worker_id"] for work in works.values()]
        if orchestrator_id is not None:
            actor_ids.append(orchestrator_id)
        titles = chat_titles(connection, project_id, actor_ids)
    holds = store.artifact_deletion_holds()
    for artifact in artifacts:
        work = works.get(artifact.origin_operation_id)
        label = worker_label(work["instruction"]) if work else None
        actor_id = work["worker_id"] if work else None
        if actor_id is None and orchestrator_id and artifact.episode_id == episode_id:
            actor_id = orchestrator_id
            label = "Orchestrator"
        if actor_id is not None:
            label = titles.get(actor_id, label)
        entries.append(
            _run_artifact_entry(
                artifact, store.artifact_delete_refusal(artifact, holds) is None, label
            )
        )
    return entries


def _unexpired(artifact: Artifact, now: str) -> bool:
    return bool(artifact.kept_at or artifact.expires_at is None or artifact.expires_at > now)


def _run_artifact_entry(
    artifact: Artifact, can_delete: bool, label: str | None = None
) -> RunArtifactEntry:
    return RunArtifactEntry(
        artifact_id=artifact.artifact_id,
        name=artifact.display_title or artifact.source_name,
        download_name=artifact.source_name,
        media_type=artifact.media_type,
        view=artifact_view(artifact.media_type),
        supplier=artifact.supplier,
        origin_operation_id=artifact.origin_operation_id,
        worker_label=label,
        created_at=artifact.created_at,
        can_delete=can_delete,
    )


def _resolved_chat_id(store: AppStore, artifact: Artifact) -> object:
    try:
        return artifact_chat_id(*artifact_reply_origin(store, artifact))
    except AgentTaskAdmissionConflict:
        return None


@agent_router.get(
    "/api/agent-threads/{thread_id}/artifact-list", response_model=list[RunArtifactEntry]
)
def agent_artifacts(
    thread_id: str,
    request: Request,
    *,
    store: Annotated[AppStore, Depends(get_store)],
    identity_access: Annotated[IdentityAccess, Depends(get_identity_access)],
) -> list[RunArtifactEntry]:
    """The unexpired artifacts whose reply thread is this agent's conversation."""
    user_id = identity_access.acting_user(request).user_id
    agent = accessible_agent(store, thread_id, user_id)
    now = store.now()
    with store.connection() as connection:
        artifacts = [
            artifact
            for artifact in store.artifacts(agent.project_id or store.space_id)
            if _unexpired(artifact, now)
            and _resolved_chat_id(store, artifact) == thread_id
            and private_artifact_owner(connection, artifact) in {None, user_id}
        ]
    artifacts.sort(key=lambda artifact: (artifact.created_at, artifact.artifact_id), reverse=True)
    holds = store.artifact_deletion_holds()
    return [
        _run_artifact_entry(artifact, store.artifact_delete_refusal(artifact, holds) is None)
        for artifact in artifacts
    ]


@router.get("/api/projects/{project_id}/artifacts/{artifact_id}/content")
@router.head("/api/projects/{project_id}/artifacts/{artifact_id}/content")
def stored_artifact_content(
    project_id: str,
    artifact_id: str,
    request: Request,
    version_id: str | None = None,
    presentation: ViewerPresentation = "panel",
    theme: str | None = None,
    color_mode: str | None = None,
    *,
    store: Annotated[AppStore, Depends(get_store)],
) -> Response:
    artifact = _stored_artifact(store, project_id, artifact_id)
    inline = (
        InlineAppearance(artifact_theme(theme), artifact_color_mode(color_mode))
        if presentation == "inline"
        else None
    )
    try:
        data = store.read_artifact_bytes(artifact_id, version_id)
        document, media_type, csp = artifact_content(
            artifact.source_name,
            artifact.media_type,
            data,
            frame_addon=selection_frame_addon() if artifact.media_type == "text/html" else None,
            inline=inline,
        )
    except (OSError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=410, detail="Artifact unavailable") from exc
    return Response(
        b"" if request.method == "HEAD" else document,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": csp,
        },
    )


@router.get("/api/projects/{project_id}/artifacts/{artifact_id}/viewer")
@router.head("/api/projects/{project_id}/artifacts/{artifact_id}/viewer")
def stored_artifact_viewer(
    project_id: str,
    artifact_id: str,
    request: Request,
    presentation: ViewerPresentation = "panel",
    version_id: str | None = None,
    *,
    store: Annotated[AppStore, Depends(get_store)],
) -> Response:
    artifact = _stored_artifact(store, project_id, artifact_id)
    shown = version_id or artifact.current_version
    if shown not in {version.version_id for version in store.artifact_versions(artifact_id)}:
        raise HTTPException(status_code=404, detail="Artifact version not found")
    base = f"/api/projects/{quote(project_id, safe='')}/artifacts/{quote(artifact_id, safe='')}"
    descriptor = AgentArtifactDescriptor(
        artifact_id=artifact.artifact_id,
        name=artifact.source_name,
        media_type=artifact.media_type,
        kept_at=artifact.kept_at,
    )
    try:
        document, csp = artifact_viewer_document(
            descriptor,
            content_url=f"{base}/content?{urlencode({'version_id': shown})}",
            live_url=f"{base}/versions/{quote(shown, safe='')}/live",
            state="temporary" if _temporary(store, artifact) else "kept",
            presentation=presentation,
            selectable=artifact.media_type in COMMENT_MEDIA_TYPES["whole"],
            panel=comment_panel(
                {
                    "projectId": project_id,
                    "artifactId": artifact_id,
                    "mediaType": artifact.media_type,
                }
            )
            if supports_comments(artifact.media_type) and shown == artifact.current_version
            else None,
        )
    except ArtifactRendererUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Artifact has no viewer") from exc
    return Response(
        b"" if request.method == "HEAD" else document,
        media_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": csp,
        },
    )


@router.get("/api/projects/{project_id}/artifacts/{artifact_id}/versions/{version_id}/live")
def stored_artifact_live(
    project_id: str,
    artifact_id: str,
    version_id: str,
    *,
    head: str | None = None,
    catalog: Annotated[ProjectCatalog, Depends(get_catalog)],
    store: Annotated[AppStore, Depends(get_store)],
):
    from rcp.live_artifact_runtime import artifact_live_snapshot

    require_registered_project(catalog, project_id)
    _stored_artifact(store, project_id, artifact_id)
    try:
        snapshot = artifact_live_snapshot(store, catalog, artifact_id, version_id, head=head)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Artifact version not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, StateUnavailable) as exc:
        raise HTTPException(status_code=503, detail="Live data unavailable") from exc
    return Response(
        snapshot.model_dump_json(),
        media_type="application/json",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post(
    "/api/projects/{project_id}/artifacts/{artifact_id}/keep",
    dependencies=[Depends(require_project_write_admission)],
)
def keep_stored_artifact(
    project_id: str,
    artifact_id: str,
    request: Request,
    *,
    store: Annotated[AppStore, Depends(get_store)],
    identity_access: Annotated[IdentityAccess, Depends(get_identity_access)],
):
    # Keep needs no history snapshot; a named member is recorded on a closed
    # consolidation row, and an unnamed one keeps the artifact unrecorded.
    user = identity_access.acting_user(request)
    human = (
        AuthorizedHuman(
            space_id=store.space_id, user_id=user.user_id, display_name=user.display_name
        )
        if user.display_name and user.display_name.strip()
        else None
    )
    # Delete takes this lock too, so the check cannot go stale before Keep.
    with store.artifact_lock(artifact_id):
        _stored_artifact(store, project_id, artifact_id)
        return store.keep_artifact(artifact_id, resolved_by=human)


class ArtifactRenameBody(BaseModel):
    model_config = {"extra": "forbid"}

    display_title: str | None = None


@router.patch(
    "/api/projects/{project_id}/artifacts/{artifact_id}",
    dependencies=[Depends(require_project_write_admission)],
)
def rename_stored_artifact(
    project_id: str,
    artifact_id: str,
    body: ArtifactRenameBody,
    request: Request,
    *,
    store: Annotated[AppStore, Depends(get_store)],
    identity_access: Annotated[IdentityAccess, Depends(get_identity_access)],
):
    """Rename the display name only; the stored file and its path stay."""
    try:
        title = normalized_display_title(body.display_title)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    user_id = identity_access.acting_user(request).user_id
    with store.artifact_lock(artifact_id):
        artifact = _stored_artifact(store, project_id, artifact_id)
        with store.connection() as connection:
            if private_artifact_owner(connection, artifact) not in {None, user_id}:
                raise HTTPException(status_code=404, detail="Artifact not found")
        renamed = store.rename_artifact(artifact_id, title)
    return {
        "artifact_id": renamed.artifact_id,
        "name": renamed.display_title or renamed.source_name,
    }


@router.delete(
    "/api/projects/{project_id}/artifacts/{artifact_id}",
    status_code=204,
    dependencies=[Depends(require_project_write_admission)],
)
def delete_stored_artifact(
    project_id: str,
    artifact_id: str,
    *,
    store: Annotated[AppStore, Depends(get_store)],
) -> Response:
    """Any member may delete; repeating a delete of a removed artifact succeeds."""
    try:
        store.delete_artifact(project_id, artifact_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Artifact not found") from None
    except ArtifactDeleteRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return Response(status_code=204)


@router.get("/api/projects/{project_id}/artifacts/{artifact_id}/download")
@router.head("/api/projects/{project_id}/artifacts/{artifact_id}/download")
def download_stored_artifact(
    project_id: str,
    artifact_id: str,
    request: Request,
    *,
    store: Annotated[AppStore, Depends(get_store)],
) -> Response:
    artifact = _stored_artifact(store, project_id, artifact_id)
    try:
        data = store.read_artifact_bytes(artifact_id)
        if artifact.media_type == "text/html":
            data = html_download(data)
    except (OSError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=410, detail="Artifact unavailable") from exc
    return Response(
        b"" if request.method == "HEAD" else data,
        media_type=artifact.media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(artifact.source_name, safe='')}",
            "Content-Length": str(len(data)),
        },
    )


class ArtifactCommentBody(BaseModel):
    model_config = {"extra": "forbid"}

    thread_ids: list[str] = Field(min_length=1, max_length=ARTIFACT_CONTEXT_MAX_SELECTIONS)
    fresh_session: bool = False


@router.post(
    "/api/projects/{project_id}/artifacts/{artifact_id}/comments",
    status_code=202,
)
def comment_artifact(
    project_id: str,
    artifact_id: str,
    body: ArtifactCommentBody,
    request: Request,
    *,
    catalog: Annotated[ProjectCatalog, Depends(get_catalog)],
    store: Annotated[AppStore, Depends(get_store)],
    identity_access: Annotated[IdentityAccess, Depends(get_identity_access)],
    background_tasks: Annotated[BackgroundAgentTasks, Depends(get_background_tasks)],
    attachment_store: Annotated[ChatAttachmentStore, Depends(get_attachment_store)],
    idempotency_key: Annotated[UUID4, Header()],
) -> dict[str, object]:
    """Send or queue; a queued send drains only after the admission is released."""
    author = identity_access.require_patch_capable_identity(request)
    with project_write_admission(project_id, request):
        result = _send_artifact_comments(
            project_id,
            artifact_id,
            body,
            author,
            str(idempotency_key),
            catalog=catalog,
            store=store,
            background_tasks=background_tasks,
            attachment_store=attachment_store,
        )
    if result.get("queued"):
        request.app.state.reconcile_thread_handoffs()
    return result


def _send_artifact_comments(
    project_id: str,
    artifact_id: str,
    body: ArtifactCommentBody,
    author: AuthorizedHuman,
    key: str,
    *,
    catalog: ProjectCatalog,
    store: AppStore,
    background_tasks: BackgroundAgentTasks,
    attachment_store: ChatAttachmentStore,
) -> dict[str, object]:
    sent = artifact_thread_context(
        store, project_id, author.user_id, body.thread_ids, key, artifact_id=artifact_id
    )
    assert sent.context is not None
    message = sent.text
    context = sent.context.model_copy(update={"fresh_session": body.fresh_session})
    artifact = store.artifact(artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    origin = store.agent_task(artifact.origin_operation_id or "")
    if origin is None:
        raise HTTPException(status_code=409, detail="The artifact's origin is unavailable.")
    try:
        with store.client_request_admission(
            project_id,
            author.user_id,
            key,
            f"artifacts/{artifact_id}/comments",
            result_kind="operation",
        ) as existing:
            if existing is not None:
                record = store.agent_task(existing.operation_id or "")
                assert record is not None
                sent.require_replay_of(record)
            else:
                service = get_graph_service(
                    catalog, project_id, origin.graph_target.branch_id, write=True
                )
                turn = artifact_send_chat_turn(store, artifact, context, message)
                if turn is not None and sent.shown is not None:
                    turn[1]["sent_comments"] = sent.shown.model_dump(mode="json")
                chat_id = str(turn[1]["chat_id"]) if turn is not None else ""
                if turn is not None and (
                    store.agent_thread_queue_for_key(chat_id, key)
                    or agent_turn_busy(store, chat_id)
                ):
                    queued = queue_message(
                        store,
                        catalog,
                        attachment_store,
                        accessible_agent(store, chat_id, author.user_id),
                        project_id,
                        author.user_id,
                        QueuedMessageBody(comment_thread_ids=body.thread_ids),
                        key,
                    )
                    if queued.removed_at is not None or queued.refusal_reason is not None:
                        raise HTTPException(status_code=409, detail="This send was removed.")
                    return {
                        "queued": True,
                        "queue_id": queued.queue_id,
                        "operation_id": queued.operation_id,
                    }
                if turn is not None:
                    record = start_ordinary_task(
                        project_id,
                        turn[0],
                        turn[1],
                        catalog=catalog,
                        store=store,
                        attachment_store=attachment_store,
                        background_tasks=background_tasks,
                        authorized_by=author,
                        branch_id=origin.graph_target.branch_id,
                    )
                else:
                    admitted = admit_artifact_edit(
                        store,
                        service,
                        project_id,
                        RunRequest(message=message, artifact_context=context),
                    )
                    record = start_artifact_edit(
                        background_tasks, project_id, admitted, authorized_by=author
                    )
            store.mark_threads_sent(sent.rendered_through, record.operation_id, key, author.user_id)
            return record.model_dump(mode="json")
    except CommentError:
        raise
    except ClientRequestConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ArtifactFreshSessionRequired as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "fresh_session_required", "message": str(exc)},
        ) from exc
    except AgentTaskAdmissionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, StateUnavailable) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/api/projects/{project_id}/artifacts/{artifact_id}/undo",
    dependencies=[Depends(require_project_write_admission)],
)
def undo_artifact(
    project_id: str,
    artifact_id: str,
    *,
    store: Annotated[AppStore, Depends(get_store)],
):
    # Delete takes this lock too, so the check cannot go stale before Undo.
    with store.artifact_lock(artifact_id):
        artifact = store.artifact(artifact_id)
        if artifact is None or artifact.project_id != project_id:
            raise HTTPException(status_code=404, detail="Artifact not found")
        try:
            return store.undo_artifact(artifact_id).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
