from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeGuard

from pydantic import BaseModel, ConfigDict

from rcp.agents import ChatContext, agent_output_schema
from rcp.agents.command_mailbox import StagedCommandMailbox
from rcp.agents.continuation_prompt import (
    LaunchPhase,
    MasterRef,
    PromptNode,
    changed_since_master,
    classify,
    master_key,
)
from rcp.agents.group_context import group_prompt_value
from rcp.agents.project_repositories import write_repositories
from rcp.agents.prompts import (
    CHAT_MASTER_CONTEXT_VERSION,
    CONVERSATION_FORK_NOTE,
    chat_master_contract_key,
    skill_prompt_values,
)
from rcp.agents.write_scope import (
    ProjectWriteScope,
    resolve_project_write_scope,
)
from rcp.artifact_comments import (
    CROPPABLE_MEDIA_TYPES,
    crop_region,
    croppable_frame,
    supports_comments,
)
from rcp.artifacts import (
    AgentArtifactDescriptor,
    classify_artifact_bytes,
    descriptor_for,
    list_local_regular_files,
    read_local_regular_file,
)
from rcp.background import AgentTaskExecution
from rcp.comments.models import ArtifactBoxSelection
from rcp.config import AgentSurface
from rcp.conversation_worktrees import validate_worktree_binding
from rcp.core.models import ConversationWorktreeBinding
from rcp.limits import (
    CHAT_ARTIFACT_MAX_COUNT,
    CHAT_ARTIFACT_MAX_FILE_BYTES,
    CHAT_ARTIFACT_MAX_TOTAL_BYTES,
    COMMAND_CLIENT_WAIT_SECONDS,
    PATCH_SELF_CHECK_TIMEOUT_SECONDS,
    RUN_STAGE_RETENTION_DAYS,
)
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.providers import AgentCapability
from rcp.rcp_home import rcp_temp_dir
from rcp.runs.paper_turns import is_paper_turn, paper_root_for
from rcp.runs.patch_validator import stage_patch_validation_mailbox
from rcp.runs.session_artifacts import commented_artifact
from rcp.runs.session_master import (
    SESSION_MASTER_KEY_ROLE,
    SESSION_MASTER_ROLE,
    continuation_session_master,
    merge_prepared_graph_observation_delta,
    read_legacy_session_master,
    record_session_master,
    recorded_master_values,
    session_master_label,
    stage_session_master,
)
from rcp.runs.shared import (
    _protected_hidden_reads,
    _protected_run_stage_roots,
    _read_local_workspace_file,
    _remove_local_tree,
    _safe_stage_name,
    _stage_or_reuse_task_input,
    _stage_task_contract,
    _task_token,
    _touch_local_stage,
)
from rcp.service import ArtifactSelection, GraphUpdateResult, ProjectService, RunRequest
from rcp.storage import (
    AgentTaskKind,
    AgentTaskReceiptRecord,
    AgentTaskRecord,
    AppStore,
    Artifact,
)
from rcp.storage.models import SpaceMachineRecord
from rcp.storage.question_models import (
    SPACE_QUESTION_CAPABILITY,
    QuestionRecord,
    question_followup_operation_id,
)
from rcp.transport import (
    RemoteRunStage,
    RunStageMailbox,
    StateUnavailable,
    clear_turn_handoff_files,
)
from rcp.transport.run_stage import remote_stage_name
from rcp.turn_outcomes import TurnOutcome

if TYPE_CHECKING:
    from rcp.runs.auto_research import AutoResearchRunRequest

CHAT_PATCH_FILE = "patch.json"

_CHAT_PROMPT_STATE_ROLE = "chat_prompt_state"


class _ChatMasterSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    master_context_version: int
    master_context_path: str
    contract_key: str
    values: dict[str, object]
    # Where the exact master bytes are recorded; absent on snapshots from before the record.
    master_operation_id: str | None = None
    master_sha256: str | None = None


class _ChatPromptCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot: _ChatMasterSnapshot
    expected_snapshot_sha256: str | None = None


@dataclass(frozen=True)
class _ChatPatchInputs:
    patch_path: str
    watch_path: str
    schema_path: str
    validator_command: str
    validator_mailbox_id: str
    validator_staged: StagedCommandMailbox
    command_client: str

    def prompt_values(self) -> dict[str, str]:
        """The Patch values a session is told once and sent again only when they change."""

        return {
            "path": self.patch_path,
            "watch_path": self.watch_path,
            "schema_path": self.schema_path,
            "command_client": self.command_client,
        }


@dataclass(frozen=True)
class StagedArtifactContext:
    pointer: dict[str, object]


def _stage_chat_patch_inputs(
    local_stage: Path | None,
    remote_stage: RemoteRunStage | None,
    *,
    workspace: Path,
    stage_name: str,
    task_id: str,
    turn_id: str,
    broker: bool = False,
    episode_id: str | None = None,
    ask_wait_seconds: float = COMMAND_CLIENT_WAIT_SECONDS,
    shell_timeout_seconds: int | None = None,
) -> _ChatPatchInputs:
    """Stage stable schema plus one turn-scoped unified validator credential."""

    schema = json.dumps(agent_output_schema(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    schema_digest = hashlib.sha256(schema.encode("utf-8")).hexdigest()[:16]
    schema_path = _stage_or_reuse_task_input(
        local_stage,
        remote_stage,
        f"chat-patch-schema-{schema_digest}.json",
        schema,
    )
    patch_path = str(workspace / CHAT_PATCH_FILE)
    validator_staged = stage_patch_validation_mailbox(
        local_stage=workspace if remote_stage is None else None,
        remote_stage=remote_stage,
        local_input_stage=local_stage if remote_stage is None else None,
        task_id=task_id,
        turn_id=turn_id,
        timeout_seconds=PATCH_SELF_CHECK_TIMEOUT_SECONDS,
        authority="broker" if broker else "validate_only",
        episode_id=episode_id,
        ask_wait_seconds=ask_wait_seconds,
        shell_timeout_seconds=shell_timeout_seconds,
    )
    validator_command = validator_staged.client_command("validate", patch_path)
    return _ChatPatchInputs(
        patch_path=patch_path,
        watch_path=str(workspace / "watchers"),
        schema_path=schema_path,
        validator_command=validator_command,
        validator_mailbox_id=validator_staged.credential.mailbox_id,
        validator_staged=validator_staged,
        command_client=validator_staged.client_command(),
    )


def chat_prompt_values(
    context: ChatContext,
    request: RunRequest,
    *,
    repositories: list[dict[str, object]],
    compute_profiles: list[dict[str, str]],
    skill_pointers: list[dict[str, object]],
    workspace: str,
    patch: Mapping[str, object] | None = None,
    work: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Every value a conversation master states that can differ between launches.

    Discuss, Work, and their recoveries and corrections build their values here, so a
    continuation's changed values are always taken against the same shape. ``patch``
    holds the Patch outputs and command client, and ``work`` what only a Work turn
    resolves: its write roots and its launch facts. Discuss retains Work values but
    replaces the command client when it stages its own question broker.
    """

    values: dict[str, object] = {
        "project": {"name": context.project_name},
        "settings": {
            "provider": request.provider,
            "model": request.model,
            "reasoning": request.reasoning,
            "fast": bool(request.fast),
            "run_on": request.run_on,
        },
        "current": {
            "graph_target": context.graph_target.key,
            "ontology_path": f"{context.graph_path}#ontology",
            "graph_path": context.graph_path,
            "research_path": context.research_md_path,
            "focused_node_id": str(context.node["id"]) if context.node else None,
            "paper_path": context.paper_path,
        },
        "repositories": repositories,
        "compute": {"active": compute_profiles},
        "skills": skill_prompt_values(skill_pointers),
        "workspace": {"path": workspace},
        "group": group_prompt_value(context.group_context),
    }
    if patch is not None:
        values["patch"] = dict(patch)
    if work is not None:
        values["work"] = dict(work)
    return values


def retained_work_values(values: Mapping[str, object] | None) -> dict[str, object]:
    """Session Work values; Discuss replaces patch values when it stages a fresh client."""

    return {key: values[key] for key in ("patch", "work") if values and key in values}


def _stage_chat_turn_contract(
    execution: AgentTaskExecution | None,
    local_stage: Path | None,
    remote_stage: RemoteRunStage | None,
    prompt: str,
) -> str:
    """Record a chat turn's inline prompt as its original contract.

    A later Resume or Retry finds it here, not in the bounded launch receipt.
    """

    contract_path, _ = _stage_task_contract(
        local_stage,
        remote_stage,
        f"task-{_task_token(execution)}-prompt.md",
        prompt,
        execution=execution,
        role="chat_turn",
    )
    return contract_path


def conversation_fork_value(
    execution: AgentTaskExecution | None, *, space: bool = False
) -> dict[str, object]:
    """Describe the pinned history and the fork's independently owned context."""
    record = execution.store.agent_task(execution.operation_id) if execution else None
    if record is None or execution is None:
        raise ValueError("A chat fork requires its admitted turn.")
    chat_id = record.request.get("chat_id")
    if not isinstance(chat_id, str):
        raise ValueError("A chat fork requires its conversation.")
    with execution.store.connection() as connection:
        fork = execution.store._chat_fork_record(connection, record.project_id, chat_id)
    if fork is None:
        raise ValueError("A chat fork requires its origin.")
    source_operation_id = record.request.get("fork_source_operation_id")
    if not isinstance(source_operation_id, str):
        raise ValueError("A chat fork requires its admitted source turn.")
    source = execution.store.agent_task(source_operation_id)
    if source is None:
        raise ValueError("A chat fork requires its pinned source turn.")
    value: dict[str, object] = {
        "source_title": fork.origin.source_title,
        "cut_at": source.finished_at,
        "instruction": CONVERSATION_FORK_NOTE,
    }
    if not space:
        value["graph_target"] = fork.graph_target.model_dump(mode="json", exclude_none=True)
        value["source_graph_target"] = fork.origin.source_graph_target.model_dump(
            mode="json", exclude_none=True
        )
        target_note = (
            "The graph target is the same."
            if fork.graph_target == fork.origin.source_graph_target
            else "The graph target differs from the source graph target."
        )
        value["instruction"] = (
            f"{CONVERSATION_FORK_NOTE} {target_note} Read its current state. It may hold changes "
            "made after cut_at, including the source's changes. Things the history calls "
            "pending may already be done."
        )
    return value


def _chat_master_status(
    execution: AgentTaskExecution | None, session_id: str | None
) -> tuple[tuple[str, str, str | None] | None, bool]:
    """The delivered master and chat-owned revocation state on this session."""

    if execution is None or session_id is None:
        return None, False
    record = execution.store.agent_task(execution.operation_id)
    if record is None:
        raise ValueError("The current chat task record is unavailable.")
    latest = execution.store.latest_session_master(record.project_id, session_id)
    revoked = bool(record.stage_root) and execution.store.episode_report_rebootstrap_pending(
        record.project_id,
        session_id,
        stage_machine_id=record.stage_machine_id,
        stage_root=record.stage_root or "",
        owner="chat",
    )
    return latest, revoked


def _prepare_chat_prompt_state(
    execution: AgentTaskExecution | None,
    request: RunRequest,
    *,
    local_stage: Path | None,
    remote_stage: RemoteRunStage | None,
    master_context: str,
    contract_key: str,
    values: dict[str, object],
    required_master_value: str | None = None,
) -> tuple[PromptNode, MasterRef, dict[str, object] | None]:
    """Persist a candidate baseline and return the turn's node, master, and compact delta.

    A session whose committed values lack ``required_master_value`` holds a master rendered
    without it, so ``master_context`` replaces that master and the first turn that needs the
    value reopens a master holding it instead of carrying it inline.
    """

    previous, expected_snapshot_sha256 = _committed_chat_prompt_state(execution, request)
    latest, revoked = _chat_master_status(execution, request.session_id)
    node = classify(
        LaunchPhase(
            session_id=request.session_id or request.fork_session_id,
            phase="wake"
            if execution is not None and execution.continuation == "watcher_wake"
            else "turn",
        )
    )
    master_operation_id: str | None = None
    master_sha256: str | None = None
    master_source = "rendered"
    lacking = (
        previous is not None
        and required_master_value is not None
        and required_master_value not in previous.values
    )
    if previous is not None and previous.contract_key == contract_key and not lacking:
        if previous.master_operation_id is not None and previous.master_sha256 is not None:
            master_operation_id = previous.master_operation_id
            master_sha256 = previous.master_sha256
            master_source = "restored"
        elif execution is not None:
            legacy = read_legacy_session_master(
                local_stage=local_stage,
                remote_stage=remote_stage,
                path=previous.master_context_path,
            )
            if (
                legacy is not None
                and not revoked
                and (
                    latest is None
                    or latest[1] == hashlib.sha256(legacy.encode("utf-8")).hexdigest()
                )
            ):
                master_operation_id = execution.operation_id
                master_sha256 = record_session_master(
                    execution.store, execution.operation_id, legacy, contract_key
                )
                master_source = "legacy_capture"
    displaced = latest is not None and latest[1] != master_sha256
    must_bootstrap = master_operation_id is None or displaced or revoked
    if not must_bootstrap:
        assert execution is not None and previous is not None and master_sha256 is not None
        assert master_operation_id is not None
        master_context_path = stage_session_master(
            execution.store,
            local_stage=local_stage,
            remote_stage=remote_stage,
            operation_id=master_operation_id,
            sha256=master_sha256,
            path=previous.master_context_path,
        )
    else:
        master_source = "rendered"
        master_context_path = _stage_or_reuse_task_input(
            local_stage,
            remote_stage,
            session_master_label(f"chat-master-v{CHAT_MASTER_CONTEXT_VERSION}", master_context),
            master_context,
        )
        if execution is not None:
            master_operation_id = execution.operation_id
            master_sha256 = record_session_master(
                execution.store, execution.operation_id, master_context, contract_key, values
            )

    # The delta is a complete overlay on the master, never on the previous turn: a value a
    # later turn leaves out is the master's, so an agent that compacted and reread the
    # master reads the same current state as one that kept every turn.
    delta = None
    if not must_bootstrap:
        assert execution is not None and master_operation_id is not None
        reference = recorded_master_values(execution.store, master_operation_id)
        delta = changed_since_master(
            MasterRef(path=master_context_path, bootstrap=False, values=reference), values
        )
    replaces = (
        previous is not None or latest is not None or bool(request.fork_session_id)
    ) and must_bootstrap
    if replaces:
        delta = {
            "master_context": {
                "version": CHAT_MASTER_CONTEXT_VERSION,
                "path": master_context_path,
            },
        }
    delta = merge_prepared_graph_observation_delta(delta, execution, request.session_id)
    if request.fork_session_id:
        delta = {
            **(delta or {}),
            "conversation_fork": conversation_fork_value(execution),
        }

    # The browser grant is also compared with the last committed turn: the human
    # toggles it between turns, so the session hears it only when it changes. A
    # fork's first turn has no committed turn of its own but continues the
    # source's session, which may hold another grant, so it always hears it.
    browser = values.get("browser")
    if delta is not None:
        delta = {key: value for key, value in delta.items() if key != "browser"} or None
    if browser is not None and (
        (previous is None and bool(request.fork_session_id))
        or (previous is not None and previous.values.get("browser") != browser)
    ):
        delta = {**(delta or {}), "browser": browser}

    snapshot = _ChatMasterSnapshot(
        master_context_version=CHAT_MASTER_CONTEXT_VERSION,
        master_context_path=master_context_path,
        contract_key=contract_key,
        values=values,
        master_operation_id=master_operation_id,
        master_sha256=master_sha256,
    )
    if execution is not None:
        candidate = _ChatPromptCandidate(
            snapshot=snapshot,
            expected_snapshot_sha256=expected_snapshot_sha256,
        )
        content = candidate.model_dump_json(indent=2)
        execution.store.record_agent_task_contract(
            execution.operation_id,
            _CHAT_PROMPT_STATE_ROLE,
            content,
            hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )
        execution.store.record_agent_task_receipt(
            execution.operation_id,
            "chat_master_context",
            {
                "node": node,
                "bootstrapped": must_bootstrap,
                "master_context_version": CHAT_MASTER_CONTEXT_VERSION,
                "master_context_path": master_context_path,
                "master_source": master_source,
                "changed_fields": sorted(delta or {}),
            },
            tier="diagnostic",
        )
    master = MasterRef(
        path=master_context_path,
        bootstrap=must_bootstrap,
        replaces=replaces,
        after_report=revoked,
        values=previous.values if previous is not None else None,
    )
    return node, master, delta


def _committed_chat_prompt_state(
    execution: AgentTaskExecution | None,
    request: RunRequest,
) -> tuple[_ChatMasterSnapshot | None, str | None]:
    if (
        execution is None
        or request.session_id is None
        or request.chat_id is None
        or request.chat_scope is None
    ):
        return None, None
    kind: Literal["node_chat", "project_chat"] = (
        "node_chat" if request.chat_scope == "node" else "project_chat"
    )
    current = execution.store.agent_task(execution.operation_id)
    if current is None:
        raise ValueError("The current chat task record is unavailable.")
    if request.provider is None or request.run_on is None:
        raise ValueError("The chat provider and execution machine must be pinned before launch.")
    baseline = execution.store.validate_chat_session_context_binding(
        request.provider,
        request.run_on,
        request.session_id,
        project_id=current.project_id,
        kind=kind,
        chat_id=request.chat_id,
        node_id=request.node_id,
    )
    if baseline is None:
        if not execution.store.has_chat_native_session_origin(
            current.project_id,
            kind,
            request.chat_id,
            request.node_id,
            request.provider,
            request.run_on,
            request.session_id,
        ):
            raise ValueError(
                "The supplied native session does not belong to this RCP chat, provider, and "
                "execution machine. Start a new chat session instead."
            )
        return None, None
    return (
        _ChatMasterSnapshot.model_validate_json(baseline.snapshot_json),
        baseline.snapshot_sha256,
    )


def chat_master_owner(execution: AgentTaskExecution | None) -> str | None:
    """Use durable turn ownership, never the chat's origin or its trigger wording.

    ``None`` is a human-owned turn, whose master keys stay the ones existing sessions hold.
    """

    if execution is None:
        return None
    task = execution.store.agent_task(execution.operation_id)
    if task is None:
        raise ValueError("The chat master owner has no task record.")
    return f"episode:{task.episode_id}" if task.episode_id is not None else None


def chat_master_label(label: str, execution: AgentTaskExecution | None) -> str:
    """Suffix a policy master label with its episode owner; a human turn keeps the label."""

    owner = chat_master_owner(execution)
    return label if owner is None else f"{label}:{owner}"


def chat_continuation_master(
    execution: AgentTaskExecution | None,
    request: RunRequest,
    *,
    session_id: str,
    local_stage: Path | None,
    remote_stage: RemoteRunStage | None,
    policy_version: str,
    ontology_extensions: bool,
    render: Callable[[], str],
    values: dict[str, object] | None = None,
    force_bootstrap: bool = False,
) -> MasterRef:
    """The master a Discuss or Work continuation points to in this native session.

    A session with a committed chat baseline restores its chat master and reopens it
    after another owner's master or file-only revocation. Any other session continues
    from the master recorded under the owner's key, or bootstraps a fresh owner contract.
    A forced bootstrap reopens the same master rather than implying its content changed.
    A launch with no task record has nowhere to find a master, so it always bootstraps one.
    """

    if execution is None:
        content = render()
        path = _stage_or_reuse_task_input(
            local_stage, remote_stage, session_master_label(policy_version, content), content
        )
        return MasterRef(path=path, bootstrap=True, values=values)
    previous, _ = _committed_chat_prompt_state(
        execution, request.model_copy(update={"session_id": session_id})
    )
    latest, revoked = _chat_master_status(execution, session_id)
    force_bootstrap = force_bootstrap or revoked
    if (
        previous is not None
        and previous.contract_key
        == chat_master_contract_key(
            ontology_extensions=ontology_extensions, owner=chat_master_owner(execution)
        )
        and previous.master_operation_id is not None
        and previous.master_sha256 is not None
    ):
        path = stage_session_master(
            execution.store,
            local_stage=local_stage,
            remote_stage=remote_stage,
            operation_id=previous.master_operation_id,
            sha256=previous.master_sha256,
            path=previous.master_context_path,
        )
        reopen = force_bootstrap or (latest is not None and latest[1] != previous.master_sha256)
        master_values = recorded_master_values(execution.store, previous.master_operation_id)
        if reopen:
            content = execution.store.agent_task_contract(
                previous.master_operation_id, SESSION_MASTER_ROLE
            )
            assert content is not None
            record_session_master(
                execution.store,
                execution.operation_id,
                content,
                execution.store.agent_task_contract(
                    previous.master_operation_id, SESSION_MASTER_KEY_ROLE
                ),
                master_values,
            )
        return MasterRef(
            path=path,
            bootstrap=reopen,
            replaces=reopen,
            after_report=revoked,
            values=master_values,
        )
    master = continuation_session_master(
        execution,
        local_stage=local_stage,
        remote_stage=remote_stage,
        native_session_id=session_id,
        label_prefix=policy_version,
        key=master_key(
            chat_master_label(policy_version, execution),
            ontology_extensions=ontology_extensions,
        ),
        render=render,
        values=values,
        force_bootstrap=force_bootstrap,
    )
    return replace(master, after_report=revoked)


def _retained_chat_patch_values(
    execution: AgentTaskExecution | None,
    request: RunRequest,
    *,
    ontology_extensions: bool,
) -> dict[str, object] | None:
    """Reuse an inactive Discuss Patch contract and Work values without issuing a credential."""

    previous, _ = _committed_chat_prompt_state(execution, request)
    if previous is None or previous.contract_key != chat_master_contract_key(
        ontology_extensions=ontology_extensions, owner=chat_master_owner(execution)
    ):
        return None
    value = previous.values.get("patch")
    if not isinstance(value, dict):
        return None
    names = ("path", "watch_path", "schema_path", "command_client")
    if not all(isinstance(value.get(name), str) and value[name] for name in names):
        return None
    return retained_work_values(previous.values)


def _commit_chat_prompt_state(
    execution: AgentTaskExecution | None,
    request: RunRequest,
    native_session_id: str | None,
) -> None:
    """Commit the candidate sent to a provider only after its ordinary turn succeeds."""

    if execution is None or native_session_id is None or request.chat_id is None:
        return
    logical_operation_id = (
        _logical_chat_turn_operation_id(execution.store, execution.operation_id)
        if execution.continuation == "resume"
        else execution.operation_id
    )
    content = execution.store.agent_task_contract(logical_operation_id, _CHAT_PROMPT_STATE_ROLE)
    if content is None:
        return
    candidate = _ChatPromptCandidate.model_validate_json(content)
    task = execution.store.agent_task(execution.operation_id)
    if task is None:
        raise ValueError("The completed chat task record is unavailable.")
    kind: Literal["node_chat", "project_chat"] = (
        "node_chat" if request.chat_scope == "node" else "project_chat"
    )
    if request.provider is None or request.run_on is None:
        raise ValueError("The chat provider and execution machine are unavailable at commit.")
    committed = execution.store.validate_chat_session_context_binding(
        request.provider,
        request.run_on,
        native_session_id,
        project_id=task.project_id,
        kind=kind,
        chat_id=request.chat_id,
        node_id=request.node_id,
    )
    if committed is not None and committed.committed_operation_id == execution.operation_id:
        return
    snapshot_json = candidate.snapshot.model_dump_json()
    execution.store.commit_chat_session_context(
        provider=request.provider,
        machine_id=request.run_on,
        native_session_id=native_session_id,
        project_id=task.project_id,
        kind=kind,
        chat_id=request.chat_id,
        node_id=request.node_id,
        protocol_version=candidate.snapshot.master_context_version,
        snapshot_json=snapshot_json,
        snapshot_sha256=hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest(),
        committed_operation_id=execution.operation_id,
        expected_snapshot_sha256=candidate.expected_snapshot_sha256,
    )


def _clear_stale_turn_handoffs(
    workspace: Path,
    remote_stage: RemoteRunStage | None,
) -> None:
    """Drop patch, watcher, and message output from a prior reusable-stage turn.

    Fails the turn if it cannot: a scratch folder is reused across a conversation,
    so a survivor could be consumed under this turn's authorization or attribution.
    """

    mailbox = RunStageMailbox.for_stage(
        local_stage=workspace if remote_stage is None else None,
        remote_stage=remote_stage,
    )
    clear_turn_handoff_files(mailbox)


def _prepare_local_chat_workspace(
    stage: Path,
    *,
    execution: AgentTaskExecution | None,
    saved_stage: bool,
) -> Path:
    """Create a split workspace or reopen the layout recorded for a saved stage."""

    task: AgentTaskRecord | None = None
    if execution is not None:
        task = execution.store.agent_task(execution.operation_id)
        if task is None:
            raise ValueError("The local conversation stage has no durable task binding.")
    if saved_stage:
        if (
            task is None
            or task.stage_root != str(stage)
            or (task.stage_machine_id or BACKEND_MACHINE_ID) != BACKEND_MACHINE_ID
        ):
            raise ValueError("The saved local conversation stage binding is unavailable.")
        workspace = _local_chat_workspace_for_task(execution.store, task)
        if workspace == stage:
            _touch_local_stage(stage)
            return stage
        require_existing = True
    else:
        workspace = stage / "workspace"
        require_existing = False
        if task is not None:
            chat_id = task.request.get("chat_id")
            if (
                task.kind not in {"node_chat", "project_chat"}
                or not isinstance(chat_id, str)
                or not chat_id
            ):
                raise ValueError("The local conversation stage has no durable chat binding.")
            layout = execution.store.chat_stage_layout(
                project_id=task.project_id,
                kind=task.kind,
                chat_id=chat_id,
                stage_machine_id=BACKEND_MACHINE_ID,
                stage_root=str(stage),
            )
            if layout is None and execution.store.chat_stage_has_prior_binding(
                operation_id=task.operation_id,
                project_id=task.project_id,
                kind=task.kind,
                chat_id=chat_id,
                stage_machine_id=BACKEND_MACHINE_ID,
                stage_root=str(stage),
            ):
                _touch_local_stage(stage)
                return stage
    if os.path.lexists(workspace):
        if workspace.is_symlink() or not workspace.is_dir():
            raise ValueError("The saved provider workspace is unsafe.")
    elif require_existing:
        raise ValueError(
            "The saved provider workspace is unavailable; retry this chat turn instead."
        )
    else:
        workspace.mkdir(mode=0o700)
    if not saved_stage and execution is not None and not require_existing:
        execution.store.record_chat_stage_layout(
            execution.operation_id,
            stage_root=str(stage),
            workspace_root=str(workspace),
        )
    _touch_local_stage(stage)
    return workspace


def _local_chat_workspace_for_task(store: AppStore, task: AgentTaskRecord) -> Path:
    """Resolve a saved local provider cwd only from its durable layout provenance."""

    if not task.stage_root:
        raise ValueError("The conversation's source stage is unavailable.")
    if (task.stage_machine_id or BACKEND_MACHINE_ID) != BACKEND_MACHINE_ID:
        raise ValueError("A remote conversation has no local workspace path.")
    chat_id = task.request.get("chat_id")
    if (
        task.kind not in {"node_chat", "project_chat"}
        or not isinstance(chat_id, str)
        or not chat_id
    ):
        raise ValueError("The conversation stage has no durable chat binding.")
    return Path(
        store.chat_stage_workspace(
            project_id=task.project_id,
            kind=task.kind,
            chat_id=chat_id,
            stage_machine_id=BACKEND_MACHINE_ID,
            stage_root=task.stage_root,
        )
    )


def _local_chat_artifact_directory(
    store: AppStore,
    task: AgentTaskRecord,
    scope_id: str,
) -> Path:
    """Reconstruct one local output boundary from durable stage-layout provenance."""

    if not task.stage_root:
        raise ValueError("The artifact's source stage is unavailable.")
    if task.request.get("mode") not in {"discuss", "work"}:
        raise ValueError("The artifact's source task has no recognized chat mode.")
    return _local_chat_workspace_for_task(store, task) / "turns" / scope_id / "artifacts"


def _prepare_local_artifact_directory(
    stage: Path,
    scope_id: str,
    *,
    reuse: bool,
) -> Path:
    """Create an empty exact output boundary, or require it for Resume."""
    if _safe_stage_name(scope_id) != scope_id:
        raise ValueError("artifact scope contains unsupported characters")
    turns = stage / "turns"
    if os.path.lexists(turns) and (turns.is_symlink() or not turns.is_dir()):
        raise ValueError("artifact parent is unsafe")
    turns.mkdir(mode=0o700, exist_ok=True)
    scope = turns / scope_id
    target = scope / "artifacts"
    if reuse:
        if scope.is_symlink() or not scope.is_dir() or target.is_symlink() or not target.is_dir():
            raise ValueError(
                "The saved artifact directory is unavailable; retry this chat turn instead."
            )
        return target
    _remove_local_tree(scope, turns)
    target.mkdir(parents=True, mode=0o700)
    return target


def _discover_chat_artifacts(
    execution: AgentTaskExecution | None,
    scope_id: str,
    directory: Path,
    remote_stage: RemoteRunStage | None,
    *,
    service: ProjectService | None = None,
) -> list[AgentArtifactDescriptor]:
    """Discover bounded attachments without making their validity part of chat success."""
    ignored: dict[str, int] = {}

    def ignore(reason: str) -> None:
        ignored[reason] = ignored.get(reason, 0) + 1

    try:
        candidates = (
            remote_stage.list_artifact_files(scope_id)
            if remote_stage is not None
            else list_local_regular_files(directory)
        )
    except (OSError, StateUnavailable, ValueError) as exc:
        _record_artifact_discovery_receipt(
            execution,
            attached=0,
            candidates=0,
            ignored={"discovery_unavailable": 1},
            detail=str(exc),
        )
        return []

    task = execution.store.agent_task(execution.operation_id) if execution is not None else None
    edit = task.request.get("artifact_edit") if task is not None else None

    attached: list[AgentArtifactDescriptor] = []
    total_bytes = 0
    allowed_candidates = 0
    for name, advertised_size in sorted(candidates):
        if advertised_size < 0 or advertised_size > CHAT_ARTIFACT_MAX_FILE_BYTES:
            ignore("file_size_limit")
            continue
        if total_bytes + advertised_size > CHAT_ARTIFACT_MAX_TOTAL_BYTES:
            ignore("total_size_limit")
            continue
        if advertised_size == 0:
            ignore("empty")
            continue
        if allowed_candidates >= CHAT_ARTIFACT_MAX_COUNT:
            ignore("count_limit")
            continue
        allowed_candidates += 1
        try:
            data = (
                remote_stage.read_artifact_bytes(
                    scope_id, name, max_bytes=CHAT_ARTIFACT_MAX_FILE_BYTES
                )
                if remote_stage is not None
                else read_local_regular_file(
                    directory, name, max_bytes=CHAT_ARTIFACT_MAX_FILE_BYTES
                )
            )
            if total_bytes + len(data) > CHAT_ARTIFACT_MAX_TOTAL_BYTES:
                ignore("total_size_limit")
                continue
            if not data:
                ignore("empty")
                continue
            media_type = classify_artifact_bytes(name, data)
            descriptor = descriptor_for(scope_id, name, media_type=media_type, size_bytes=len(data))
            if execution is not None:
                if task is None:
                    raise ValueError("The artifact supplier task is unavailable.")
                now = execution.store.now()
                stored_artifact = execution.store.create_turn_artifact(
                    Artifact(
                        artifact_id=descriptor.artifact_id,
                        project_id=task.project_id,
                        supplier="turn",
                        supplier_id=scope_id,
                        source_name=name,
                        media_type=media_type,
                        created_at=now,
                        expires_at=(
                            datetime.fromisoformat(now) + timedelta(days=RUN_STAGE_RETENTION_DAYS)
                        ).isoformat(),
                        origin_operation_id=task.operation_id,
                        episode_id=edit.get("episode_id")
                        if isinstance(edit, dict)
                        else task.episode_id,
                        chat_id=task.request.get("chat_id"),
                        synced_sha256=hashlib.sha256(data).hexdigest(),
                    ),
                    data=data,
                )
                descriptor = descriptor.model_copy(update={"kept_at": stored_artifact.kept_at})
                if service is not None and media_type == "text/html":
                    from rcp.live_artifact_runtime import resolve_artifact_live_version

                    resolve_artifact_live_version(
                        execution.store,
                        service,
                        stored_artifact.artifact_id,
                        stored_artifact.current_version,
                    )
        except (FileNotFoundError, OSError, StateUnavailable, ValueError):
            ignore("invalid_or_unavailable")
            continue
        attached.append(descriptor)
        total_bytes += len(data)
    _record_artifact_discovery_receipt(
        execution,
        attached=len(attached),
        candidates=len(candidates),
        ignored=ignored,
    )
    return attached


def stage_artifact_context(
    service: ProjectService,
    request: RunRequest,
    execution: AgentTaskExecution | None,
    *,
    local_stage: Path | None,
    remote_stage: RemoteRunStage | None,
    edit_paths: dict[str, str],
) -> StagedArtifactContext | None:
    """Stage the commented version and bounded human selection context.

    The prompt points at the artifact's tracked file in `edit_paths`, which turn start
    re-synced to the same version; this read-only copy carries the selection crops.
    """

    context = request.artifact_context
    if context is None:
        return None
    if execution is None or (local_stage is None) == (remote_stage is None):
        raise ValueError("Artifact context requires one durable chat stage.")
    current = execution.store.agent_task(execution.operation_id)
    origin = execution.store.agent_task(context.operation_id)
    if current is None or origin is None or origin.project_id != current.project_id:
        raise ValueError("The artifact context origin is unavailable.")
    comment = commented_artifact(execution, request)
    edit_path = edit_paths.get(comment.artifact_id) if comment is not None else None
    if comment is None or edit_path is None:
        raise ValueError("An artifact comment requires its tracked file.")
    artifact = execution.store.artifact(comment.artifact_id)
    if artifact is None or artifact.project_id != current.project_id:
        raise ValueError("The artifact context is unavailable.")
    stage_root = str(remote_stage.root if remote_stage is not None else local_stage)
    stage_machine = execution.stage_machine_id or BACKEND_MACHINE_ID
    candidate = current
    seen: set[str] = set()
    while candidate is not None and candidate.operation_id not in seen:
        seen.add(candidate.operation_id)
        if candidate.project_id != current.project_id or candidate.kind != current.kind:
            raise ValueError("The artifact context recovery crosses a task boundary.")
        saved = execution.store.agent_task_contract(candidate.operation_id, "artifact_context")
        if saved is not None:
            snapshot = json.loads(saved)
            pointer = snapshot["pointer"]
            if (
                snapshot["stage_root"] == stage_root
                and snapshot["stage_machine"] == stage_machine
                and pointer["source_artifact_id"] == artifact.artifact_id
            ):
                pointer["path"] = edit_path
                pointer["current_version"] = comment.base_version or artifact.current_version
                return StagedArtifactContext(pointer=pointer)
        if execution.continuation not in {"resume", "retry", "handoff"}:
            break
        candidate = execution.store.agent_task(candidate.parent_operation_id or "")
    data = execution.store.read_artifact_bytes(
        artifact.artifact_id, comment.base_version or artifact.current_version
    )
    descriptor = AgentArtifactDescriptor(
        artifact_id=artifact.artifact_id,
        name=artifact.source_name,
        media_type=artifact.media_type,
        size_bytes=len(data) or None,
    )
    if not supports_comments(descriptor.media_type):
        raise ValueError("The artifact type does not support comments.")
    if classify_artifact_bytes(descriptor.name, data) != descriptor.media_type:
        raise ValueError("The current artifact no longer matches its declared type.")
    current_version = comment.base_version or artifact.current_version
    versions: dict[str, bytes | None] = {current_version: data}
    for selection in context.selections:
        version = selection.drawn_version or current_version
        if version not in versions:
            try:
                versions[version] = execution.store.read_artifact_bytes(
                    artifact.artifact_id, version
                )
            except (KeyError, FileNotFoundError):
                versions[version] = None
    frames = {
        version: croppable_frame(content)
        for version, content in versions.items()
        if content is not None
        and descriptor.media_type in CROPPABLE_MEDIA_TYPES
        and any(
            _crops(selection) and (selection.drawn_version or current_version) == version
            for selection in context.selections
        )
    }
    crops: dict[int, tuple[bytes, bool]] = {}
    for index, selection in enumerate(context.selections, 1):
        if not _crops(selection):
            continue
        frame, animated = frames.get(selection.drawn_version or current_version, (None, False))
        if frame is not None:
            rect = selection.rect
            crops[index] = (
                crop_region(frame, x=rect.x, y=rect.y, width=rect.width, height=rect.height),
                animated,
            )

    def write_crops(folder: Path) -> None:
        for index, (content, _) in crops.items():
            path = folder / f"{index}.png"
            path.write_bytes(content)
            path.chmod(0o400)

    label = f"artifact-context-v2-{execution.operation_id}-{descriptor.artifact_id}"
    if remote_stage is not None:
        with tempfile.TemporaryDirectory(
            prefix="rcp-artifact-context-", dir=rcp_temp_dir()
        ) as temporary:
            root = Path(temporary)
            _write_artifact_context(root, descriptor.name, data, write_crops if crops else None)
            staged_root = Path(remote_stage.put_directory(root, label, reuse=True))
            remote_stage.finalize_inputs()
    else:
        assert local_stage is not None
        staged_root = local_stage / "inputs" / label
        if staged_root.exists():
            existing = read_local_regular_file(
                staged_root,
                descriptor.name,
                max_bytes=CHAT_ARTIFACT_MAX_FILE_BYTES,
            )
            if existing != data:
                raise ValueError("The saved artifact context changed during this turn.")
        else:
            staged_root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = Path(tempfile.mkdtemp(prefix=f".{label}-", dir=staged_root.parent))
            try:
                _write_artifact_context(
                    temporary, descriptor.name, data, write_crops if crops else None
                )
                os.replace(temporary, staged_root)
            finally:
                if temporary.exists():
                    _make_tree_writable(temporary)
                    shutil.rmtree(temporary)

    pointer = {
        "path": str(staged_root / descriptor.name),
        "name": descriptor.name,
        "media_type": descriptor.media_type,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "source_operation_id": origin.operation_id,
        "source_artifact_id": descriptor.artifact_id,
        "current_version": current_version,
        "selections": [
            {
                **item.model_dump(mode="json"),
                "drawn_version_missing": versions[item.drawn_version or current_version] is None,
                **(
                    {
                        "crop_path": str(staged_root / _SELECTION_CROPS / f"{index}.png"),
                        "first_frame_only": crops[index][1],
                    }
                    if index in crops
                    else {}
                ),
            }
            for index, item in enumerate(context.selections, 1)
        ],
    }
    pointer["path"] = edit_path
    content = json.dumps(
        {"stage_root": stage_root, "stage_machine": stage_machine, "pointer": pointer},
        sort_keys=True,
    )
    execution.store.record_agent_task_contract(
        execution.operation_id,
        "artifact_context",
        content,
        hashlib.sha256(content.encode()).hexdigest(),
    )
    return StagedArtifactContext(pointer=pointer)


_SELECTION_CROPS = "selections"


def _crops(selection: ArtifactSelection) -> TypeGuard[ArtifactBoxSelection]:
    """A box drawn in a viewer that knew its target: current element boxes or a drawn version."""
    return selection.kind == "box" and (
        selection.elements is not None or selection.drawn_version is not None
    )


def _write_artifact_context(
    root: Path, name: str, data: bytes, write_crops: Callable[[Path], None] | None
) -> None:
    """Write the artifact copy and its selection crops as one read-only tree."""

    (root / name).write_bytes(data)
    (root / name).chmod(0o400)
    if write_crops is not None:
        folder = root / _SELECTION_CROPS
        folder.mkdir()
        write_crops(folder)
        folder.chmod(0o500)
    root.chmod(0o500)


def _make_tree_writable(root: Path) -> None:
    for folder in (root, root / _SELECTION_CROPS):
        if folder.is_dir():
            folder.chmod(0o700)


def artifact_omissions(receipt: AgentTaskReceiptRecord) -> dict[str, int | bool]:
    """Project only omission counts, never diagnostic paths or errors."""
    ignored = receipt.payload.get("ignored")
    if not isinstance(ignored, dict):
        ignored = {}
    result: dict[str, int | bool] = {}
    for reason in (
        "count_limit",
        "file_size_limit",
        "total_size_limit",
        "empty",
        "invalid_or_unavailable",
    ):
        count = ignored.get(reason)
        if type(count) is int and count >= 0:
            result[reason] = count
    result["discovery_failed"] = any(
        type(ignored.get(reason)) is int and ignored[reason] > 0
        for reason in ("discovery_unavailable", "unexpected_error")
    )
    return result


def _record_artifact_discovery_receipt(
    execution: AgentTaskExecution | None,
    *,
    attached: int,
    candidates: int,
    ignored: dict[str, int],
    detail: str | None = None,
) -> None:
    if execution is None:
        return
    payload: dict[str, object] = {
        "candidate_count": candidates,
        "attached_count": attached,
        "ignored": ignored,
    }
    if detail:
        payload["detail"] = " ".join(detail.split())[:400]
    latest = execution.store.agent_task_artifact_discoveries([execution.operation_id]).get(
        execution.operation_id
    )
    if latest is not None and latest.payload == payload:
        return
    execution.store.record_agent_task_receipt(
        execution.operation_id,
        "artifact_discovery",
        payload,
        tier="summary",
    )


def _read_chat_patch(workspace: Path, remote_stage: RemoteRunStage | None) -> str | None:
    """Read `patch.json` if the agent wrote one. Absence is the normal case.

    Unlike an ingest run, chat does not hunt the scratch folder for a stray JSON
    file — with no patch expected, that search would misread scratch work as a
    graph change. A file that exists but cannot be read raises: a written patch
    that silently reads as "no patch" is the one outcome nobody can see.
    """
    if remote_stage is not None:
        if CHAT_PATCH_FILE not in remote_stage.list_workspace_files():
            return None
        return remote_stage.read_text(remote_stage.workspace / CHAT_PATCH_FILE)
    return _read_local_workspace_file(workspace / CHAT_PATCH_FILE)


def _read_turn_outcome(workspace: Path, remote_stage: RemoteRunStage | None) -> str | None:
    """Read only the exact regular outcome file in this turn's stage."""
    if remote_stage is not None:
        if "outcome.json" not in remote_stage.list_workspace_files():
            return None
        return remote_stage.read_text(remote_stage.workspace / "outcome.json")
    return _read_local_workspace_file(workspace / "outcome.json")


def _record_chat_context_receipt(
    execution: AgentTaskExecution | None,
    context: ChatContext,
    *,
    surface: AgentSurface,
) -> None:
    if execution is None:
        return
    execution.store.record_agent_task_receipt(
        execution.operation_id,
        "chat_context_assembled",
        {
            "surface": surface,
            "repository_count": len(context.repositories),
            "relation_count": len(context.relations),
            "graph_revision": context.graph_revision,
            "node_id": context.node["id"] if context.node else None,
        },
    )


def _logical_chat_turn_operation_id(store: AppStore, operation_id: str) -> str:
    """Resume shares its original turn directory; Retry begins a fresh one."""
    seen: set[str] = set()
    current_id = operation_id
    project_id: str | None = None
    kind: AgentTaskKind | None = None
    while current_id not in seen:
        seen.add(current_id)
        record = store.agent_task(current_id)
        if record is None:
            raise ValueError("chat task provenance is missing")
        if project_id is None:
            project_id = record.project_id
            kind = record.kind
        elif record.project_id != project_id or record.kind != kind:
            raise ValueError("chat task provenance crosses a task boundary")
        resumed = _attempt_was_resumed(store.agent_task_receipts(current_id), record)
        if not resumed:
            return current_id
        if record.parent_operation_id is None:
            raise ValueError("resumed chat task has no parent")
        current_id = record.parent_operation_id
    raise ValueError("chat task provenance contains a cycle")


def _resume_lineage_error(detail: str) -> ValueError:
    return ValueError(
        "Cannot safely resume this chat because "
        f"{detail}. Retry the turn from the beginning instead."
    )


def _attempt_was_resumed(receipts: list[AgentTaskReceiptRecord], record: AgentTaskRecord) -> bool:
    created = [receipt for receipt in receipts if receipt.category == "operation_created"]
    if len(created) != 1:
        raise _resume_lineage_error(
            f"task {record.operation_id!r} has no unique operation-created receipt"
        )
    payload = created[0].payload
    has_parent = payload.get("has_parent")
    attempt = payload.get("attempt")
    if (
        not isinstance(payload.get("resumed"), bool)
        or not isinstance(has_parent, bool)
        or isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or attempt != record.attempt
        or payload.get("kind") != record.kind
        or record.kind not in {"node_chat", "project_chat", "space_chat"}
    ):
        raise _resume_lineage_error(
            f"task {record.operation_id!r} has invalid operation-created provenance"
        )
    # Only Resume reruns its parent's turn in place. A wake, Retry, or repair
    # reuses the native session but opens a turn of its own, often with no parent.
    # A receipt that names no cause keeps the meaning its `resumed` flag recorded.
    cause = payload.get("continuation_cause")
    resumed = cause == "resume" if cause is not None else payload["resumed"] is True
    actual_has_parent = record.parent_operation_id is not None
    if has_parent != actual_has_parent or (resumed and not actual_has_parent):
        raise _resume_lineage_error(
            f"task {record.operation_id!r} has inconsistent parent provenance"
        )
    return resumed


def _chat_stage_name(
    service: ProjectService,
    request: RunRequest,
    execution: AgentTaskExecution | None,
) -> str:
    """Name a reusable chat workspace inside one stable project boundary."""
    if not request.chat_id:
        raise ValueError("Chat requires a chat_id")
    if execution is not None:
        if execution.stage_root:
            if (execution.stage_machine_id or BACKEND_MACHINE_ID) != BACKEND_MACHINE_ID:
                stage_name = remote_stage_name(execution.stage_root) or ""
            else:
                stage_name = Path(execution.stage_root).name
            if not stage_name or _safe_stage_name(stage_name) != stage_name:
                raise ValueError(
                    "Cannot safely resume this chat because its saved stage is invalid. "
                    "Retry the turn from the beginning."
                )
            return stage_name
        task = execution.store.agent_task(execution.operation_id)
        if task is None or not task.project_id:
            raise ValueError(
                "Cannot identify this chat's project workspace; retry the turn from the beginning."
            )
        if request.artifact_edit is not None and request.artifact_edit.fresh_session:
            if task.attempt > 1 or execution.operation_id != request.artifact_edit.operation_id:
                raise ValueError(
                    "Cannot resume the artifact edit because its saved stage is missing."
                )
            return _safe_stage_name(f"artifact-edit-{request.artifact_edit.operation_id}")
        project_identity = f"task-project\0{task.project_id}"
    else:
        # Direct streams have no catalog task record. The canonical workspace
        # location is the stable project identity available at this boundary.
        project_identity = f"canonical-workspace\0{service.history.workspace.location}"
    project_key = hashlib.sha256(project_identity.encode()).hexdigest()[:16]
    return _safe_stage_name(f"chat-{project_key}-{request.chat_id}")


def _chat_stage_owner(service: ProjectService, request: RunRequest) -> str | None:
    """Use the same private conversation namespace for Work, Discuss and recovery."""
    return service.paper.store.private_chat_owner(request.chat_id) if request.chat_id else None


def open_remote_conversation_stage(
    machine: SpaceMachineRecord,
    stage_name: str,
    execution: AgentTaskExecution | None,
    *,
    saved_stage: bool,
    thread_owner: str | None = None,
) -> RemoteRunStage:
    """Open or attach the conversation's exact stage and checkpoint its binding."""
    if saved_stage:
        root = _validated_remote_chat_resume_stage(execution, machine.machine_id, stage_name)
        stage = RemoteRunStage(machine.host).attach(root)
    else:
        stage = RemoteRunStage(machine.host).open(
            stage_name,
            reuse=True,
            thread_owner=thread_owner,
            protected_roots=_protected_run_stage_roots(
                execution.store if execution is not None else None,
                machine.machine_id,
            ),
            protected_hidden_reads=_protected_hidden_reads(
                execution.store if execution is not None else None
            ),
        )
    stage.touch()
    assert stage.root is not None
    if execution is not None:
        execution.checkpoint_stage(machine.machine_id, str(stage.root))
    return stage


def _validated_remote_chat_resume_stage(
    execution: AgentTaskExecution | None,
    machine_id: str,
    stage_name: str,
) -> str:
    if execution is None or not execution.stage_root:
        raise ValueError(
            "Cannot safely resume this chat because its saved stage is missing. "
            "Retry the turn from the beginning."
        )
    if (execution.stage_machine_id or "") != machine_id:
        raise ValueError(
            "Cannot safely resume this chat because its saved stage host does not match "
            "the execution machine. Retry the turn from the beginning."
        )
    # The remote home is checked on the host when the stage is attached. A saved
    # legacy `/tmp/rcp-run.<name>` stage still resumes; a later release removes it.
    if remote_stage_name(execution.stage_root) != stage_name:
        raise ValueError(
            "Cannot safely resume this chat because its saved stage belongs to a different "
            "project or conversation. Retry the turn from the beginning."
        )
    return execution.stage_root


def _validated_local_chat_resume_stage(
    execution: AgentTaskExecution | None,
    expected: Path,
) -> Path:
    if execution is None or not execution.stage_root:
        raise ValueError(
            "Cannot safely resume this chat because its saved stage is missing. "
            "Retry the turn from the beginning."
        )
    stored = Path(execution.stage_root)
    if (execution.stage_machine_id or BACKEND_MACHINE_ID) != BACKEND_MACHINE_ID:
        problem = "its saved stage host does not match the execution machine"
    elif stored.absolute() != expected.absolute() or stored.is_symlink() or not stored.is_dir():
        # A moved or copied data directory lands here: the saved path names the
        # old directory. Native resume needs that exact cwd, so the session cannot
        # move with it. The receipt makes Retry and the next message start fresh.
        problem = (
            "its saved stage is unavailable, moved, or belongs to a different "
            "project or conversation"
        )
    else:
        return stored
    execution.store.record_agent_task_receipt(
        execution.operation_id,
        "continuation_context_unavailable",
        {"reason": "chat_stage_unavailable", "retry_required": True},
    )
    raise ValueError(
        f"Cannot safely resume this chat because {problem}. Retry the turn from the beginning."
    )


def _chat_read_dirs(
    context: ChatContext,
    local_stage: Path | None,
    remote_stage: RemoteRunStage | None,
    service: ProjectService,
    machine_id: str,
) -> list[Path]:
    """Provider-generic graph and exact repository roots outside chat scratch."""
    read_dirs = [Path(item.path) for item in context.repositories if item.machine == machine_id]
    if remote_stage is not None:
        assert remote_stage.root is not None
        read_dirs.append(Path(str(remote_stage.root / "inputs")))
        state_repository = service.manifest.repository_map[service.manifest.state.repository]
        if state_repository.machine == machine_id:
            state_root = Path(state_repository.path) / ".research"
            if str(state_root) not in {str(item) for item in read_dirs}:
                read_dirs.append(state_root)
        return read_dirs
    read_dirs = [item for item in read_dirs if item.exists()]
    if local_stage is None:
        raise ValueError("The local chat input stage is unavailable.")
    read_dirs.append(local_stage / "inputs")
    read_dirs.append(service.manifest.research_dir)
    if context.paper_path is not None and Path(context.paper_path).is_dir():
        read_dirs.append(Path(context.paper_path))
    return read_dirs


def _machine_writable_paths(machine: SpaceMachineRecord, store: AppStore | None) -> list[str]:
    """The space-level writable paths granted on this execution machine."""

    if store is None:
        return []
    return list(machine.writable_paths)


def _project_write_scope(
    context: ChatContext,
    service: ProjectService,
    machine: SpaceMachineRecord,
    *,
    workspace: Path,
    remote_stage: RemoteRunStage | None,
    data_dir: Path,
    execution: AgentTaskExecution | None,
    capability: AgentCapability,
    episode_request: RunRequest | AutoResearchRunRequest | None = None,
    stage_only: bool = False,
    local_stage: Path | None = None,
) -> ProjectWriteScope:
    """Resolve one durable provider-neutral scope from project-owned authority."""

    task = execution.store.agent_task(execution.operation_id) if execution is not None else None
    if execution is not None and task is None:
        raise ValueError("project write scope has no durable agent task binding")
    if stage_only:
        admitted_aliases: list[str] = []
    elif task is not None:
        if task.dispatch_authority is None:
            raise ValueError("Work-like task has no durable dispatch authority")
        if task.dispatch_authority.task_contract != capability:
            raise ValueError("Work-like capability conflicts with its durable dispatch authority")
        admitted_aliases = list(task.dispatch_authority.scope.run_truth_scope)
        if sorted(set(context.run_truth_scope)) != admitted_aliases:
            raise ValueError("Work-like context conflicts with its durable repository scope")
    else:
        admitted_aliases = sorted(set(context.run_truth_scope))
    project_id = (
        task.project_id
        if task is not None
        else service.history.project_id
        or "manifest-" + hashlib.sha256(str(service.manifest.path).encode("utf-8")).hexdigest()
    )
    stage_root = (
        str(remote_stage.root)
        if remote_stage is not None and remote_stage.root is not None
        else str(local_stage or workspace)
    )
    binding = None
    include_shared = False
    if task is not None and execution is not None and not stage_only:
        if task.episode_id is not None:
            from rcp.runs.episodes.isolation import ensure_episode_isolation

            if episode_request is None:
                raise ValueError("episode write scope requires its owner's launch request")
            isolation = ensure_episode_isolation(
                service, execution.store, task.episode_id, episode_request
            )
            binding = isolation.worktree
            if binding is not None:
                context.repositories = [
                    pointer.model_copy(update={"path": binding.worktree_path})
                    if pointer.alias == binding.repository_alias
                    else pointer
                    for pointer in context.repositories
                ]
        else:
            chat_id = task.request.get("chat_id")
            if isinstance(chat_id, str):
                binding = execution.store.conversation_worktree(project_id, chat_id)
        if isinstance(binding, ConversationWorktreeBinding):
            if task.kind not in {"node_chat", "project_chat"} or task.episode_id is not None:
                raise ValueError("Episodes and workers cannot use conversation worktrees.")
            request = RunRequest.model_validate(task.request)
            validate_worktree_binding(service, request, binding, execution.store)
            include_shared = request.worktree_integration in {"starting_branch", "default_branch"}
            if include_shared and not request.worktree_integration_target:
                raise ValueError("The integration turn has no admitted target branch.")
    from rcp.agents.memory_files import (
        prepare_member_memory,
        prepare_project_memory,
        task_has_project_memory,
        task_member_memory_owner,
    )

    memory_roots = []
    if task is not None and execution is not None and task_has_project_memory(task):
        shared, _index_bytes = prepare_project_memory(execution.store, project_id, remote_stage)
        memory_roots = [] if shared is None else [shared]
    member_memory_root = None
    # Member memory lives on the backend, so only a backend-run turn can write it.
    if execution is not None and remote_stage is None:
        owner = task_member_memory_owner(execution.store, task)
        if owner is not None:
            member_memory_root, _index_bytes = prepare_member_memory(execution.store, owner)
    paper_root = None
    if task is not None and execution is not None and is_paper_turn(task):
        paper_root = paper_root_for(execution.store, project_id, remote_stage)
    scope = resolve_project_write_scope(
        manifest=service.manifest,
        truth_scope=write_repositories(service.history.state()),
        project_id=project_id,
        machine=machine,
        capability=capability,
        stage_root=stage_root,
        workspace_root=str(workspace),
        memory_roots=memory_roots,
        member_memory_root=member_memory_root,
        paper_root=paper_root,
        admitted_aliases=admitted_aliases,
        repository_pointers=context.repositories,
        remote_stage=remote_stage,
        app_data_dir=data_dir,
        repository_inventory=service.repository_ownership_inventory(project_id=project_id),
        conversation_worktree=binding,
        include_shared_checkout=include_shared,
        machine_writable_paths=_machine_writable_paths(
            machine, execution.store if execution is not None else None
        ),
        additional_protected_write_paths=(
            [str(local_stage / "inputs")]
            if remote_stage is None and local_stage is not None and workspace == local_stage
            else []
        ),
    )
    return scope


def _chat_path(service: ProjectService, request: RunRequest) -> Path:
    assert request.chat_id is not None
    return service.chat_path(
        request.chat_id,
        chat_scope=request.chat_scope,
        node_id=request.node_id,
        private_owner=service.paper.store.private_chat_owner(request.chat_id),
    )


def question_answer_text(question: QuestionRecord) -> str:
    from rcp.runs.questions import answer_provenance

    provenance = answer_provenance(question)
    answer = question.answer or "\n".join(question.chosen_choices)
    wording = provenance.get("answered_question")
    return f"Answer to: {wording}\n\n{answer}" if wording else answer


def question_answer_message_id(question: QuestionRecord) -> str:
    return str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"rcp:question:{question.question_id}:answer:{question.answer_revision}",
        )
    )


def project_chat_question_answer(
    service: ProjectService, store: AppStore, question: QuestionRecord
) -> None:
    """Retry canonical projection from SQLite; the stable id makes replay harmless."""
    from rcp.runs.questions import answer_provenance

    provenance = answer_provenance(question)
    current = store.get_question(question.question_id)
    if current is not None and current.answer_projected_revision >= question.answer_revision:
        return
    task = store.agent_task(question.origin.operation_id)
    if task is None:
        raise ValueError("question_origin_missing")
    request = RunRequest.model_validate(task.request)
    path = _chat_path(service, request)
    with service.history.workspace.transaction():
        if question.origin.owner_kind == "chat" and request.trigger != "watcher":
            # A chat turn's exchange may not be written yet (live, paused, or
            # interrupted), never (failed), or not at all (a swallowed write failure).
            # Reserve its prompt first, as a live steer does, so the answer cannot
            # precede it; an already recorded prompt makes this a no-op. An Experiment
            # transcript shows no turn prompts, so it gets none.
            _append_chat_records(
                service,
                path,
                [
                    {
                        "uuid": str(uuid.uuid4()),
                        "sessionId": request.chat_id,
                        "nativeSessionId": question.origin.native_session_id,
                        "nodeId": request.node_id,
                        "chatScope": request.chat_scope,
                        "provider": request.provider,
                        "model": request.model or "provider-default",
                        "reasoning": request.reasoning,
                        "fast": bool(request.fast),
                        "executionMachine": request.run_on,
                        "cwd": str(service.manifest.research_dir.parent),
                        "timestamp": task.created_at,
                        "operationId": task.operation_id,
                        "mode": request.mode,
                        "trigger": request.trigger,
                        "type": "user",
                        "role": "user",
                        "text": request.message,
                        "attachments": [
                            item.model_dump(mode="json") for item in request.attachments
                        ],
                    }
                ],
                reserve_prompt=True,
            )
        _append_chat_records(
            service,
            path,
            [
                {
                    "uuid": question_answer_message_id(question),
                    "sessionId": request.chat_id,
                    "nativeSessionId": question.origin.native_session_id,
                    "nodeId": request.node_id,
                    "chatScope": request.chat_scope,
                    "provider": question.origin.provider,
                    "model": request.model or "provider-default",
                    "reasoning": request.reasoning,
                    "fast": bool(request.fast),
                    "executionMachine": request.run_on,
                    "cwd": str(service.manifest.research_dir.parent),
                    "timestamp": question.resolved_at,
                    # A chat follow-up always takes the derived id, so the answer can
                    # name it before admission. An Experiment answer may instead be
                    # claimed by a continuation with its own id, so it names only a
                    # claimed follow-up.
                    "operationId": question.followup_operation_id
                    or (
                        question_followup_operation_id(
                            question.question_id, question.answer_revision
                        )
                        if question.origin.owner_kind == "chat"
                        else None
                    ),
                    "mode": request.mode,
                    "trigger": "agent" if provenance.get("answered_by") == "parent" else "human",
                    "type": "user",
                    "role": "user",
                    "text": question_answer_text(question),
                    "questionId": question.question_id,
                    "answerRevision": question.answer_revision,
                    "attachments": [],
                }
            ],
        )
    store.mark_question_answer_projected(question.question_id, question.answer_revision)
    service.invalidate_source_index()


def reconcile_chat_question_answers(
    store: AppStore,
    background_tasks,
    project_service: Callable[[str], ProjectService],
    *,
    project_id: str | None = None,
) -> dict[str, str]:
    """Answer/API, settlement and startup entry; never invoked by provider output.

    The question itself is the durable projection outbox. Pending revisions repair
    crashes between SQLite admission and canonical history publication.
    Deferred or unusable origins remain unclaimed with a returned reason.
    """
    statuses = {}
    for question in store.questions_needing_chat_reconciliation(project_id=project_id):
        if question.origin.capability == SPACE_QUESTION_CAPABILITY:
            continue
        origin_task = store.agent_task(question.origin.operation_id)
        if origin_task is not None and origin_task.kind not in {"node_chat", "project_chat"}:
            continue
        if refusal := store.chat_turn_refusal(question.origin.project_id, question.origin.owner_id):
            statuses[question.question_id] = refusal
            continue
        try:
            from rcp.runs.questions import reconcile_question_receipt

            reconcile_question_receipt(store, question.question_id)
            question = store.get_question(question.question_id)
            assert question is not None
            if question.answer_projected_revision < question.answer_revision:
                service = project_service(question.origin.project_id).for_graph_target(
                    question.origin.graph_target
                )
                from rcp.runs.steering import (
                    repair_received_answer_steer,
                    steer_question_answer,
                )

                # Steer over a new turn: a running turn in the same binding takes the
                # answer now. The steer is the answer's transcript projection.
                steered = (
                    steer_question_answer(service, store, background_tasks, question)
                    if question.client_receipt_revision is None
                    and question.followup_operation_id is None
                    else "steered"
                    if repair_received_answer_steer(service, store, background_tasks, question)
                    else "not_steered"
                )
                if steered == "in_flight":
                    statuses[question.question_id] = "answer_steer_in_flight"
                    continue
                if steered == "steered":
                    store.mark_question_answer_projected(
                        question.question_id, question.answer_revision
                    )
                    question = store.get_question(question.question_id) or question
                else:
                    project_chat_question_answer(service, store, question)
            if question.origin.owner_kind != "chat":
                # Experiment's owner admits its paid invocation after projection.
                statuses[question.question_id] = "projected"
                continue
            if question.client_receipt_revision is not None:
                statuses[question.question_id] = "received"
                continue
            if question.followup_operation_id:
                task = store.agent_task(question.followup_operation_id)
            else:
                if origin_task is not None:
                    # Provider admission precedes the follow-up row, as on every
                    # other path; a refusal leaves the answer unclaimed.
                    background_tasks.admit_provider_task(
                        origin_task.project_id,
                        RunRequest.model_validate(
                            {
                                **origin_task.request,
                                "session_id": question.origin.native_session_id,
                                "invoked_workflow_ids": [],
                                "invoked_skill_ids": [],
                                "invoked_provider_skill_names": [],
                                "resolved_provider_skills": [],
                            }
                        ),
                        authorized_by=origin_task.authorized_by,
                        machine_id=(
                            (origin_task.stage_machine_id or "") if origin_task.stage_root else None
                        ),
                    )
                task = store.admit_chat_question_followup(question.question_id)
            if task is not None and task.status == "queued":
                background_tasks.launch_admitted(task.operation_id)
            current = store.agent_task(task.operation_id) if task is not None else None
            if current is not None and current.status in {"failed", "interrupted", "paused"}:
                statuses[question.question_id] = (
                    current.error or f"question_followup_{current.status}"
                )
            else:
                statuses[question.question_id] = "admitted" if task is not None else "ineligible"
        except (KeyError, ValueError, RuntimeError, OSError) as exc:
            statuses[question.question_id] = str(exc)
    return statuses


def _append_chat_exchange(
    service: ProjectService,
    request: RunRequest,
    answer: str,
    native_session_id: str | None,
    applied_revision: int | None,
    *,
    graph_update: GraphUpdateResult | None = None,
    turn_outcome: TurnOutcome | None = None,
    execution: AgentTaskExecution | None = None,
) -> None:
    assert request.message is not None
    assert request.chat_id is not None
    with service.history.workspace.transaction():
        path = _chat_path(service, request)
        path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(UTC).isoformat()
        common = {
            "sessionId": request.chat_id,
            "nativeSessionId": native_session_id,
            "nodeId": request.node_id,
            "chatScope": request.chat_scope,
            "provider": request.provider,
            "model": request.model or "provider-default",
            "reasoning": request.reasoning,
            "fast": bool(request.fast),
            "executionMachine": request.run_on,
            "cwd": str(service.manifest.research_dir.parent),
            "timestamp": timestamp,
            "operationId": execution.operation_id if execution is not None else None,
            "mode": request.mode,
            "trigger": request.trigger,
        }
        records = []
        if request.trigger != "watcher":
            question = (
                execution.store.question_for_followup(execution.operation_id)
                # Experiment roots may claim answers alongside their human prompt.
                if execution is not None and request.trigger == "human"
                else None
            )
            records.append(
                {
                    **common,
                    "uuid": (
                        question_answer_message_id(question)
                        if question is not None
                        else str(uuid.uuid4())
                    ),
                    "type": "user",
                    "role": "user",
                    "text": request.message,
                    **({"source": request.source} if request.source is not None else {}),
                    **({"questionId": question.question_id} if question is not None else {}),
                    "attachments": [item.model_dump(mode="json") for item in request.attachments],
                }
            )
        records.append(
            {
                **common,
                "uuid": str(uuid.uuid4()),
                "type": "assistant",
                "role": "assistant",
                "text": answer,
                "appliedRevision": applied_revision,
                "turnOutcome": turn_outcome.model_dump(mode="json") if turn_outcome else None,
                "graphUpdate": (
                    graph_update.model_dump(mode="json") if graph_update is not None else None
                ),
            }
        )
        _append_chat_records(service, path, records, reserve_prompt=True)


def _append_chat_graph_receipt(
    service: ProjectService,
    request: RunRequest,
    native_session_id: str | None,
    graph_update: GraphUpdateResult,
    operation_id: str,
) -> None:
    """Append only a durable receipt for a patch repair or an Apply again."""

    assert request.chat_id is not None
    with service.history.workspace.transaction():
        path = _chat_path(service, request)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "sessionId": request.chat_id,
            "nativeSessionId": native_session_id,
            "nodeId": request.node_id,
            "chatScope": request.chat_scope,
            "provider": request.provider,
            "model": request.model or "provider-default",
            "reasoning": request.reasoning,
            "fast": bool(request.fast),
            "executionMachine": request.run_on,
            "cwd": str(service.manifest.research_dir.parent),
            "timestamp": datetime.now(UTC).isoformat(),
            "operationId": operation_id,
            "mode": "work",
            "trigger": request.trigger,
            "uuid": str(uuid.uuid4()),
            "type": "assistant",
            "role": "assistant",
            "text": "",
            "appliedRevision": graph_update.applied_revision,
            "graphUpdate": graph_update.model_dump(mode="json"),
        }
        _append_chat_records(service, path, [record])
    service.invalidate_source_index()


@contextmanager
def chat_lock(service: ProjectService, operation: int) -> Iterator[None]:
    """The graph target's transcript lock: appenders hold it exclusive, readers shared."""
    with (service.history.workspace.root / ".chat.lock").open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), operation)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _append_chat_records(
    service: ProjectService,
    path: Path,
    records: list[dict[str, object]],
    *,
    reserve_prompt: bool = False,
) -> int:
    """Append under the chat lock and return how many records it wrote.

    Callers own the StateWorkspace transaction.
    """
    records = [
        {
            **record,
            "graphTarget": service.history.graph_target.model_dump(mode="json"),
            **(
                {"privateOwner": owner}
                if (
                    owner := service.paper.store.private_chat_owner(
                        str(record.get("sessionId", ""))
                    )
                )
                else {}
            ),
        }
        for record in records
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with chat_lock(service, fcntl.LOCK_EX):
        if path.exists():
            existing_ids = {
                json.loads(line).get("uuid") for line in path.read_text().split("\n") if line
            }
            # Steering appends receipt snapshots under the original message
            # UUID; the transcript reader folds them and validates identity.
            records = [
                item
                for item in records
                if item.get("steering") is not None or item.get("uuid") not in existing_ids
            ]
        if reserve_prompt and path.exists():
            # A live steer may already have recorded this attempt's original
            # human prompt, or finalization may be resuming after appending
            # the answer. Inspect only identity, never use transcript as input:
            # the transcript exists for display, and continuity comes from the
            # provider's native session
            # (tests/test_module_boundaries.py::test_task_runtime_never_reads_chat_transcripts).
            existing = [json.loads(line) for line in path.read_text().split("\n") if line]
            recorded = {
                (item.get("operationId"), item.get("role"))
                for item in existing
                if item.get("role") in {"user", "assistant"}
                and item.get("steering") is None
                and item.get("questionId") is None
            }
            records = [
                item
                for item in records
                if not item.get("operationId")
                or (item.get("operationId"), item.get("role")) not in recorded
            ]
        if not records:
            return 0
        with path.open("a", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    service.history.workspace.publish([path.relative_to(service.history.workspace.root)])
    return len(records)
