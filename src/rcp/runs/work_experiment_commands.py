"""A Work turn's ``episode`` command: Experiments its human asked for, and episode controls."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from rcp.agents.command_protocol import (
    CommandResponse,
    EpisodeCommandRequest,
    EpisodeControlArguments,
    ExperimentKickoffArguments,
)
from rcp.agents.staged_command_client import (
    EPISODE_OVERRIDE_BLOCKERS,
    EPISODE_RESUME,
    episode_control_usage,
)
from rcp.approval_actions import AutoResearchAction, ExperimentStartAction
from rcp.plan_folder import plan_folder_contract
from rcp.runs.approval_cards import (
    APPROVAL_OUTCOMES,
    PLAN_RUN_HERE,
    PLAN_RUN_HERE_MEANING,
    approval_pins,
)
from rcp.runs.experiment_admission import (
    WorkExperimentResume,
    WorkExperimentResumer,
    experiment_node,
)
from rcp.runs.work_episode_controls import (
    _AUTO_RESEARCH_RECEIPT,
    EpisodeRefused,
    WorkEpisodeAct,
    chat_started_episode,
    control_own_turn,
    handle_work_episode_controls,
    intent_sha256,
    member_spoke,
    previous_receipt,
    refuse_episode,
    refuse_woken_override,
    stop_own_episode,
    turn_keyed_branch_id,
    turn_keyed_id,
    turn_lineage,
)
from rcp.service import ProjectService
from rcp.storage.approval_cards import PLAN_CARD_RAISED_RECEIPT

if TYPE_CHECKING:
    from collections.abc import Callable

    from rcp.background import AgentTaskExecution
    from rcp.plan_folder import PlanFile
    from rcp.projects import ProjectCatalog
    from rcp.storage import AgentTaskRecord, AppStore, EpisodeRecord
    from rcp.storage.question_models import QuestionOrigin
    from rcp.transport.workspace_mailbox import RunStageMailbox

logger = logging.getLogger(__name__)

_RECEIPT = "work_experiment_kickoff"
_RECEIPT_BOOKKEEPING = frozenset(
    {"phase", "kickoff_id", "intent_sha256", "goal", "question_id", "expected_sha256"}
)
_RESUME_RECEIPT = "work_experiment_resume"


def work_experiment_allowed(execution: AgentTaskExecution | None) -> bool:
    """Only a human's ordinary Work chat, or a wake in it, may raise an Experiment plan card."""

    return (
        execution is not None
        and execution.experiment_card_raiser is not None
        and member_work_chat_turn(execution)
    )


def member_work_chat_turn(execution: AgentTaskExecution | None) -> bool:
    """A human's ordinary Work chat turn, or a wake in it, acting for that human.

    An Experiment turn starting another would chain episodes nobody authorized,
    an artifact edit is scoped to its artifact, and a graph repair to its Patch.
    """

    if execution is None:
        return False
    from rcp.runs.tasks.compute_commands import compute_recovery_lineage

    store = execution.store
    task = store.agent_task(execution.operation_id)
    lineage = compute_recovery_lineage(
        store, execution.operation_id, continuation=execution.continuation
    )
    # Graph repair only reflects the turn's finished work; it authorizes no new effect.
    if execution.continuation == "graph_repair" or any(
        store.agent_task_continuation_cause(operation_id) == "graph_repair"
        for operation_id in lineage
    ):
        return False
    return (
        task is not None
        and task.kind in {"node_chat", "project_chat"}
        and task.episode_id is None
        and task.request.get("mode") == "work"
        and task.request.get("patch_kind", "work") == "work"
        and task.dispatch_authority is not None
        and task.dispatch_authority.is_work_chat
        and not task.request.get("artifact_edit")
    )


def paused_experiment_refusal(
    project_id: str, episode: EpisodeRecord | None, store: AppStore
) -> str | None:
    """Why ``episode`` cannot resume with its unused turns, or None when it can.

    Only an Experiment that paused for its human resumes this way; one that ran
    out of turns or finished takes Add N turns or a new episode instead.
    """

    if episode is None or episode.project_id != project_id:
        return "No such episode in this project."
    if episode.mode != "experiment_loop":
        return "Only an Experiment episode can be resumed."
    if episode.ending != "human_pause":
        return "Only an Experiment that paused for its human can be resumed."
    if store.episode_continuation(episode.episode_id) is not None:
        return "This episode has already been continued."
    if unused_turns(episode) < 1:
        return "This episode has no unused turns."
    return None


def unused_turns(episode: EpisodeRecord) -> int:
    return episode.invocation_ceiling - episode.invocations_used


def handle_work_episode_command(
    execution: AgentTaskExecution,
    mailbox: RunStageMailbox | None,
    request: EpisodeCommandRequest,
) -> CommandResponse:
    """Route a Work turn's ``episode`` command to its control; plans are files instead.

    Resume of an Experiment that ended to wait for its human continues it with
    its unused turns; resume of a live episode resumes its paused turn.
    """

    arguments = request.arguments
    if isinstance(arguments, ExperimentKickoffArguments):
        return CommandResponse(
            request_id=request.request_id,
            status="invalid",
            message="Write the plan as a file in plans/ instead; RCP raises the card when "
            "this turn ends.",
            result={"code": "plan_files_replace_kickoff"},
        )
    if not isinstance(arguments, EpisodeControlArguments):
        return handle_work_episode_controls(execution, mailbox, request, arguments)
    if arguments.action == "stop":
        return stop_own_episode(execution, request, arguments.episode_id)
    from rcp.api.episode_routes import _newest_chain_member

    named = execution.store.episode(arguments.episode_id)
    episode = None if named is None else _newest_chain_member(execution.store, named)
    if episode is not None and (episode.mode == "auto_research" or episode.ending is None):
        return control_own_turn(execution, request, arguments.episode_id, "resume")
    return _schedule_work_experiment_resume(
        execution, request, episode, override_blockers=arguments.override_blockers
    )


def _schedule_work_experiment_resume(
    execution: AgentTaskExecution,
    request: EpisodeCommandRequest,
    episode: EpisodeRecord | None,
    *,
    override_blockers: bool,
) -> CommandResponse:
    """Record the resume of the chain's current episode; it starts once this turn succeeds.

    The paused episode resumes its own session, which is usually this chat's,
    and this turn's Patch lands only when the turn ends, so nothing starts now.
    """

    woken = refuse_woken_override(execution, request, override_blockers)
    if woken is not None:
        return woken
    store = execution.store
    task = store.agent_task(execution.operation_id)
    refusal = (
        "Experiment resume is unavailable for this turn."
        if task is None
        else paused_experiment_refusal(task.project_id, episode, store)
    )
    if refusal is not None:
        return CommandResponse(request_id=request.request_id, status="invalid", message=refusal)
    assert episode is not None and task is not None
    root = store.agent_task(episode.root_operation_id) if episode.root_operation_id else None
    runs_here = root is not None and root.request.get("chat_id") == task.request.get("chat_id")
    if not (runs_here or chat_started_episode(store, task, episode.episode_id)):
        return CommandResponse(
            request_id=request.request_id,
            status="invalid",
            message="This chat may control only an episode it started; tell the human to use Runs.",
            result={"code": "episode_not_started_here"},
        )
    controls = execution.episode_controls
    if controls is None:
        return CommandResponse(
            request_id=request.request_id,
            status="unavailable",
            message="Episode controls are unavailable for this turn.",
        )
    try:
        overridden = controls.check_experiment_resume(
            WorkEpisodeAct(
                source_operation_id=execution.operation_id, episode_id=episode.episode_id
            ),
            override_blockers=override_blockers,
        )
    except EpisodeRefused as exc:
        return refuse_episode(request, exc, offer_override=member_spoke(execution))
    request_id = turn_keyed_id(turn_lineage(execution), "resume", request.idempotency_key)
    store.record_agent_task_receipt(
        execution.operation_id,
        _RESUME_RECEIPT,
        {
            "episode_id": episode.episode_id,
            "request_id": request_id,
            **({"override_blocker_ids": overridden} if overridden else {}),
        },
        tier="diagnostic",
    )
    return CommandResponse(
        request_id=request.request_id,
        status="ok",
        result={
            "disposition": "scheduled",
            "episode_id": episode.episode_id,
            "turns": unused_turns(episode),
        },
    )


def start_scheduled_experiment_resumes(
    store: AppStore, operation_id: str, resumer: WorkExperimentResumer
) -> None:
    """Resume what a finished Work turn scheduled, once it succeeded.

    A failure is recorded on the turn; the Resume button stays available.
    """

    task = store.agent_task(operation_id)
    if task is None or task.status != "succeeded":
        return
    scheduled: dict[str, tuple[str, tuple[str, ...]]] = {}
    for receipt in store.agent_task_receipts_by_category(operation_id, _RESUME_RECEIPT):
        payload = receipt.payload
        granted = payload.get("override_blocker_ids")
        scheduled.setdefault(
            str(payload["episode_id"]),
            (
                str(payload["request_id"]),
                tuple(str(item) for item in granted) if isinstance(granted, list) else (),
            ),
        )
    for episode_id, (request_id, override_blocker_ids) in scheduled.items():
        try:
            resumer(
                WorkExperimentResume(
                    source_operation_id=operation_id,
                    episode_id=episode_id,
                    request_id=request_id,
                    override_blocker_ids=override_blocker_ids,
                )
            )
        except Exception as exc:
            store.record_agent_task_event(
                operation_id,
                f"Experiment episode {episode_id} did not resume: {exc}",
                level="warning",
            )
        else:
            store.record_agent_task_event(operation_id, f"Experiment episode {episode_id} resumed.")


def record_plan_card(
    execution: AgentTaskExecution,
    name: str,
    plan: PlanFile,
    *,
    revises: tuple[str, str] | None = None,
) -> str | None:
    """Record one plan file's card request for when this turn lands, or say why not.

    `revises` names the open card the file was staged from and the version it showed,
    so the card is revised only if nobody changed it during the turn.
    """
    from rcp.runs.questions import work_ask_authorized

    auto = plan.node is None
    category = _AUTO_RESEARCH_RECEIPT if auto else _RECEIPT
    if not (member_work_chat_turn(execution) and work_ask_authorized(execution)):
        return "This turn cannot raise a plan card."
    if execution.experiment_card_raiser is None:
        return "Plan cards are unavailable for this turn."
    store = execution.store
    task = store.agent_task(execution.operation_id)
    assert task is not None
    if auto and task.graph_target.kind != "main":
        return "Auto-research branches from main; propose it from a chat on main."
    intent = intent_sha256(plan.intent())
    lineage = turn_lineage(execution)
    key = f"plan:{name}:{intent[:16]}"
    kickoff_id = (
        turn_keyed_branch_id(lineage, "auto-research", key)
        if auto
        else turn_keyed_id(lineage, "episode", key)
    )
    if not auto:
        assert plan.node is not None
        runtime = store.experiment_loop_runtime(
            task.project_id, plan.node, graph_target=task.graph_target
        )
        if runtime.episode_live:
            return (
                f"{plan.node}'s run is live. Wait for it to end, or ask the human to stop "
                "it, before proposing another plan."
            )
    if previous_receipt(store, (execution.operation_id,), category, kickoff_id=kickoff_id) is None:
        store.record_agent_task_receipt(
            execution.operation_id,
            category,
            {
                "phase": "card_pending",
                "kickoff_id": kickoff_id,
                "intent_sha256": intent,
                "goal": plan.goal,
                "invocation_ceiling": plan.invocation_limit,
                "provider": plan.provider,
                "model": plan.model,
                "reasoning": plan.reasoning,
                **(
                    {
                        "code_worktree": plan.code_worktree,
                        "worktree_repository": plan.worktree_repository,
                        "branch_name": plan.branch_name,
                    }
                    if auto
                    else {"node_id": plan.node}
                ),
                **(
                    {"question_id": revises[0], "expected_sha256": revises[1]}
                    if revises is not None
                    else {}
                ),
            },
            tier="diagnostic",
        )
    return None


def raise_plan_cards(execution: AgentTaskExecution, catalog: ProjectCatalog) -> None:
    """Raise the plan cards a finished Work turn's plan files asked for, from the settled graph.

    Only a succeeded turn raises them. A request from an edited card file names that
    card and the hash it was staged with: it revises the card only while the card still
    carries that hash, and of several such requests in one turn only the last counts.
    Otherwise the edit is reported as the human's to keep. A request with no named card
    (a new file, or an older receipt) revises the chat's open card for its node or
    Auto-research, pending or parked, or raises a new card.
    """

    store = execution.store
    task = store.agent_task(execution.operation_id)
    if task is None or task.status != "succeeded":
        return
    raised = {
        receipt.payload["kickoff_id"]
        for receipt in store.agent_task_receipts_by_category(
            execution.operation_id, PLAN_CARD_RAISED_RECEIPT
        )
    }
    requests = {
        str(receipt.payload["kickoff_id"]): (kind, receipt.payload)
        for category, kind in (
            (_RECEIPT, "experiment_start"),
            (_AUTO_RESEARCH_RECEIPT, "auto_research"),
        )
        for receipt in store.agent_task_receipts_by_category(execution.operation_id, category)
        if receipt.payload.get("phase") == "card_pending"
        and receipt.payload["kickoff_id"] not in raised
    }
    last_for_card = {
        payload["question_id"]: kickoff_id
        for kickoff_id, (_kind, payload) in requests.items()
        if payload.get("question_id")
    }
    for kickoff_id, (_kind, payload) in list(requests.items()):
        if payload.get("question_id") and last_for_card[payload["question_id"]] != kickoff_id:
            _mark_raised(store, execution.operation_id, kickoff_id)
            del requests[kickoff_id]
    if not requests:
        return
    from rcp.runs.agent_threads import task_owner
    from rcp.runs.questions import question_origin, work_command_handler

    origin = question_origin(work_command_handler(execution, None).profile, task)
    service = task_owner(store, task, catalog=catalog)
    assert isinstance(service, ProjectService) and task.authorized_by is not None
    state = service.history.state()
    for kickoff_id, (kind, payload) in requests.items():
        subject = str(payload["node_id"]) if kind == "experiment_start" else "auto_research"
        if _newer_card_for(store, task, origin.owner_id, subject):
            store.record_agent_task_event(
                execution.operation_id,
                f"No plan card for {subject}: a later turn already proposed it.",
                level="warning",
            )
            _mark_raised(store, execution.operation_id, kickoff_id)
            continue
        if kind == "auto_research":
            action = AutoResearchAction.model_validate(
                {
                    "kind": kind,
                    "project_id": task.project_id,
                    "starting_instruction": payload.get(
                        "goal", payload.get("starting_instruction")
                    ),
                    **{
                        key: value
                        for key, value in payload.items()
                        if key not in _RECEIPT_BOOKKEEPING
                    },
                }
            )
            action = _with_worktree_default(service, store, action)
            title = "Auto-research"
        else:
            node = experiment_node(state, subject)
            if node is None:
                store.record_agent_task_event(
                    execution.operation_id,
                    f"No plan card for {subject}: it is not an Experiment on this chat's graph.",
                    level="warning",
                )
                _mark_raised(store, execution.operation_id, kickoff_id)
                continue
            action = ExperimentStartAction.model_validate(
                {
                    "kind": kind,
                    "project_id": task.project_id,
                    "node_id": subject,
                    "branch_id": task.graph_target.branch_id,
                    "goal": payload["goal"],
                    "invocation_ceiling": payload.get(
                        "invocation_ceiling", payload.get("invocation_limit")
                    )
                    or node.invocation_ceiling,
                    "provider": payload["provider"],
                    "model": payload["model"],
                    "reasoning": payload["reasoning"],
                    "run_truth_scope": task.request.get("run_truth_scope"),
                }
            )
            title = node.title
        card = {
            "action": action.model_dump(mode="json"),
            "pinned": approval_pins(service, store, action, task.authorized_by, state=state),
        }
        text = f"Start {title}?"
        open_cards = _open_cards(store, origin, subject)
        target = payload.get("question_id")
        if target is not None:
            open_cards = [item for item in open_cards if item[0] == target]
        kept = None
        revised = bool(open_cards) and (
            store.revise_approval_card(
                open_cards[-1][0],
                revised_by={"kind": "agent", "name": _agent_name(store, origin.owner_id)},
                action=card["action"],
                pinned=card["pinned"],
                question=text,
                operation_id=execution.operation_id,
                raised_kickoff_id=kickoff_id,
                expected_sha256=str(payload["expected_sha256"]) if target else None,
            )
            is not None
        )
        if target is not None and not revised:
            store.record_agent_task_event(
                execution.operation_id,
                f"Plan card for {subject} was not revised: the human changed or closed it "
                "during this turn.",
                level="warning",
            )
            _mark_raised(store, execution.operation_id, kickoff_id)
            continue
        if revised:
            kept = open_cards[-1][0]
            store.record_agent_task_event(
                execution.operation_id, f"Plan card revised for {subject}."
            )
        else:
            key_prefix = "experiment-start" if kind == "experiment_start" else "auto-research"
            kept = store.create_or_get_question(
                origin=origin,
                key=f"{key_prefix}:{kickoff_id}",
                question=text,
                choices=["Approve", "Decline"],
                card=card,
            ).question_id
            _mark_raised(store, execution.operation_id, kickoff_id)
            store.record_agent_task_event(
                execution.operation_id, f"Plan card raised for {subject}."
            )
        for question_id, pinned_sha256 in open_cards:
            if question_id != kept and store.claim_approval_card(question_id, pinned_sha256):
                store.settle_approval_card(question_id, {"outcome": "stale"})


def _open_cards(store: AppStore, origin: QuestionOrigin, subject: str) -> list[tuple[str, str]]:
    """This chat's open cards for the node or Auto-research, oldest first, with their hash."""

    from rcp.plan_folder import open_plan_cards

    return [
        (question_id, card["pinned_sha256"])
        for question_id, card in open_plan_cards(store, origin.project_id, origin.owner_id)
        if _card_subject(card["action"]) == subject
    ]


def _agent_name(store: AppStore, chat_id: str) -> str | None:
    agent = store.agent(chat_id)
    return agent.title if agent is not None else None


def _card_subject(action: dict[str, object]) -> str | None:
    if action["kind"] == "auto_research":
        return "auto_research"
    return str(action["node_id"]) if action["kind"] == "experiment_start" else None


def _with_worktree_default(
    service: ProjectService, store: AppStore, action: AutoResearchAction
) -> AutoResearchAction:
    """A card the agent left the worktree open on opens with what Start would choose."""
    if action.code_worktree is not None or action.worktree_repository is not None:
        return action
    from rcp.api.episode_routes import _resolved_auto_research_start_request
    from rcp.api.episodes import StartEpisodeBody

    try:
        resolved = _resolved_auto_research_start_request(
            service,
            StartEpisodeBody(
                mode="auto_research",
                invocation_ceiling=action.invocation_ceiling,
                starting_instruction=action.starting_instruction,
                provider=action.provider,
                model=action.model,
                reasoning=action.reasoning,
            ),
            store=store,
            project_id=action.project_id,
        )
    except (ValueError, LookupError):
        return action
    return action.model_copy(update={"code_worktree": resolved.code_worktree})


def _mark_raised(store: AppStore, operation_id: str, kickoff_id: str) -> None:
    store.record_agent_task_receipt(
        operation_id, PLAN_CARD_RAISED_RECEIPT, {"kickoff_id": kickoff_id}, tier="diagnostic"
    )


def _newer_card_for(store: AppStore, task: AgentTaskRecord, chat_id: str, subject: str) -> bool:
    """Whether a later turn already raised or revised a card for this node or Auto-research."""
    with store.connection() as connection:
        return (
            connection.execute(
                "SELECT 1 FROM questions q "
                "JOIN approval_cards c ON c.question_id=q.question_id "
                "JOIN graph_runs r ON r.operation_id="
                "coalesce(c.revised_operation_id,json_extract(q.origin_json,'$.operation_id')) "
                "WHERE q.project_id=? AND q.owner_kind='chat' AND q.owner_id=? "
                "AND r.created_at>? AND ("
                "(json_extract(c.action_json,'$.kind')='auto_research' AND ?='auto_research') "
                "OR (json_extract(c.action_json,'$.kind')='experiment_start' "
                "AND json_extract(c.action_json,'$.node_id')=?)) LIMIT 1",
                (task.project_id, chat_id, task.created_at, subject, subject),
            ).fetchone()
            is not None
        )


def raise_pending_experiment_cards(
    store: AppStore, execution_for: Callable[[AgentTaskRecord], AgentTaskExecution]
) -> None:
    """Raise the plan cards a crash or a failed hook left behind, oldest turn first.

    A failure leaves the card pending for the next startup and records why.
    """
    for task in store.pending_experiment_card_tasks():
        try:
            execution = execution_for(task)
            if execution.experiment_card_raiser is not None:
                execution.experiment_card_raiser(execution)
        except Exception as exc:
            logger.exception("Plan card recovery failed for %s", task.operation_id)
            store.record_agent_task_event(
                task.operation_id,
                f"plan_card_raise_failed: {exc}",
                level="warning",
            )


def work_experiment_command_usage(client: str, profile_choices: str) -> str:
    """The Experiment plan card and human-pause resume usage of a Work turn granted ``episode``."""

    return (
        'Experiment resume: when this chat\'s loop status shows ending "human_pause", that '
        "episode stopped to wait for its human. If the human's message says what it waited "
        'for is done ("done" counts) or asks to continue, run '
        f"`{client} {episode_control_usage(EPISODE_RESUME, optional=(EPISODE_OVERRIDE_BLOCKERS,))}` "
        "with the loop status's episode_id. The command checks its gates at once, against the "
        "graph before this turn's Patch: a Decision to decide or a Blocker to resolve must land "
        "in an earlier turn's Patch, or pass the override flag for open Blockers. Never tell "
        "the human to press a button for it: the episode resumes its own session with its "
        "unused turns once this reply ends. Say so in your reply.\n"
        "Experiment change or continue: when the human wants more turns or a changed design "
        "for an Experiment this chat ran, fix the Experiment in your Patch if the design "
        "changes, then use the episode controls above in a later turn: message it while it "
        "runs, or add turns with a note once it has ended. The human's message is the "
        "authorization.\n"
        "Experiment plan card: propose a new episode for the human to review, edit, and Start "
        "only when the human asks to run an Experiment, or the discussion settles on running "
        "one, and no episode of it can resume or take added turns; otherwise use the episode "
        "controls. "
        "Before proposing, audit the Experiment and every node one edge away (its Hypotheses, "
        "Decisions, Blockers, and Evidence). Write or fix the Experiment and its neighbors in "
        "this same turn's Patch: the card appears when the turn ends, drawn from the settled "
        "graph. A node that is missing or not an Experiment by then gets no card and a task "
        "event.\n"
        f"{plan_folder_contract()}\n"
        "The goal is the handoff the experiment agent starts with: what the human asked to "
        "run and the specifics from this chat (settings, data, what to compare). How the "
        "episode runs (who builds what, which agent, receipts to collect) goes in the goal, "
        "never in the Experiment's fields, which state only its scientific design. The limit "
        "defaults to the Experiment's own. Pick the provider, model, and effort that fit the "
        "work, or omit them for Settings. Ready profiles:\n"
        f"{profile_choices}\n"
        "While the Experiment's run is live a new plan for it is refused: message or stop the "
        "run with the episode controls if this chat started it; otherwise ask the human to "
        "stop it in Runs. The question snapshot shows each card's outcome: "
        + "; ".join(f"{outcome}: {meaning}" for outcome, meaning in APPROVAL_OUTCOMES.items())
        + f"; {PLAN_RUN_HERE}: {PLAN_RUN_HERE_MEANING}"
        + " Its ending reaches this chat through the episode mailbox."
    )
