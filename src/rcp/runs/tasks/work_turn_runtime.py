from __future__ import annotations

import asyncio
import hashlib
import math
import subprocess
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable
from concurrent.futures import Future
from contextlib import aclosing, suppress
from dataclasses import asdict, dataclass, field, replace
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Literal

from rcp.agents import AgentEvent, AgentLauncher
from rcp.agents.agent_profile import AgentProfile
from rcp.agents.command_mailbox import (
    CommandHandler,
    CommandTurnCredential,
    CommandTurnIdentity,
    StagedCommandMailbox,
)
from rcp.agents.command_protocol import CommandResponse
from rcp.agents.context import ChatContext
from rcp.agents.graph_read_scope import GraphReadScope
from rcp.agents.invocation_broker import ProviderInvocationGate
from rcp.agents.project_repositories import RepositoryReadScope
from rcp.agents.prompts import GraphReadPrompt
from rcp.agents.write_scope import ProjectWriteScope
from rcp.background import AgentTaskContinuation, AgentTaskExecution
from rcp.config import AgentSurface
from rcp.core.authority import AgentAuthorizerDeparted
from rcp.core.models import HiddenReadScope, Patch
from rcp.history import PatchRejected, ReplayHalted
from rcp.limits import COMMAND_CLIENT_WAIT_SECONDS
from rcp.machine_cards import BACKEND_MACHINE_ID, host_of
from rcp.providers.browser_grant import BrowserGrant
from rcp.runs.chat import _ChatPatchInputs
from rcp.runs.paper_turns import paper_git_facts
from rcp.runs.patch_validator import (
    PatchValidationBudget,
    PatchValidationResult,
    serve_patch_validation_mailbox,
)
from rcp.runs.question_snapshots import (
    QuestionSnapshot,
    question_snapshot,
    question_snapshot_part,
    record_question_snapshot_sent,
)
from rcp.runs.shared import (
    _ProviderOutcome,
    _record_patch_applied_receipt,
    _record_patch_receipt,
    _sse,
    _stream_agent_events,
)
from rcp.runs.tasks.compute_commands import WorkComputeCommands
from rcp.service import GraphUpdateResult, ProjectService, RunRequest
from rcp.skill_registry import SkillSelection
from rcp.storage.command_mailbox import CommandMailboxStore
from rcp.storage.models import SpaceMachineRecord
from rcp.transport import (
    BatchPublishFailed,
    RemoteRunStage,
    RunLockCancelled,
    RunLockOwnershipLost,
    RunStageMailbox,
    StateUnavailable,
    StateUnreachable,
)
from rcp.transport.run_stage import RemoteStageTransportFailure
from rcp.turn_outcomes import TurnOutcome


@dataclass(frozen=True)
class PreparedWorkPatch:
    patch: Patch
    change_summary: tuple[str, ...]
    proposal_ids: tuple[str, ...]


@dataclass(frozen=True)
class DeliverableFailure:
    message: str
    correctable: bool
    change_summary: tuple[str, ...] = ()
    proposal_ids: tuple[str, ...] = ()
    # Set only when Apply could not reach canonical state: what its commit point
    # showed. The rules never judged the Patch, so this is not a rejection.
    commit_status: Literal["absent", "present", "unknown"] | None = None
    code: str | None = None


def failed_graph_update(
    failure: DeliverableFailure,
    *,
    bounded_messages: Callable[..., list[str]],
    correction_rounds: int = 0,
    repairable: bool = False,
) -> GraphUpdateResult:
    """Record a failed Apply as a rejection, or as unavailable canonical state."""

    unavailable = failure.commit_status is not None
    return GraphUpdateResult(
        status="unavailable" if unavailable else "rejected",
        change_summary=list(failure.change_summary),
        proposal_ids=list(failure.proposal_ids),
        validation_messages=bounded_messages(failure.message),
        correction_rounds=correction_rounds,
        repairable=repairable and not unavailable,
        commit_status=failure.commit_status,
    )


@dataclass(frozen=True)
class CorrectionPatchRead:
    text: str | None
    problem: Literal["unreadable", "missing"] | None = None
    detail: str | None = None


@dataclass
class WorkValidatorMailboxLifecycle:
    staged: StagedCommandMailbox
    execution: AgentTaskExecution | None
    stop: asyncio.Event | threading.Event
    task: asyncio.Task[None] | Future[None]
    closed: bool = False
    detached: bool = False
    suspension: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    command_handler: CommandHandler | None = None
    profile: AgentProfile | None = None
    _ownership_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def allowed_verbs(self) -> frozenset[str] | None:
        """The verbs this mailbox enforces, from the profile its owner resolved."""
        return self.profile.verbs if self.profile is not None else None

    def detach(self) -> None:
        if self.thread is None:
            raise RuntimeError("A detached mailbox requires its own worker thread")
        with self._ownership_lock:
            self.detached = True

    def settle(self) -> None:
        """Hand admission and all in-flight effects back to recorded settlement."""
        with self._ownership_lock:
            self.detached = False
        asyncio.run(self.close())
        if self.suspension.is_set():
            raise StateUnavailable("Mailbox settlement suspended for backend shutdown")

    def suspend(self, *, timeout: float | None = None) -> None:
        """Backend shutdown leaves the same credential and checkpoint resumable."""
        self.suspension.set()
        if self.thread is not None:
            self.thread.join(timeout)

    async def close(self, *, primary_error: BaseException | None = None) -> None:
        with self._ownership_lock:
            if self.closed or self.detached:
                return
            self.closed = True
        await close_work_validator_mailbox(
            self.staged,
            stop=self.stop,
            task=self.task,
            execution=self.execution,
            primary_error=primary_error,
            suspend=self.suspension,
        )
        if self.execution is not None and self.thread is not None and not self.suspension.is_set():
            CommandMailboxStore.for_data_dir(self.execution.store.path.parent).delete(
                self.execution.operation_id,
                mailbox_id=self.staged.credential.mailbox_id,
            )


@dataclass
class WorkTurn:
    """Cross-phase state carried by one operational Work turn."""

    service: ProjectService
    request: RunRequest
    compute_profiles: list[dict[str, str]]
    execution: AgentTaskExecution | None
    context: ChatContext
    workspace: Path
    local_stage: Path | None
    remote_stage: RemoteRunStage | None
    execution_host: str
    provider_binary: str | None
    read_dirs: list[Path]
    write_dirs: list[Path]
    write_scope: ProjectWriteScope
    patch_inputs: _ChatPatchInputs
    validator_lifecycle: WorkValidatorMailboxLifecycle
    validator_budget: PatchValidationBudget
    outcome: _ProviderOutcome
    answer: str | None = None
    compute_commands: WorkComputeCommands | None = None
    question_snapshot: QuestionSnapshot | None = None
    hidden_read_scope: HiddenReadScope | None = None
    data_dir: Path | None = None
    graph_read_scope: GraphReadScope | None = None

    @cached_property
    def graph_read_prompt(self) -> GraphReadPrompt:
        return GraphReadPrompt(self.graph_read_scope, self.service.paper.store)

    @cached_property
    def paper_git(self) -> dict[str, str] | None:
        if not self.write_scope.paper_root:
            return None
        return paper_git_facts(
            self.service.paper.store, self.write_scope.project_id, self.context.repositories
        )

    @property
    def run_truth_scope(self) -> list[str]:
        return self.context.run_truth_scope

    @property
    def read_scope(self) -> RepositoryReadScope:
        return self.context.read_scope

    @property
    def continuation(self) -> AgentTaskContinuation:
        return self.execution.continuation if self.execution is not None else "fresh"

    @property
    def surface(self) -> AgentSurface:
        return "project_chat" if self.request.chat_scope == "project" else "node_chat"

    @property
    def reusing_checkpoint(self) -> bool:
        return bool(self.execution is not None and self.execution.reuses_native_checkpoint)

    @property
    def resuming(self) -> bool:
        return self.continuation == "resume"

    @property
    def retrying(self) -> bool:
        return self.continuation == "retry"

    @property
    def waking(self) -> bool:
        return self.continuation == "watcher_wake"

    @property
    def retry_attempt(self) -> bool:
        return self.continuation in {"retry", "handoff"}

    @property
    def uses_master_protocol(self) -> bool:
        return (
            _chat_trigger(self.request.trigger, self.continuation)
            and self.request.patch_kind == "work"
            and (not self.retry_attempt or bool(self.request.fork_session_id))
        )


@dataclass(frozen=True)
class ResolvedWorkExecution:
    request: RunRequest
    compute_profiles: list[dict[str, str]]
    machine: SpaceMachineRecord
    execution_host: str
    provider_binary: str | None
    ask_wait_seconds: float = COMMAND_CLIENT_WAIT_SECONDS
    shell_timeout_seconds: int | None = None


@dataclass(frozen=True)
class StagedWorkInputs:
    token: str
    artifact_scope_id: str
    artifact_directory: Path | PurePosixPath
    skill_selection: SkillSelection
    skill_pointers: list[dict[str, object]]
    attachment_pointers: list[dict[str, object]]
    repositories: list[dict[str, object]]


@dataclass
class WorkFinalizationContext:
    """The launch-time facts needed after a Work provider has stopped.

    Live delivery and recorded delivery both enter finalization through this
    value.  It deliberately excludes prompt inputs, validator credentials and
    provider-launch controls: rebuilding any of those after a disconnect would
    turn result application back into a second launch preparation pass.
    """

    service: ProjectService
    request: RunRequest
    execution: AgentTaskExecution | None
    run_truth_scope: list[str]
    # None only for a turn retained before reads were stamped.
    read_scope: RepositoryReadScope | None
    workspace: Path
    local_stage: Path | None
    remote_stage: RemoteRunStage | None
    execution_host: str
    write_scope: ProjectWriteScope
    outcome: _ProviderOutcome
    artifact_scope_id: str
    artifact_directory: Path | PurePosixPath
    skill_selection: SkillSelection
    compute_commands: WorkComputeCommands | None
    #: The contract role this owner retained its launch under, when it retained
    #: one. Owners share this type and never a role, so anything asking whether
    #: this turn is recoverable must ask about its own owner's role.
    finalization_role: str | None = None
    #: The native provider session this launch pinned, when it pinned one. A
    #: recovered continuation is held to it exactly as the live stream was.
    required_session_id: str | None = None
    answer: str | None = None
    #: Settling a pass its host recorded. Canonical state it cannot reach then
    #: means retry the settlement, never a verdict on the pass.
    recorded: bool = False

    @property
    def surface(self) -> AgentSurface:
        return "project_chat" if self.request.chat_scope == "project" else "node_chat"

    @property
    def write_dirs(self) -> list[Path]:
        # Every launch builds these from the same scope, so recovery derives
        # them rather than retaining a second copy that could disagree.
        return [Path(item) for item in self.write_scope.repository_roots]

    @property
    def continuation(self) -> AgentTaskContinuation:
        return self.execution.continuation if self.execution is not None else "fresh"

    @property
    def uses_master_protocol(self) -> bool:
        return (
            _chat_trigger(self.request.trigger, self.continuation)
            and self.request.patch_kind == "work"
            and (
                self.continuation not in {"retry", "handoff"} or bool(self.request.fork_session_id)
            )
        )


def _chat_trigger(trigger: str, continuation: AgentTaskContinuation) -> bool:
    """A human or orchestrator turn, or an ordinary chat's watcher wake."""

    return trigger in {"human", "orchestrator"} or (
        trigger == "watcher" and continuation in {"watcher_wake", "resume"}
    )


@dataclass(frozen=True)
class ComposedWorkPrompt:
    contract_path: str
    prompt: str
    base_contract_path: str
    #: Renders the owner's full start contract, for a later continuation in this
    #: session that finds no master to point to.
    render_master: Callable[[], str] | None = None
    #: The stable values this launch was composed with; a later correction in the
    #: same turn sends what differs from its master's values.
    prompt_values: dict[str, object] | None = None
    browser_grant: BrowserGrant | None = None


@dataclass(frozen=True)
class RetryDeliverableBaseline:
    patch_digest: str | None
    watch_digest: str | None
    outcome_digest: str | None = None


@dataclass
class SettledWorkDeliverables:
    native_session_id: str | None
    graph_update: GraphUpdateResult = field(
        default_factory=lambda: GraphUpdateResult(status="none")
    )
    turn_outcome: TurnOutcome | None = None
    watch_correction_rounds: int = 0
    stop: bool = False


@dataclass
class AppliedWorkTurn:
    graph_update: GraphUpdateResult
    native_session_id: str | None
    stop: bool = False


@dataclass(frozen=True)
class DeliverableRead:
    text: str | None
    failure: DeliverableFailure | None = None


@dataclass(frozen=True)
class DeliverableStep:
    failure: DeliverableFailure | None = None
    frames: tuple[str, ...] = ()
    stop: bool = False


@dataclass(frozen=True)
class GraphRepairPatchResult:
    patch_text: str | None = None
    graph_update: GraphUpdateResult | None = None
    frames: tuple[str, ...] = ()


_NEW_LOGICAL_WORK_TURN_CONTINUATIONS = frozenset(
    {
        "fresh",
        "handoff",
        "watcher_wake",
        "graph_condition_wake",
        "message_wake",
        "lifecycle_wake",
    }
)
_SAME_LOGICAL_WORK_TURN_CONTINUATIONS = frozenset({"resume", "retry", "graph_repair"})


def clears_stale_turn_handoffs(continuation: AgentTaskContinuation) -> bool:
    if continuation in _NEW_LOGICAL_WORK_TURN_CONTINUATIONS:
        return True
    if continuation in _SAME_LOGICAL_WORK_TURN_CONTINUATIONS:
        return False
    raise ValueError(f"Unsupported Work continuation: {continuation}")


#: The native session a supervised continuation of this turn must resume. The
#: launch snapshot is immutable and a correction's session is only known after
#: the pass it corrects, so the correction records its own pin here instead.
WORK_CORRECTION_SESSION_ROLE = "work_correction_session"


def checkpoint_required_session(
    execution: AgentTaskExecution | None,
    required_session_id: str | None,
) -> None:
    """Write down the session a recovered continuation must be held to.

    The live stream refuses a provider that answers on another session. A
    supervised pass can be read back long after that stream is gone, so what it
    was pinned to has to outlive the stream that enforced it.
    """

    if execution is None or required_session_id is None:
        return
    execution.store.record_agent_task_contract(
        execution.operation_id,
        WORK_CORRECTION_SESSION_ROLE,
        required_session_id,
        hashlib.sha256(required_session_id.encode("utf-8")).hexdigest(),
    )


def prepare_work_question_snapshot(turn: WorkTurn) -> str:
    """Compose fresh question input before the owner records its launch prompt."""
    from rcp.runs.questions import work_ask_authorized

    turn.question_snapshot = None
    if turn.execution is None or not turn.request.chat_id:
        return ""
    task = turn.execution.store.agent_task(turn.execution.operation_id)
    if task is None or task.episode_id is not None or not work_ask_authorized(turn.execution):
        return ""
    turn.question_snapshot = question_snapshot(
        turn.execution.store,
        project_id=task.project_id,
        owner_kind="chat",
        owner_ids=[turn.request.chat_id],
        operation_id=turn.execution.operation_id,
        write_scope_fingerprint=turn.write_scope.fingerprint,
    )
    return question_snapshot_part(
        turn.question_snapshot,
        local_stage=turn.local_stage,
        remote_stage=turn.remote_stage,
    )


async def stream_turn_agent_events(
    turn: WorkTurn,
    launcher: AgentLauncher,
    prompt: str,
    *,
    session_id: str | None,
    required_session_id: str | None = None,
    outcome: _ProviderOutcome,
    validator_staged: StagedCommandMailbox | None = None,
    validator_lifecycle: WorkValidatorMailboxLifecycle | None = None,
    browser_grant: BrowserGrant | None = None,
) -> AsyncGenerator[str, None]:
    """Stream one provider continuation from a staged Work execution context."""

    snapshot = turn.question_snapshot
    hidden_read_scope = turn.hidden_read_scope
    turn.hidden_read_scope = None
    # Every owner's launch comes through here, so a pinned continuation cannot
    # reach a host without its pin being recoverable.
    checkpoint_required_session(turn.execution, required_session_id)
    async with aclosing(
        stream_work_agent_events(
            launcher,
            turn.request,
            prompt,
            workspace=turn.workspace,
            service=turn.service,
            data_dir=turn.data_dir,
            hidden_read_scope=hidden_read_scope,
            session_id=session_id,
            read_dirs=turn.read_dirs,
            write_dirs=turn.write_dirs,
            write_scope=turn.write_scope,
            execution_host=turn.execution_host,
            execution=turn.execution,
            remote_stage=turn.remote_stage,
            outcome=outcome,
            binary=turn.provider_binary,
            validator_staged=validator_staged or turn.patch_inputs.validator_staged,
            validator_lifecycle=(
                validator_lifecycle if validator_staged is not None else turn.validator_lifecycle
            ),
            required_session_id=required_session_id,
            browser_grant=browser_grant,
        )
    ) as stream:
        async for frame in stream:
            yield frame
    if snapshot is not None and outcome.completed and turn.execution is not None:
        record_question_snapshot_sent(
            turn.execution.store, snapshot, operation_id=turn.execution.operation_id
        )


async def stream_work_agent_events(
    launcher: AgentLauncher,
    request: RunRequest,
    prompt: str,
    *,
    workspace: Path,
    service: ProjectService | None = None,
    data_dir: Path | None = None,
    hidden_read_scope: HiddenReadScope | None = None,
    session_id: str | None,
    read_dirs: list[Path],
    write_dirs: list[Path],
    write_scope: ProjectWriteScope,
    execution_host: str,
    execution: AgentTaskExecution | None,
    remote_stage: RemoteRunStage | None,
    outcome: _ProviderOutcome,
    binary: str | None,
    validator_staged: StagedCommandMailbox,
    validator_lifecycle: WorkValidatorMailboxLifecycle,
    required_session_id: str | None = None,
    browser_grant: BrowserGrant | None = None,
) -> AsyncGenerator[str, None]:
    primary_error: BaseException | None = None
    try:
        async with aclosing(
            _stream_agent_events(
                launcher,
                request,
                prompt,
                workspace=workspace,
                service=service,
                data_dir=data_dir,
                hidden_read_scope=hidden_read_scope,
                session_id=session_id,
                read_dirs=read_dirs,
                write_dirs=write_dirs,
                write_scope=write_scope,
                execution_host=execution_host,
                execution=execution,
                remote_stage=remote_stage,
                capability="work_auto",
                outcome=outcome,
                binary=binary,
                invocation_gate=validator_staged.invocation_gate,
                shell_timeout_seconds=validator_staged.shell_timeout_seconds,
                required_session_id=required_session_id,
                browser_grant=browser_grant,
            )
        ) as stream:
            async for frame in stream:
                yield frame
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        if outcome.remote_result_pending:
            validator_lifecycle.detach()
        else:
            await validator_lifecycle.close(primary_error=primary_error)


def start_work_validator_mailbox(
    staged: StagedCommandMailbox,
    *,
    execution: AgentTaskExecution | None,
    budget: PatchValidationBudget | None,
    validate: Callable[[str], PatchValidationResult] | None,
    serve: Callable[..., Awaitable[None]] = serve_patch_validation_mailbox,
    command_handler: CommandHandler | None = None,
    profile: AgentProfile | None = None,
    resume_context: dict[str, object] | None = None,
    responses: dict[str, CommandResponse] | None = None,
    terminal: dict[str, str] | None = None,
) -> WorkValidatorMailboxLifecycle:
    remote = staged.mailbox.remote_stage
    kwargs = dict(staged=staged, execution=execution, validate=validate, budget=budget)
    if command_handler is not None:
        kwargs["command_handler"] = command_handler
    if remote is None:
        stop = asyncio.Event()
        try:
            task = asyncio.create_task(serve(stop=stop, **kwargs))
        except BaseException:
            with suppress(BaseException):
                staged.cleanup()
            raise
        return WorkValidatorMailboxLifecycle(
            staged,
            execution,
            stop,
            task,
            command_handler=command_handler,
            profile=profile,
        )

    stop = threading.Event()
    result: Future[None] = Future()
    owner = WorkValidatorMailboxLifecycle(
        staged,
        execution,
        stop,
        result,
        command_handler=command_handler,
        profile=profile,
    )
    responses = responses if responses is not None else {}
    terminal = terminal if terminal is not None else {}
    checkpoint_store = (
        CommandMailboxStore.for_data_dir(execution.store.path.parent) if execution else None
    )
    document = {
        "version": 1,
        "identity": asdict(staged.credential.identity),
        "mailbox_id": staged.credential.mailbox_id,
        "token": staged.credential.token,
        "host": remote.host,
        "root": str(remote.root),
        "workspace": staged.workspace,
        "client_path": staged.client_path,
        "credential_path": staged.credential_path,
        "gate": asdict(staged.invocation_gate) if staged.invocation_gate else None,
        "timeout_seconds": staged.timeout_seconds,
        "ask_wait_seconds": staged.ask_wait_seconds,
        "shell_timeout_seconds": staged.shell_timeout_seconds,
        "context": resume_context,
    }

    def checkpoint() -> None:
        if checkpoint_store is not None:
            checkpoint_store.save(
                execution.operation_id,
                {
                    **document,
                    "budget_count": budget.count if budget is not None else None,
                    "budget_requests": budget.requests if budget is not None else None,
                    "terminal": terminal,
                    "responses": {
                        key: value.model_dump(mode="json") for key, value in responses.items()
                    },
                },
            )

    checkpoint()

    def run() -> None:
        try:
            asyncio.run(
                serve(
                    stop=stop,
                    suspend=owner.suspension,
                    responses=responses,
                    terminal=terminal,
                    checkpoint=checkpoint,
                    **kwargs,
                )
            )
        except BaseException as exc:
            result.set_exception(exc)
        else:
            result.set_result(None)

    owner.thread = threading.Thread(
        target=run,
        name=f"command-mailbox-{staged.credential.mailbox_id}",
        daemon=True,
    )
    if execution is not None:
        execution.command_mailbox = owner
    owner.thread.start()
    return owner


def load_work_mailbox_context(execution: AgentTaskExecution) -> dict[str, object] | None:
    saved = CommandMailboxStore.for_data_dir(execution.store.path.parent).load(
        execution.operation_id
    )
    return saved.get("context") if saved is not None else None


def restore_work_validator_mailbox(
    execution: AgentTaskExecution,
    *,
    validate: Callable[[str], PatchValidationResult] | None,
    command_handler: CommandHandler | None = None,
    serve: Callable[..., Awaitable[None]] = serve_patch_validation_mailbox,
) -> WorkValidatorMailboxLifecycle | None:
    """Continue this turn's private credential; never stage, clear, or reissue it."""
    saved = CommandMailboxStore.for_data_dir(execution.store.path.parent).load(
        execution.operation_id
    )
    if saved is None:
        return None
    identity = CommandTurnIdentity(**saved["identity"])
    if (
        saved["version"] != 1
        or identity.task_id != execution.operation_id
        or saved["host"]
        != host_of(execution.store, execution.stage_machine_id or BACKEND_MACHINE_ID)
        or saved["root"] != execution.stage_root
    ):
        raise ValueError("The saved command mailbox does not belong to this task stage")
    remote = RemoteRunStage(saved["host"])
    # This binding already passed launch-time stage admission. Listing performs
    # the first host check so an unreachable host still gets an owner and backoff.
    remote.root = PurePosixPath(saved["root"])
    mailbox = RunStageMailbox.for_stage(local_stage=None, remote_stage=remote)
    if str(mailbox.workspace) != saved["workspace"]:
        raise ValueError("The saved command mailbox workspace changed")
    ask_wait = saved.get("ask_wait_seconds", COMMAND_CLIENT_WAIT_SECONDS)
    if not isinstance(ask_wait, (int, float)) or not math.isfinite(ask_wait) or ask_wait <= 0:
        raise ValueError("The saved command mailbox has an invalid ask wait")
    shell_timeout = saved.get("shell_timeout_seconds")
    if shell_timeout is not None and (type(shell_timeout) is not int or shell_timeout <= 0):
        raise ValueError("The saved command mailbox has an invalid shell timeout")
    staged = StagedCommandMailbox(
        mailbox=mailbox,
        credential=CommandTurnCredential(identity, saved["mailbox_id"], saved["token"]),
        client_path=saved["client_path"],
        credential_path=saved["credential_path"],
        invocation_gate=ProviderInvocationGate(**saved["gate"]) if saved["gate"] else None,
        timeout_seconds=saved["timeout_seconds"],
        ask_wait_seconds=ask_wait,
        shell_timeout_seconds=shell_timeout,
    )
    budget = None
    if validate is not None:
        count, requests = saved["budget_count"], saved["budget_requests"]
        if not isinstance(count, int) or not isinstance(requests, dict):
            raise ValueError("The saved command mailbox has no Patch validation budget")
        budget = PatchValidationBudget(count, requests)
    from rcp.runs.questions import WorkCommandHandler

    if isinstance(command_handler, WorkCommandHandler):
        command_handler = replace(command_handler, mailbox=mailbox)
    owner = start_work_validator_mailbox(
        staged,
        execution=execution,
        budget=budget,
        validate=validate,
        command_handler=command_handler,
        serve=serve,
        resume_context=saved["context"],
        terminal=saved["terminal"],
        responses={
            key: CommandResponse.model_validate(value) for key, value in saved["responses"].items()
        },
    )
    owner.detach()
    return owner


def discard_work_mailbox_checkpoint(data_dir: Path, operation_id: str) -> dict[str, object] | None:
    """Forget a turn's saved credential; return what it named, if readable."""

    store = CommandMailboxStore.for_data_dir(data_dir)
    try:
        saved = store.load(operation_id)
    except (OSError, ValueError):
        saved = None
    store.delete(operation_id)
    return saved


def clear_saved_remote_mailbox(saved: dict[str, object]) -> bool:
    """Remove a discarded turn's command files from its stage; report success.

    Only names carrying this mailbox's random id go, so a newer turn on the
    same stage keeps its own requests and credential. A malformed document has
    nothing to clean and counts as done.
    """

    mailbox_id, host, root = (str(saved.get(key) or "") for key in ("mailbox_id", "host", "root"))
    if len(mailbox_id) != 32 or not host or not root:
        return True
    try:
        remote = RemoteRunStage(host)
        remote.root = PurePosixPath(root)
        mailbox = RunStageMailbox.for_stage(local_stage=None, remote_stage=remote)
        for name in mailbox.entry_names():
            if mailbox_id in name:
                mailbox.remove(name, missing_ok=True)
    except Exception:
        return False
    return True


async def _wait_for_work_validator_task(
    task: asyncio.Task[None] | Future[None],
) -> tuple[BaseException | None, asyncio.CancelledError | None]:
    """Wait without allowing caller cancellation to abandon an owned mailbox task."""

    if isinstance(task, Future):
        task = asyncio.wrap_future(task)
    caller_cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if caller_cancelled is None:
                caller_cancelled = exc
        except BaseException:
            break
    try:
        task.result()
    except BaseException as exc:
        return exc, caller_cancelled
    return None, caller_cancelled


async def close_work_validator_mailbox(
    staged: StagedCommandMailbox,
    *,
    stop: asyncio.Event | threading.Event | None,
    task: asyncio.Task[None] | Future[None] | None,
    execution: AgentTaskExecution | None,
    primary_error: BaseException | None = None,
    suspend: threading.Event | None = None,
) -> None:
    if stop is not None:
        stop.set()

    serve_error: BaseException | None = None
    caller_cancelled: asyncio.CancelledError | None = None
    if task is not None:
        serve_error, caller_cancelled = await _wait_for_work_validator_task(task)

    if suspend is not None and suspend.is_set():
        return
    cleanup_task = asyncio.create_task(asyncio.to_thread(staged.cleanup))
    cleanup_error, cleanup_cancelled = await _wait_for_work_validator_task(cleanup_task)
    if caller_cancelled is None:
        caller_cancelled = cleanup_cancelled

    def warning(message: str) -> None:
        if execution is None:
            return
        with suppress(Exception):
            execution.store.record_agent_task_event(
                execution.operation_id,
                message,
                level="warning",
            )

    expected_errors = (OSError, StateUnavailable, ValueError)
    if primary_error is not None:
        if serve_error is not None and not isinstance(serve_error, asyncio.CancelledError):
            warning(f"Patch validator became unavailable: {serve_error}")
        if cleanup_error is not None and not isinstance(cleanup_error, asyncio.CancelledError):
            warning(f"Patch validator cleanup failed: {cleanup_error}")
        return

    if caller_cancelled is not None:
        if serve_error is not None and not isinstance(serve_error, asyncio.CancelledError):
            warning(f"Patch validator became unavailable: {serve_error}")
        if cleanup_error is not None and not isinstance(cleanup_error, asyncio.CancelledError):
            warning(f"Patch validator cleanup failed: {cleanup_error}")
        raise caller_cancelled

    if serve_error is not None:
        if isinstance(serve_error, expected_errors):
            warning(f"Patch validator became unavailable: {serve_error}")
        else:
            if cleanup_error is not None:
                warning(f"Patch validator cleanup failed: {cleanup_error}")
            raise serve_error
    if cleanup_error is not None:
        if isinstance(cleanup_error, expected_errors):
            warning(f"Patch validator cleanup failed: {cleanup_error}")
        else:
            raise cleanup_error


def validate_work_patch_live(
    service: ProjectService,
    patch_text: str,
    *,
    prepare_candidate: Callable[[str], PreparedWorkPatch],
    bounded_messages: Callable[..., list[str]],
) -> PatchValidationResult:
    """Run shared live-history validation around an owner-prepared candidate."""

    try:
        candidate = prepare_candidate(patch_text)
        prepared, report, state = service.history.validate_candidate(candidate.patch)
    except (StateUnreachable, RemoteStageTransportFailure):
        raise
    except (ReplayHalted, StateUnavailable, OSError, subprocess.TimeoutExpired) as exc:
        return PatchValidationResult(status="unavailable", messages=[str(exc)])
    except ValueError as exc:
        return PatchValidationResult(status="invalid", messages=[str(exc)])
    rejects = [item.message for item in report.messages if item.level == "reject"]
    if rejects:
        return PatchValidationResult(
            status="invalid",
            messages=bounded_messages(*rejects),
            live_revision=state.revision,
            candidate_revision=prepared.revision,
        )
    return PatchValidationResult(
        status="valid",
        messages=bounded_messages(*(item.message for item in report.flags)),
        live_revision=state.revision,
        candidate_revision=prepared.revision,
    )


def _record_work_lock_wait(
    execution: AgentTaskExecution,
    message: str,
    location: str,
) -> None:
    detail = f"{message} Location: {location}"
    execution.store.update_agent_task_message(
        execution.operation_id,
        detail,
        phase="waiting",
        event=True,
    )
    execution.store.record_agent_task_receipt(
        execution.operation_id,
        "canonical_state_lock_wait",
        {"location": location},
        tier="diagnostic",
    )


def _record_work_lock_lost(
    execution: AgentTaskExecution,
    message: str,
    location: str,
) -> None:
    detail = (
        f"{message} RCP will report the observed outcome of the retained Work patch without "
        f"repeating operational work. Location: {location}"
    )
    execution.store.update_agent_task_message(
        execution.operation_id,
        detail,
        phase="applying",
    )
    execution.store.record_agent_task_event(
        execution.operation_id,
        detail,
        level="warning",
    )
    execution.store.record_agent_task_receipt(
        execution.operation_id,
        "canonical_state_lock_lost",
        {"location": location},
        tier="diagnostic",
    )


def apply_work_patch(
    service: ProjectService,
    execution: AgentTaskExecution | None,
    patch_text: str,
    *,
    prepare_candidate: Callable[[str], PreparedWorkPatch],
    source_operation_id: str | None,
    source_effect_id: str | None,
    canonical_matches: Callable[[Patch, Patch], bool],
    canonical_binding_error: str,
    rejected_patch_error: str,
    proposal_ids_for_patch: Callable[[Patch], list[str]],
    bounded_messages: Callable[..., list[str]],
    cancelled: Callable[[], bool] | None = None,
    under_lock: Callable[[], None] | None = None,
    prior_commit_status: Literal["present", "unknown"] | None = None,
) -> tuple[GraphUpdateResult | None, DeliverableFailure | None]:
    """Validate and atomically commit one candidate prepared by its concrete owner.

    A transport failure is classified by how far the commit got: before the
    append it is absent, after it present, and inside it what the commit point
    reported. An unknown commit is never retried here (invariants 6 and 6b).
    ``under_lock`` runs once the canonical run lock is owned and before anything
    is read or appended; an exception it raises leaves history untouched.
    ``prior_commit_status`` is what an earlier attempt with the same source
    binding established; a failure before this attempt's history check keeps it.
    """

    if execution is not None:
        execution.store.record_agent_task_patch_output(execution.operation_id, patch_text)
        execution.store.record_agent_task_receipt(
            execution.operation_id,
            "patch_retained",
            {"byte_length": len(patch_text.encode("utf-8")), "file_name": "patch.json"},
            tier="diagnostic",
        )
    change_summary: tuple[str, ...] = ()
    proposal_ids: tuple[str, ...] = ()
    canonical_patch: Patch | None = None
    commit_phase: Literal["before", "appending", "committed"] = "before"
    try:
        candidate = prepare_candidate(patch_text)
        patch = candidate.patch
        change_summary = candidate.change_summary
        proposal_ids = candidate.proposal_ids
        _record_patch_receipt(
            execution,
            patch,
            byte_length=len(patch_text.encode("utf-8")),
        )
        if not patch.ops:
            return GraphUpdateResult(status="none"), None
        workspace = service.history.workspace
        with workspace.run_lock(
            on_wait=(
                (lambda message: _record_work_lock_wait(execution, message, workspace.location))
                if execution is not None
                else None
            ),
            on_lost=(
                (lambda message: _record_work_lock_lost(execution, message, workspace.location))
                if execution is not None
                else None
            ),
            cancelled=(
                execution.control.pause_requested.is_set if execution is not None else cancelled
            ),
        ) as lease:
            lease.assert_owned()
            if under_lock is not None:
                under_lock()
                lease.assert_owned()
            if source_operation_id:
                matches = [
                    item
                    for item in service.history.load_patches()
                    if (
                        item.source_effect_id == source_effect_id
                        if source_effect_id is not None
                        else item.source_operation_id == source_operation_id
                    )
                    and item.admission == "accepted"
                ]
                if len(matches) > 1:
                    raise ValueError("One agent effect has multiple canonical Patch commits.")
                if matches:
                    canonical_patch = matches[0]
                    if not canonical_matches(canonical_patch, patch):
                        raise ValueError(canonical_binding_error)
                    # The commit is present from here on, even if materializing it fails.
                    commit_phase = "committed"
                    result = service.history.current_materialization()
                    appended = canonical_patch
                else:
                    commit_phase = "appending"
                    appended, result = service.history.append(
                        patch,
                        discard_on_reject=True,
                    )
            else:
                commit_phase = "appending"
                appended, result = service.history.append(
                    patch,
                    discard_on_reject=True,
                )
            commit_phase = "committed"
    except PatchRejected as exc:
        messages = [item.message for item in exc.report.messages if item.level == "reject"]
        detail = "; ".join(messages) or str(exc) or rejected_patch_error
        if execution is not None:
            execution.store.record_agent_task_receipt(
                execution.operation_id,
                "patch_rejected",
                {"messages": [item.model_dump(mode="json") for item in exc.report.messages[:16]]},
                tier="diagnostic",
            )
        return None, DeliverableFailure(
            detail,
            correctable=True,
            change_summary=change_summary,
            proposal_ids=proposal_ids,
        )
    except ReplayHalted as exc:
        # Canonical history is read-only until a human repairs it. That is not
        # a lost link, so it stays a non-correctable rejection.
        return None, DeliverableFailure(
            str(exc),
            correctable=False,
            change_summary=change_summary,
            proposal_ids=proposal_ids,
        )
    except StateUnavailable as exc:
        commit_status: Literal["absent", "present", "unknown"]
        if commit_phase == "committed":
            commit_status = "present"
        elif commit_phase == "appending" and isinstance(exc, BatchPublishFailed):
            commit_status = exc.commit_status
        elif commit_phase == "appending" and isinstance(exc, RunLockOwnershipLost):
            # The append's own lease is also checked after publication, so a
            # lost lease there cannot say which side of the commit it was on.
            commit_status = "unknown"
        elif commit_phase == "before" and prior_commit_status is not None:
            # This attempt never read history, so it has no evidence to lower
            # what an earlier attempt established.
            commit_status = prior_commit_status
        else:
            # Before the commit point, or inside append before it published:
            # history reports a failed publication as BatchPublishFailed.
            commit_status = "absent"
        return None, DeliverableFailure(
            str(exc),
            correctable=False,
            change_summary=change_summary,
            proposal_ids=proposal_ids,
            commit_status=commit_status,
        )
    except ValueError as exc:
        return None, DeliverableFailure(
            str(exc),
            correctable=True,
            change_summary=change_summary,
            proposal_ids=proposal_ids,
            code=exc.code if isinstance(exc, AgentAuthorizerDeparted) else None,
        )

    if canonical_patch is not None:
        change_summary = tuple(canonical_patch.change_summary)
        proposal_ids = tuple(proposal_ids_for_patch(canonical_patch))
    report = result.reports[appended.revision]
    _record_patch_applied_receipt(execution, result.state)
    return (
        GraphUpdateResult(
            status="applied",
            applied_revision=appended.revision,
            change_summary=list(change_summary),
            proposal_ids=list(proposal_ids),
            validation_messages=bounded_messages(*(item.message for item in report.flags)),
        ),
        None,
    )


def read_correction_patch(
    read_patch: Callable[[], str | None],
) -> CorrectionPatchRead:
    """Read a completed correction's candidate for live validation by its owner."""

    try:
        corrected = read_patch()
    except (OSError, StateUnavailable, ValueError) as exc:
        return CorrectionPatchRead(text=None, problem="unreadable", detail=str(exc))
    if corrected is None:
        return CorrectionPatchRead(text=None, problem="missing")
    return CorrectionPatchRead(text=corrected)


def settle_graph_repair_patch(
    outcome: _ProviderOutcome,
    *,
    provider: str,
    read_patch: Callable[[], str | None],
    apply_patch: Callable[[str], tuple[GraphUpdateResult | None, DeliverableFailure | None]],
    bounded_messages: Callable[..., list[str]],
    record_rejection: Callable[[GraphUpdateResult], None],
) -> GraphRepairPatchResult:
    """Read and apply a repaired Patch after its owner-specific correction prompt."""

    if not outcome.completed:
        if outcome.failed or outcome.paused:
            return GraphRepairPatchResult()
        return GraphRepairPatchResult(
            frames=(_sse(AgentEvent(event="error", text=f"{provider} produced no result.")),)
        )
    try:
        patch_text = read_patch()
    except (OSError, StateUnavailable, ValueError) as exc:
        return GraphRepairPatchResult(
            frames=(
                _sse(
                    AgentEvent(
                        event="error",
                        text=f"The repaired patch could not be read: {exc}",
                    )
                ),
            )
        )
    if patch_text is None:
        return GraphRepairPatchResult(
            frames=(_sse(AgentEvent(event="error", text="The repair did not write patch.json.")),)
        )
    try:
        graph_update, failure = apply_patch(patch_text)
    except RunLockCancelled:
        return GraphRepairPatchResult(
            frames=(
                _sse(
                    AgentEvent(
                        event="paused",
                        text=(
                            "Paused while waiting for canonical state. The retained patch is "
                            "preserved."
                        ),
                    )
                ),
            )
        )
    if graph_update is None:
        assert failure is not None
        graph_update = failed_graph_update(
            failure,
            bounded_messages=bounded_messages,
            correction_rounds=1,
        )
        record_rejection(graph_update)
    return GraphRepairPatchResult(patch_text=patch_text, graph_update=graph_update)


# The concrete owners historically exposed these private names to their focused
# helpers and tests. Keep that vocabulary while moving the shared values here.
_AppliedWorkTurn = AppliedWorkTurn
_ComposedWorkPrompt = ComposedWorkPrompt
_CorrectionPatchRead = CorrectionPatchRead
_DeliverableFailure = DeliverableFailure
_DeliverableRead = DeliverableRead
_DeliverableStep = DeliverableStep
_PreparedWorkPatch = PreparedWorkPatch
_ResolvedWorkExecution = ResolvedWorkExecution
_RetryDeliverableBaseline = RetryDeliverableBaseline
_SettledWorkDeliverables = SettledWorkDeliverables
_StagedWorkInputs = StagedWorkInputs
_WorkValidatorMailboxLifecycle = WorkValidatorMailboxLifecycle
