from __future__ import annotations

import re
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from copy import copy
from pathlib import Path
from typing import Annotated, Literal, cast
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import UUID4, BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from rcp.agents.agent_owner import (
    RetryProfileOverrides,
    limit_resume_eligible,
    resolve_agent_task,
    task_retry_overrides,
    task_write_admission,
)
from rcp.api.chats import _artifact_comments, _sent_comments
from rcp.api.conditional_reads import conditional_json
from rcp.api.dependencies import (
    get_artifact_mutation_locks,
    get_attachment_store,
    get_background_tasks,
    get_catalog,
    get_experiment_admission,
    get_experiment_operation_lock,
    get_graph_service,
    get_identity_access,
    get_store,
    get_watcher_delivery,
    project_write_admission,
    require_agent_project_membership,
    require_project_membership,
    require_project_write_admission,
    require_registered_project,
)
from rcp.api.graph_changes import require_graph_edit_admission
from rcp.api.identity import IdentityAccess
from rcp.api.task_requests import _resolved_auto_research_request, _resolved_graph_request
from rcp.artifact_comments import (
    comment_panel,
    selection_frame_addon,
    supports_comments,
)
from rcp.artifact_theme import artifact_color_mode, artifact_theme
from rcp.artifact_views import (
    InlineAppearance,
    ViewerPresentation,
    artifact_content,
    artifact_viewer_document,
)
from rcp.artifacts import (
    AgentArtifactDescriptor,
    ArtifactView,
    artifact_view,
    classify_artifact_bytes,
    task_artifact_descriptor,
)
from rcp.artifacts import (
    artifact_id as scoped_artifact_id,
)
from rcp.attachments import ChatAttachmentStore
from rcp.background import AgentTaskRequest, BackgroundAgentTasks
from rcp.comments.models import COMMENT_MEDIA_TYPES
from rcp.comments.send import CommentSend, chat_turn_send, thread_send_text
from rcp.conversation_worktrees import conversation_worktree_recovery_admission
from rcp.core.models import AuthorizedHuman
from rcp.keyed_locks import ExperimentAdmission, KeyedLocks
from rcp.limits import ARTIFACT_CONTEXT_MAX_SELECTIONS, STEERING_MESSAGE_MAX_CHARS
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.projects import ProjectCatalog
from rcp.providers import provider_label, runtime_compacts_first
from rcp.report_reader import html_download
from rcp.runs.agent_thread_queue import queued_turn_operation_id
from rcp.runs.agent_threads import task_owner
from rcp.runs.auto_research import AutoResearchRunRequest
from rcp.runs.chat import (
    _logical_chat_turn_operation_id,
    artifact_omissions,
)
from rcp.runs.chat_admission import admit_fresh_chat_turn
from rcp.runs.pending_change import pending_change
from rcp.runs.session_artifacts import artifact_edit_outcomes
from rcp.runs.space_chat import SpaceThreadOwner
from rcp.runs.steering import (
    SteerDelivery,
    begin_chat_steer,
    chat_delivery,
    chat_steer_action_label,
    chat_steering_state,
    chat_steering_visible,
    finish_chat_steer,
    settle_steer_as_queued,
)
from rcp.runs.task_policy import load_stored_request, task_graph_capable
from rcp.runs.tasks.work_apply_again import apply_again_refusal, apply_work_graph_update_again
from rcp.runs.turn_attachments import claim_turn_attachments
from rcp.service import ChatMessage, ProjectService, QueuedTurn, RunRequest
from rcp.skill_registry import SkillSelection, official_registry
from rcp.storage import (
    AgentTaskAdmissionConflict,
    AgentTaskKind,
    AgentTaskReceiptRecord,
    AgentTaskRecord,
    AppStore,
)
from rcp.storage.agent_tasks import SESSION_TASK_KINDS
from rcp.storage.client_requests import ClientRequestConflict
from rcp.transport import StateUnavailable
from rcp.watchers import WatcherDelivery

router = APIRouter(dependencies=[Depends(require_project_membership)])
agent_router = APIRouter(dependencies=[Depends(require_agent_project_membership)])

CatalogDependency = Annotated[ProjectCatalog, Depends(get_catalog)]
IdentityDependency = Annotated[IdentityAccess, Depends(get_identity_access)]
StoreDependency = Annotated[AppStore, Depends(get_store)]
AttachmentStoreDependency = Annotated[ChatAttachmentStore, Depends(get_attachment_store)]
BackgroundTasksDependency = Annotated[BackgroundAgentTasks, Depends(get_background_tasks)]
ExperimentAdmissionDependency = Annotated[
    ExperimentAdmission,
    Depends(get_experiment_admission),
]
WatcherDeliveryDependency = Annotated[WatcherDelivery, Depends(get_watcher_delivery)]


ArtifactMutationLocksDependency = Annotated[KeyedLocks, Depends(get_artifact_mutation_locks)]


class RetryAgentTaskRequest(BaseModel):
    provider: str | None = None
    model: str | None = None
    reasoning: str | None = None
    fast: bool | None = None
    run_on: str | None = None


class SteerAgentTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: uuid.UUID
    attempt: int = Field(ge=1, strict=True)
    expected_turn_id: str = Field(min_length=1)
    message: str = Field(default="", max_length=STEERING_MESSAGE_MAX_CHARS)
    comment_thread_ids: list[str] = Field(
        default_factory=list, max_length=ARTIFACT_CONTEXT_MAX_SELECTIONS
    )

    @model_validator(mode="after")
    def require_message_or_threads(self) -> SteerAgentTaskRequest:
        if not self.message.strip() and not self.comment_thread_ids:
            raise ValueError("A steering message must not be blank.")
        return self


class TrackedFileLocation(BaseModel):
    turn_folder: str
    name: str


class AgentArtifactResponse(AgentArtifactDescriptor):
    """One stored descriptor plus backend-owned availability decisions."""

    display_name: str
    view: ArtifactView
    available: bool
    unavailable_reason: str | None
    can_open: bool
    can_download: bool
    can_keep: bool
    can_discuss: bool
    # The `turns/` folder holding the artifact's tracked file, named by its
    # supplier: a turn, or an episode for its report. A later turn's citation of
    # that path resolves to the card it published.
    turn_folder: str | None = None
    # A fork's source: the tracked file this turn edited, which its reply cites,
    # before the file moved and the edit was kept as this separate artifact.
    forked_from: TrackedFileLocation | None = None


def _agent_artifact_response(
    store: AppStore,
    record: AgentTaskRecord,
    descriptor: AgentArtifactDescriptor,
) -> AgentArtifactResponse:
    stored = store.artifact(descriptor.artifact_id)
    kept = stored is not None and stored.kept_at is not None
    if stored is not None:
        descriptor = descriptor.model_copy(update={"kept_at": stored.kept_at})
    available = stored is not None and (
        stored.expires_at is None
        or stored.expires_at > store.now()
        or descriptor.artifact_id
        in (store.protected_edit_artifact_ids() | store.legacy_artifact_import_ids())
    )
    unavailable_reason = (
        None
        if available
        else "Artifact bytes were not retained with this task history."
        if record.history_only
        else "Artifact bytes are no longer available."
    )
    if stored is None:
        status = store.artifact_import_status(descriptor.artifact_id)
        unavailable_reason = (
            status["reason"] if status and status["reason"] else "Artifact import is pending."
        )
    can_discuss = (
        available
        and record.kind != "space_chat"
        and supports_comments(descriptor.media_type)
        and isinstance(record.request.get("chat_id"), str)
        and not record.history_only
        and bool(record.native_session_id)
        and bool(record.stage_root)
    )
    return AgentArtifactResponse(
        **descriptor.model_dump(mode="python"),
        display_name=(stored.display_title or stored.source_name)
        if stored is not None
        else descriptor.name,
        available=available,
        unavailable_reason=unavailable_reason,
        view=artifact_view(descriptor.media_type),
        can_open=available and artifact_view(descriptor.media_type) != "file",
        can_download=available,
        can_keep=available and not kept and not record.history_only and record.kind != "space_chat",
        can_discuss=can_discuss,
        turn_folder=stored.supplier_id if stored is not None else None,
    )


def _agent_artifact_response_json(response: AgentArtifactResponse) -> dict[str, object]:
    return response.model_dump(mode="json")


def task_limit_reset(store: AppStore, record: AgentTaskRecord) -> dict[str, object] | None:
    if record.status != "failed":
        return None
    resets = store.agent_task_receipts_by_category(record.operation_id, "provider_terminal_error")
    reset = resets[-1] if resets else None
    if (
        reset is None
        or reset.payload.get("classification") != "session_limit"
        or not reset.payload.get("resets_at")
    ):
        return None
    stops = store.agent_task_receipts_by_category(record.operation_id, "limit_auto_resume_stopped")
    stopped = stops[-1] if stops else None
    member = store.space_user(record.authorized_by.user_id) if record.authorized_by else None
    reason = stopped.payload.get("reason") if stopped else None
    if stopped is None and not limit_resume_eligible(record):
        reason = "not_resumable"
    elif stopped is None and member is not None and not member.auto_resume_after_limits:
        reason = "switch_off"
    return {
        "resets_at": reset.payload.get("resets_at"),
        "estimated": reset.payload.get("estimated"),
        "state": "stopped" if stopped is not None or reason is not None else "waiting",
        "reason": reason,
    }


def _provider_limits(store: AppStore, record: AgentTaskRecord) -> dict[str, object] | None:
    provider = record.request.get("provider")
    if not isinstance(provider, str) or not provider or record.login_id is None:
        return None
    reading = store.provider_limit_reading(
        LoginKey(provider, record.stage_machine_id or BACKEND_MACHINE_ID, record.login_id)
    )
    if reading is None:
        return None
    return {**reading.model_dump(mode="json"), "provider_label": provider_label(provider)}


def _agent_task_response(
    store: AppStore,
    record: AgentTaskRecord,
    background_tasks: BackgroundAgentTasks,
    degradations: Mapping[str, str] | None = None,
    discoveries: Mapping[str, AgentTaskReceiptRecord] | None = None,
    chat_sessions: dict[tuple[str, str], str | None] | None = None,
    edit_outcomes: Mapping[str, list[AgentTaskReceiptRecord]] | None = None,
    session_resolutions: Mapping[str, AgentTaskReceiptRecord] | None = None,
    followup_question_ids: Mapping[str, str] | None = None,
    branchable: set[str] | None = None,
) -> dict[str, object]:
    response = record.model_dump(mode="json")
    if branchable is None:
        branchable = store.branchable_chat_turns([record.operation_id])
    response["can_branch"] = record.operation_id in branchable
    provider = record.request.get("provider")
    response["can_compact_first"] = bool(
        isinstance(provider, str)
        and record.runtime_id
        and runtime_compacts_first(provider, record.runtime_id)
    )
    response["limit_reset"] = task_limit_reset(store, record)
    response["provider_limits"] = _provider_limits(store, record)
    response["via_agent"] = store.via_agent(record.operation_id)
    if session_resolutions is None:
        session_resolutions = store.agent_task_session_resolutions([record.operation_id])
    resolution = session_resolutions.get(record.operation_id)
    response["chat_session_resolution"] = (
        {key: resolution.payload.get(key) for key in ("outcome", "reason_code")}
        if resolution is not None
        else None
    )
    consolidation = store.consolidation_run_for_operation(record.operation_id) is not None
    refused_worker = (
        record.can_retry
        and store.agent_task_has_receipt(record.operation_id, "codex_resume_refused")
        and (worker := store.auto_research_child_work_for_operation(record.operation_id))
        is not None
        and worker.current_operation_id == record.operation_id
        and worker.stop_requested_at is None
        and (episode := store.episode(worker.episode_id)) is not None
        and episode.status == "running"
        and episode.stop_requested_at is None
    )
    if consolidation or (
        (record.can_resume or record.can_retry)
        and store.episode_child_recovery_refusal(record) is not None
        and not refused_worker
    ):
        response.update(can_resume=False, can_retry=False)
    if refused_worker:
        response.update(can_resume=False, can_retry=True)
    if record.request.get("sent_comments") is not None and _sent_comments(store, record) is None:
        response["request"] = {**record.request, "sent_comments": None}
    if record.kind in {"node_chat", "project_chat"}:
        if record.request.get("trigger", "human") == "human":
            comments = _artifact_comments(store, record.request)
            response["artifact_comments"] = (
                comments.model_dump(mode="json") if comments is not None else None
            )
            if followup_question_ids is None:
                followup_question_ids = {
                    operation_id: question.question_id
                    for operation_id, question in store.questions_for_followups(
                        [record.operation_id]
                    ).items()
                }
            question_id = followup_question_ids.get(record.operation_id)
            if question_id is not None:
                # Task and transcript reads can straddle answer admission. Keep
                # a reconstructed prompt identifiable before its transcript refresh.
                response["question_id"] = question_id
        chat_id = record.request.get("chat_id")
        session_id = None
        if isinstance(chat_id, str):
            # A list shares one lookup per chat; a single task reads its own.
            cache = chat_sessions if chat_sessions is not None else {}
            key = (record.kind, chat_id)
            if key not in cache:
                cache[key] = _current_chat_session_id(store, record.project_id, *key)
            session_id = cache[key]
        response["current_chat_session_id"] = session_id
    steering = chat_steering_state(background_tasks, record)
    response.update(
        steer_visible=chat_steering_visible(store, record),
        can_steer=steering.can_steer,
        steer_action_label=chat_steer_action_label(record),
        steer_unavailable_reason=steering.reason,
        steer_turn_id=steering.turn_id,
        steer_revision=background_tasks.steer_revision(record.operation_id),
        # The provider ran without part of what the launch asked for. Exported
        # here so no surface has to read exit receipts to learn it.
        degradation=(degradations or {}).get(record.operation_id),
        can_apply_again=not consolidation and _can_apply_again(store, record),
    )
    pending = pending_change(store, record)
    response["pending_change"] = pending.model_dump(mode="json") if pending else None
    result = response.get("result")
    stored_artifacts = record.result.get("artifacts") if record.result else None
    if not isinstance(result, dict):
        return response
    receipt = (discoveries or {}).get(record.operation_id)
    if receipt is not None:
        result["artifact_omissions"] = artifact_omissions(receipt)
    edit = record.request.get("artifact_edit")
    edit = edit if isinstance(edit, dict) else {}
    operation_ids = _artifact_outcome_operation_ids([record])
    if edit_outcomes is None:
        edit_outcomes = store.agent_task_artifact_edit_outcomes(operation_ids)
    receipts = [
        receipt for operation_id in operation_ids for receipt in edit_outcomes.get(operation_id, [])
    ]
    outcomes = artifact_edit_outcomes(
        receipts,
        edit["artifact_id"] if isinstance(edit.get("artifact_id"), str) else None,
    )
    if outcomes:
        result["artifact_edit_outcomes"] = outcomes
    if record.history_only or consolidation:
        graph_update = result.get("graph_update")
        if isinstance(graph_update, dict):
            graph_update["repairable"] = False
        graph_updates = result.get("graph_updates")
        if isinstance(graph_updates, list):
            for update in graph_updates:
                if isinstance(update, dict):
                    update["repairable"] = False
    if not isinstance(stored_artifacts, list):
        return response
    # Where each published file and each fork's source lived, as settlement
    # recorded it: the reply cites that path after Delete or expiry removes the row.
    located: dict[str, dict[str, object]] = {}
    for receipt in receipts:
        payload = receipt.payload
        if "turn_folder" in payload:
            located[str(payload["artifact_id"])] = {"turn_folder": payload["turn_folder"]}
        if "forked_from" in payload:
            located[str(payload["separate_artifact_id"])] = {
                "forked_from": TrackedFileLocation.model_validate(payload["forked_from"])
            }
    projected: list[object] = []
    for raw in stored_artifacts:
        try:
            descriptor = AgentArtifactDescriptor.model_validate(raw)
        except (TypeError, ValueError):
            projected.append(raw)
            continue
        card = _agent_artifact_response(store, record, descriptor)
        if descriptor.artifact_id in located:
            card = card.model_copy(update=located[descriptor.artifact_id])
        projected.append(_agent_artifact_response_json(card))
    result["artifacts"] = projected
    return response


def _artifact_outcome_operation_ids(records: list[AgentTaskRecord]) -> list[str]:
    """Each turn's own receipts; an edit retry also shows its admitted edit's."""
    operation_ids: list[str] = []
    for record in records:
        edit = record.request.get("artifact_edit")
        if isinstance(edit, dict) and isinstance(edit.get("operation_id"), str):
            operation_ids.append(edit["operation_id"])
        operation_ids.append(record.operation_id)
    return list(dict.fromkeys(operation_ids))


def _current_chat_session_id(
    store: AppStore, project_id: str, kind: str, chat_id: str
) -> str | None:
    current = store.current_chat_session(project_id, kind, chat_id)
    return (
        current.native_session_id
        if current is not None and not current.history_only and current.stage_root
        else None
    )


def _can_apply_again(store: AppStore, record: AgentTaskRecord) -> bool:
    graph_update = record.result.get("graph_update") if record.result else None
    if not isinstance(graph_update, dict) or graph_update.get("status") != "unavailable":
        return False
    return apply_again_refusal(store, record) is None


def _reject_history_only_control(record: AgentTaskRecord) -> None:
    if record.history_only or record.kind in {"seed", "refresh"}:
        raise HTTPException(
            status_code=409,
            detail="This task is retained as history and cannot be controlled or continued.",
        )


def require_attachment_pair(attachment_set_id: str | None, client_id: str | None) -> None:
    if bool(attachment_set_id) != bool(client_id):
        raise ValueError(
            "Chat attachments require both attachment_set_id and attachment_client_id."
        )


@contextmanager
def released_unless_started(
    store: AppStore,
    attachment_store: ChatAttachmentStore,
    attachment_batch_id: str | None,
    operation_id: str,
) -> Iterator[None]:
    """A claimed batch returns to its pending set when starting records no task."""
    try:
        yield
    except BaseException:
        if attachment_batch_id is not None and store.agent_task(operation_id) is None:
            attachment_store.release(attachment_batch_id, operation_id)
        raise


def start_ordinary_task(
    project_id: str,
    kind: AgentTaskKind,
    body: dict[str, object],
    *,
    catalog: ProjectCatalog,
    store: AppStore,
    attachment_store: ChatAttachmentStore,
    background_tasks: BackgroundAgentTasks,
    authorized_by: AuthorizedHuman,
    branch_id: str | None,
) -> AgentTaskRecord:
    """Validate, admit, and start one task exactly as the task route does."""
    supersedes = body.get("supersedes") if kind in {"node_chat", "project_chat"} else None
    body = {key: value for key, value in body.items() if key != "supersedes"}
    thread = store.agent_thread(str(body.get("chat_id", "")))
    if thread is not None:
        if thread.user_id != authorized_by.user_id or thread.project_id != project_id:
            raise HTTPException(status_code=404, detail="Thread not found")
        if kind != "project_chat" or body.get("mode", "work") != "work":
            raise HTTPException(
                status_code=422,
                detail="Agent threads require project Work.",
            )
        body = {**body, "mode": "work", "chat_scope": "project"}
        from rcp.runs.agent_thread_commands import sent_thread_agent

        body = {**body, **sent_thread_agent(store, thread, body)}
    service = get_graph_service(catalog, project_id, branch_id, initialize=False, write=True)
    if branch_id is not None and kind not in {"node_chat", "project_chat"}:
        raise HTTPException(
            status_code=422,
            detail="Only ordinary conversations can target a graph branch here.",
        )
    chat_admission_lock = None
    try:
        if kind in {"node_chat", "project_chat"} and isinstance(body.get("chat_id"), str):
            # A branched chat's first turn forks with its source's profile; admission rechecks it.
            fork_profile = store.pending_chat_fork_profile(project_id, str(body["chat_id"]))
            if fork_profile is not None:
                body = {**body, **fork_profile, "session_id": None}
        with _task_preparation_service(service) as reader:
            request = _validated_task_request(reader, kind, body)
            if isinstance(request, RunRequest):
                request = _admit_artifact_context_request(
                    store,
                    reader,
                    project_id,
                    kind,
                    request,
                )
        if task_graph_capable(kind, request):
            require_graph_edit_admission(
                store, catalog.resolve_project_id(project_id), service.history.graph_target
            )

        if isinstance(request, RunRequest) and request.artifact_edit is not None:
            kind = "artifact_edit"
        if kind in {"node_chat", "project_chat"}:
            assert isinstance(request, RunRequest)
            assert request.chat_id is not None
            chat_admission_lock = admit_fresh_chat_turn(service, store, project_id, request)
            request = chat_admission_lock.__enter__()
        if supersedes is not None:
            assert isinstance(request, RunRequest)
            _require_superseded_discuss_turn(
                store, catalog.resolve_project_id(project_id), request, supersedes
            )
        operation_id = (
            request.artifact_edit.operation_id
            if isinstance(request, RunRequest) and request.artifact_edit is not None
            else str(uuid.uuid4())
        )
        claimed_batch: str | None = None
        if kind in {"node_chat", "project_chat"}:
            assert isinstance(request, RunRequest)
            require_attachment_pair(request.attachment_set_id, request.attachment_client_id)
            request, claimed_batch = claim_turn_attachments(
                store,
                catalog,
                attachment_store,
                project_id,
                request,
                operation_id=operation_id,
                viewer_id=authorized_by.user_id,
            )
        comment = (
            request.artifact_context
            if isinstance(request, RunRequest) and request.artifact_edit is None
            else None
        )
        # Expiry checks admitted comments under this lock, so the base must
        # stay readable until the task that protects it is recorded.
        with (
            released_unless_started(store, attachment_store, claimed_batch, operation_id),
            store.artifact_lock(comment.artifact_id) if comment is not None else nullcontext(),
        ):
            if comment is not None:
                try:
                    store.read_artifact_bytes(comment.artifact_id, comment.base_version)
                except (KeyError, OSError, ValueError) as exc:
                    raise AgentTaskAdmissionConflict(
                        "The selected artifact version is no longer available. "
                        "Send the comment again."
                    ) from exc
                # An Undo or another edit since admission makes the
                # comment's base stale; the human must select again.
                current = store.artifact(comment.artifact_id)
                if current is None or current.current_version != comment.base_version:
                    raise AgentTaskAdmissionConflict(
                        "This artifact changed to a new version after the parts "
                        "were selected. Select them again."
                    )
            if supersedes is not None:
                store.record_agent_task_receipt(
                    str(supersedes),
                    "transport_auto_retry_superseded",
                    {"reason": "sent again as an ordinary turn"},
                    tier="summary",
                )
            record = background_tasks.start(
                project_id,
                kind,
                request,
                operation_id=operation_id,
                authorized_by=authorized_by,
                graph_target=service.history.graph_target,
            )
    except AgentTaskAdmissionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ClientRequestConflict:
        raise
    except StateUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        if chat_admission_lock is not None:
            chat_admission_lock.__exit__(None, None, None)
    return record


def _discuss_chat_turn(task: AgentTaskRecord) -> bool:
    return (
        task.kind in {"node_chat", "project_chat"}
        and task.request.get("mode", "discuss") == "discuss"
        and task.request.get("artifact_edit") is None
    )


def _require_superseded_discuss_turn(
    store: AppStore, project_id: str, request: RunRequest, supersedes: object
) -> None:
    old = store.agent_task(supersedes) if isinstance(supersedes, str) else None
    if (
        old is None
        or old.project_id != project_id
        or not _discuss_chat_turn(old)
        or old.request.get("chat_id") != request.chat_id
        or old.status in {"queued", "running", "pausing", "paused"}
    ):
        raise ValueError("Only a settled Discuss turn of this chat can be sent again.")


@router.post(
    "/api/projects/{project_id}/tasks/{kind}",
    status_code=202,
    dependencies=[Depends(require_project_write_admission)],
)
def start_agent_task(
    project_id: str,
    kind: AgentTaskKind,
    body: dict[str, object],
    http_request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    attachment_store: AttachmentStoreDependency,
    background_tasks: BackgroundTasksDependency,
    idempotency_key: Annotated[UUID4 | None, Header()] = None,
    branch_id: str | None = None,
) -> dict[str, object]:
    if kind == "paper_coach":
        raise HTTPException(status_code=405, detail="Paper coaching is a Paper chat.")
    if kind in {"seed", "refresh"}:
        raise HTTPException(status_code=405, detail="Seed and Refresh runs are retired.")
    body = dict(body)
    body.pop("sent_comments", None)
    try:
        thread_ids = TypeAdapter(list[str]).validate_python(
            body.pop("comment_thread_ids", []), strict=True
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid comment thread ids.") from exc
    context = body.get("artifact_context")
    if isinstance(context, dict) and context.get("selections"):
        raise HTTPException(
            status_code=422, detail="Send saved comment threads instead of selections."
        )
    if thread_ids and kind not in {"node_chat", "project_chat"}:
        raise HTTPException(status_code=409, detail="Comment threads require a chat.")
    if body.get("references") and kind not in {"node_chat", "project_chat"}:
        raise HTTPException(status_code=422, detail="Project references require an ordinary chat.")
    if kind in {"auto_research", "branch_merge", "episode_report", "artifact_edit"}:
        raise HTTPException(
            status_code=405,
            detail="Use the project episode endpoint for Auto-research and branch merge.",
        )
    if kind in {"node_chat", "project_chat"}:
        if body.get("mode", "work") != "work":
            raise HTTPException(status_code=422, detail="Conversation turns are Work turns.")
        body = {**body, "mode": "work"}
    authorized_by = identity_access.require_patch_capable_identity(http_request)
    if idempotency_key is not None:
        project_id = catalog.resolve_project_id(project_id)
    sent: CommentSend | None = None
    if thread_ids:
        message = body.get("message", "")
        if not isinstance(message, str):
            raise HTTPException(status_code=422, detail="Invalid message.")
        key = str(idempotency_key) if idempotency_key is not None else ""
        sent = chat_turn_send(
            store,
            project_id,
            authorized_by.user_id,
            thread_ids,
            key,
            message=message,
            chat_id=str(body.get("chat_id") or ""),
            paper=body.get("focus") == "paper",
        )
        body["message"] = sent.text
        if sent.shown is not None:
            body["sent_comments"] = sent.shown.model_dump(mode="json")
        if sent.context is not None:
            body["artifact_context"] = sent.context.model_dump(mode="json")
    try:
        with store.client_request_admission(
            project_id,
            authorized_by.user_id,
            str(idempotency_key) if idempotency_key is not None else None,
            f"tasks/{kind}",
            result_kind="operation",
        ) as existing:
            if existing is not None:
                record = store.agent_task(existing.operation_id or "")
                assert record is not None
                if sent is not None:
                    sent.require_replay_of(record)
                    store.mark_threads_sent(
                        sent.rendered_through,
                        record.operation_id,
                        str(idempotency_key),
                        authorized_by.user_id,
                    )
                return _agent_task_response(store, record, background_tasks)
            record = start_ordinary_task(
                project_id,
                kind,
                body,
                catalog=catalog,
                store=store,
                attachment_store=attachment_store,
                background_tasks=background_tasks,
                authorized_by=authorized_by,
                branch_id=branch_id,
            )
            if sent is not None:
                store.mark_threads_sent(
                    sent.rendered_through,
                    record.operation_id,
                    str(idempotency_key),
                    authorized_by.user_id,
                )
            # A task admitted a moment ago has not run, so it can carry no note yet.
            return _agent_task_response(store, record, background_tasks)
    except ClientRequestConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/projects/{project_id}/client-requests/{key}")
def client_request(
    project_id: str,
    key: UUID4,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> dict[str, str]:
    member = identity_access.acting_user(request)
    record = store.client_request(catalog.resolve_project_id(project_id), str(key))
    if record is None or record.user_id != member.user_id:
        raise HTTPException(status_code=404, detail="Client request not found")
    if record.operation_id is not None:
        found = {"route": record.route, "operation_id": record.operation_id}
        # An Experiment start admits its first turn; Resume watches the whole episode.
        task = store.agent_task(record.operation_id)
        if task is not None and task.episode_id is not None:
            found["episode_id"] = task.episode_id
        return found
    assert record.episode_id is not None
    return {"route": record.route, "episode_id": record.episode_id}


@router.get("/api/projects/{project_id}/tasks")
def agent_tasks(
    project_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    background_tasks: BackgroundTasksDependency,
    branch_id: str | None = None,
) -> list[dict[str, object]]:
    require_registered_project(catalog, project_id)
    target = (
        get_graph_service(catalog, project_id, branch_id, initialize=False).history.graph_target
        if branch_id is not None
        else None
    )
    user = get_identity_access(request).acting_user(request)
    records = store.agent_tasks(project_id, graph_target=target, user_id=user.user_id)
    branchable = store.branchable_chat_turns([record.operation_id for record in records])
    degradations = store.agent_task_degradations([record.operation_id for record in records])
    discoveries = store.agent_task_artifact_discoveries([record.operation_id for record in records])
    edit_outcomes = store.agent_task_artifact_edit_outcomes(
        _artifact_outcome_operation_ids(records)
    )
    chat_sessions: dict[tuple[str, str], str | None] = {}
    session_resolutions = store.agent_task_session_resolutions(
        [record.operation_id for record in records]
    )
    followup_question_ids = {
        operation_id: question.question_id
        for operation_id, question in store.questions_for_followups(
            [
                record.operation_id
                for record in records
                if record.kind in {"node_chat", "project_chat"}
                and record.request.get("trigger", "human") == "human"
            ]
        ).items()
    }
    return [
        _without_turn_messages(
            _agent_task_response(
                store,
                record,
                background_tasks,
                degradations,
                discoveries,
                chat_sessions,
                edit_outcomes,
                session_resolutions,
                followup_question_ids,
                branchable,
            )
        )
        for record in records
    ]


def _without_turn_messages(response: dict[str, object]) -> dict[str, object]:
    """A settled turn's in-between messages travel only with its task detail."""

    status = response.get("agent_status")
    if isinstance(status, dict) and not response.get("active"):
        response["agent_status"] = {**status, "messages": []}
    return response


@router.get("/api/projects/{project_id}/tasks/{operation_id}")
@agent_router.get("/api/agent-threads/{thread_id}/tasks/{operation_id}")
def agent_task(
    operation_id: str,
    request: Request,
    *,
    project_id: str | None = None,
    thread_id: str | None = None,
    after_event: Annotated[int | None, Header(alias="X-RCP-After-Event", ge=0)] = None,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
) -> Response:
    """A task's detail; `X-RCP-After-Event` returns only newer events, and leaves out the
    receipts and contracts a running turn's poller already holds until it settles."""
    record = resolve_agent_task(
        store,
        operation_id,
        identity_access.acting_user(request).user_id,
        project_id=project_id,
        thread_id=thread_id,
    )
    detail = _agent_task_response(
        store,
        record,
        background_tasks,
        store.agent_task_degradations([operation_id]),
        store.agent_task_artifact_discoveries([operation_id]),
    )
    detail["events"] = [
        event.model_dump(mode="json")
        for event in store.agent_task_events(operation_id, after_event=after_event)
    ]
    if after_event is not None and not detail.get("settled"):
        return conditional_json(request, detail)
    detail["debug_receipts"] = [
        receipt.model_dump(mode="json") for receipt in store.agent_task_receipts(operation_id)
    ]
    detail["contracts"] = [
        contract.model_dump(mode="json") for contract in store.agent_task_contracts(operation_id)
    ]
    return conditional_json(request, detail)


@router.post("/api/projects/{project_id}/tasks/{operation_id}/steer")
@agent_router.post("/api/agent-threads/{thread_id}/tasks/{operation_id}/steer")
def steer_agent_task(
    operation_id: str,
    body: SteerAgentTaskRequest,
    http_request: Request,
    *,
    project_id: str | None = None,
    thread_id: str | None = None,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
    attachment_store: AttachmentStoreDependency,
) -> ChatMessage:
    author = identity_access.require_patch_capable_identity(http_request)
    record = resolve_agent_task(
        store,
        operation_id,
        identity_access.acting_user(http_request).user_id,
        project_id=project_id,
        thread_id=thread_id,
    )
    project_id = record.project_id
    sent = (
        thread_send_text(
            store,
            project_id,
            author.user_id,
            body.comment_thread_ids,
            str(body.message_id),
            message=body.message,
            chat_id=str(record.request.get("chat_id") or ""),
            paper=record.request.get("focus") == "paper",
        )
        if body.comment_thread_ids
        else None
    )
    service = task_owner(store, record, catalog=catalog)
    try:
        with chat_delivery(str(record.request.get("chat_id") or "")) as place:
            with task_write_admission(record, http_request):
                delivery = begin_chat_steer(
                    service,
                    background_tasks,
                    record,
                    place,
                    message_id=str(body.message_id),
                    attempt=body.attempt,
                    expected_turn_id=body.expected_turn_id,
                    text=sent.text if sent is not None else body.message,
                    sent_comments=sent.shown if sent is not None else None,
                )
            message = finish_chat_steer(service, background_tasks, record, delivery)
            if message.steering is not None and message.steering.status == "refused":
                message = _queue_undelivered_steer(
                    service,
                    background_tasks,
                    record,
                    delivery,
                    message,
                    body,
                    http_request,
                    store=store,
                    catalog=catalog,
                    attachment_store=attachment_store,
                    user_id=author.user_id,
                    sent_at=place.sent_at,
                )
        if message.queued:
            http_request.app.state.reconcile_thread_handoffs()
        if (
            sent is not None
            and message.steering is not None
            and message.steering.status not in {"refused", "queued"}
        ):
            store.mark_threads_sent(
                sent.rendered_through, operation_id, str(body.message_id), author.user_id
            )
        return _with_queued_turn(store, record, message)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, StateUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _queue_undelivered_steer(
    service: ProjectService | SpaceThreadOwner,
    background_tasks: BackgroundAgentTasks,
    record: AgentTaskRecord,
    delivery: SteerDelivery,
    message: ChatMessage,
    body: SteerAgentTaskRequest,
    http_request: Request,
    *,
    store: AppStore,
    catalog: ProjectCatalog,
    attachment_store: ChatAttachmentStore,
    user_id: str,
    sent_at: str,
) -> ChatMessage:
    """A steer the live turn cannot take waits in the chat's order for a turn that can."""
    from rcp.api.agent_threads import QueuedMessageBody, queue_message

    thread = store.agent(str(record.request.get("chat_id") or ""))
    if thread is None:
        return message
    try:
        with (
            project_write_admission(thread.project_id, http_request)
            if thread.project_id
            else nullcontext(store.space_id)
        ) as project_id:
            queue_message(
                store,
                catalog,
                attachment_store,
                thread,
                project_id,
                user_id,
                QueuedMessageBody(
                    message=body.message,
                    comment_thread_ids=list(body.comment_thread_ids),
                    sent=True,
                ),
                str(body.message_id),
                sent_at=sent_at,
            )
    except HTTPException:
        return message
    return settle_steer_as_queued(service, background_tasks, record, delivery)


def _with_queued_turn(
    store: AppStore, record: AgentTaskRecord, message: ChatMessage
) -> ChatMessage:
    """Name the queue row a queued steer waits in, on a replay as on the first answer."""
    if not message.queued:
        return message
    row = store.agent_thread_queue_for_key(
        str(record.request.get("chat_id") or ""), message.message_id
    )
    if row is None:
        return message
    queued = QueuedTurn(queue_id=row.queue_id, turn_id=queued_turn_operation_id(row.queue_id))
    return message.model_copy(update={"queued_turn": queued})


@router.get("/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/content")
@router.head("/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/content")
def content_agent_artifact(
    project_id: str,
    operation_id: str,
    artifact_id: str,
    request: Request,
    version_id: str | None = None,
    presentation: ViewerPresentation = "panel",
    theme: str | None = None,
    color_mode: str | None = None,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> Response:
    if project_id != store.space_id:
        require_registered_project(catalog, project_id)
    descriptor, data = _load_agent_artifact(
        store,
        project_id,
        operation_id,
        artifact_id,
        "open",
    )
    inline = (
        InlineAppearance(artifact_theme(theme), artifact_color_mode(color_mode))
        if presentation == "inline"
        else None
    )
    try:
        if version_id is not None:
            data = store.read_artifact_bytes(artifact_id, version_id)
        document, media_type, csp = artifact_content(
            descriptor.name,
            descriptor.media_type,
            data,
            frame_addon=selection_frame_addon() if descriptor.media_type == "text/html" else None,
            inline=inline,
        )
    except (OSError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=410, detail="Preview unavailable") from exc
    return Response(
        b"" if request.method == "HEAD" else document,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": csp,
        },
    )


@router.get("/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/preview")
@router.head("/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/preview")
def preview_agent_artifact(
    project_id: str,
    operation_id: str,
    artifact_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> Response:
    """Keep the old desktop route on the unified shell after source updates."""

    # Retained clients also used this URL as the src for small inline images.
    # A browser image request is distinguishable from a viewer navigation by
    # its Accept header, so keep that bounded compatibility without restoring
    # the old raw-preview entrance for ordinary navigation.
    record = store.agent_task(operation_id)
    image_request = (
        record is not None
        and record.project_id == project_id
        and artifact_view(_agent_artifact_descriptor(record, artifact_id).media_type) == "image"
    )
    if image_request and "image/" in request.headers.get("accept", "").casefold():
        return content_agent_artifact(
            project_id,
            operation_id,
            artifact_id,
            request,
            catalog=catalog,
            store=store,
        )
    return _artifact_viewer_response(
        project_id,
        operation_id,
        artifact_id,
        catalog=catalog,
        store=store,
        head=request.method == "HEAD",
    )


@router.get("/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/download")
@router.head("/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/download")
def download_agent_artifact(
    project_id: str,
    operation_id: str,
    artifact_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> Response:
    if project_id != store.space_id:
        require_registered_project(catalog, project_id)
    descriptor, data = _load_agent_artifact(
        store,
        project_id,
        operation_id,
        artifact_id,
        "download",
    )
    if descriptor.media_type == "text/html":
        try:
            data = html_download(data)
        except ValueError as exc:
            raise HTTPException(status_code=410, detail="Artifact unavailable") from exc
    suffix = Path(descriptor.name).suffix.casefold()
    fallback = f"artifact{suffix}" if re.fullmatch(r"\.[a-z0-9]{1,16}", suffix) else "artifact"
    disposition = (
        f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(descriptor.name, safe='')}"
    )
    return Response(
        b"" if request.method == "HEAD" else data,
        media_type=descriptor.media_type,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": disposition,
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/viewer")
def view_agent_artifact(
    project_id: str,
    operation_id: str,
    artifact_id: str,
    presentation: ViewerPresentation = "panel",
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> Response:
    return _artifact_viewer_response(
        project_id,
        operation_id,
        artifact_id,
        catalog=catalog,
        store=store,
        presentation=presentation,
    )


def _artifact_viewer_response(
    project_id: str,
    operation_id: str,
    artifact_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    head: bool = False,
    presentation: ViewerPresentation = "panel",
    version_id: str | None = None,
) -> Response:
    if project_id != store.space_id:
        require_registered_project(catalog, project_id)
    descriptor, _ = _load_agent_artifact(
        store,
        project_id,
        operation_id,
        artifact_id,
        "open",
    )
    content_url = (
        f"/api/projects/{quote(project_id, safe='')}/tasks/{quote(operation_id, safe='')}"
        f"/artifacts/{quote(artifact_id, safe='')}/content"
    )
    if project_id == store.space_id:
        record = store.agent_task(operation_id)
        assert record is not None
        thread_id = str(record.request["chat_id"])
        content_url = (
            f"/api/agent-threads/{quote(thread_id, safe='')}/tasks/{quote(operation_id, safe='')}"
            f"/artifacts/{quote(artifact_id, safe='')}/content"
        )
    panel = (
        comment_panel(
            {"projectId": project_id, "artifactId": artifact_id, "mediaType": descriptor.media_type}
        )
        if project_id != store.space_id and supports_comments(descriptor.media_type)
        else None
    )
    version_id = _retained_artifact_version(store, artifact_id, version_id)
    content_url += "?" + urlencode({"version_id": version_id})
    live_url = None
    if project_id != store.space_id:
        live_url = (
            f"/api/projects/{quote(project_id, safe='')}/artifacts/{quote(artifact_id, safe='')}"
            f"/versions/{quote(version_id, safe='')}/live"
        )
    document, csp = artifact_viewer_document(
        descriptor,
        content_url=content_url,
        state="kept" if descriptor.is_kept() else "temporary",
        panel=panel,
        live_url=live_url,
        presentation=presentation,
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


def _retained_artifact_version(store: AppStore, artifact_id: str, version_id: str | None) -> str:
    """Capture a retained version before composing a viewer's content and live URLs."""
    with store.artifact_lock(artifact_id):
        artifact = store.artifact(artifact_id)
        if artifact is None:
            raise HTTPException(status_code=410, detail="Preview unavailable")
        version_id = version_id or artifact.current_version
        if not any(
            version.version_id == version_id for version in store.artifact_versions(artifact_id)
        ):
            raise HTTPException(status_code=410, detail="Preview unavailable")
        return version_id


@router.post(
    "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/keep",
    dependencies=[Depends(require_project_write_admission)],
)
def keep_agent_artifact(
    project_id: str,
    operation_id: str,
    artifact_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    artifact_mutation_locks: ArtifactMutationLocksDependency,
) -> dict[str, object]:
    require_registered_project(catalog, project_id)
    with artifact_mutation_locks(_artifact_mutation_key(project_id, operation_id, artifact_id)):
        descriptor, data = _load_agent_artifact(
            store,
            project_id,
            operation_id,
            artifact_id,
            "keep",
        )
        try:
            # Under Delete's lock, so a Delete cannot land between the two and
            # leave a kept binding on an artifact that no longer exists.
            with store.artifact_lock(artifact_id):
                stored = store.keep_artifact(artifact_id)
                assert stored.kept_at is not None
                kept = store.mark_agent_artifact_kept(
                    operation_id,
                    artifact_id,
                    kept_at=stored.kept_at,
                )
        except (FileNotFoundError, OSError, StateUnavailable, ValueError) as exc:
            raise HTTPException(status_code=503, detail="Artifact Keep unavailable") from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Artifact not found") from exc
    updated = store.agent_task(operation_id)
    assert updated is not None
    return _agent_artifact_response_json(_agent_artifact_response(store, updated, kept))


@router.post("/api/projects/{project_id}/tasks/{operation_id}/pause", status_code=202)
@agent_router.post("/api/agent-threads/{thread_id}/tasks/{operation_id}/pause", status_code=202)
def pause_agent_task(
    operation_id: str,
    request: Request,
    *,
    project_id: str | None = None,
    thread_id: str | None = None,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
) -> dict[str, object]:
    record = resolve_agent_task(
        store,
        operation_id,
        identity_access.acting_user(request).user_id,
        project_id=project_id,
        thread_id=thread_id,
    )
    return pause_task_as(record, background_tasks).model_dump(mode="json")


def pause_task_as(
    record: AgentTaskRecord, background_tasks: BackgroundAgentTasks
) -> AgentTaskRecord:
    """Pause one visible running turn, as Pause does; raises the HTTP refusal."""

    _reject_history_only_control(record)
    try:
        return background_tasks.pause(record.operation_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/projects/{project_id}/tasks/{operation_id}/resume", status_code=202)
@agent_router.post("/api/agent-threads/{thread_id}/tasks/{operation_id}/resume", status_code=202)
def resume_agent_task(
    operation_id: str,
    request: Request,
    *,
    project_id: str | None = None,
    thread_id: str | None = None,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
    experiment_admission: ExperimentAdmissionDependency,
    idempotency_key: Annotated[UUID4 | None, Header()] = None,
) -> dict[str, object]:
    previous = resolve_agent_task(
        store,
        operation_id,
        identity_access.acting_user(request).user_id,
        project_id=project_id,
        thread_id=thread_id,
    )
    project_id = previous.project_id
    _reject_history_only_control(previous)
    if previous.kind == "branch_merge":
        raise HTTPException(
            status_code=409,
            detail="Dispatch a new Merge to main task from the episode detail.",
        )
    authorized_by = identity_access.require_patch_capable_identity(request)
    try:
        with (
            task_write_admission(previous, request),
            store.client_request_admission(
                project_id,
                authorized_by.user_id,
                str(idempotency_key) if idempotency_key is not None else None,
                f"tasks/{operation_id}/resume",
            ) as existing,
        ):
            if existing is not None:
                record = store.agent_task(existing.operation_id or "")
                assert record is not None
                return record.model_dump(mode="json")
            return resume_task_as(
                previous,
                authorized_by,
                catalog=catalog,
                background_tasks=background_tasks,
                experiment_admission=experiment_admission,
            ).model_dump(mode="json")
    except ClientRequestConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def resume_task_as(
    previous: AgentTaskRecord,
    authorized_by: AuthorizedHuman,
    *,
    catalog: ProjectCatalog,
    background_tasks: BackgroundAgentTasks,
    experiment_admission: ExperimentAdmission,
) -> AgentTaskRecord:
    """Resume one paused turn in its saved session, as Resume does; raises the HTTP refusal.

    The caller holds the owner's write admission.
    """

    try:
        return resume_task(
            previous,
            authorized_by,
            catalog=catalog,
            background_tasks=background_tasks,
            experiment_admission=experiment_admission,
        )
    except (OSError, StateUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def resume_task(
    previous: AgentTaskRecord,
    authorized_by: AuthorizedHuman,
    *,
    catalog: ProjectCatalog,
    background_tasks: BackgroundAgentTasks,
    experiment_admission: ExperimentAdmission,
    limit_auto_resume: bool = False,
) -> AgentTaskRecord:
    store = background_tasks.store
    owner = task_owner(store, previous, catalog=catalog)
    skills = _admit_stored_request(owner, previous.kind, previous.request, experiment_admission)
    with _chat_recovery_admission(owner, store, previous):
        return background_tasks.resume(
            previous.operation_id,
            skills=skills,
            authorized_by=authorized_by,
            limit_auto_resume=limit_auto_resume,
        )


def retry_task_as(
    previous: AgentTaskRecord,
    authorized_by: AuthorizedHuman,
    overrides: RetryProfileOverrides,
    *,
    catalog: ProjectCatalog,
    background_tasks: BackgroundAgentTasks,
    experiment_admission: ExperimentAdmission,
) -> AgentTaskRecord:
    """Retry one stopped turn under its stored request, as Retry does; raises the HTTP refusal.

    The caller holds the owner's write admission.
    """

    store = background_tasks.store
    operation_id = previous.operation_id
    owner = task_owner(store, previous, catalog=catalog)
    try:
        if previous.kind == "auto_research":
            candidate = load_stored_request(
                AutoResearchRunRequest,
                {**previous.request, **overrides},
                operation_id=operation_id,
            )
        else:
            candidate = load_stored_request(
                RunRequest,
                {**previous.request, **overrides, "session_id": None},
                operation_id=operation_id,
            )
        skills = _admit_stored_request(
            owner, previous.kind, candidate.model_dump(mode="json"), experiment_admission
        )
        if previous.kind == "auto_research":
            return background_tasks.retry_auto_research(
                operation_id,
                service=cast(ProjectService, owner),
                skills=skills,
                **overrides,
            )
        assert isinstance(candidate, RunRequest)
        with _chat_recovery_admission(owner, store, previous, candidate):
            return background_tasks.retry(
                operation_id,
                skills=skills,
                authorized_by=authorized_by,
                **overrides,
            )
    except (OSError, StateUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _admit_stored_request(
    owner: ProjectService | SpaceThreadOwner,
    kind: AgentTaskKind,
    body: dict[str, object],
    experiment_admission: ExperimentAdmission,
) -> SkillSelection | None:
    """Run the stored-request checks every Retry and Resume shares, through the task's owner."""
    if isinstance(owner, SpaceThreadOwner):
        return owner.validate_stored_request(body)[1]
    with _task_preparation_service(owner) as reader:
        experiment_admission.require_current(reader, body)
        return _validate_stored_task_request(reader, kind, body)[1]


@router.post(
    "/api/projects/{project_id}/tasks/{operation_id}/repair-graph-update",
    status_code=202,
    dependencies=[Depends(require_project_write_admission)],
)
def repair_agent_task_graph_update(
    project_id: str,
    operation_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
    experiment_admission: ExperimentAdmissionDependency,
) -> dict[str, object]:
    previous = store.agent_task(operation_id)
    if previous is None or previous.project_id != project_id or not previous.visible:
        raise HTTPException(status_code=404, detail="Agent task not found")
    _reject_history_only_control(previous)
    if previous.kind == "branch_merge":
        raise HTTPException(
            status_code=409,
            detail="Dispatch a new Merge to main task from the episode detail.",
        )
    authorized_by = (
        identity_access.require_patch_capable_identity(request)
        if task_graph_capable(previous.kind, previous.request)
        else None
    )
    service = cast(ProjectService, task_owner(store, previous, catalog=catalog))
    try:
        experiment_admission.require_current(service, previous.request)
        with _chat_recovery_admission(service, store, previous):
            return background_tasks.repair_graph_update(
                operation_id,
                authorized_by=authorized_by,
            ).model_dump(mode="json")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Agent task not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/api/projects/{project_id}/tasks/{operation_id}/apply-graph-update-again",
    dependencies=[Depends(require_project_write_admission)],
)
def apply_agent_task_graph_update_again(
    project_id: str,
    operation_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
    watcher_delivery: WatcherDeliveryDependency,
) -> dict[str, object]:
    """Re-apply a Work turn's retained Patch after canonical state was unreachable."""

    previous = store.agent_task(operation_id)
    if previous is None or previous.project_id != project_id or not previous.visible:
        raise HTTPException(status_code=404, detail="Agent task not found")
    _reject_history_only_control(previous)
    if not task_graph_capable(previous.kind, previous.request):
        raise HTTPException(status_code=409, detail="This task cannot change the graph.")
    authorized_by = identity_access.require_patch_capable_identity(request)
    service = cast(ProjectService, task_owner(store, previous, catalog=catalog))
    target = service.history.graph_target
    require_graph_edit_admission(store, catalog.resolve_project_id(project_id), target)
    try:
        record = apply_work_graph_update_again(
            service,
            store,
            operation_id,
            authorized_by=authorized_by,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Agent task not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    graph_update = record.result.get("graph_update") if record.result else None
    if isinstance(graph_update, dict) and graph_update.get("status") == "applied":
        watcher_delivery.evaluate_graph_wake_boundary(
            catalog.resolve_project_id(project_id),
            None,
            source="Apply again",
            graph_target=target,
        )
    return _agent_task_response(store, record, background_tasks)


@router.post("/api/projects/{project_id}/tasks/{operation_id}/retry", status_code=202)
@agent_router.post("/api/agent-threads/{thread_id}/tasks/{operation_id}/retry", status_code=202)
def retry_agent_task(
    operation_id: str,
    request: Request,
    body: RetryAgentTaskRequest | None = None,
    *,
    project_id: str | None = None,
    thread_id: str | None = None,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    background_tasks: BackgroundTasksDependency,
    experiment_admission: ExperimentAdmissionDependency,
    idempotency_key: Annotated[UUID4 | None, Header()] = None,
) -> dict[str, object]:
    previous = resolve_agent_task(
        store,
        operation_id,
        identity_access.acting_user(request).user_id,
        project_id=project_id,
        thread_id=thread_id,
    )
    project_id = previous.project_id
    _reject_history_only_control(previous)
    if previous.kind == "branch_merge":
        raise HTTPException(
            status_code=409,
            detail="Dispatch a new Merge to main task from the episode detail.",
        )
    if _discuss_chat_turn(previous):
        raise HTTPException(status_code=409, detail="Send it again as an ordinary turn.")
    authorized_by = identity_access.require_patch_capable_identity(request)
    try:
        with (
            task_write_admission(previous, request),
            store.client_request_admission(
                project_id,
                authorized_by.user_id,
                str(idempotency_key) if idempotency_key is not None else None,
                f"tasks/{operation_id}/retry",
            ) as existing,
        ):
            if existing is not None:
                record = store.agent_task(existing.operation_id or "")
                assert record is not None
                return record.model_dump(mode="json")
            if previous.episode_id is None and (
                successor := store.agent_task_continuation(operation_id)
            ):
                return successor.model_dump(mode="json")
            return retry_task_as(
                previous,
                authorized_by,
                task_retry_overrides(
                    previous,
                    cast(RetryProfileOverrides, body.model_dump(exclude_none=True))
                    if body is not None
                    else {},
                    store,
                ),
                catalog=catalog,
                background_tasks=background_tasks,
                experiment_admission=experiment_admission,
            ).model_dump(mode="json")
    except ClientRequestConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@contextmanager
def _task_preparation_service(service: ProjectService) -> Iterator[ProjectService]:
    """Resolve one remote request from a pinned generation; execution keeps its owner."""
    if not service.history.workspace.remote:
        yield service
        return
    with service.history.read_view() as history:
        reader = copy(service)
        reader.history = history
        yield reader


def _chat_recovery_admission(
    service: ProjectService | SpaceThreadOwner,
    store: AppStore,
    previous: AgentTaskRecord,
    candidate: RunRequest | None = None,
):
    if previous.kind not in {"node_chat", "project_chat"}:
        return nullcontext()
    request = candidate or load_stored_request(
        RunRequest, previous.request, operation_id=previous.operation_id
    )
    assert isinstance(request, RunRequest)
    if request.artifact_edit is not None and request.artifact_edit.origin_bound:
        return nullcontext()
    return conversation_worktree_recovery_admission(
        cast(ProjectService, service), store, previous.project_id, request
    )


def _artifact_mutation_key(project_id: str, operation_id: str, artifact_id: str) -> str:
    return f"artifact:{project_id}:{operation_id}:{artifact_id}"


def _load_agent_artifact(
    store: AppStore,
    project_id: str,
    operation_id: str,
    artifact_id: str,
    action: Literal["open", "download", "keep"],
) -> tuple[AgentArtifactResponse, bytes]:
    """Resolve an attachment through its persisted task and RCP-owned bytes."""
    try:
        projected, data = _read_agent_artifact_bytes(
            store,
            project_id,
            operation_id,
            artifact_id,
            action,
        )
        if (
            projected.media_type != "application/octet-stream"
            and classify_artifact_bytes(projected.name, data) != projected.media_type
        ):
            raise ValueError("artifact media type changed")
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=410, detail="Preview unavailable") from exc
    except StateUnavailable as exc:
        raise HTTPException(status_code=503, detail="Preview unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=410, detail="Preview unavailable") from exc
    return projected, data


def _read_agent_artifact_bytes(
    store: AppStore,
    project_id: str,
    operation_id: str,
    artifact_id: str,
    action: Literal["open", "download", "keep"],
) -> tuple[AgentArtifactResponse, bytes]:
    """Read bounded source bytes without applying viewer-specific media validation."""
    record = store.agent_task(operation_id)
    # A turn lists the earlier artifacts it published a version of, which their origin
    # turns' scopes own. Its other outputs, and a separate artifact, share its own scope.
    edit = record.request.get("artifact_edit") if record is not None else None
    edited = (isinstance(edit, dict) and edit.get("artifact_id") == artifact_id) or (
        record is not None
        and any(
            receipt.payload.get("artifact_id") == artifact_id
            and receipt.payload.get("status") == "published"
            for receipts in store.agent_task_artifact_edit_outcomes(
                _artifact_outcome_operation_ids([record])
            ).values()
            for receipt in receipts
        )
    )
    if (
        record is None
        or record.project_id != project_id
        or not (
            record.kind in SESSION_TASK_KINDS
            or (record.kind == "artifact_edit" and isinstance(edit, dict))
        )
    ):
        raise HTTPException(status_code=404, detail="Agent task not found")
    descriptor = _agent_artifact_descriptor(record, artifact_id)
    projected = _agent_artifact_response(store, record, descriptor)
    allowed = {
        "open": projected.can_open,
        "download": projected.can_download,
        "keep": projected.can_keep,
    }[action]
    if action == "open" and projected.view == "file":
        raise HTTPException(status_code=404, detail="Artifact has no viewer")
    if not allowed:
        raise HTTPException(
            status_code=410 if action in {"open", "download"} else 409,
            detail=projected.unavailable_reason or f"Artifact {action} unavailable",
        )
    # Mirrors the turn's staging: a revoking edit's folder is its own operation. An
    # older edit binding staged its copy under a fixed scope, even across a Retry,
    # whose own outputs still use the turn's scope.
    legacy_scope = edit.get("staged_scope_id") if isinstance(edit, dict) else None
    if (
        not edited
        and not (
            isinstance(legacy_scope, str)
            and scoped_artifact_id(legacy_scope, descriptor.name) == descriptor.artifact_id
        )
        and scoped_artifact_id(
            record.operation_id
            if record.kind == "artifact_edit"
            else _logical_chat_turn_operation_id(store, record.operation_id),
            descriptor.name,
        )
        != descriptor.artifact_id
    ):
        raise ValueError("artifact descriptor does not match its task scope")
    stored = store.artifact(artifact_id)
    if stored is None or stored.project_id != project_id:
        raise FileNotFoundError(descriptor.name)
    data = store.read_artifact_bytes(artifact_id)
    return projected, data


def _agent_artifact_descriptor(
    record: AgentTaskRecord,
    artifact_id: str,
) -> AgentArtifactDescriptor:
    descriptor = task_artifact_descriptor(record.result, artifact_id)
    if descriptor is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return descriptor


def _admit_artifact_context_request(
    store: AppStore,
    service: ProjectService,
    project_id: str,
    kind: AgentTaskKind,
    request: RunRequest,
) -> RunRequest:
    if request.artifact_context is None:
        return request
    if kind not in {"node_chat", "project_chat"}:
        raise ValueError("Artifact comments require a conversation or artifact comment route.")
    from rcp.runs.artifact_edit_admission import admit_chat_artifact_comment

    admitted = admit_chat_artifact_comment(store, service, project_id, request)
    if admitted.artifact_edit is not None:
        return admitted
    # A composer comment is an ordinary turn, resolved like one.
    return _resolved_graph_request(service, kind, admitted)


def _validated_task_request(
    service: ProjectService,
    kind: AgentTaskKind,
    body: dict[str, object],
) -> AgentTaskRequest:
    if "graph_target" in body or "branch_id" in body:
        raise ValueError("Select the graph target with the branch_id route parameter.")
    if body.get("references") and kind not in {"node_chat", "project_chat"}:
        raise ValueError("Project references require an ordinary chat.")
    client_request = dict(body)
    # Claimed batches and descriptors are server-owned for every composer.
    client_request.pop("attachments", None)
    client_request.pop("attachment_batch_id", None)

    # Resolved compute metadata is a server-owned admission snapshot. A client
    # may echo or forge this field, but it never participates in resolution.
    client_request.pop("artifact_edit", None)
    client_request.pop("resolved_compute_context", None)
    client_request.pop("worktree_integration_target", None)
    for field in (
        "fork_session_id",
        "fork_source_cwd",
        "fork_source_machine_id",
        "fork_source_operation_id",
    ):
        client_request.pop(field, None)
    request = RunRequest.model_validate(client_request).model_copy(
        update={
            "trigger": "human",
            "patch_kind": "work",
            "control_node_id": None,
            "control_revision": None,
            "control_episode_id": None,
            "control_invocation": None,
            "control_invocation_ceiling": None,
            "charge_turn": True,
            "control_decision_bundle": [],
            "control_completion_criteria": [],
            "watcher_ids": [],
            "check_in_watcher_ids": [],
        }
    )
    chat_scope: Literal["node", "project"] = "node" if kind == "node_chat" else "project"
    request = request.model_copy(
        update={
            "chat_scope": chat_scope,
            "node_id": request.node_id if chat_scope == "node" else None,
            "session_id": None,
        }
    )
    # Artifact comments are a turn's text by themselves; admission writes them in.
    commented = request.artifact_context is not None and request.artifact_context.selections
    if not request.chat_id or not (commented or (request.message and request.message.strip())):
        raise ValueError("Chat requires a chat_id and message")
    if chat_scope == "node":
        if not request.node_id:
            raise ValueError("Node chat requires a node_id")
        if request.node_id not in service.history.state().nodes:
            raise HTTPException(status_code=404, detail="Node not found")
    try:
        uuid.UUID(request.chat_id)
    except ValueError as exc:
        raise ValueError("chat_id must be a UUID") from exc
    # An artifact comment is classified first: an Experiment or orchestrator
    # artifact runs on its origin's profile, so a composer pick must not refuse it.
    if request.artifact_context is not None:
        return request
    return _resolved_graph_request(service, kind, request)


def _validate_stored_task_request(
    service: ProjectService,
    kind: AgentTaskKind,
    body: dict[str, object],
) -> tuple[AgentTaskRequest, SkillSelection | None]:
    """Resolve one stored request and its refreshed package selection together."""

    if kind == "auto_research":
        auto_research_request = AutoResearchRunRequest.model_validate(body)
        resolved_auto_research = _resolved_auto_research_request(
            service,
            auto_research_request,
        )
        return resolved_auto_research, service.resolve_skill_selection(
            cast(RunRequest, resolved_auto_research)
        )
    if kind == "paper_coach":
        raise ValueError("A retired Paper coach turn cannot run again.")
    if kind in {"seed", "refresh"}:
        raise ValueError("A retired Seed or Refresh run cannot run again.")
    request = RunRequest.model_validate(body)
    if request.artifact_edit is not None and request.artifact_edit.origin_bound:
        selection = service.resolve_skill_selection(request)
        official_registry().validate_invocations(
            selection,
            workflow_ids=request.invoked_workflow_ids,
            skill_ids=request.invoked_skill_ids,
        )
        return request, selection
    resolved_run = _resolved_graph_request(
        service,
        kind,
        request,
    )
    return resolved_run, service.resolve_skill_selection(resolved_run)


__all__ = [
    "RetryAgentTaskRequest",
    "agent_task",
    "agent_tasks",
    "content_agent_artifact",
    "download_agent_artifact",
    "pause_agent_task",
    "preview_agent_artifact",
    "repair_agent_task_graph_update",
    "resume_agent_task",
    "retry_agent_task",
    "router",
    "start_agent_task",
    "view_agent_artifact",
]


@router.post(
    "/api/projects/{project_id}/tasks/{operation_id}/limit-resume/decline", status_code=202
)
@agent_router.post(
    "/api/agent-threads/{thread_id}/tasks/{operation_id}/limit-resume/decline", status_code=202
)
def decline_limit_resume(
    operation_id: str,
    request: Request,
    *,
    project_id: str | None = None,
    thread_id: str | None = None,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> dict[str, bool]:
    member = identity_access.acting_user(request)
    task = resolve_agent_task(
        store, operation_id, member.user_id, project_id=project_id, thread_id=thread_id
    )
    if task.authorized_by is None or task.authorized_by.user_id != member.user_id:
        raise HTTPException(status_code=403, detail="Only the authorizing member may decline.")
    with get_experiment_operation_lock(request)(task.project_id):
        if store.agent_task_has_continuation(operation_id):
            raise HTTPException(status_code=409, detail="This turn already has a continuation.")
        if task_limit_reset(store, task) is None:
            raise HTTPException(
                status_code=409, detail="This turn is not waiting for a usage limit."
            )
        if limit_resume_eligible(task) and not store.agent_task_has_receipt(
            operation_id, "limit_auto_resume_stopped"
        ):
            store.record_agent_task_receipt(
                operation_id, "limit_auto_resume_stopped", {"reason": "declined"}
            )
    return {"ok": True}
