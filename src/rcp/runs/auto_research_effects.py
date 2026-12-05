from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import suppress
from typing import TYPE_CHECKING

from rcp.agents.command_protocol import (
    ApplyArguments,
    CommandRequest,
    EpisodeCommandRequest,
    EpisodeControlArguments,
    ExperimentKickoffArguments,
    FinishCommandRequest,
    InboxArguments,
    InboxClearArguments,
    InboxCommandRequest,
    InboxHarvestArguments,
    MessageArguments,
    MessageCommandRequest,
    PauseCommandRequest,
    ResumeCommandRequest,
    SpawnArguments,
    StatusArguments,
    StopCommandRequest,
    WorkEpisodeControlArguments,
)
from rcp.core.models import GraphState
from rcp.core.transition_models import GraphHeadRef, GraphTargetRef
from rcp.limits import AUTO_RESEARCH_FORK_STATUS_MAX_ROWS
from rcp.loop_status import other_branch_auto_research, other_branch_loops
from rcp.runs.auto_research import (
    AutoResearchCommandContext,
    AutoResearchCommandEffectResult,
    AutoResearchCommandEffects,
    AutoResearchCommandInvalid,
    AutoResearchCommandUnavailable,
    AutoResearchMergeCommand,
    AutoResearchValidateCommand,
    project_auto_research_episode,
    validate_auto_research_worker_request,
)
from rcp.runs.auto_research_admission import (
    AutoResearchChildProfileInvalid,
    ensure_auto_research_child_work_spawned,
    pause_auto_research_child_work,
    resume_auto_research_child_work,
    start_auto_research_child_work,
    stop_auto_research_child_work,
)
from rcp.runs.auto_research_delivery import (
    deliver_pending_auto_research_mail,
    record_auto_research_message,
)
from rcp.runs.auto_research_experiments import (
    AutoResearchExperimentCoordinator,
    AutoResearchExperimentLimitInvalid,
    AutoResearchMessageConflict,
)
from rcp.runs.experiment_loop import experiment_mail_wait, wake_experiment_for_mail
from rcp.service import GraphUpdateResult, RunRequest
from rcp.storage import (
    AgentTaskRecord,
    AppStore,
    AutoResearchApplyResultRecord,
    AutoResearchChildWorkRecord,
    AutoResearchExperimentAllowanceReached,
    AutoResearchFinishReceiptRecord,
    AutoResearchInboxReceiptRecord,
    AutoResearchMessageRecord,
    EpisodeNotRunning,
)
from rcp.storage.auto_research_children import (
    AutoResearchInboxClearTooLarge,
    AutoResearchInboxHarvestTooLarge,
    AutoResearchInboxNoticeUnacknowledgeable,
    auto_research_inbox_projection,
)
from rcp.transport import StateUnavailable

if TYPE_CHECKING:
    from rcp.background import BackgroundAgentTasks


AutoResearchWorkerRequestFactory = Callable[
    [AutoResearchCommandContext, SpawnArguments, str, str],
    RunRequest,
]
AutoResearchGraphState = Callable[[], GraphState]
AutoResearchApplyPatch = Callable[
    [AutoResearchCommandContext, str, str],
    tuple[GraphUpdateResult | None, str | None, bool],
]
AutoResearchGraphApplied = Callable[[], None]


def auto_research_command_effects(
    *,
    store: AppStore,
    background: BackgroundAgentTasks,
    validate: AutoResearchValidateCommand,
    worker_request_factory: AutoResearchWorkerRequestFactory,
    graph_state: AutoResearchGraphState,
    apply_patch: AutoResearchApplyPatch | None = None,
    merge: AutoResearchMergeCommand | None = None,
    on_graph_applied: AutoResearchGraphApplied | None = None,
    experiment_coordinator: AutoResearchExperimentCoordinator | None = None,
    branch_head: Callable[[GraphTargetRef], GraphHeadRef] | None = None,
) -> AutoResearchCommandEffects:
    """Bind staged auto_research commands to the existing durable runtime seams.

    Semantic Patch authority and worker profile selection remain injected. This
    module only composes already-authoritative graph, task, watcher, and mail
    primitives behind the staged command dispatcher.
    """

    if background.store is not store:
        raise ValueError("Auto-research command effects require one shared task store.")

    def apply(
        context: AutoResearchCommandContext,
        arguments: ApplyArguments,
        planned_apply_id: str,
    ) -> AutoResearchCommandEffectResult:
        if apply_patch is None:
            raise AutoResearchCommandUnavailable("In-turn Apply is unavailable.")
        snapshot = context.command_file
        if snapshot is None or snapshot.filename != arguments.patch_file:
            raise AutoResearchCommandUnavailable(
                "Apply lost its immutable Patch snapshot before validation."
            )
        graph_update, failure, correctable = apply_patch(
            context,
            snapshot.text,
            planned_apply_id,
        )
        if graph_update is None:
            message = failure or "The Patch could not be applied."
            live_revision, graph_path, research_path = _refreshed_paths(context, graph_state)
            rejected_update = (
                GraphUpdateResult(
                    status="rejected",
                    validation_messages=[message[:1_600]],
                    repairable=True,
                )
                if correctable
                else None
            )
            outcome = AutoResearchCommandEffectResult(
                status="invalid" if correctable else "unavailable",
                message=message,
                result={
                    "disposition": "invalid" if correctable else "unavailable",
                    "applied_revision": None,
                    "live_revision": live_revision,
                    "patch_sha256": snapshot.sha256,
                    "validation_messages": [message[:1_600]],
                    "graph_path": graph_path,
                    "research_path": research_path,
                    **(
                        {"graph_update": rejected_update.model_dump(mode="json")}
                        if rejected_update is not None
                        else {}
                    ),
                },
            )
            if not correctable:
                return outcome
            return _save_apply_result(store, context, planned_apply_id, snapshot.sha256, outcome)
        if graph_update.status not in {"none", "applied"}:
            raise AutoResearchCommandUnavailable(
                "In-turn Apply returned an unsupported graph disposition."
            )
        if context.consume_command_file is None:
            raise AutoResearchCommandUnavailable(
                "Apply completed but the exact Patch handoff could not be consumed."
            )
        consumed = context.consume_command_file(snapshot.filename, snapshot.sha256)
        if graph_update.status == "applied" and on_graph_applied is not None:
            on_graph_applied()
        live_revision, graph_path, research_path = _refreshed_paths(context, graph_state)
        disposition = "applied" if graph_update.status == "applied" else "valid_empty"
        if graph_update.status == "applied":
            message = f"Patch applied at revision {graph_update.applied_revision}."
        elif consumed:
            message = "The valid empty Patch was consumed without spending a revision."
        else:
            message = "The valid empty Patch spent no revision; a newer patch.json remains."
        outcome = AutoResearchCommandEffectResult(
            message=message,
            result={
                "disposition": disposition,
                "applied_revision": graph_update.applied_revision,
                "live_revision": live_revision,
                "patch_sha256": snapshot.sha256,
                "validation_messages": list(graph_update.validation_messages),
                "graph_path": graph_path,
                "research_path": research_path,
                "patch_consumed": consumed,
                "graph_update": graph_update.model_dump(mode="json"),
            },
        )
        return _save_apply_result(store, context, planned_apply_id, snapshot.sha256, outcome)

    def status(
        context: AutoResearchCommandContext,
        arguments: StatusArguments,
    ) -> AutoResearchCommandEffectResult:
        episode = store.episode(context.episode.episode_id)
        if episode is None or episode.mode != "auto_research":
            raise AutoResearchCommandUnavailable(
                "The Auto-research episode status is no longer available."
            )
        result = project_auto_research_episode(store, episode.episode_id).status_result()
        result["other_branch_loops"] = other_branch_loops(
            store, episode.project_id, graph_target=episode.graph_target
        ).model_dump(mode="json", exclude_none=True)
        result["other_auto_research"] = other_branch_auto_research(
            store, episode.project_id, graph_target=episode.graph_target
        ).model_dump(mode="json", exclude_none=True)
        forks = [
            branch
            for branch in store.branches_owned_by(episode.project_id, episode.episode_id)
            if branch.branch_id != episode.graph_target.branch_id
        ]
        names = store.branch_names(episode.project_id)
        fork_rows = []
        unavailable_heads = []
        for branch in forks[:AUTO_RESEARCH_FORK_STATUS_MAX_ROWS]:
            if branch_head is None:
                unavailable_heads.append(branch.branch_id)
                continue
            parent = branch.parent_head
            parent_ref = (
                "main"
                if parent.target.kind == "main"
                else f"branch:{names[parent.target.branch_id or '']}"
            )
            target = GraphTargetRef(kind="branch", branch_id=branch.branch_id)
            try:
                head = branch_head(target)
            except (
                AutoResearchCommandUnavailable,
                StateUnavailable,
                OSError,
                ValueError,
                KeyError,
            ):
                unavailable_heads.append(branch.branch_id)
                continue
            fork_rows.append(
                {
                    "branch_id": branch.branch_id,
                    "name": branch.name,
                    "parent": f"{parent_ref}@{parent.revision}",
                    "head": head.model_dump(mode="json"),
                    **store.graph_branch_live_child_counts(episode.project_id, branch.branch_id),
                    "archived": branch.archived,
                }
            )
        if unavailable_heads:
            raise AutoResearchCommandUnavailable(
                "Branch heads are unavailable: " + ", ".join(unavailable_heads)
            )
        result["forks"] = {"rows": fork_rows, "omitted": max(0, len(forks) - len(fork_rows))}
        if arguments.worker_id is not None:
            route, leaf = _worker_leaf(store, context, arguments.worker_id)
            result["worker"] = _worker_status(store, route, leaf)
        if arguments.episode_id is not None:
            route = store.auto_research_child_experiment(arguments.episode_id)
            child = store.episode(arguments.episode_id)
            if (
                route is None
                or route.auto_research_episode_id != context.episode.episode_id
                or child is None
            ):
                raise AutoResearchCommandInvalid(
                    "Experiment status target is outside this Auto-research episode."
                )
            result["child_episode"] = {
                "episode_id": child.episode_id,
                "control_node_id": child.control_node_id,
                "status": child.status,
                "ending": child.ending,
                "route_state": route.state,
                "stop_requested": child.stop_requested_at is not None,
            }
        return AutoResearchCommandEffectResult(
            message="Auto-research status is current.",
            result=result,
        )

    def spawn(
        context: AutoResearchCommandContext,
        arguments: SpawnArguments,
        planned_worker_id: str,
    ) -> AutoResearchCommandEffectResult:
        snapshot = context.command_file
        if (
            snapshot is None
            or snapshot.kind != "instruction"
            or snapshot.filename != arguments.instruction_file
        ):
            raise AutoResearchCommandUnavailable(
                "Spawn lost its immutable instruction snapshot before admission."
            )
        try:
            request = worker_request_factory(
                context,
                arguments,
                snapshot.text,
                planned_worker_id,
            )
            validate_auto_research_worker_request(
                arguments,
                snapshot.text,
                planned_worker_id,
                request,
            )
            worker = start_auto_research_child_work(
                background,
                context.episode.episode_id,
                request,
                admitted_by_operation_id=context.task.operation_id,
                worker_id=planned_worker_id,
                instruction=snapshot.text,
                instruction_sha256=snapshot.sha256,
                admission_id=planned_worker_id,
                graph_target=context.child_graph_target,
            )
        except AutoResearchChildProfileInvalid as exc:
            # The dispatcher cancels the accepted admission on an invalid result.
            return exc.refusal()
        except ValueError:
            if store.auto_research_child_work(planned_worker_id) is None:
                with suppress(KeyError, ValueError):
                    store.cancel_auto_research_child_admission(planned_worker_id)
            raise
        return AutoResearchCommandEffectResult(
            message="Ordinary Work was seated and queued.",
            result={
                "worker_id": planned_worker_id,
                "current_operation_id": worker.operation_id,
                "status": worker.status,
                "disposition": "created",
            },
        )

    def pause(
        context: AutoResearchCommandContext,
        worker_id: str,
    ) -> AutoResearchCommandEffectResult:
        route, _ = _worker_leaf(store, context, worker_id)
        try:
            paused = pause_auto_research_child_work(
                background,
                context.episode.episode_id,
                worker_id,
            )
        except EpisodeNotRunning as exc:
            raise AutoResearchCommandUnavailable(str(exc)) from exc
        return AutoResearchCommandEffectResult(
            message="Pause was requested for the current worker task attempt.",
            result=_worker_control_result(route, paused),
        )

    def resume(
        context: AutoResearchCommandContext,
        worker_id: str,
        planned_operation_id: str,
    ) -> AutoResearchCommandEffectResult:
        try:
            resumed = resume_auto_research_child_work(
                background,
                context.episode.episode_id,
                worker_id,
                operation_id=planned_operation_id,
            )
        except EpisodeNotRunning as exc:
            raise AutoResearchCommandUnavailable(str(exc)) from exc
        if resumed.disposition == "resume_unavailable":
            return AutoResearchCommandEffectResult(
                status="invalid",
                message=(
                    f"Worker Resume is unavailable because {resumed.reason}; "
                    "use Spawn with a fresh instruction file."
                ),
                result={
                    "disposition": resumed.disposition,
                    "worker_id": worker_id,
                    "current_operation_id": resumed.current_operation_id,
                    "reason": resumed.reason,
                    "replacement_command": resumed.replacement_command,
                },
            )
        assert resumed.task is not None
        return AutoResearchCommandEffectResult(
            message=(
                "The current worker task attempt is resuming from its exact saved "
                "session and allocation."
            ),
            result={
                "disposition": "resumed",
                "worker_id": worker_id,
                "current_operation_id": resumed.current_operation_id,
                "status": resumed.task.status,
            },
        )

    def stop(
        context: AutoResearchCommandContext,
        worker_id: str,
    ) -> AutoResearchCommandEffectResult:
        route, _ = _worker_leaf(store, context, worker_id)
        stopped = stop_auto_research_child_work(
            background,
            context.episode.episode_id,
            worker_id,
        )
        return AutoResearchCommandEffectResult(
            message="Stop was recorded and the current worker attempt is stopping gracefully.",
            result={
                **_worker_control_result(route, stopped),
                "disposition": "stopped",
            },
        )

    def message(
        context: AutoResearchCommandContext,
        arguments: MessageArguments,
        planned_message_id: str,
    ) -> AutoResearchCommandEffectResult:
        recipient_task_id = arguments.recipient_task_id or context.episode.root_operation_id
        if recipient_task_id is None:
            raise AutoResearchCommandUnavailable(
                "The Auto-research episode has no orchestrator mail recipient."
            )
        try:
            saved = record_auto_research_message(
                store,
                message_id=planned_message_id,
                episode_id=context.episode.episode_id,
                sender_role=context.request.role,
                sender_task_id=context.task.operation_id,
                authorized_by=None,
                recipient_task_id=recipient_task_id,
                control_node_id=context.request.control_node_id,
                body=arguments.body,
            )
        except EpisodeNotRunning as exc:
            raise AutoResearchCommandUnavailable(str(exc)) from exc
        started_operation_id = deliver_pending_auto_research_mail(
            background,
            episode_id=context.episode.episode_id,
            recipient_task_id=recipient_task_id,
        )
        canonical = store.auto_research_message(saved.message_id)
        if canonical is None:
            raise AutoResearchCommandUnavailable(
                "The persisted Auto-research message disappeared before delivery was recorded."
            )
        delivery_operation_id = canonical.delivery_operation_id
        return AutoResearchCommandEffectResult(
            message=(
                "The message was accepted and a delivery turn started."
                if delivery_operation_id is not None
                else (
                    "The message was queued behind an older pending delivery."
                    if started_operation_id is not None
                    else "The message was queued for the recipient's next delivery turn."
                )
            ),
            result=_message_command_result(
                canonical,
                delivery_operation_id=delivery_operation_id,
                disposition="created",
            ),
        )

    def episode(
        context: AutoResearchCommandContext,
        arguments: ExperimentKickoffArguments
        | EpisodeControlArguments
        | WorkEpisodeControlArguments,
        planned_episode_effect_id: str,
    ) -> AutoResearchCommandEffectResult:
        if experiment_coordinator is None:
            raise AutoResearchCommandUnavailable("Experiment episode control is unavailable.")
        if isinstance(arguments, WorkEpisodeControlArguments):
            return child_message(context, arguments, planned_episode_effect_id)
        if isinstance(arguments, ExperimentKickoffArguments):
            snapshot = context.command_file
            if arguments.goal_file is not None:
                if (
                    snapshot is None
                    or snapshot.kind != "goal"
                    or snapshot.filename != arguments.goal_file
                ):
                    raise AutoResearchCommandUnavailable(
                        "Experiment kickoff lost its immutable goal snapshot."
                    )
                goal = snapshot.text
                goal_sha256 = snapshot.sha256
            else:
                if snapshot is not None:
                    raise AutoResearchCommandUnavailable(
                        "Experiment kickoff received an unexpected command-file snapshot."
                    )
                goal = None
                goal_sha256 = None
            try:
                action = experiment_coordinator.kick_off(
                    auto_research_episode_id=context.episode.episode_id,
                    parent_operation_id=context.task.operation_id,
                    child_episode_id=planned_episode_effect_id,
                    node_id=arguments.node_id,
                    goal=goal,
                    goal_sha256=goal_sha256,
                    invocation_limit=arguments.invocation_limit,
                    admission_id=planned_episode_effect_id,
                    graph_target=context.child_graph_target,
                    provider=arguments.provider,
                    model=arguments.model,
                    reasoning=arguments.reasoning,
                    fast=context.request.fast,
                )
            except AutoResearchChildProfileInvalid as exc:
                return exc.refusal()
            except AutoResearchExperimentLimitInvalid as exc:
                return AutoResearchCommandEffectResult(
                    status="invalid",
                    message=str(exc),
                    result={
                        "disposition": "limit_too_high",
                        "experiment_allowance": exc.allowance.model_dump(mode="json"),
                    },
                )
            except AutoResearchExperimentAllowanceReached as exc:
                return AutoResearchCommandEffectResult(
                    status="invalid",
                    message=(
                        "The Auto-research child Experiment allowance is exhausted; "
                        "no Experiment was started."
                    ),
                    result={
                        "disposition": "allowance_exhausted",
                        "experiment_allowance": exc.allowance.model_dump(mode="json"),
                    },
                )
        elif arguments.action == "stop":
            action = experiment_coordinator.stop(
                context.episode.episode_id,
                arguments.episode_id,
                operation_id=context.task.operation_id,
            )
        else:
            action = experiment_coordinator.resume(
                context.episode.episode_id,
                arguments.episode_id,
                operation_id=planned_episode_effect_id,
            )
        result = {
            "disposition": action.disposition,
            "episode_id": action.episode_id,
            "status": action.status,
            "experiment_allowance": action.allowance.model_dump(mode="json"),
        }
        if action.operation_id is not None:
            result["operation_id"] = action.operation_id
        if action.reason is not None:
            result["reason"] = action.reason
        if action.replacement_command is not None:
            result["replacement_command"] = action.replacement_command
        if isinstance(arguments, ExperimentKickoffArguments):
            result["live_elsewhere"] = action.live_elsewhere.model_dump(
                mode="json", exclude_none=True
            )
        status = "invalid" if action.disposition == "resume_unavailable" else "ok"
        message = {
            "created": "Experiment episode was created and queued.",
            "stopping": "Experiment episode is stopping gracefully.",
            "stopped": "Experiment episode is stopped.",
            "existing": "The existing Experiment kickoff result was recovered.",
            "resumed": "Experiment episode resumed its exact saved allocation.",
            "resume_unavailable": action.reason or "Experiment Resume is unavailable.",
        }[action.disposition]
        return AutoResearchCommandEffectResult(
            status=status,
            message=message,
            result=result,
        )

    def child_message(
        context: AutoResearchCommandContext,
        arguments: WorkEpisodeControlArguments,
        message_id: str,
    ) -> AutoResearchCommandEffectResult:
        assert experiment_coordinator is not None
        snapshot = context.command_file
        if (
            arguments.action != "message"
            or arguments.invocation_limit is not None
            or snapshot is None
            or snapshot.kind != "instruction"
            or snapshot.filename != arguments.body_file
        ):
            raise AutoResearchCommandUnavailable(
                "A child message lost its immutable body snapshot."
            )
        try:
            saved = experiment_coordinator.message(
                context.episode.episode_id,
                arguments.episode_id,
                message_id=message_id,
                sender_task_id=context.task.operation_id,
                body=snapshot.text,
            )
        except EpisodeNotRunning:
            return AutoResearchCommandEffectResult(
                status="invalid",
                message=(
                    "This child Experiment has ended and takes no more mail. "
                    "Kick off a new child Experiment instead."
                ),
                result={"code": "child_experiment_ended", "episode_id": arguments.episode_id},
            )
        except AutoResearchMessageConflict as exc:
            return AutoResearchCommandEffectResult(
                status="invalid", message=str(exc), result={"code": "message_key_conflict"}
            )
        except ValueError as exc:
            return AutoResearchCommandEffectResult(
                status="invalid",
                message=f"{exc} Only your own child Experiments take episode mail.",
                result={"code": "episode_not_owned_child", "episode_id": arguments.episode_id},
            )
        read_at = (
            wake_experiment_for_mail(
                experiment_coordinator.background, saved.episode_id, cause="mail"
            )
            if saved.delivered_at is None and not arguments.no_wake
            else "next_turn"
        )
        if read_at == "steered":
            saved = store.auto_research_message(saved.message_id) or saved
        woken = read_at == "now"
        child = store.episode(saved.episode_id)
        wait = (
            None
            if woken or saved.delivered_at is not None or child is None
            else experiment_mail_wait(store, child)
        )
        return AutoResearchCommandEffectResult(
            message=(
                "The child Experiment wakes now to read this message."
                if woken
                else "The child Experiment's running turn received this message."
                if read_at == "steered"
                else "The child Experiment paused for a human, so it reads this message only "
                "after a human resumes it."
                if wait == "after_resume"
                else "The child Experiment cannot run another turn, so it reads this message "
                "only after a human adds turns; you cannot add them."
                if wait == "after_added_turns"
                else "The message waits for the child Experiment's next turn."
            ),
            result={
                "disposition": "sent",
                "message_id": saved.message_id,
                "episode_id": saved.episode_id,
                "delivered": saved.delivered_at is not None,
                "read_at": (
                    "delivered"
                    if saved.delivered_at is not None
                    else "now"
                    if woken
                    else wait or "next_turn"
                ),
            },
        )

    def finish(
        context: AutoResearchCommandContext,
        planned_finish_effect_id: str,
    ) -> AutoResearchCommandEffectResult:
        actor_operation_id = _finish_actor_operation_id(store, context)
        try:
            receipt = store.guard_auto_research_finish(
                context.episode.episode_id,
                effect_id=planned_finish_effect_id,
                actor_operation_id=actor_operation_id,
            )
        except EpisodeNotRunning as exc:
            raise AutoResearchCommandUnavailable(str(exc)) from exc
        return _finish_command_result(receipt)

    def inbox(
        context: AutoResearchCommandContext,
        arguments: InboxArguments,
        planned_inbox_effect_id: str,
    ) -> AutoResearchCommandEffectResult:
        if not isinstance(arguments, (InboxHarvestArguments, InboxClearArguments)):
            raise AssertionError(f"unhandled inbox action: {arguments}")
        try:
            receipt = store.process_auto_research_lifecycle_inbox(
                context.episode.episode_id,
                effect_id=planned_inbox_effect_id,
                mode=arguments.action,
                delivery_operation_id=context.task.operation_id,
                acknowledged_by=(context.request.actor_operation_id or context.task.operation_id),
            )
        except AutoResearchInboxClearTooLarge as exc:
            return AutoResearchCommandEffectResult(
                status="invalid",
                message=str(exc),
                result={
                    "action": "clear",
                    "disposition": "response_too_large",
                },
            )
        except AutoResearchInboxHarvestTooLarge as exc:
            return AutoResearchCommandEffectResult(
                status="invalid",
                message=str(exc),
                result={
                    "action": "harvest",
                    "disposition": "notice_too_large",
                    "replacement_command": "inbox --key <new-key> --clear",
                },
            )
        except AutoResearchInboxNoticeUnacknowledgeable as exc:
            return AutoResearchCommandEffectResult(
                status="unavailable",
                message=str(exc),
                result={
                    "action": "harvest",
                    "disposition": "response_too_large",
                },
            )
        return _inbox_command_result(receipt)

    def reconcile_unknown(
        context: AutoResearchCommandContext,
        request: CommandRequest,
        planned_effect_id: str | None,
    ) -> AutoResearchCommandEffectResult | None:
        if isinstance(request, ResumeCommandRequest) and planned_effect_id is not None:
            if store.agent_task(planned_effect_id) is None:
                return None
            return resume(
                context,
                request.arguments.worker_id,
                planned_effect_id,
            )
        if isinstance(request, PauseCommandRequest):
            _, current = _worker_leaf(store, context, request.arguments.worker_id)
            if current.status in {"pausing", "paused"}:
                return pause(context, request.arguments.worker_id)
            return None
        if isinstance(request, StopCommandRequest):
            route, current = _worker_leaf(store, context, request.arguments.worker_id)
            if route.stop_requested_at is not None and current.status not in {
                "queued",
                "running",
            }:
                return stop(context, request.arguments.worker_id)
            return None
        if (
            isinstance(request, EpisodeCommandRequest)
            and isinstance(request.arguments, WorkEpisodeControlArguments)
            and planned_effect_id is not None
        ):
            if store.auto_research_message(planned_effect_id) is None:
                return None
            outcome = episode(context, request.arguments, planned_effect_id)
            if outcome.status != "ok":
                raise AutoResearchCommandUnavailable(
                    "The interrupted child message does not match its original command."
                )
            return outcome
        if (
            isinstance(request, EpisodeCommandRequest)
            and isinstance(request.arguments, ExperimentKickoffArguments)
            and planned_effect_id is not None
        ):
            if store.auto_research_child_experiment(planned_effect_id) is None:
                return None
            return episode(context, request.arguments, planned_effect_id)
        if (
            isinstance(request, EpisodeCommandRequest)
            and isinstance(request.arguments, EpisodeControlArguments)
            and request.arguments.action == "resume"
            and planned_effect_id is not None
        ):
            if store.agent_task(planned_effect_id) is None:
                return None
            return episode(context, request.arguments, planned_effect_id)
        if (
            isinstance(request, EpisodeCommandRequest)
            and isinstance(request.arguments, EpisodeControlArguments)
            and request.arguments.action == "stop"
            and planned_effect_id is not None
            and experiment_coordinator is not None
        ):
            route = store.auto_research_child_experiment(request.arguments.episode_id)
            child = store.episode(request.arguments.episode_id)
            if route is None or (
                route.state not in {"cancelled", "terminal"}
                and (child is None or child.stop_requested_at is None)
            ):
                return None
            return episode(context, request.arguments, planned_effect_id)
        if request.verb == "apply" and planned_effect_id is not None:
            saved = store.auto_research_apply_result(planned_effect_id)
            if saved is None:
                return None
            snapshot = context.command_file
            if (
                saved.episode_id != context.episode.episode_id
                or saved.operation_id != context.task.operation_id
                or snapshot is None
                or snapshot.kind != "apply"
                or saved.patch_sha256 != snapshot.sha256
            ):
                raise AutoResearchCommandUnavailable(
                    "The interrupted Apply result does not match its immutable command."
                )
            disposition = (
                saved.result.get("result", {}).get("disposition")
                if isinstance(saved.result.get("result"), dict)
                else None
            )
            if disposition in {"applied", "valid_empty"}:
                if context.consume_command_file is None:
                    raise AutoResearchCommandUnavailable(
                        "The interrupted Apply cannot consume its exact Patch handoff."
                    )
                context.consume_command_file(snapshot.filename, snapshot.sha256)
            return AutoResearchCommandEffectResult.model_validate(saved.result)
        if isinstance(request, FinishCommandRequest) and planned_effect_id is not None:
            receipt = store.auto_research_finish_receipt(planned_effect_id)
            if receipt is None:
                return None
            if (
                receipt.episode_id != context.episode.episode_id
                or receipt.actor_operation_id != _finish_actor_operation_id(store, context)
            ):
                raise AutoResearchCommandUnavailable(
                    "The interrupted Finish result does not match its original command."
                )
            return _finish_command_result(receipt)
        if isinstance(request, InboxCommandRequest) and planned_effect_id is not None:
            receipt = store.auto_research_inbox_receipt(planned_effect_id)
            if receipt is None:
                return None
            if (
                receipt.episode_id != context.episode.episode_id
                or receipt.mode != request.arguments.action
                or receipt.acknowledged_by
                != (context.request.actor_operation_id or context.task.operation_id)
            ):
                raise AutoResearchCommandUnavailable(
                    "The interrupted inbox result does not match its original command."
                )
            return _inbox_command_result(receipt)
        if not _is_canonical_uuid(planned_effect_id):
            return None
        assert planned_effect_id is not None
        if isinstance(request, MessageCommandRequest):
            saved = store.auto_research_message(planned_effect_id)
            if saved is None or not _auto_research_message_matches(
                store,
                context,
                request.arguments,
                saved,
            ):
                return None
            return AutoResearchCommandEffectResult(
                message="The existing message was recovered after an interrupted delivery.",
                result=_message_command_result(
                    saved,
                    delivery_operation_id=saved.delivery_operation_id,
                    disposition="existing",
                ),
            )
        return None

    def seat_node_type(_project_id: str, _episode_id: str, node_id: str) -> str | None:
        node = graph_state().nodes.get(node_id)
        return node.type if node is not None else None

    def worker_lookup(
        context: AutoResearchCommandContext,
        worker_id: str,
    ) -> AgentTaskRecord:
        _, current = _worker_leaf(store, context, worker_id)
        return current

    def verify_spawn(
        context: AutoResearchCommandContext,
        arguments: SpawnArguments,
        worker_id: str,
    ) -> AgentTaskRecord:
        route, _ = _worker_leaf(store, context, worker_id)
        root = store.agent_task(route.root_operation_id)
        snapshot = context.command_file
        if (
            root is None
            or route.worker_id != worker_id
            or route.root_operation_id != worker_id
            or route.admitted_by_operation_id != context.task.operation_id
            or route.control_node_id != arguments.seat_node_id
            or snapshot is None
            or snapshot.kind != "instruction"
            or snapshot.filename != arguments.instruction_file
            or route.instruction != snapshot.text
            or route.instruction_sha256 != snapshot.sha256
            or root.kind != ("project_chat" if arguments.project else "node_chat")
            or root.graph_target != (context.child_graph_target or context.episode.graph_target)
            or root.project_id != context.episode.project_id
            or root.episode_id != context.episode.episode_id
            or root.parent_operation_id is not None
        ):
            raise AutoResearchCommandUnavailable(
                "Auto-research Spawn created an ordinary Work task with incorrect routing."
            )
        request = RunRequest.model_validate(root.request)
        validate_auto_research_worker_request(
            arguments,
            snapshot.text,
            worker_id,
            request,
        )
        return ensure_auto_research_child_work_spawned(
            background,
            context.episode.episode_id,
            worker_id,
            operation_id=root.operation_id,
            continuation="fresh",
        )

    return AutoResearchCommandEffects(
        validate=validate,
        apply=apply,
        status=status,
        spawn=spawn,
        pause=pause,
        resume=resume,
        stop=stop,
        message=message,
        episode=episode,
        inbox=inbox,
        finish=finish,
        seat_node_type=seat_node_type,
        reconcile_unknown=reconcile_unknown,
        worker_lookup=worker_lookup,
        verify_spawn=verify_spawn,
        merge=merge,
    )


def _refreshed_paths(
    context: AutoResearchCommandContext,
    graph_state: AutoResearchGraphState,
) -> tuple[int, str | None, str | None]:
    if context.refresh_command_state is None:
        return graph_state().revision, None, None
    return context.refresh_command_state()


def _save_apply_result(
    store: AppStore,
    context: AutoResearchCommandContext,
    apply_id: str,
    patch_sha256: str,
    outcome: AutoResearchCommandEffectResult,
) -> AutoResearchCommandEffectResult:
    stored = store.save_auto_research_apply_result(
        AutoResearchApplyResultRecord(
            apply_id=apply_id,
            episode_id=context.episode.episode_id,
            operation_id=context.task.operation_id,
            patch_sha256=patch_sha256,
            result=outcome.model_dump(mode="json"),
            created_at=store.now(),
        )
    )
    return AutoResearchCommandEffectResult.model_validate(stored.result)


def _inbox_command_result(
    receipt: AutoResearchInboxReceiptRecord,
) -> AutoResearchCommandEffectResult:
    result, message = auto_research_inbox_projection(
        receipt.mode,
        notice_ids=receipt.notice_ids,
        notices=receipt.notices,
        message_ids=receipt.message_ids,
        messages=receipt.messages,
    )
    return AutoResearchCommandEffectResult(message=message, result=result)


def _finish_command_result(
    receipt: AutoResearchFinishReceiptRecord,
) -> AutoResearchCommandEffectResult:
    compact_result: dict[str, object] = {
        "finish_receipt_id": receipt.effect_id,
        "disposition": receipt.disposition,
        "blocker_count": receipt.blocker_count,
        "digest": receipt.result_sha256,
    }
    if receipt.disposition == "blocked":
        count = receipt.blocker_count
        return AutoResearchCommandEffectResult(
            status="invalid",
            message=(
                f"Auto-research has {count} unsettled obligation"
                f"{'s' if count != 1 else ''}; settle them, then call finish with a new key."
            ),
            result=compact_result,
        )
    return AutoResearchCommandEffectResult(
        message=(
            "Auto-research accepted Finish; episode wrap-up will begin after every "
            "already-admitted turn settles."
        ),
        result=compact_result,
    )


def _finish_actor_operation_id(
    store: AppStore,
    context: AutoResearchCommandContext,
) -> str:
    binding = store.auto_research_actor_binding(context.task.operation_id)
    if (
        binding.episode_id != context.episode.episode_id
        or binding.role != "orchestrator"
        or context.request.role != "orchestrator"
    ):
        raise AutoResearchCommandUnavailable(
            "Guarded Finish requires the canonical Auto-research orchestrator actor."
        )
    return binding.actor_operation_id


def _is_canonical_uuid(value: str | None) -> bool:
    if value is None:
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _auto_research_message_matches(
    store: AppStore,
    context: AutoResearchCommandContext,
    arguments: MessageArguments,
    saved: AutoResearchMessageRecord,
) -> bool:
    if context.request.role not in {"orchestrator", "worker"}:
        return False
    recipient_task_id = arguments.recipient_task_id or context.episode.root_operation_id
    if recipient_task_id is None:
        return False
    try:
        sender = store.auto_research_actor_binding(context.task.operation_id)
    except KeyError:
        return False
    # Routed child Work has no actor binding; its stable id is the route's worker id.
    route = store.auto_research_child_work(recipient_task_id)
    if (
        route is not None
        and route.episode_id == context.episode.episode_id
        and route.worker_id == recipient_task_id
    ):
        recipient_role = "worker"
    else:
        try:
            recipient = store.auto_research_actor_binding(recipient_task_id)
        except KeyError:
            return False
        if (
            recipient.episode_id != context.episode.episode_id
            or recipient.actor_operation_id != recipient_task_id
        ):
            return False
        recipient_role = recipient.role
    expected_actor_id = context.request.actor_operation_id or context.task.operation_id
    if (
        sender.episode_id != context.episode.episode_id
        or sender.actor_operation_id != expected_actor_id
        or sender.role != context.request.role
        or store.auto_research_invocation_role(context.task.operation_id) != sender.role
    ):
        return False
    if sender.role == "worker":
        if (
            recipient_role != "orchestrator"
            or recipient_task_id != context.episode.root_operation_id
        ):
            return False
    elif recipient_role != "worker":
        return False
    return (
        saved.episode_id == context.episode.episode_id
        and saved.sender_role == sender.role
        and saved.sender_task_id == context.task.operation_id
        and saved.authorized_by is None
        and saved.recipient_task_id == recipient_task_id
        and saved.control_node_id == context.request.control_node_id
        and saved.body == arguments.body
    )


def _message_command_result(
    saved: AutoResearchMessageRecord,
    *,
    delivery_operation_id: str | None,
    disposition: str,
) -> dict[str, object]:
    return {
        "message_id": saved.message_id,
        "recipient_task_id": saved.recipient_task_id,
        "delivery_operation_id": delivery_operation_id,
        "delivery": "started" if delivery_operation_id is not None else "pending",
        "graph_authority": "none",
        "epistemic_status": "hearsay",
        "disposition": disposition,
    }


def _worker_leaf(
    store: AppStore,
    context: AutoResearchCommandContext,
    worker_id: str,
) -> tuple[AutoResearchChildWorkRecord, AgentTaskRecord]:
    route = store.auto_research_child_work(worker_id)
    if route is None or route.episode_id != context.episode.episode_id:
        raise AutoResearchCommandInvalid(
            "The worker control target is outside this Auto-research episode."
        )
    leaf = store.agent_task(route.current_operation_id)
    if leaf is None:
        raise AutoResearchCommandUnavailable(
            "The Auto-research worker's current task attempt is no longer available."
        )
    return route, leaf


def _worker_status(
    store: AppStore,
    route: AutoResearchChildWorkRecord,
    leaf: AgentTaskRecord,
) -> dict[str, object]:
    waiting = route.worker_id in store.auto_research_waiting_child_work_ids(route.episode_id)
    return {
        "worker_id": route.worker_id,
        "current_operation_id": leaf.operation_id,
        "control_node_id": route.control_node_id,
        "status": "waiting" if waiting else leaf.status,
        "status_message": "Waiting for watched work." if waiting else leaf.status_message[:2_000],
        "stop_requested": route.stop_requested_at is not None,
        "can_pause": leaf.can_pause,
        "can_resume": leaf.can_resume,
    }


def _worker_control_result(
    route: AutoResearchChildWorkRecord,
    task: AgentTaskRecord,
) -> dict[str, object]:
    return {
        "worker_id": route.worker_id,
        "current_operation_id": task.operation_id,
        "status": task.status,
    }
