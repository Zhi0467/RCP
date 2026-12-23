"""A member's Work chat runs the episode controls Runs gives that member.

Each action reaches the same function as the member's own control, through
`WorkEpisodeControls`, which the app provides. Only an episode this chat
started is the chat's to control.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from rcp.agents.command_protocol import (
    CommandResponse,
    EpisodeAnswerArguments,
    EpisodeCommandRequest,
    EpisodeEscalateArguments,
    WorkEpisodeControlArguments,
)
from rcp.agents.staged_command_client import (
    DETAILS_FILE_OPTION,
    EPISODE_ADD_TURNS,
    EPISODE_ANSWER,
    EPISODE_ANSWER_FILE,
    EPISODE_BODY,
    EPISODE_ESCALATE,
    EPISODE_MESSAGE,
    EPISODE_NO_WAKE,
    EPISODE_OVERRIDE_BLOCKERS,
    EPISODE_PAUSE,
    EPISODE_RESUME,
    EPISODE_RETRY,
    EPISODE_STOP,
    KICKOFF_LIMIT,
    QUESTION_OPTION,
    episode_control_usage,
)
from rcp.core.project_types import project_type_of
from rcp.limits import AUTO_RESEARCH_PROMPT_FILE_MAX_BYTES
from rcp.runs.experiment_admission import CONTINUATION_BLOCKED

if TYPE_CHECKING:
    from rcp.api.episode_routes import EpisodeMessageSent
    from rcp.background import AgentTaskExecution
    from rcp.storage import AgentTaskRecord, AppStore, EpisodeRecord
    from rcp.transport.workspace_mailbox import RunStageMailbox

_AUTO_RESEARCH_RECEIPT = "work_auto_research_kickoff"
_TURN_CONTROL_RECEIPT = "work_episode_turn_control"
RESTART_RECEIPT = "work_experiment_resume"
RESTART_SETTLED_RECEIPT = "work_experiment_resume_settled"


def escalation_reasons() -> tuple[str, ...]:
    chooser = project_type_of().label_list(project_type_of().chooser_types)
    return (
        "it would spend more turns, compute or money than the approved plan",
        f"the answer would contradict an existing protected belief, a recorded {chooser}, or the approved goal, hypothesis or success measure; choosing among options those already allow is not a change",
        "it cannot be undone or leaves the project: deleting results, merging to main, publishing, sending anything outside",
        "it is a preference only the human holds, and the chat, the handoff, memory and the graph do not answer it",
    )


def escalation_rule() -> str:
    chooser = project_type_of().label_list(project_type_of().chooser_types)
    return (
        f"Answer by default. Before escalating, look the question up in each recorded {chooser} "
        "and belief in the graph, the approved plan, memory, the handoff and the chat. If they "
        "settle it, answer from them and cite where. Escalate only when "
        + "; or ".join(escalation_reasons())
        + ". Anything else is yours to decide, with one line of why. Your answer is your own decision. Never present it as the human's. A sent-back question is yours to answer."
    )


TURN_CONTROL_REFUSALS = {
    "pause": "episode_not_pausable",
    "resume": "episode_not_resumable",
    "retry": "episode_not_retryable",
}
TURN_CONTROL_DISPOSITIONS = {"pause": "paused", "resume": "resumed", "retry": "retried"}


class EpisodeRefused(ValueError):
    """A refused episode action, with the code the member's own control answers."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class WorkEpisodeAct:
    """One member Work turn acting on one episode its chat started."""

    source_operation_id: str
    episode_id: str


@dataclass(frozen=True)
class WorkAutoResearchStart:
    """A human-authorized plan card start with a stable episode id for tap recovery."""

    source_operation_id: str
    episode_id: str
    goal: str
    invocation_ceiling: int
    code_worktree: bool | None
    worktree_repository: str | None
    branch_name: str | None
    provider: str | None
    model: str | None
    reasoning: str | None


@dataclass(frozen=True)
class ExperimentContinuationCheck:
    """What an admissible continuation still depends on when the turn's Patch lands.

    ``closed_status`` is the node's closed status, which this turn's Patch must reopen.
    """

    overridden_blocker_ids: tuple[str, ...] = ()
    closed_status: str | None = None


class WorkEpisodeControls(Protocol):
    """The member's episode controls, each raising `EpisodeRefused` or ValueError."""

    def stop(self, act: WorkEpisodeAct) -> None: ...

    def pause(self, act: WorkEpisodeAct) -> AgentTaskRecord: ...

    def resume_turn(self, act: WorkEpisodeAct) -> AgentTaskRecord: ...

    def retry_turn(self, act: WorkEpisodeAct) -> AgentTaskRecord: ...

    def check_turn_control(self, act: WorkEpisodeAct, action: str) -> None: ...

    def check_experiment_continuation(
        self, act: WorkEpisodeAct, *, turns: int | None, override_blockers: bool
    ) -> ExperimentContinuationCheck: ...

    def add_turns(
        self,
        act: WorkEpisodeAct,
        *,
        invocation_ceiling: int,
        request_id: str,
        note: str | None = None,
        override_blockers: bool = False,
    ) -> EpisodeRecord: ...

    def answer(
        self, act: WorkEpisodeAct, *, question_id: str, answer: str, choices: list[str]
    ) -> None: ...

    def escalate(
        self, act: WorkEpisodeAct, *, question_id: str, question: str | None, details: str | None
    ) -> None: ...

    def message(
        self,
        act: WorkEpisodeAct,
        *,
        body: str,
        invocation_ceiling: int | None,
        request_id: str,
        wake: bool,
    ) -> EpisodeMessageSent: ...


def chat_started_episode(store: AppStore, task: AgentTaskRecord, episode_id: str) -> bool:
    """Whether a Work turn of ``task``'s chat started this episode or the one it continues.

    A continuation, whether this chat's or the member's Add N turns, runs the
    same episode the chat started, so it stays the chat's to control.
    """

    chat_id = task.request.get("chat_id")
    current = store.episode(episode_id)
    seen: set[str] = set()
    while current is not None and current.episode_id not in seen:
        if current.project_id != task.project_id:
            return False
        seen.add(current.episode_id)
        if current.continues_episode_id is None:
            started = store.episode_started_from_chat(current.episode_id)
            return bool(chat_id) and started is not None and started.chat_id == chat_id
        current = store.episode(current.continues_episode_id)
    return False


def runs_in_chat(store: AppStore, task: AgentTaskRecord, episode_id: str) -> bool:
    """Whether this episode is an Experiment whose own chat is ``task``'s chat."""

    episode = store.episode(episode_id)
    if (
        episode is None
        or episode.mode != "experiment_loop"
        or episode.project_id != task.project_id
        or episode.root_operation_id is None
    ):
        return False
    root = store.agent_task(episode.root_operation_id)
    chat_id = task.request.get("chat_id")
    return root is not None and bool(chat_id) and root.request.get("chat_id") == chat_id


def turn_lineage(execution: AgentTaskExecution) -> tuple[str, ...]:
    """This turn's attempts, newest first; the oldest names the turn across retries."""

    from rcp.runs.tasks.compute_commands import compute_recovery_lineage

    return compute_recovery_lineage(
        execution.store, execution.operation_id, continuation=execution.continuation
    )


def turn_keyed_id(lineage: tuple[str, ...], scope: str, key: str | None) -> str:
    """An id a Resume or Retry of this turn names again for the same command key."""

    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:work:{lineage[-1]}:{scope}:{key}"))


def turn_keyed_branch_id(lineage: tuple[str, ...], scope: str, key: str | None) -> str:
    """`turn_keyed_id` in the canonical UUIDv4 form a graph branch id requires."""

    return sha256_uuid4(f"rcp:work:{lineage[-1]}:{scope}:{key}")


def sha256_uuid4(value: str) -> str:
    """Encode a stable identity as the UUIDv4 required for graph branches."""
    digest = hashlib.sha256(value.encode()).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


def read_workspace_text(mailbox: RunStageMailbox, filename: str, label: str) -> str:
    """One nonblank command file from this turn's workspace; ValueError says why not."""

    try:
        text = mailbox.read_text(filename, max_bytes=AUTO_RESEARCH_PROMPT_FILE_MAX_BYTES)
    except FileNotFoundError as exc:
        raise ValueError(f"{label} {filename!r} does not exist in this turn's workspace.") from exc
    if not text.strip():
        raise ValueError(f"{label} {filename!r} must not be blank.")
    return text


def intent_sha256(payload: dict[str, object]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    ).hexdigest()


def previous_receipt(
    store: AppStore, lineage: tuple[str, ...], category: str, **match: str
) -> dict[str, object] | None:
    """The payload an earlier attempt of this turn recorded for the same command."""

    return next(
        (
            receipt.payload
            for operation_id in lineage
            for receipt in store.agent_task_receipts_by_category(operation_id, category)
            if all(receipt.payload.get(name) == value for name, value in match.items())
        ),
        None,
    )


def record_scheduled_restart(
    execution: AgentTaskExecution,
    *,
    action: str,
    episode_id: str,
    request_id: str,
    **details: object,
) -> None:
    """Keep one episode restart for when this turn has succeeded and freed its session."""

    execution.store.record_agent_task_receipt(
        execution.operation_id,
        RESTART_RECEIPT,
        {"action": action, "episode_id": episode_id, "request_id": request_id, **details},
        tier="diagnostic",
    )


def _refuse(request: EpisodeCommandRequest, message: str, code: str | None) -> CommandResponse:
    return CommandResponse(
        request_id=request.request_id,
        status="invalid",
        message=message,
        result={"code": code} if code else {},
    )


OVERRIDE_NEEDS_MEMBER_TURN = "override_needs_member_turn"


def member_spoke(execution: AgentTaskExecution) -> bool:
    """Whether this turn carries the member's own words, not a watcher, mail or Bulletin wake."""
    from rcp.runs.agent_schedules import member_turn

    task = execution.store.agent_task(execution.operation_id)
    return task is not None and member_turn(execution.store, task)


def refuse_woken_override(
    execution: AgentTaskExecution, request: EpisodeCommandRequest, override_blockers: bool
) -> CommandResponse | None:
    """The Blocker override is the member's word, so a woken turn cannot pass it."""

    if not override_blockers or member_spoke(execution):
        return None
    return _refuse(
        request,
        f"{EPISODE_OVERRIDE_BLOCKERS[1]} needs a turn the member started. Tell the member; "
        "they can continue it anyway from Runs or by replying here.",
        OVERRIDE_NEEDS_MEMBER_TURN,
    )


def refuse_episode(
    request: EpisodeCommandRequest, exc: EpisodeRefused, *, offer_override: bool = False
) -> CommandResponse:
    """The member control's refusal; on a member's turn, one only open Blockers cause
    names the override flag."""

    message = str(exc)
    if offer_override and exc.code == CONTINUATION_BLOCKED:
        message += (
            f" If the member confirms, run it again with {EPISODE_OVERRIDE_BLOCKERS[1]} "
            "to continue anyway."
        )
    return _refuse(request, message, exc.code)


def _unavailable(request: EpisodeCommandRequest, message: str) -> CommandResponse:
    return CommandResponse(request_id=request.request_id, status="unavailable", message=message)


def _ok(request: EpisodeCommandRequest, **result: object) -> CommandResponse:
    return CommandResponse(request_id=request.request_id, status="ok", result=result)


def _attempt(
    request: EpisodeCommandRequest,
    default_code: str,
    action: Callable[[], CommandResponse],
    *,
    offer_override: bool = False,
) -> CommandResponse:
    try:
        return action()
    except EpisodeRefused as exc:
        return refuse_episode(request, exc, offer_override=offer_override)
    except ValueError as exc:
        return _refuse(request, str(exc), default_code)


def project_episode(
    execution: AgentTaskExecution, request: EpisodeCommandRequest, episode_id: str
) -> tuple[WorkEpisodeControls, WorkEpisodeAct] | CommandResponse:
    """The controls and act for any episode of this project, as the member's Runs card has."""

    controls = execution.episode_controls
    if controls is None or execution.store.agent_task(execution.operation_id) is None:
        return _unavailable(request, "Episode controls are unavailable for this turn.")
    return controls, WorkEpisodeAct(
        source_operation_id=execution.operation_id, episode_id=episode_id
    )


def own_episode(
    execution: AgentTaskExecution,
    request: EpisodeCommandRequest,
    episode_id: str,
    *,
    or_runs_here: bool = False,
) -> tuple[WorkEpisodeControls, WorkEpisodeAct] | CommandResponse:
    """The controls and act for an episode this chat started, or the refusal.

    ``or_runs_here`` also admits the Experiment whose own chat this is.
    """

    store = execution.store
    task = store.agent_task(execution.operation_id)
    if (
        task is not None
        and not chat_started_episode(store, task, episode_id)
        and not (or_runs_here and runs_in_chat(store, task, episode_id))
    ):
        return _refuse(
            request,
            "This chat may control only an episode it started or its own Experiment, and "
            "answer only one it started; tell the human to use Runs.",
            "episode_not_started_here",
        )
    return project_episode(execution, request, episode_id)


def stop_own_episode(
    execution: AgentTaskExecution, request: EpisodeCommandRequest, episode_id: str
) -> CommandResponse:
    """Stop an episode this chat started or runs, now, as the member's Stop would.

    Stop is a graceful fence that changes no graph, so it does not wait for this
    turn's Patch: the running turn finishes and nothing continues it.
    """

    owned = own_episode(execution, request, episode_id, or_runs_here=True)
    if isinstance(owned, CommandResponse):
        return owned
    controls, act = owned
    store = execution.store
    from rcp.api.episode_routes import _newest_chain_member

    started = store.episode(episode_id)
    assert started is not None
    episode = _newest_chain_member(store, started)

    def stop() -> CommandResponse:
        if episode.stop_requested_at is None:
            controls.stop(act)
            store.record_agent_task_event(
                execution.operation_id, f"Episode {episode.episode_id} is stopping."
            )
        current = store.episode(episode.episode_id)
        assert current is not None
        return _ok(
            request,
            disposition="stopped" if current.status == "stopped" else "stopping",
            episode_id=current.episode_id,
            status=current.status,
        )

    return _attempt(request, "episode_not_stoppable", stop)


def control_own_turn(
    execution: AgentTaskExecution,
    request: EpisodeCommandRequest,
    episode_id: str,
    action: str,
) -> CommandResponse:
    """Pause, resume or retry the episode's current turn, as its Runs card button does.

    A replay of the same key answers with the turn it already controlled. A resume or
    retry of the Experiment whose own chat this is waits for this turn, which holds
    its session.
    """

    owned = own_episode(execution, request, episode_id, or_runs_here=True)
    if isinstance(owned, CommandResponse):
        return owned
    controls, act = owned
    store = execution.store
    lineage = turn_lineage(execution)
    source = store.agent_task(execution.operation_id)
    if action != "pause" and source is not None and runs_in_chat(store, source, episode_id):

        def schedule() -> CommandResponse:
            controls.check_turn_control(act, action)
            record_scheduled_restart(
                execution,
                action=action,
                episode_id=episode_id,
                request_id=turn_keyed_id(lineage, action, request.idempotency_key),
            )
            return _ok(
                request,
                disposition="scheduled",
                starts="when_this_turn_ends",
                episode_id=episode_id,
            )

        return _attempt(request, TURN_CONTROL_REFUSALS[action], schedule)
    previous = previous_receipt(
        store,
        lineage,
        _TURN_CONTROL_RECEIPT,
        action=action,
        episode_id=episode_id,
        key=str(request.idempotency_key),
    )
    if previous is not None:
        return _ok(
            request,
            disposition="existing",
            episode_id=episode_id,
            operation_id=previous["operation_id"],
        )

    def control() -> CommandResponse:
        task = {
            "pause": controls.pause,
            "resume": controls.resume_turn,
            "retry": controls.retry_turn,
        }[action](act)
        store.record_agent_task_receipt(
            execution.operation_id,
            _TURN_CONTROL_RECEIPT,
            {
                "action": action,
                "episode_id": episode_id,
                "key": str(request.idempotency_key),
                "operation_id": task.operation_id,
            },
            tier="diagnostic",
        )
        store.record_agent_task_event(
            execution.operation_id, f"Episode {episode_id} turn {task.operation_id}: {action}."
        )
        return _ok(
            request,
            disposition=TURN_CONTROL_DISPOSITIONS[action],
            episode_id=episode_id,
            operation_id=task.operation_id,
            status=task.status,
        )

    return _attempt(request, TURN_CONTROL_REFUSALS[action], control)


def handle_work_episode_controls(
    execution: AgentTaskExecution,
    mailbox: RunStageMailbox | None,
    request: EpisodeCommandRequest,
    arguments: WorkEpisodeControlArguments | EpisodeAnswerArguments | EpisodeEscalateArguments,
) -> CommandResponse:
    """Pause, retry or answer an episode this chat started; add turns to or message any."""

    if isinstance(arguments, (EpisodeAnswerArguments, EpisodeEscalateArguments)):
        question = execution.store.get_question(arguments.question_id)
        if question is None or question.origin.owner_kind != "episode":
            return _refuse(request, "No such child question.", "question_not_found")
        owned = own_episode(execution, request, question.origin.owner_id)
        if isinstance(owned, CommandResponse):
            return owned
        controls, act = owned
        if isinstance(arguments, EpisodeEscalateArguments):
            from rcp.runs.questions import (
                QuestionInputRefused,
                read_question_details,
                require_readable_question,
            )

            try:
                require_readable_question(arguments.question or "", [])
            except QuestionInputRefused as exc:
                return exc.response(request.request_id)

            def escalate() -> CommandResponse:
                try:
                    details = (
                        read_question_details(mailbox, arguments.details_file)
                        if arguments.details_file
                        else None
                    )
                except QuestionInputRefused as exc:
                    return exc.response(request.request_id)
                controls.escalate(
                    act,
                    question_id=arguments.question_id,
                    question=arguments.question,
                    details=details,
                )
                return _ok(request, disposition="escalated", question_id=arguments.question_id)

            return _attempt(request, "episode_escalate_refused", escalate)
        if mailbox is None:
            return _unavailable(request, "Episode answers are unavailable for this turn.")

        def answer() -> CommandResponse:
            controls.answer(
                act,
                question_id=arguments.question_id,
                answer=read_workspace_text(mailbox, arguments.answer_file, "Answer file"),
                choices=arguments.choices,
            )
            return _ok(request, disposition="answered", question_id=arguments.question_id)

        return _attempt(request, "episode_answer_refused", answer)
    if arguments.action in ("pause", "retry"):
        return control_own_turn(execution, request, arguments.episode_id, arguments.action)
    owned = project_episode(execution, request, arguments.episode_id)
    if isinstance(owned, CommandResponse):
        return owned
    controls, act = owned
    lineage = turn_lineage(execution)
    request_id = turn_keyed_id(lineage, arguments.action, request.idempotency_key)
    if arguments.action == "add_turns":
        assert arguments.invocation_limit is not None
        woken = refuse_woken_override(execution, request, arguments.override_blockers)
        if woken is not None:
            return woken
        limit = arguments.invocation_limit
        note = None
        if arguments.body_file is not None:
            if mailbox is None:
                return _unavailable(request, "Episode notes are unavailable for this turn.")
            try:
                note = read_workspace_text(mailbox, arguments.body_file, "Note file")
            except ValueError as exc:
                return _refuse(request, str(exc), None)
        from rcp.api.episode_routes import _newest_chain_member
        from rcp.runs.work_experiment_commands import schedule_experiment_continuation

        named = execution.store.episode(arguments.episode_id)
        if named is not None and named.mode == "experiment_loop":
            return schedule_experiment_continuation(
                execution,
                request,
                _newest_chain_member(execution.store, named),
                turns=limit,
                note=note,
                override_blockers=arguments.override_blockers,
            )

        def add_turns() -> CommandResponse:
            continuation = controls.add_turns(
                act,
                invocation_ceiling=limit,
                request_id=request_id,
                note=note,
                override_blockers=arguments.override_blockers,
            )
            execution.store.record_agent_task_event(
                execution.operation_id,
                f"Episode {arguments.episode_id} continues as {continuation.episode_id}.",
            )
            return _ok(
                request,
                disposition="continued",
                episode_id=continuation.episode_id,
                continues_episode_id=arguments.episode_id,
                status=continuation.status,
                invocation_limit=continuation.invocation_ceiling,
            )

        return _attempt(
            request,
            "episode_not_continuable",
            add_turns,
            offer_override=member_spoke(execution),
        )
    assert arguments.body_file is not None
    if mailbox is None:
        return _unavailable(request, "Episode messages are unavailable for this turn.")
    try:
        body = read_workspace_text(mailbox, arguments.body_file, "Body file")
    except ValueError as exc:
        return _refuse(request, str(exc), None)

    def message() -> CommandResponse:
        from rcp.runs.experiment_loop import experiment_mail_wait

        sent, woke = controls.message(
            act,
            body=body,
            invocation_ceiling=arguments.invocation_limit,
            request_id=request_id,
            wake=not arguments.no_wake,
        )
        recipient = execution.store.episode(sent.episode_id)
        wait = (
            None
            if recipient is None or recipient.control_node_id is None
            else experiment_mail_wait(execution.store, recipient)
        )
        return _ok(
            request,
            disposition="sent",
            message_id=sent.message_id,
            episode_id=sent.episode_id,
            delivered=sent.delivered_at is not None,
            read_at=(
                "now"
                if woke
                else "delivered"
                if sent.delivered_at is not None
                else wait or "next_turn"
            ),
        )

    return _attempt(request, "episode_message_refused", message)


def work_auto_research_command_usage(orchestrator_profiles: str) -> str:
    """The Auto-research plan card usage of a Work turn granted ``episode``."""

    from rcp.runs.approval_cards import APPROVAL_OUTCOMES

    return (
        "Auto-research plan card: propose one only when the human asks for Auto-research, "
        "as a plans/ file with kind auto_research and no node, from a chat on main. The goal is "
        "what the human asked the orchestrator to pursue, with the specifics from this chat; "
        "the limit is the orchestrator's turn budget. code_worktree gives it a code worktree, "
        "worktree_repository names its one writable repository, branch_name names the branch. "
        "Omit any of these, and the provider, model, and effort, for Settings. Ready "
        "orchestrator profiles:\n"
        f"{orchestrator_profiles}\n"
        "The question snapshot shows the card outcome: "
        + "; ".join(f"{outcome}: {meaning}" for outcome, meaning in APPROVAL_OUTCOMES.items())
    )


def work_episode_control_usage(client: str) -> str:
    """Controls a Work turn has over the project's Experiment and Auto-research episodes."""

    from rcp.agents.prompts import EPISODE_MAILBOX_RULES, MAIL_SEND_RULE

    add_turns = episode_control_usage(
        EPISODE_ADD_TURNS,
        required=(KICKOFF_LIMIT,),
        optional=(EPISODE_BODY, EPISODE_OVERRIDE_BLOCKERS),
    )
    message = episode_control_usage(
        EPISODE_MESSAGE, required=(EPISODE_BODY,), optional=(EPISODE_NO_WAKE,)
    )
    return (
        "Episode controls (Experiments and Auto-research alike):\n"
        f"{EPISODE_MAILBOX_RULES}\n"
        f"{escalation_rule()}\n"
        f"Answer a child question with `{client} {episode_control_usage(EPISODE_ANSWER, required=(EPISODE_ANSWER_FILE,))} [--choice <choice>]`.\n"
        f"Escalate with `{client} {episode_control_usage(EPISODE_ESCALATE, optional=(QUESTION_OPTION, DETAILS_FILE_OPTION))}`; reword only an unclear question. question_with_human means the human now holds it; question_sent_back means you must answer.\n"
        "Message and add turns reach any episode of this project, as the human's Runs card "
        "would. Stop, pause, resume and retry act only on episodes this chat started and on "
        "this chat's own Experiment; tell the human to use Runs for any other. A restart of an "
        "Experiment that answers `scheduled` starts when this turn ends. Each direct child "
        "episode shows its Runs health, recommendation and turn. Pick the control from those, never "
        "from status alone: a running episode whose turn failed shows turn failed.\n"
        f"- Any state: `{client} {message}` mails it direction. {MAIL_SEND_RULE}\n"
        f"- Not ended: `{client} {episode_control_usage(EPISODE_STOP)}` stops it gracefully: "
        "the running turn finishes, then it ends.\n"
        f"- turn running: `{client} {episode_control_usage(EPISODE_PAUSE)}` pauses it.\n"
        f"- turn paused: `{client} {episode_control_usage(EPISODE_RESUME)}` resumes it in "
        "its session.\n"
        f"- turn failed: `{client} {episode_control_usage(EPISODE_RETRY)}` retries it.\n"
        "- Ended with unused turns, an Experiment that waited for its human included: "
        f"`{client} {episode_control_usage(EPISODE_RESUME, optional=(EPISODE_OVERRIDE_BLOCKERS,))}` "
        "continues its session with its unused turns. When those are too few for the work "
        "left, such as a full run plus fixing what it breaks, add turns instead with a limit "
        "sized for that work.\n"
        f"- Ended otherwise: `{client} {add_turns}` continues it on the same branch, code "
        "worktree, and session. The optional body file is a note the continued agent reads "
        "first.\n"
        f"An open Blocker refuses both. Pass `{EPISODE_OVERRIDE_BLOCKERS[1]}` only when the "
        "member asked to continue past that Blocker, or confirms after the refusal.\n"
        "Every correction says what changed and which node to re-read. A graph change lands "
        "with your Patch at the end of this turn. An Experiment you resume or add turns to "
        "starts after that, so do both in one turn. Message a running episode, or add turns to "
        "an Auto-research episode, in a later turn, once the Patch has landed. If the "
        "run must not start another turn on the old design, stop it; once it has ended, add "
        "turns with a note. The Bulletin is for everyone on the branch, never for steering one "
        "run. The same key replays the same action after a Resume or Retry."
    )
