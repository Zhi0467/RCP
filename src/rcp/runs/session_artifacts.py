"""A session's turn artifacts: an earlier turn's file, changed in place, is its next version.

Each turn artifact has one tracked file, `turns/<supplier_id>/artifacts/<source_name>`
in the workspace of the stage its origin task ran on. RCP records the digest it last
knows is there (`Artifact.synced_sha256`). Turn start rewrites a tracked file the
agent has not changed to the version the human sees; turn end publishes a changed
one as the next version. Versions are artifact storage, never graph authority.

A comment is an ordinary turn's `artifact_context`: its artifact is tracked like any
other, and its first attempt edits the version the comment was drawn on. A saved
artifact the human attached is edited the same way from the version they attached,
but settles an outcome only when the agent changed it.

A turn never tracks a file on another stage. An edit in a new session runs on a
fresh stage: it writes the commented artifact there for that one turn and publishes
from it at turn end; nothing later tracks that file.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from rcp.agents.artifact_contract import SESSION_ARTIFACT_INDEX
from rcp.artifacts import (
    AgentArtifactDescriptor,
    ArtifactMediaType,
    classify_artifact_bytes,
    descriptor_for,
    read_local_regular_file,
)
from rcp.attachments import ChatAttachmentDescriptor
from rcp.background import AgentTaskExecution
from rcp.limits import CHAT_ARTIFACT_MAX_FILE_BYTES, RUN_STAGE_RETENTION_DAYS
from rcp.regular_file_reader import RegularFileTooLargeError
from rcp.service import ProjectService, RunRequest
from rcp.storage import AgentTaskReceiptRecord, AppStore, Artifact, ArtifactVersionConflict
from rcp.storage.artifact_models import ArtifactOperationConflict, ArtifactVersion
from rcp.storage.artifacts import ArtifactByteLimitError, ArtifactDeleted
from rcp.transport import RemoteRunStage
from rcp.transport.remote_stage_root import artifact_digests, sync_artifact
from rcp.transport.workspace_mailbox import RunStageMailbox

OUTCOME_CATEGORIES = {
    "published": "artifact_edit_published",
    "forked": "artifact_edit_published",
    "failed": "artifact_edit_publish_failed",
    "unchanged": "artifact_edit_unchanged",
}
_FAILURE_REASONS = {"missing", "type_changed", "too_large", "unverified"}
_SAFE_SCOPE = re.compile(r"[A-Za-z0-9._-]+")


@dataclass(frozen=True)
class _Tracked:
    artifact: Artifact
    # The artifact's own tracked file, whose synced digest RCP stores. False only
    # for the commented artifact written into a fresh edit stage for one turn.
    durable: bool


@dataclass(frozen=True)
class EditedArtifact:
    """An artifact this turn may change in place, from `base_version` when set.

    A comment edits the version it was drawn on for its first attempt only: a retry
    or resume edits the current version, so a pruned base never refuses it. Its
    artifact must exist and its turn settles an outcome. An attached artifact edits
    the attached version on every attempt and settles only a change.
    """

    artifact_id: str
    base_version: str | None
    commented: bool


def _first_attempt(execution: AgentTaskExecution) -> bool:
    task = execution.store.agent_task(execution.operation_id)
    return task is not None and task.parent_operation_id is None


def commented_artifact(execution: AgentTaskExecution, request: RunRequest) -> EditedArtifact | None:
    """The artifact a turn comments on; an origin edit, or older record, names it in its edit."""
    edit, context = request.artifact_edit, request.artifact_context
    if edit is not None:
        first = execution.operation_id == edit.operation_id
        return EditedArtifact(edit.artifact_id, edit.base_version if first else None, True)
    if context is None:
        return None
    first = _first_attempt(execution)
    return EditedArtifact(context.artifact_id, context.base_version if first else None, True)


def edited_artifacts(
    execution: AgentTaskExecution,
    comment: EditedArtifact | None,
    attachments: list[ChatAttachmentDescriptor],
) -> dict[str, EditedArtifact]:
    """The commented artifact and every saved artifact the human attached to the turn."""
    edits = {comment.artifact_id: comment} if comment is not None else {}
    for attachment in attachments:
        reference = attachment.reference
        if reference is not None and reference.kind == "artifact":
            edits.setdefault(
                reference.source_id,
                EditedArtifact(reference.source_id, reference.version, False),
            )
    return edits


def run_edits(
    execution: AgentTaskExecution | None, request: RunRequest
) -> dict[str, EditedArtifact]:
    """A chat turn's edited artifacts: its comment's and the saved ones it attached."""
    if execution is None:
        return {}
    return edited_artifacts(execution, commented_artifact(execution, request), request.attachments)


def turn_artifact_directory(workspace: Path | PurePosixPath, scope_id: str) -> Path | PurePosixPath:
    return workspace / "turns" / scope_id / "artifacts"


def _trackable(artifact: Artifact) -> bool:
    """A folder name RCP makes and the plain base name discovery accepts."""
    scope, name = artifact.supplier_id, artifact.source_name
    return (
        bool(_SAFE_SCOPE.fullmatch(scope))
        and scope not in {".", ".."}
        and "\0" not in name
        and PurePosixPath(name).name == name
        and name not in {"", ".", ".."}
    )


def _parts(directory: Path | PurePosixPath) -> tuple[Path | PurePosixPath, str]:
    """This turn's workspace and folder, from its `turns/<scope>/artifacts` directory."""
    return directory.parents[2], directory.parent.name


def _tracked(
    execution: AgentTaskExecution, edits: dict[str, EditedArtifact], scope_id: str
) -> list[_Tracked]:
    store = execution.store
    task = store.agent_task(execution.operation_id)
    if task is None:
        raise ValueError("The turn's task is unavailable.")
    found = [
        _Tracked(artifact, durable=True)
        for artifact in (
            store.session_artifacts(
                task.project_id, execution.stage_machine_id or "", execution.stage_root
            )
            if execution.stage_root
            else []
        )
        # This turn's own folder belongs to discovery.
        if artifact.supplier_id != scope_id and _trackable(artifact)
    ]
    for edit in edits.values():
        if any(item.artifact.artifact_id == edit.artifact_id for item in found):
            continue
        artifact = store.artifact(edit.artifact_id)
        if artifact is None or not _trackable(artifact):
            if edit.commented:
                raise ValueError("The commented artifact is unavailable.")
            continue
        path = (artifact.supplier_id, artifact.source_name)
        if not edit.commented and any(
            (item.artifact.supplier_id, item.artifact.source_name) == path for item in found
        ):
            continue
        origin = store.agent_task(artifact.origin_operation_id or "")
        # A kept or reported artifact of this very stage is still its own file.
        own = (
            origin is not None
            and bool(execution.stage_root)
            and origin.stage_root == execution.stage_root
            and origin.stage_machine_id == execution.stage_machine_id
        )
        # Otherwise this turn runs elsewhere: a fresh-session edit, or a standalone
        # recovery that moved the chat to another machine. The file is written for
        # this turn alone and publishes at its end; no later turn tracks it.
        found.append(_Tracked(artifact, durable=own))
    return found


def _digests(
    workspace: Path | PurePosixPath, remote: RemoteRunStage | None, tracked: list[_Tracked]
) -> dict[tuple[str, str], tuple[str, int]]:
    entries = [(item.artifact.supplier_id, item.artifact.source_name) for item in tracked]
    if remote is not None:
        return remote.artifact_digests(entries)
    return {
        (scope, name): (digest, size)
        for scope, name, digest, size in artifact_digests(
            str(workspace), [list(entry) for entry in entries], CHAT_ARTIFACT_MAX_FILE_BYTES
        )
    }


def _write(
    workspace: Path | PurePosixPath,
    remote: RemoteRunStage | None,
    artifact: Artifact,
    expected: str,
    data: bytes,
) -> bool:
    if remote is not None:
        return remote.sync_artifact(artifact.supplier_id, artifact.source_name, expected, data)
    return sync_artifact(
        str(workspace),
        artifact.supplier_id,
        artifact.source_name,
        expected,
        data,
        CHAT_ARTIFACT_MAX_FILE_BYTES,
    )


def _version_sha(store: AppStore, artifact_id: str, version_id: str) -> str:
    for version in store.artifact_versions(artifact_id):
        if version.version_id == version_id:
            return version.sha256
    raise KeyError(version_id)


def _tracked_path(workspace: Path | PurePosixPath, artifact: Artifact) -> str:
    return str(turn_artifact_directory(workspace, artifact.supplier_id) / artifact.source_name)


# A fresh edit's file changed between its digest and its rewrite; the agent
# would read bytes the human did not see.
_CHANGED_WHILE_PREPARED = "The artifact changed while it was prepared. Send the message again."


def sync_session_artifacts(
    execution: AgentTaskExecution,
    edits: dict[str, EditedArtifact],
    directory: Path | PurePosixPath,
    remote: RemoteRunStage | None,
) -> dict[str, str]:
    """At turn start, give every untouched tracked file the version the human sees.

    An edited artifact gets the version the human saw, written back even when its
    file is gone or dirty; a comment's retry keeps its failed attempt's bytes and
    otherwise gets the current version. Returns the edited files' paths for the
    turn's prompt, by artifact id. An edited file that cannot be made ready refuses
    the turn; any other is left for a later turn with a warning. Every tracked file
    left ready is listed in the workspace's artifact index, so the agent can find an
    earlier artifact to revise without a human attaching it.
    """
    workspace, scope_id = _parts(directory)
    tracked = _tracked(execution, edits, scope_id)
    ready: list[Artifact] = []
    paths = _sync_tracked(execution, edits, workspace, remote, tracked, ready)
    _write_index(execution, workspace, remote, ready)
    return paths


def _sync_tracked(
    execution: AgentTaskExecution,
    edits: dict[str, EditedArtifact],
    workspace: Path | PurePosixPath,
    remote: RemoteRunStage | None,
    tracked: list[_Tracked],
    ready: list[Artifact],
) -> dict[str, str]:
    store = execution.store
    if not tracked:
        return {}
    try:
        digests = _digests(workspace, remote, tracked)
    except Exception:
        store.record_agent_task_event(
            execution.operation_id,
            "Earlier artifacts of this session could not be checked before the turn.",
            level="warning",
        )
        # Only the edited files must be checked; the others wait for a later turn.
        tracked = [item for item in tracked if item.artifact.artifact_id in edits]
        if not tracked:
            return {}
        digests = _digests(workspace, remote, tracked)
    paths: dict[str, str] = {}
    for item in tracked:
        edit = edits.get(item.artifact.artifact_id)
        found = digests.get((item.artifact.supplier_id, item.artifact.source_name))
        if edit is None and found is None:
            continue
        try:
            # A fresh edit starts from the version the human saw; only a retry of the
            # same turn keeps the bytes its failed attempt left.
            _sync_one(store, workspace, remote, item, found, edit.base_version if edit else None)
        except Exception:
            if edit is not None:
                raise
            store.record_agent_task_event(
                execution.operation_id,
                f"{item.artifact.source_name} could not be restored before the turn.",
                level="warning",
            )
            continue
        if item.durable:
            ready.append(item.artifact)
        if edit is not None:
            paths[item.artifact.artifact_id] = _tracked_path(workspace, item.artifact)
    return paths


def _write_index(
    execution: AgentTaskExecution,
    workspace: Path | PurePosixPath,
    remote: RemoteRunStage | None,
    ready: list[Artifact],
) -> None:
    lines = [
        "# Artifacts of this session",
        "",
        "Change a file here in place to publish that artifact's next version.",
        "",
        *(
            f"- {artifact.display_title or artifact.source_name}: "
            f"`{_tracked_path(workspace, artifact)}`"
            for artifact in sorted(ready, key=lambda artifact: artifact.created_at)
        ),
    ]
    if not ready:
        lines.append("None yet.")
    try:
        RunStageMailbox(Path(str(workspace)), remote).write_text(
            SESSION_ARTIFACT_INDEX, "\n".join(lines) + "\n"
        )
    except (OSError, ValueError, RuntimeError):
        execution.store.record_agent_task_event(
            execution.operation_id,
            "The list of this session's artifacts could not be written before the turn.",
            level="warning",
        )


def _sync_one(
    store: AppStore,
    workspace: Path | PurePosixPath,
    remote: RemoteRunStage | None,
    item: _Tracked,
    found: tuple[str, int] | None,
    base: str | None,
) -> None:
    """Write one tracked file's version; raises when it cannot be made ready."""
    fresh = base is not None
    with store.artifact_lock(item.artifact.artifact_id):
        artifact = store.artifact(item.artifact.artifact_id)
        if artifact is None:
            raise ValueError("The artifact is unavailable.")
        target = base or artifact.current_version
        try:
            target_sha = _version_sha(store, artifact.artifact_id, target)
            data = store.read_artifact_bytes(artifact.artifact_id, target)
        except KeyError as exc:
            raise ValueError(
                "The selected artifact version is no longer available. Send the message again."
            ) from exc
        if not item.durable:
            if fresh or found is None:
                written = _write(workspace, remote, artifact, found[0] if found else "", data)
                if fresh and not written:
                    raise ValueError(_CHANGED_WHILE_PREPARED)
            return
        synced = store.synced_artifact_digest(artifact)
        if found is not None and not fresh and (found[0] != synced or target_sha == synced):
            return  # The agent's change, which turn end settles; or already current.
        if found is not None and found[0] == target_sha:
            store.record_artifact_sync(artifact.artifact_id, target_sha)
            return
        if _write(workspace, remote, artifact, found[0] if found else "", data):
            store.record_artifact_sync(artifact.artifact_id, target_sha)
        elif fresh:
            raise ValueError(_CHANGED_WHILE_PREPARED)


def _record(
    execution: AgentTaskExecution, status: str, artifact_id: str, **payload: object
) -> None:
    execution.store.record_agent_task_receipt(
        execution.operation_id,
        OUTCOME_CATEGORIES[status],
        {"status": status, "artifact_id": artifact_id, **payload},
        tier="summary",
    )


def publish_session_artifacts(
    execution: AgentTaskExecution | None,
    edits: dict[str, EditedArtifact],
    directory: Path | PurePosixPath,
    remote: RemoteRunStage | None,
    *,
    artifacts: list[AgentArtifactDescriptor],
    service: ProjectService | None,
) -> list[AgentArtifactDescriptor]:
    """At turn end, publish each changed tracked file as its artifact's next version.

    Failures leave a tracked file's change in place, so a later turn end still
    publishes it. A one-turn file has no later turn end, so its commented or
    attached edit settles as failed instead of ending without an outcome.
    A project service resolves live dependencies after publication; Space's
    static artifacts publish without that project authority.
    """
    if execution is None:
        return artifacts
    try:
        return [*artifacts, *_publish(execution, edits, directory, remote, service)]
    except Exception as exc:
        execution.store.record_agent_task_event(
            execution.operation_id,
            f"Changed artifacts of this session could not be published yet: {exc}",
            level="warning",
        )
        _settle_one_turn_edits(execution, edits, directory)
        return artifacts


def _settle_one_turn_edits(
    execution: AgentTaskExecution,
    edits: dict[str, EditedArtifact],
    directory: Path | PurePosixPath,
) -> None:
    store = execution.store
    settled = {
        receipt.payload.get("artifact_id")
        for category in dict.fromkeys(OUTCOME_CATEGORIES.values())
        for receipt in store.agent_task_receipts_by_category(execution.operation_id, category)
    }
    try:
        durable = {
            item.artifact.artifact_id
            for item in _tracked(execution, edits, _parts(directory)[1])
            if item.durable
        }
    except ValueError:
        durable = set()
    for edit in edits.values():
        if (
            edit.artifact_id in settled
            or edit.artifact_id in durable
            # Published before the failure: a replayed turn end finishes its receipt.
            or store.artifact_operation_version(edit.artifact_id, execution.operation_id)
            is not None
        ):
            continue
        _record(execution, "failed", edit.artifact_id, reason="unverified")


def _publish(
    execution: AgentTaskExecution,
    edits: dict[str, EditedArtifact],
    directory: Path | PurePosixPath,
    remote: RemoteRunStage | None,
    service: ProjectService | None,
) -> list[AgentArtifactDescriptor]:
    workspace, scope_id = _parts(directory)
    store = execution.store
    tracked = _tracked(execution, edits, scope_id)
    if not tracked:
        return []
    # Unbounded per category: a replay must see every artifact this turn settled.
    settled = {
        receipt.payload.get("artifact_id"): receipt
        for category in dict.fromkeys(OUTCOME_CATEGORIES.values())
        for receipt in store.agent_task_receipts_by_category(execution.operation_id, category)
    }
    digests = _digests(workspace, remote, tracked)
    listed: list[AgentArtifactDescriptor] = []
    for item in tracked:
        artifact = store.artifact(item.artifact.artifact_id)
        if artifact is None:
            continue
        edit = edits.get(artifact.artifact_id)
        commented = edit is not None and edit.commented
        if artifact.artifact_id in settled:
            # A replayed turn end lists what it already published.
            descriptor = settled[artifact.artifact_id].payload.get("descriptor")
            if descriptor:
                listed.append(AgentArtifactDescriptor.model_validate(descriptor))
            continue
        published = store.artifact_operation_version(artifact.artifact_id, execution.operation_id)
        if published is not None:
            # A turn end that stopped between publishing and its receipt finishes here.
            listed.append(_published(execution, service, item, published, artifact.media_type))
            continue
        if item.durable:
            synced: str | None = store.synced_artifact_digest(artifact)
        else:
            assert edit is not None
            try:
                synced = _version_sha(
                    store, artifact.artifact_id, edit.base_version or artifact.current_version
                )
            except KeyError:
                synced = None  # A pruned base: any change is a conflict.
        found = digests.get((artifact.supplier_id, artifact.source_name))
        if (
            not item.durable
            and found is not None
            and edit is not None
            and edit.base_version is None
            and found[0] == _version_sha(store, artifact.artifact_id, artifact.current_version)
        ):
            # A retry that lost its one-turn file restored the current version;
            # left untouched, it is unchanged rather than a conflict.
            synced = found[0]
        if found is None or found[0] == synced:
            if commented:
                _record(
                    execution,
                    "unchanged" if found else "failed",
                    artifact.artifact_id,
                    **({} if found else {"reason": "missing"}),
                )
            continue

        reason, data = None, b""
        if found[1] > CHAT_ARTIFACT_MAX_FILE_BYTES:
            reason = "too_large"
        else:
            try:
                data = (
                    remote.read_artifact_bytes(
                        artifact.supplier_id,
                        artifact.source_name,
                        max_bytes=CHAT_ARTIFACT_MAX_FILE_BYTES,
                    )
                    if remote is not None
                    else read_local_regular_file(
                        Path(str(workspace)) / "turns" / artifact.supplier_id / "artifacts",
                        artifact.source_name,
                        max_bytes=CHAT_ARTIFACT_MAX_FILE_BYTES,
                    )
                )
            except FileNotFoundError:
                reason = "missing"
            except RegularFileTooLargeError:
                reason = "too_large"
            except (ValueError, PermissionError):
                # An unreadable file stays unreadable; other OS errors are transient.
                reason = "unverified"
        media_type = classify_artifact_bytes(artifact.source_name, data) if not reason else None
        if media_type is not None and media_type != artifact.media_type:
            reason = "type_changed"
        if reason == "missing" and not commented:
            continue
        if reason is not None:
            _record(execution, "failed", artifact.artifact_id, reason=reason)
            # What the digest saw, so the next turn start restores the current version.
            _settle(store, item, found[0])
            continue
        assert media_type is not None
        digest = hashlib.sha256(data).hexdigest()
        try:
            # Delete takes this lock, so a source removed mid-settlement is skipped
            # rather than read as a missing base and forked.
            with store.artifact_lock(artifact.artifact_id):
                if store.artifact(artifact.artifact_id) is None:
                    continue
                base = _base_version(store, artifact.artifact_id, synced)
                if base is None:
                    raise ArtifactVersionConflict("the tracked file's version is unavailable")
                version = store.publish_artifact_version(
                    artifact.artifact_id,
                    base_version=base,
                    operation_id=execution.operation_id,
                    data=data,
                )
        except ArtifactByteLimitError:
            _record(execution, "failed", artifact.artifact_id, reason="too_large")
            _settle(store, item, digest)
            continue
        except ArtifactOperationConflict:
            raise
        except ArtifactVersionConflict:
            fork = _fork(
                execution, service, workspace, remote, artifact, scope_id, media_type, data
            )
            if fork is None:
                _record(execution, "failed", artifact.artifact_id, reason="unverified")
            else:
                _record(
                    execution,
                    "forked",
                    artifact.artifact_id,
                    separate_artifact_id=fork.artifact_id,
                    descriptor=fork.model_dump(mode="json"),
                    # The tracked file the reply cites; the source may expire first.
                    forked_from={"turn_folder": artifact.supplier_id, "name": artifact.source_name},
                )
                listed.append(fork)
            _settle(store, item, digest)
            continue
        listed.append(_published(execution, service, item, version, media_type))
    return listed


def _published(
    execution: AgentTaskExecution,
    service: ProjectService | None,
    item: _Tracked,
    version: ArtifactVersion,
    media_type: ArtifactMediaType,
) -> AgentArtifactDescriptor:
    from rcp.live_artifact_runtime import resolve_artifact_live_version

    artifact = item.artifact
    if service is not None:
        resolve_artifact_live_version(
            execution.store, service, artifact.artifact_id, version.version_id
        )
    descriptor = AgentArtifactDescriptor(
        artifact_id=artifact.artifact_id,
        name=artifact.source_name,
        media_type=media_type,
        size_bytes=version.size_bytes or None,
    )
    _settle(execution.store, item, version.sha256)
    _record(
        execution,
        "published",
        artifact.artifact_id,
        version_id=version.version_id,
        descriptor=descriptor.model_dump(mode="json"),
        # The folder the reply cites; Delete or expiry may remove the row first.
        turn_folder=artifact.supplier_id,
    )
    return descriptor


def _settle(store: AppStore, item: _Tracked, digest: str) -> None:
    """Every outcome records what the tracked file holds, so the next turn start
    rewrites a rejected or forked file."""
    if item.durable:
        store.record_artifact_sync(item.artifact.artifact_id, digest)


def _base_version(store: AppStore, artifact_id: str, synced: str | None) -> str | None:
    """The version the tracked file last held; None, a conflict, when it is gone."""
    artifact = store.artifact(artifact_id)
    assert artifact is not None
    matches = [v.version_id for v in store.artifact_versions(artifact_id) if v.sha256 == synced]
    if artifact.current_version in matches:
        return artifact.current_version
    return matches[-1] if matches else None


def _fork(
    execution: AgentTaskExecution,
    service: ProjectService | None,
    workspace: Path | PurePosixPath,
    remote: RemoteRunStage | None,
    artifact: Artifact,
    scope_id: str,
    media_type: ArtifactMediaType,
    data: bytes,
) -> AgentArtifactDescriptor | None:
    """The artifact moved since the turn's base: keep the bytes as a separate artifact."""
    from rcp.live_artifact_runtime import resolve_artifact_live_version

    store = execution.store
    task = store.agent_task(execution.operation_id)
    if task is None:
        raise ValueError("The turn's task is unavailable.")
    # The turn may have made its own file under the original name; the original's
    # id keeps the fork's name distinct and stable across a replayed turn end.
    original = PurePosixPath(artifact.source_name)
    tag = f"-{artifact.artifact_id[:8]}{original.suffix}".encode()
    # Trim the stem by encoded bytes so the name stays within a 255-byte component.
    stem = original.stem.encode()[: 255 - len(tag)].decode(errors="ignore")
    name = f"{stem}{tag.decode()}"
    descriptor = descriptor_for(scope_id, name, media_type=media_type, size_bytes=len(data) or None)
    now = store.now()
    chat_id = task.request.get("chat_id")
    try:
        forked = store.create_artifact(
            Artifact(
                artifact_id=descriptor.artifact_id,
                project_id=task.project_id,
                supplier="turn",
                supplier_id=scope_id,
                source_name=name,
                media_type=descriptor.media_type,
                created_at=now,
                expires_at=(
                    datetime.fromisoformat(now) + timedelta(days=RUN_STAGE_RETENTION_DAYS)
                ).isoformat(),
                origin_operation_id=task.operation_id,
                episode_id=artifact.episode_id or task.episode_id,
                chat_id=chat_id if isinstance(chat_id, str) else None,
            ),
            data=data,
        )
    except ArtifactVersionConflict:
        return None  # A replay found different bytes already forked.
    except ArtifactDeleted:
        return None  # A member deleted this fork; a replay does not restore it.
    # Later turns track the fork at its own path in this turn's folder.
    if _write(workspace, remote, forked, "", data):
        store.record_artifact_sync(forked.artifact_id, hashlib.sha256(data).hexdigest())
    if service is not None:
        resolve_artifact_live_version(store, service, forked.artifact_id, forked.current_version)
    return descriptor


def artifact_edit_outcomes(
    receipts: list[AgentTaskReceiptRecord], edited_artifact_id: str | None
) -> list[dict[str, object]]:
    """Project one stable outcome per artifact, latest receipt first to last."""
    outcomes: dict[str, dict[str, object]] = {}
    for receipt in receipts:
        # Receipts from before per-artifact outcomes name only their edit's artifact.
        artifact_id = (
            receipt.payload.get("artifact_id")
            if receipt.payload.get("status") in OUTCOME_CATEGORIES
            else edited_artifact_id
        )
        if isinstance(artifact_id, str):
            outcomes[artifact_id] = _outcome(receipt, artifact_id)
    return list(outcomes.values())


def _outcome(receipt: AgentTaskReceiptRecord, artifact_id: str) -> dict[str, object]:
    payload = receipt.payload
    status = payload.get("status")
    separate_id = payload.get("separate_artifact_id")
    if status not in OUTCOME_CATEGORIES:
        status = (
            "unchanged"
            if receipt.category == "artifact_edit_unchanged"
            else "failed"
            if receipt.category == "artifact_edit_publish_failed"
            else "forked"
            if payload.get("artifact_id") != artifact_id
            else "published"
        )
        if status == "forked":
            separate_id = payload.get("artifact_id")
    reason = payload.get("reason")
    return {
        "status": status,
        "artifact_id": artifact_id,
        "version_id": payload.get("version_id") if status == "published" else None,
        "separate_artifact_id": separate_id if status == "forked" else None,
        "reason": (reason if reason in _FAILURE_REASONS else "unverified")
        if status == "failed"
        else None,
    }
