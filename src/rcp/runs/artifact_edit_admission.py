"""Resolve an artifact edit from durable origin facts, never the open view."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rcp.artifact_comments import supports_comments
from rcp.artifacts import task_artifact_descriptor
from rcp.comments.models import COMMENT_MEDIA_TYPES
from rcp.machine_cards import BACKEND_MACHINE_ID, host_of
from rcp.providers import profile_for
from rcp.runs.provider_login import ProviderSignedOut
from rcp.runs.session_master import SESSION_MASTER_ROLE, session_master_label
from rcp.service import (
    ArtifactContextRequest,
    ArtifactEditAdmission,
    ProjectService,
    RunRequest,
)
from rcp.storage import AgentTaskAdmissionConflict, AgentTaskRecord, AppStore, Artifact
from rcp.storage.agent_threads import AgentThreadRecord, space_thread_task
from rcp.storage.artifact_replies import artifact_chat_id, artifact_reply_origin
from rcp.storage.request_compat import persisted_request_roundtrips
from rcp.transport import RemoteRunStage


class ArtifactFreshSessionRequired(AgentTaskAdmissionConflict):
    """The origin can only be edited with an explicitly requested new session."""


@dataclass(frozen=True)
class ArtifactEditAvailability:
    can_comment: bool
    comment_unavailable_reason: str | None = None
    # Send where the chat takes no human turns resumes the origin's session.
    fresh_session_required: bool = False


def artifact_edit_availability(
    store: AppStore, service: ProjectService, artifact: Artifact
) -> ArtifactEditAvailability:
    """Read durable availability hints; POST proves stage, bytes, and master integrity.

    A comment that is an ordinary chat turn needs only readable context and a chat
    that takes human turns; the origin's master and session gate only the origin edit.
    """
    try:
        origin, reply_episode_id = artifact_reply_origin(store, artifact)
        if not supports_comments(artifact.media_type):
            raise ValueError("The artifact type does not support editing.")
        if origin.graph_target != service.history.graph_target:
            raise ValueError("The artifact belongs to another graph target.")
    except (KeyError, OSError, ValueError) as exc:
        return ArtifactEditAvailability(False, str(exc))
    chat_id = artifact_chat_id(origin, reply_episode_id)
    if (
        isinstance(chat_id, str)
        and chat_id
        and store.child_human_turn_refusal(artifact.project_id, chat_id) is None
    ):
        expired = (
            artifact.expires_at is not None
            and artifact.expires_at <= store.now()
            and artifact.artifact_id not in store.protected_edit_artifact_ids()
        )
        reason = "The artifact has expired." if expired else None
        return ArtifactEditAvailability(reason is None, reason)
    provider_fresh = _origin_keeps_tools(origin)
    fresh = False
    try:
        if not provider_fresh:
            try:
                _origin_master(store, artifact.project_id, origin, verify=False)
            except ArtifactFreshSessionRequired:
                fresh = True
        now = store.now()
        edit_reason = store.session_launch_unavailable_reason(
            AgentTaskRecord(
                operation_id=str(uuid.uuid4()),
                project_id=artifact.project_id,
                kind="artifact_edit",
                status="queued",
                status_message="Checking artifact edit availability.",
                created_at=now,
                updated_at=now,
                request={"provider": origin.request.get("provider")},
                native_session_id=None if fresh or provider_fresh else origin.native_session_id,
                stage_machine_id=None if fresh or provider_fresh else origin.stage_machine_id,
                stage_root=None if fresh or provider_fresh else origin.stage_root,
            )
        )
    except (KeyError, OSError, ValueError) as exc:
        return ArtifactEditAvailability(False, str(exc), fresh or provider_fresh)
    return ArtifactEditAvailability(edit_reason is None, edit_reason, fresh or provider_fresh)


def _origin_keeps_tools(origin: AgentTaskRecord) -> bool:
    provider = origin.request.get("provider")
    return isinstance(provider, str) and profile_for(provider).resume_keeps_tools


def _require_master_owner(owner: AgentTaskRecord | None) -> None:
    """The task that recorded a session's master is that master's owner.

    Only a chat or orchestrator master admits the revoking edit; the master's
    prose is never parsed for authority.
    """

    if owner is not None and owner.kind in {"auto_research", "node_chat", "project_chat"}:
        return
    raise ArtifactFreshSessionRequired(
        "The artifact's session holds no master that can admit an edit. "
        "Edit in a new session explicitly."
    )


def _origin_master(store: AppStore, project_id: str, origin: AgentTaskRecord, *, verify: bool):
    """Require resumable origin facts; availability skips SSH and content hashing."""
    stage_root = origin.stage_root
    available = not origin.history_only and bool(origin.native_session_id and stage_root)
    if available and stage_root:
        if origin.stage_machine_id and origin.stage_machine_id != BACKEND_MACHINE_ID:
            if verify:
                remote = RemoteRunStage(host_of(store, origin.stage_machine_id))
                available = remote.directory_exists(stage_root) is True
        else:
            stage = Path(stage_root)
            available = stage.is_absolute() and stage.is_dir() and not stage.is_symlink()
    if not available:
        raise ArtifactFreshSessionRequired(
            "The artifact's native session or stage is unavailable. Edit in a new session explicitly."
        )
    found = store.latest_session_master(project_id, origin.native_session_id)
    content = None if found is None else store.agent_task_contract(found[0], SESSION_MASTER_ROLE)
    if found is None or content is None:
        raise ArtifactFreshSessionRequired(
            "The artifact's recorded master is unavailable. Edit in a new session explicitly."
        )
    if verify and hashlib.sha256(content.encode()).hexdigest() != found[1]:
        raise AgentTaskAdmissionConflict("The artifact's recorded master is corrupt.")
    _require_master_owner(store.agent_task(found[0]))
    return found, content


def admit_space_artifact_comment(
    store: AppStore, thread: AgentThreadRecord, context: ArtifactContextRequest, text: str
) -> tuple[ArtifactContextRequest, str]:
    """Admit comments on an artifact one of this Space thread's own turns produced."""
    if context.source != "task":
        raise ValueError("A Space comment names a turn's artifact.")
    task = space_thread_task(store, thread, context.operation_id)
    if task is None:
        raise ValueError("Agent task not found")
    descriptor = task_artifact_descriptor(task.result, context.artifact_id)
    if descriptor is None:
        raise ValueError("Artifact not found")
    if not supports_comments(descriptor.media_type):
        raise ValueError("The artifact type does not support comments.")
    if any(
        descriptor.media_type not in COMMENT_MEDIA_TYPES[selection.kind]
        for selection in context.selections
    ):
        raise ValueError("This anchor is not supported by the artifact media type.")
    artifact = store.artifact(context.artifact_id)
    if artifact is None:
        raise ValueError("The artifact is unavailable.")
    context = context.model_copy(
        update={"base_version": _edit_version(store, artifact, context), "fresh_session": False}
    )
    return context, artifact_comment_message(text, context)


def artifact_comment_message(message: str | None, context: ArtifactContextRequest) -> str:
    """The human's turn text: any free text, then each anchored comment by its number.

    The prompt's artifact item anchors the same numbers, so every route that comments
    on an artifact (viewer or chat) reaches the agent in one shape.
    """
    if any(not selection.comment.strip() for selection in context.selections):
        raise ValueError("Every artifact comment needs text.")
    composed = "\n\n".join(
        part
        for part in [
            (message or "").strip(),
            *(
                f"Comment {index}: {selection.comment.strip()}"
                for index, selection in enumerate(context.selections, 1)
            ),
        ]
        if part
    )
    if not composed:
        raise ValueError("The artifact comment is empty.")
    return composed


def _checked_artifact(
    store: AppStore, service: ProjectService, project_id: str, context: ArtifactContextRequest
) -> tuple[Artifact, AgentTaskRecord, str | None]:
    artifact = store.artifact(context.artifact_id)
    if artifact is None or artifact.project_id != project_id:
        raise ValueError("The artifact is unavailable.")
    if (
        artifact.expires_at is not None
        and artifact.expires_at <= store.now()
        and (artifact.artifact_id not in store.protected_edit_artifact_ids())
    ):
        raise AgentTaskAdmissionConflict("The artifact has expired.")
    if not supports_comments(artifact.media_type):
        raise ValueError("The artifact type does not support editing.")
    origin, reply_episode_id = artifact_reply_origin(store, artifact)
    if origin.graph_target != service.history.graph_target:
        raise ValueError("The artifact belongs to another graph target.")
    # A later turn's card carries the artifact when that turn published a version of it.
    if context.operation_id not in {
        artifact.origin_operation_id,
        origin.operation_id,
    } and (store.artifact_operation_version(artifact.artifact_id, context.operation_id) is None):
        raise ValueError("The artifact does not belong to this origin task.")
    if context.source == "episode_report" and context.episode_id != artifact.episode_id:
        raise ValueError("The report belongs to another episode.")
    if any(
        artifact.media_type not in COMMENT_MEDIA_TYPES[selection.kind]
        for selection in context.selections
    ):
        raise ValueError("This anchor is not supported by the artifact media type.")
    return artifact, origin, reply_episode_id


def _edit_version(store: AppStore, artifact: Artifact, context: ArtifactContextRequest) -> str:
    with store.artifact_lock(artifact.artifact_id):
        current = store.artifact(artifact.artifact_id)
        if current is None:
            raise ValueError("The artifact is unavailable.")  # Deleted since it was checked.
        if context.base_version is not None and context.base_version != current.current_version:
            raise ValueError(
                "This artifact changed to a new version after the parts were selected. "
                "Select them again."
            )
        store.read_artifact_bytes(artifact.artifact_id)
        return current.current_version


def admit_chat_artifact_comment(
    store: AppStore, service: ProjectService, project_id: str, request: RunRequest
) -> RunRequest:
    """A comment in its artifact's chat is an ordinary turn of that chat.

    Only its text and the version it was drawn on are fixed here; session artifact
    tracking restores that version and publishes the change, as for any tracked file.
    """
    context = request.artifact_context
    assert context is not None
    artifact, origin, reply_episode_id = _checked_artifact(store, service, project_id, context)
    if not request.chat_id or artifact_chat_id(origin, reply_episode_id) != request.chat_id:
        raise ValueError("The artifact belongs to another chat.")
    # A read-only Auto-research child or running orchestrator chat composes only
    # comments, which keep the origin-bound scratch edit the viewer uses. Any
    # other chat, Experiment chats included, takes an ordinary human turn.
    if store.child_human_turn_refusal(project_id, request.chat_id) is not None:
        if request.references:
            raise ValueError("Project references require an ordinary chat.")
        return admit_artifact_edit(store, service, project_id, request)
    comment = context.model_copy(
        update={"base_version": _edit_version(store, artifact, context), "fresh_session": False}
    )
    return request.model_copy(
        update={
            "artifact_context": comment,
            "message": artifact_comment_message(request.message, context),
        }
    )


def artifact_turn_chat(
    store: AppStore, artifact: Artifact
) -> tuple[AgentTaskRecord, str | None, str] | None:
    """The artifact's chat when it takes human turns now, with its origin task."""
    origin, reply_episode_id = artifact_reply_origin(store, artifact)
    chat_id = artifact_chat_id(origin, reply_episode_id)
    if not isinstance(chat_id, str) or not chat_id:
        return None
    if store.child_human_turn_refusal(artifact.project_id, chat_id) is not None:
        return None
    return origin, reply_episode_id, chat_id


def artifact_send_chat_turn(
    store: AppStore, artifact: Artifact, context: ArtifactContextRequest, message: str
) -> tuple[Literal["node_chat", "project_chat"], dict[str, object]] | None:
    """The viewer's Send as an ordinary Work turn in the artifact's chat.

    Returns the task kind and the body a composer would post, or None when the
    origin's chat takes no human turns now (a running orchestrator or a read-only
    Auto-research child), which keeps the origin-bound edit. An ended chain's
    orchestrator thread is its root's project chat. The turn runs on the chat's
    latest profile, as the composer would.
    """
    chat = artifact_turn_chat(store, artifact)
    if chat is None:
        return None
    origin, reply_episode_id, chat_id = chat
    kind: Literal["node_chat", "project_chat"] = (
        "project_chat"
        if reply_episode_id is not None or origin.request.get("chat_scope") == "project"
        else "node_chat"
    )
    latest = store.current_chat_session(artifact.project_id, kind, chat_id) or origin
    body: dict[str, object] = {
        "message": message,
        "mode": "work",
        "chat_id": chat_id,
        "node_id": None if reply_episode_id is not None else origin.request.get("node_id"),
        "artifact_context": context.model_dump(mode="json"),
    }
    for key in ("provider", "model", "reasoning", "run_on"):
        body[key] = latest.request.get(key)
    return kind, body


def admit_artifact_edit(
    store: AppStore, service: ProjectService, project_id: str, request: RunRequest
) -> RunRequest:
    context = request.artifact_context
    assert context is not None
    if context.fresh_session:
        exact = request.model_copy(
            update={"artifact_context": context.model_copy(update={"fresh_session": False})}
        )
        try:
            return admit_artifact_edit(store, service, project_id, exact)
        except ArtifactFreshSessionRequired:
            pass
    artifact, origin, reply_episode_id = _checked_artifact(store, service, project_id, context)
    provider_fresh = _origin_keeps_tools(origin)
    fresh = context.fresh_session or provider_fresh
    found, content = None, None
    if not fresh:
        found, content = _origin_master(store, project_id, origin, verify=True)
    operation_id = str(uuid.uuid4())
    base_version = _edit_version(store, artifact, context)
    edit = ArtifactEditAdmission(
        artifact_id=artifact.artifact_id,
        base_version=base_version,
        source_name=artifact.source_name,
        media_type=artifact.media_type,
        operation_id=operation_id,
        origin_operation_id=origin.operation_id,
        launch_kind="revoking",
        master_operation_id=found[0] if found else None,
        master_sha256=found[1] if found else None,
        master_path=session_master_label("artifact-master", content) if content else None,
        stage_machine_id=origin.stage_machine_id if not fresh else None,
        stage_root=origin.stage_root if not fresh else None,
        reply_episode_id=reply_episode_id,
        episode_id=artifact.episode_id or origin.episode_id,
        fresh_session=fresh,
    )
    updates = {
        "message": artifact_comment_message(request.message, context),
        "artifact_edit": edit,
        "mode": "discuss",
        "patch_kind": "work",
        "trigger": "human",
        "control_episode_id": None,
        "control_node_id": None,
        "session_id": None if fresh else origin.native_session_id,
        "chat_id": origin.request.get("chat_id") if reply_episode_id is None else None,
        "chat_scope": origin.request.get("chat_scope", "node"),
        "node_id": origin.request.get("node_id") if reply_episode_id is None else None,
        "workflow_ids": None,
        "skill_ids": None,
        "resolved_skill_packages": None,
        "invoked_provider_skill_names": [],
        "resolved_provider_skills": [],
    }
    for key in ("provider", "model", "reasoning", "run_on"):
        updates[key] = origin.request.get(key)
    if fresh:
        updates.update(fork_session_id=None, fork_source_machine_id=None, fork_source_cwd=None)
    admitted = RunRequest.model_validate({**request.model_dump(mode="python"), **updates})
    if not provider_fresh and (
        fresh or not admitted.provider or not admitted.reasoning or not admitted.run_on
    ):
        if not fresh:
            raise AgentTaskAdmissionConflict("The artifact's execution profile is unavailable.")
        profile = service.resolve_agent_profile(
            "project_chat" if admitted.chat_scope == "project" else "node_chat",
            provider=request.provider,
            model=request.model,
            reasoning=request.reasoning,
            fast=request.fast,
            run_on=request.run_on,
        )
        admitted = admitted.model_copy(
            update={
                "provider": profile.provider,
                "model": profile.model,
                "reasoning": profile.reasoning,
                "fast": profile.fast,
                "run_on": service.manifest.base_machine,
            }
        )
    if provider_fresh and not admitted.run_on:
        admitted = admitted.model_copy(update={"run_on": service.manifest.base_machine})
    resolved = service.resolve_skill_request(admitted)
    assert isinstance(resolved, RunRequest)
    return resolved


def refused_artifact_edit_request(request: RunRequest) -> RunRequest:
    """Rebuild the admitted file-only edit without the refused native binding."""
    edit = request.artifact_edit
    assert edit is not None
    return request.model_copy(
        update={
            "session_id": None,
            "fork_session_id": None,
            "fork_source_machine_id": None,
            "fork_source_cwd": None,
            "artifact_edit": edit.model_copy(
                update={
                    "fresh_session": True,
                    "stage_machine_id": None,
                    "stage_root": None,
                    "master_operation_id": None,
                    "master_sha256": None,
                    "master_path": None,
                }
            ),
        }
    )


def start_artifact_edit(
    tasks,
    project_id,
    request,
    *,
    authorized_by,
    parent=None,
    continuation="fresh",
    limit_auto_resume=False,
):
    """Reserve an edit without going through operational episode admission."""
    edit = request.artifact_edit
    if edit is None or request.mode != "discuss":
        raise ValueError("An artifact edit requires its admitted Discuss binding.")
    tasks._require_startup_effects_open("artifact edit admission")
    origin = tasks.store.agent_task(edit.origin_operation_id)
    if origin is None:
        raise ValueError("The artifact origin is unavailable.")
    login_wait = None
    try:
        tasks.admit_provider_task(
            project_id,
            request,
            machine_id=edit.stage_machine_id if edit.stage_root else None,
            graph_target=origin.graph_target,
            authorized_by=authorized_by,
            automatic=limit_auto_resume,
        )
    except ProviderSignedOut as exc:
        if parent is None or limit_auto_resume:
            raise
        login_wait = str(exc)
    kind = (
        "artifact_edit"
        if edit.launch_kind == "revoking"
        else ("project_chat" if request.chat_scope == "project" else "node_chat")
    )
    now = tasks.store.now()
    record = AgentTaskRecord(
        operation_id=str(uuid.uuid4()) if parent else edit.operation_id,
        project_id=project_id,
        graph_target=origin.graph_target,
        kind=kind,
        status="queued",
        status_message=login_wait or "Editing artifact.",
        request=request.model_dump(mode="json"),
        created_at=now,
        updated_at=now,
        authorized_by=authorized_by,
        parent_operation_id=parent.operation_id if parent else None,
        attempt=parent.attempt + 1 if parent else 1,
        native_session_id=request.session_id,
        stage_machine_id=(
            parent.stage_machine_id
            if parent and continuation != "handoff"
            else edit.stage_machine_id
        ),
        stage_root=parent.stage_root if parent and continuation != "handoff" else edit.stage_root,
        phase="queued",
        last_activity_at=now,
    )
    with tasks.store.artifact_lock(edit.artifact_id):
        try:
            # A retry or resume edits the current version; only a fresh comment needs its base.
            tasks.store.read_artifact_bytes(edit.artifact_id, None if parent else edit.base_version)
        except (KeyError, OSError, ValueError) as exc:
            raise AgentTaskAdmissionConflict(
                "The selected artifact version is no longer available. Send the comment again."
            ) from exc
        tasks.store.create_artifact_edit_task(
            record, continuation_cause=continuation, limit_auto_resume=limit_auto_resume
        )
    return tasks.launch_admitted(record.operation_id)


def validate_artifact_edit_launch(record, request, *, parent, store):
    """The file-only owner validates its immutable dispatch and recovery boundary."""
    edit = request.artifact_edit
    if edit is None or request.mode != "discuss" or record.dispatch_authority is not None:
        raise ValueError("An artifact edit has only scratch authority.")
    expected = (
        "artifact_edit"
        if edit.launch_kind == "revoking"
        else ("project_chat" if request.chat_scope == "project" else "node_chat")
    )
    if record.kind != expected or record.episode_id is not None:
        raise ValueError("The edit changed its admitted launch or episode binding.")
    expected_edit = parent.request.get("artifact_edit") if parent else None
    if parent is not None and store.agent_task_has_receipt(
        parent.operation_id, "codex_resume_refused"
    ):
        fresh = refused_artifact_edit_request(RunRequest.model_validate(parent.request))
        assert fresh.artifact_edit is not None
        expected_edit = fresh.artifact_edit.model_dump(mode="json")
    if parent is not None and (
        parent.project_id != record.project_id
        or parent.kind != record.kind
        or parent.graph_target != record.graph_target
        or not persisted_request_roundtrips(edit, expected_edit)
    ):
        raise ValueError("The edit recovery changed its admitted binding.")
