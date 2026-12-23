from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from rcp.agents.project_repositories import write_repositories
from rcp.control import (
    ExperimentControlState,
    ExperimentOperationalState,
    ExperimentSessionBinding,
    derive_experiment_control_state,
)
from rcp.core.models import AuthorizedHuman, Experiment, ExperimentDecisionPin, GraphState
from rcp.core.transition_models import GraphTargetRef
from rcp.service import ProjectService, RunRequest
from rcp.storage import AgentTaskRecord, AppStore, EpisodeRecord, ExperimentLoopRuntime
from rcp.storage.models import ACTIVE_AGENT_TASK_STATUSES, AWAITING_HUMAN_AGENT_TASK_STATUSES

if TYPE_CHECKING:
    from rcp.background import AgentTaskExecution, BackgroundAgentTasks


def experiment_control(
    store: AppStore,
    project_id: str,
    state: GraphState,
    experiment_id: str,
    *,
    graph_target: GraphTargetRef,
) -> tuple[ExperimentLoopRuntime, ExperimentControlState]:
    """Derive one Experiment's operational and semantic control state together.

    Deriving is also where a graceful stop is reconciled, so the same joint
    handoff settles identically after a restart without anyone replaying it.
    A caller that can reach reconciliation must already hold the canonical
    project operation lock; this helper deliberately does not reacquire it.
    """

    runtime = store.experiment_loop_runtime(
        project_id,
        experiment_id,
        graph_target=graph_target,
    )
    if runtime.stop_requested and not runtime.stop_settled and not runtime.task_active:
        store.settle_experiment_loop_stop(
            project_id,
            experiment_id,
            episode_id=runtime.episode_id,
            graph_target=graph_target,
        )
        runtime = store.experiment_loop_runtime(
            project_id,
            experiment_id,
            graph_target=graph_target,
        )
    return runtime, experiment_control_from_runtime(state, experiment_id, runtime)


def continuation_control(
    store: AppStore,
    project_id: str,
    state: GraphState,
    experiment_id: str,
    *,
    graph_target: GraphTargetRef,
    source_episode_id: str,
) -> ExperimentControlState:
    """Control for continuing ``source_episode_id`` in its own chat.

    Watchers belong to the chat, so continuing the ended newest episode inherits
    the jobs its turns left running, and their finish wakes the continuation.
    Only a start in another chat has to wait for them.
    """

    runtime, control = experiment_control(
        store, project_id, state, experiment_id, graph_target=graph_target
    )
    if not (
        runtime.detached_work_active
        and runtime.episode_exited
        and runtime.episode_id == source_episode_id
    ):
        return control
    return experiment_control_from_runtime(
        state, experiment_id, runtime.model_copy(update={"detached_work_active": False})
    )


def experiment_control_from_runtime(
    state: GraphState,
    experiment_id: str,
    runtime: ExperimentLoopRuntime,
) -> ExperimentControlState:
    """Combine graph authority with one already-projected operational runtime."""

    pins = [ExperimentDecisionPin.model_validate(item) for item in runtime.decision_bundle]
    return derive_experiment_control_state(
        state,
        experiment_id,
        {experiment_id} if runtime.active else set(),
        episode_id=runtime.episode_id,
        invocations_used=runtime.invocations_used,
        invocation_ceiling=runtime.invocation_ceiling,
        paused=runtime.paused,
        detached_work_active=runtime.detached_work_active,
        episode_decision_bundle=pins if runtime.episode_id is not None else None,
        operational=experiment_operational_state(runtime),
        overridden_blocker_ids=() if runtime.episode_exited else runtime.overridden_blocker_ids,
    )


def experiment_operational_state(runtime: ExperimentLoopRuntime) -> ExperimentOperationalState:
    """Project the loop runtime onto the operational block Runs reads.

    The native session id itself stays in the backend; whether one is bound is
    the only part of it the human needs.
    """

    return ExperimentOperationalState(
        task_active=runtime.task_active,
        detached_work_active=runtime.detached_work_active,
        watcher_degraded=runtime.watcher_degraded,
        watcher_completion_pending=runtime.watcher_completion_pending,
        watcher_delivery_diagnostic=runtime.watcher_delivery_diagnostic,
        episode_exited=runtime.episode_exited,
        episode_live=runtime.episode_live,
        stop_requested=runtime.stop_requested,
        stop_settled=runtime.stop_settled,
        chat_id=runtime.chat_id,
        current_operation_id=runtime.current_operation_id,
        current_status=runtime.current_status,
        current_queued=runtime.current_status == "queued",
        current_active=runtime.current_status in ACTIVE_AGENT_TASK_STATUSES,
        current_awaiting_human=runtime.current_status in AWAITING_HUMAN_AGENT_TASK_STATUSES,
        current_phase=runtime.current_phase,
        current_status_message=runtime.current_status_message,
        current_failure_kind=runtime.current_failure_kind,
        current_last_activity_at=runtime.current_last_activity_at,
        current_invocation=runtime.current_invocation,
        session=ExperimentSessionBinding(
            provider=runtime.provider,
            model=runtime.model,
            reasoning=runtime.reasoning,
            fast=runtime.fast,
            run_on=runtime.run_on,
            run_truth_scope=runtime.run_truth_scope,
            native_session_bound=runtime.session_bound,
            diagnostic=runtime.session_diagnostic,
        ),
    )


def experiment_start_message(message: str | None, node_id: str) -> str:
    """Preserve an explicit goal and use the canonical fallback only for blank input."""

    if message is not None and message.strip():
        return message
    return f"Begin a bounded Experiment-loop episode for {node_id}."


def resolve_experiment_node_work_request(
    service: ProjectService,
    request: RunRequest,
) -> RunRequest:
    """Resolve one Experiment turn from the node-Work profile and the human's pick.

    A human start may name provider, model, and reasoning; the machine stays the
    profile's. An orchestrator child carries the orchestrator's pick, or none, so it
    keeps the Settings profile.
    """

    profile = service.resolve_agent_profile(
        "node_chat",
        provider=request.provider,
        model=request.model,
        reasoning=request.reasoning,
    )
    resolved = request.model_copy(
        update={
            "provider": profile.provider,
            "model": profile.model,
            "reasoning": profile.reasoning,
            "fast": False,
            "run_on": service.manifest.base_machine,
            # A start derived from an authorized turn keeps that turn's write set.
            "run_truth_scope": list(
                request.run_truth_scope or write_repositories(service.history.state())
            ),
        }
    )
    skill_resolved = service.resolve_skill_request(resolved)
    if not isinstance(skill_resolved, RunRequest):
        raise TypeError("Experiment skill resolution changed the task request type.")
    return skill_resolved


def fresh_experiment_run_request(
    service: ProjectService,
    supplied: RunRequest,
    *,
    node: Experiment,
    state_revision: int,
    control: ExperimentControlState,
    episode_id: str,
    invocation_ceiling: int | None = None,
    trigger: Literal["experiment_run", "orchestrator"] = "experiment_run",
) -> RunRequest:
    """Build the immutable invocation-one contract for a fresh Experiment episode."""

    ceiling = node.invocation_ceiling if invocation_ceiling is None else invocation_ceiling
    if ceiling < 1:
        raise ValueError("Experiment invocation limit must be positive.")
    request = supplied.model_copy(
        update={
            "chat_scope": "node",
            "node_id": node.id,
            "message": experiment_start_message(supplied.message, node.id),
            "session_id": None,
            "mode": "work",
            "trigger": trigger,
            "patch_kind": "experiment_loop",
            "control_node_id": node.id,
            "control_revision": state_revision,
            "control_episode_id": episode_id,
            "control_invocation": 1,
            "control_invocation_ceiling": ceiling,
            "control_decision_bundle": control.governing_decisions,
            "control_completion_criteria": list(node.completion_criteria),
            "watcher_ids": [],
            "check_in_watcher_ids": [],
        }
    )
    return resolve_experiment_node_work_request(service, request)


@dataclass(frozen=True)
class WorkExperimentStart:
    """One Start a member pressed on a Work chat's Experiment plan card."""

    #: The Work turn that raised the card; it supplies project, target and run scope.
    source_operation_id: str
    #: Derived from the card's request, so a repeated or resumed Start names the same episode.
    episode_id: str
    node_id: str
    node_rev: int
    governing: tuple[tuple[str, str | None], ...]
    goal: str
    invocation_limit: int | None
    provider: str | None
    model: str | None
    reasoning: str | None
    authorized_by: AuthorizedHuman


WorkExperimentCardRaiser = Callable[["AgentTaskExecution"], None]


@dataclass(frozen=True)
class WorkExperimentResume:
    """An ended Experiment episode a finished Work turn continues for its human.

    ``turns`` is the added limit, or None to spend the turns the episode left unused.

    ``override_blocker_ids`` are the open Blockers the member overrode when the
    command ran; settlement refuses if any other Blocker is open.
    """

    #: The Work task that scheduled it; it supplies the authorizer.
    source_operation_id: str
    episode_id: str
    #: Derived from the turn and the command key, so a replay names the same continuation.
    request_id: str
    override_blocker_ids: tuple[str, ...] = ()
    turns: int | None = None
    note: str | None = None


WorkExperimentResumer = Callable[[WorkExperimentResume], EpisodeRecord]


def experiment_node(state: GraphState, node_id: str) -> Experiment | None:
    """The node `node_id` names when it is an Experiment on this graph."""
    node = state.nodes.get(node_id)
    return node if isinstance(node, Experiment) else None


def is_experiment_episode(episode: EpisodeRecord) -> bool:
    return episode.mode == "experiment_loop"


def runs_in_chat(store: AppStore, task: AgentTaskRecord, episode_id: str) -> bool:
    """Whether this episode is an Experiment whose own chat is ``task``'s chat."""

    episode = store.episode(episode_id)
    if (
        episode is None
        or not is_experiment_episode(episode)
        or episode.project_id != task.project_id
        or episode.root_operation_id is None
    ):
        return False
    root = store.agent_task(episode.root_operation_id)
    chat_id = task.request.get("chat_id")
    return root is not None and bool(chat_id) and root.request.get("chat_id") == chat_id


def run_here_message(node: Experiment, handoff: str) -> str:
    """The member's message that runs a plan in its own chat: the card's Handoff unless it
    repeats the Design, and the node's Design and Done when as the card shows them."""
    done_when = "\n".join(f"- {criterion}" for criterion in node.completion_criteria)
    handoff_part = (
        "" if handoff.strip() == node.design.strip() else f"Handoff:\n{handoff.strip()}\n\n"
    )
    return (
        f"Run this Experiment here, in this chat, now. Do not start an Experiment episode "
        f"for it.\n"
        f"- You are its runner until Done when is met, as an Experiment episode agent would "
        f"be. This turn runs the plan; it is not a review of it.\n"
        f"- A check, gate or review step in the design is yours to run, record on the "
        f"Experiment, and act on as the evidence supports. A Decision's choice stays mine.\n"
        f"- When you need my input, a Decision's choice, or would end short of Done when "
        f"(abandon, or stop because the design cannot work as written), use `ask`, wait for "
        f"the answer, then continue. If the wait runs out, end your turn; my answer resumes "
        f"you. Never end with a question or a list of options in your reply.\n"
        f"- Stop without asking only for a blocker you cannot resolve, and say exactly what "
        f"I need to do.\n"
        f"- Keep the Experiment's status, current summary and next action current. For jobs "
        f"that outlast a turn, arm watchers so this chat wakes when they finish, and continue "
        f"from there.\n"
        f"- Keep one report for this run, written with the report skill's article skeleton. "
        f"If an earlier turn wrote it, revise that file at its original path.\n\n"
        f"Experiment: {node.title} ({node.id})\n\n"
        f"{handoff_part}"
        f"Design:\n{node.design.strip()}\n\n"
        f"Done when:\n{done_when}"
    )


CONTINUATION_BLOCKED = "continuation_blocked"


class ExperimentNotReady(ValueError):
    """The Experiment's graph or operational state refuses a fresh episode."""


class PlanChanged(Exception):
    """The Experiment changed after the member read its plan card."""


def ready_experiment_control(
    store: AppStore,
    project_id: str,
    state: GraphState,
    node_id: str,
    *,
    graph_target: GraphTargetRef,
) -> tuple[ExperimentLoopRuntime, ExperimentControlState]:
    """The one start rule: this target's loop runtime and a control that is ready."""

    runtime, control = experiment_control(
        store, project_id, state, node_id, graph_target=graph_target
    )
    if not control.ready:
        raise ExperimentNotReady(" ".join(control.reasons))
    return runtime, control


def start_fresh_experiment(
    tasks: BackgroundAgentTasks,
    service: ProjectService,
    project_id: str,
    supplied: RunRequest,
    *,
    node: Experiment,
    state: GraphState,
    invocation_ceiling: int,
    authorized_by: AuthorizedHuman,
    ensure_graph_target: Callable[[EpisodeRecord], None],
    episode_id: str,
) -> AgentTaskRecord:
    """Admit invocation 1 of a fresh Experiment episode on the service's graph target.

    A human Run and a Work turn's ``episode --kick-off-experiment`` both start
    here, so they share one readiness rule. ``supplied`` must carry a fresh chat id.
    """

    store = tasks.store
    target = service.history.graph_target
    if not supplied.chat_id:
        raise ValueError("Run requires a chat_id")
    # A fresh Run is its own conversation; joining an existing chat would
    # file the episode inside that chat's history.
    if store.chat_graph_target(project_id, supplied.chat_id) is not None:
        raise ValueError("Run requires a new chat_id; this conversation already has turns.")
    creates_branch = supplied.graph_isolation and target.kind == "main"
    _runtime, control = ready_experiment_control(
        store,
        project_id,
        state,
        node.id,
        graph_target=(
            # An episode's own branch is named by the episode, as before
            # forks; chat and Runs readers key on that identity.
            GraphTargetRef(kind="branch", branch_id=episode_id) if creates_branch else target
        ),
    )
    request = fresh_experiment_run_request(
        service,
        supplied,
        node=node,
        state_revision=state.revision,
        control=control,
        episode_id=episode_id,
        invocation_ceiling=invocation_ceiling,
    )
    return tasks.start(
        project_id,
        "node_chat",
        request,
        authorized_by=authorized_by,
        graph_target=target,
        graph_base_head=service.history.head_ref() if creates_branch else None,
        ensure_graph_target=ensure_graph_target if creates_branch else None,
    )


def start_experiment_continuation(
    tasks: BackgroundAgentTasks,
    project_id: str,
    request: RunRequest,
    *,
    source: EpisodeRecord,
    authorized_by: AuthorizedHuman,
    stage_machine_id: str | None,
    stage_root: str,
    continuation_request_id: str,
) -> AgentTaskRecord:
    """Admit invocation 1 of a continuation that resumes its source's session.

    ``start`` refuses a saved stage and a watcher notification refuses a session
    on a human Run, because both are fresh episodes; a continuation is the one
    Experiment Run that carries the ended episode's exact session and stage.
    """

    if not authorized_by.display_name.strip():
        raise ValueError("An Experiment continuation requires a named human authorizer snapshot.")
    if (
        request.patch_kind != "experiment_loop"
        or request.trigger != "experiment_run"
        or request.control_invocation != 1
        or not request.session_id
        or not request.chat_id
        or request.control_node_id != source.control_node_id
    ):
        raise ValueError("An Experiment continuation is invocation 1 on the source's session.")
    estimate, samples = tasks.store.agent_task_estimate(
        project_id, "node_chat", request.model_dump(mode="json")
    )
    record = tasks._create_and_spawn(
        project_id,
        "node_chat",
        request,
        estimate_seconds=estimate,
        estimate_samples=samples,
        authorized_by=authorized_by,
        stage_machine_id=stage_machine_id,
        stage_root=stage_root,
        graph_target=source.graph_target,
        continues_episode_id=source.episode_id,
        continuation_request_id=continuation_request_id,
    )
    if record is None:
        raise RuntimeError("Experiment continuation admission returned no task")
    return record


def proven_reserved_experiment_branch_roots(
    tasks: BackgroundAgentTasks,
) -> list[tuple[EpisodeRecord, AgentTaskRecord]]:
    """Graph-isolated Experiments admitted but interrupted before their branch existed."""

    reserved: list[tuple[EpisodeRecord, AgentTaskRecord]] = []
    for project in tasks.store.projects():
        for episode in tasks.store.episodes(project.project_id, limit=None):
            if (
                episode.mode != "experiment_loop"
                or episode.root_operation_id is None
                or episode.graph_target.kind != "branch"
                or tasks.store.branch_owner(
                    episode.project_id, episode.graph_target.branch_id or ""
                )
                != episode.episode_id
                or episode.status not in {"queued", "running"}
            ):
                continue
            task = tasks.store.agent_task(episode.root_operation_id)
            if (
                task is None
                or task.episode_id != episode.episode_id
                or task.graph_target != episode.graph_target
                or task.status != "queued"
                or not tasks.store.agent_task_dispatch_was_proven_not_started(task.operation_id)
            ):
                continue
            reserved.append((episode, task))
    return reserved


def reconcile_reserved_experiment_branch_roots(
    tasks: BackgroundAgentTasks,
    ensure_graph_target: Callable[[EpisodeRecord], None],
) -> list[str]:
    """Finish branch creation and launch Experiment roots reserved before an interruption."""

    from rcp.runs.episodes.wrapup import EpisodeWrapupSpec, begin_episode_report_wrapup

    started: list[str] = []
    for episode, task in proven_reserved_experiment_branch_roots(tasks):
        try:
            ensure_graph_target(episode)
        except Exception as exc:
            tasks.store.fail_agent_task(task.operation_id, str(exc))
            begin_episode_report_wrapup(
                tasks.store,
                EpisodeWrapupSpec(
                    episode_id=episode.episode_id,
                    ending="failed",
                    partial=True,
                    continuation_operation_id=task.operation_id,
                    receipt={"reason": "graph_branch_unavailable_before_launch"},
                    diagnostic=str(exc),
                ),
            )
            continue
        tasks.launch_admitted(task.operation_id)
        started.append(task.operation_id)
    return started
