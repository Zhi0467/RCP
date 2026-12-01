from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from rcp.core.models import Experiment
from rcp.core.transition_models import GraphTargetRef
from rcp.loop_status import LoopOverlap, other_branch_loops
from rcp.runs.auto_research_admission import (
    ensure_auto_research_child_experiment_spawned,
    require_auto_research_child_profile_pick,
    resume_auto_research_child_experiment,
    start_auto_research_child_experiment,
)
from rcp.runs.experiment_admission import fresh_experiment_run_request, ready_experiment_control
from rcp.service import ProjectService, RunRequest
from rcp.storage import (
    AppStore,
    AutoResearchChildExperimentRecord,
    AutoResearchExperimentAllowance,
    AutoResearchExperimentAllowanceReached,
    AutoResearchMessageRecord,
    EpisodeNotRunning,
)

if TYPE_CHECKING:
    from rcp.background import BackgroundAgentTasks


ProjectServiceLookup = Callable[[str, str], ProjectService]
ExperimentOperationLock = Callable[[str], AbstractContextManager[object]]


@dataclass(frozen=True)
class AutoResearchExperimentAction:
    disposition: Literal[
        "created",
        "stopping",
        "stopped",
        "existing",
        "resumed",
        "resume_unavailable",
    ]
    episode_id: str
    status: str
    allowance: AutoResearchExperimentAllowance
    operation_id: str | None = None
    reason: str | None = None
    replacement_command: str | None = None
    live_elsewhere: LoopOverlap = field(default_factory=LoopOverlap)


class AutoResearchExperimentLimitInvalid(ValueError):
    def __init__(self, allowance: AutoResearchExperimentAllowance) -> None:
        self.allowance = allowance
        super().__init__(
            "The requested Experiment invocation limit exceeds the Auto-research "
            f"allowance of {allowance.total}; lower --invocation-limit to "
            f"{allowance.total} or less."
        )


class AutoResearchMessageConflict(ValueError):
    """A child-message key was replayed with a different body or recipient."""


def require_auto_research_experiment_limit(
    allowance: AutoResearchExperimentAllowance, invocation_limit: int | None
) -> None:
    if invocation_limit is not None and invocation_limit > allowance.total:
        raise AutoResearchExperimentLimitInvalid(allowance)


class AutoResearchExperimentCoordinator:
    """Graceful Auto-research child Experiment admission above existing paths."""

    def __init__(
        self,
        store: AppStore,
        background: BackgroundAgentTasks,
        *,
        project_service: ProjectServiceLookup,
        operation_lock: ExperimentOperationLock,
    ) -> None:
        self.store = store
        self.background = background
        self.project_service = project_service
        self.operation_lock = operation_lock

    def kick_off(
        self,
        *,
        auto_research_episode_id: str,
        parent_operation_id: str,
        child_episode_id: str,
        node_id: str,
        goal: str | None,
        goal_sha256: str | None,
        invocation_limit: int | None,
        admission_id: str,
        graph_target: GraphTargetRef | None = None,
        provider: str | None = None,
        model: str | None = None,
        reasoning: str | None = None,
        fast: bool = False,
    ) -> AutoResearchExperimentAction:
        parent = self._parent(auto_research_episode_id, parent_operation_id)
        allowance = self.store.auto_research_experiment_allowance(auto_research_episode_id)
        require_auto_research_experiment_limit(allowance, invocation_limit)
        if goal is not None:
            actual = hashlib.sha256(goal.encode("utf-8")).hexdigest()
            if goal_sha256 != actual or not goal.strip():
                raise ValueError("The Experiment goal snapshot is blank or has the wrong digest.")
        elif goal_sha256 is not None:
            raise ValueError("An absent Experiment goal cannot carry a digest.")

        target = graph_target or parent.graph_target
        existing = self.store.auto_research_child_experiment(child_episode_id)
        if target != parent.graph_target and target.key not in {
            f"branch:{branch.branch_id}"
            for branch in self.store.branches_owned_by(parent.project_id, auto_research_episode_id)
            if not branch.archived or existing is not None
        }:
            raise ValueError("The child Experiment target is not an open owned branch.")
        service = self.project_service(parent.project_id, auto_research_episode_id)
        if target != parent.graph_target:
            service = service.for_graph_target(target)
        now = self.store.now()
        pick = {
            field: value
            for field, value in (
                ("provider", provider),
                ("model", model),
                ("reasoning", reasoning),
                ("fast", True if fast else None),
            )
            if value is not None
        }
        # The pick joins the intent only when named, so a route admitted before
        # picks existed still equals a pick-less replay and keeps Settings.
        intent: dict[str, object] = {
            "goal": goal,
            "invocation_limit": invocation_limit,
            **pick,
        }
        if existing is not None:
            child = self.store.episode(child_episode_id)
            if (
                existing.auto_research_episode_id != auto_research_episode_id
                or existing.project_id != parent.project_id
                or existing.control_node_id != node_id
                or {k: v for k, v in existing.request.items() if k != "resolved_graph_target"}
                != intent
                or child is None
                or child.graph_target != target
                or existing.goal_sha256 != goal_sha256
                or existing.parent_operation_id != parent_operation_id
            ):
                raise ValueError(
                    "The Experiment kickoff identity already names another durable intent."
                )
            task = (
                self.store.agent_task(child.root_operation_id)
                if child.root_operation_id is not None
                else None
            )
            if existing.state == "running" and task is not None:
                task = ensure_auto_research_child_experiment_spawned(
                    self.background,
                    auto_research_episode_id,
                    child_episode_id,
                    operation_id=task.operation_id,
                    continuation="fresh",
                )
            return AutoResearchExperimentAction(
                disposition="existing",
                episode_id=child_episode_id,
                operation_id=task.operation_id if task is not None else None,
                status=(
                    existing.state if existing.state in {"cancelled", "terminal"} else child.status
                ),
                allowance=self.store.auto_research_experiment_allowance(auto_research_episode_id),
                live_elsewhere=other_branch_loops(
                    self.store,
                    parent.project_id,
                    graph_target=target,
                    node_id=node_id,
                ),
            )
        if allowance.remaining == 0:
            raise AutoResearchExperimentAllowanceReached(allowance)
        admission = self.store.auto_research_child_admission(admission_id)
        if (
            admission is None
            or admission.episode_id != auto_research_episode_id
            or admission.project_id != parent.project_id
            or admission.child_kind != "experiment"
            or admission.child_id != child_episode_id
            or admission.state != "accepted"
        ):
            raise ValueError("Experiment kickoff has no matching durable command admission.")
        try:
            # Checked outside the lock: an uncached pick probes its provider CLI.
            launch_reasoning = require_auto_research_child_profile_pick(
                service,
                provider=provider,
                model=model,
                reasoning=reasoning,
                member_id=parent.authorized_by.user_id if parent.authorized_by else None,
            )
            with self.operation_lock(parent.project_id):
                locked_allowance = self.store.auto_research_experiment_allowance(
                    auto_research_episode_id
                )
                if locked_allowance.remaining == 0:
                    raise AutoResearchExperimentAllowanceReached(locked_allowance)
                request = self._fresh_request(
                    service,
                    project_id=parent.project_id,
                    graph_target=target,
                    child_episode_id=child_episode_id,
                    node_id=node_id,
                    goal=goal,
                    invocation_limit=invocation_limit,
                    provider=provider,
                    model=model,
                    reasoning=launch_reasoning,
                    fast=fast,
                )
                route = AutoResearchChildExperimentRecord(
                    child_episode_id=child_episode_id,
                    auto_research_episode_id=auto_research_episode_id,
                    project_id=parent.project_id,
                    control_node_id=node_id,
                    state="running",
                    request=intent,
                    goal_sha256=goal_sha256,
                    parent_operation_id=parent_operation_id,
                    created_at=now,
                    updated_at=now,
                )
                task = start_auto_research_child_experiment(
                    self.background,
                    route,
                    request,
                    admission_id=admission_id,
                    graph_target=target,
                )
                return AutoResearchExperimentAction(
                    disposition="created",
                    episode_id=child_episode_id,
                    operation_id=task.operation_id,
                    status=task.status,
                    allowance=self.store.auto_research_experiment_allowance(
                        auto_research_episode_id
                    ),
                    live_elsewhere=other_branch_loops(
                        self.store,
                        parent.project_id,
                        graph_target=target,
                        node_id=node_id,
                    ),
                )
        except ValueError:
            if self.store.auto_research_child_experiment(child_episode_id) is None:
                self._cancel_unreferenced_admission(admission_id)
            raise

    def stop(
        self,
        auto_research_episode_id: str,
        child_episode_id: str,
        *,
        operation_id: str | None = None,
    ) -> AutoResearchExperimentAction:
        initiated_by = f"orchestrator:{operation_id}" if operation_id is not None else None
        route = self._child(auto_research_episode_id, child_episode_id)
        if route.state in {"cancelled", "terminal"}:
            return AutoResearchExperimentAction(
                disposition="stopped",
                episode_id=child_episode_id,
                status=route.state,
                allowance=self.store.auto_research_experiment_allowance(auto_research_episode_id),
            )
        with self.operation_lock(route.project_id):
            child = self.store.episode(child_episode_id)
            if child is None or child.mode != "experiment_loop":
                raise ValueError("The child Experiment route lost its episode parent.")
            runtime = self.store.experiment_loop_runtime(
                route.project_id,
                route.control_node_id,
                graph_target=child.graph_target,
            )
            if runtime.episode_id != child_episode_id and child.stop_requested_at is None:
                raise ValueError("The requested child is no longer the current Experiment episode.")
            if runtime.episode_id == child_episode_id:
                self.store.request_experiment_loop_stop(
                    route.project_id,
                    route.control_node_id,
                    episode_id=child.episode_id,
                    graph_target=child.graph_target,
                    initiated_by=initiated_by,
                )
        child = self.store.episode(child_episode_id)
        status = child.status if child is not None else "stopped"
        return AutoResearchExperimentAction(
            disposition="stopped" if status == "stopped" else "stopping",
            episode_id=child_episode_id,
            status=status,
            allowance=self.store.auto_research_experiment_allowance(auto_research_episode_id),
        )

    def resume(
        self,
        auto_research_episode_id: str,
        child_episode_id: str,
        *,
        operation_id: str | None = None,
    ) -> AutoResearchExperimentAction:
        route = self._child(auto_research_episode_id, child_episode_id)
        existing = self.store.agent_task(operation_id) if operation_id is not None else None
        if route.state != "running" and existing is None:
            raise ValueError("Only a running child Experiment episode can be resumed.")
        result = resume_auto_research_child_experiment(
            self.background,
            auto_research_episode_id,
            child_episode_id,
            operation_id=operation_id,
        )
        return AutoResearchExperimentAction(
            disposition=result.disposition,
            episode_id=child_episode_id,
            operation_id=result.task.operation_id if result.task is not None else None,
            status=result.task.status if result.task is not None else "resume_unavailable",
            allowance=self.store.auto_research_experiment_allowance(auto_research_episode_id),
            reason=result.reason,
            replacement_command=result.replacement_command,
        )

    def message(
        self,
        auto_research_episode_id: str,
        child_episode_id: str,
        *,
        message_id: str,
        sender_task_id: str,
        body: str,
    ) -> AutoResearchMessageRecord:
        """Mail an owned running child Experiment's next invocation; replay by message id.

        Raises ``EpisodeNotRunning`` for an ended child and
        ``AutoResearchMessageConflict`` when the id already carries another message.
        """

        route = self._child(auto_research_episode_id, child_episode_id)
        saved = self.store.auto_research_message(message_id)
        if saved is None:
            if route.state != "running":
                raise EpisodeNotRunning("child_experiment_ended")
            saved = self.store.record_episode_message(
                AutoResearchMessageRecord(
                    message_id=message_id,
                    episode_id=child_episode_id,
                    sender_role="orchestrator",
                    sender_task_id=sender_task_id,
                    recipient_kind="episode",
                    body=body,
                    created_at=self.store.now(),
                )
            )
        if (
            saved.episode_id != child_episode_id
            or saved.recipient_kind != "episode"
            or saved.sender_role != "orchestrator"
            or saved.sender_task_id != sender_task_id
            or saved.body != body.strip()
        ):
            raise AutoResearchMessageConflict(
                "This key already carries a different message; use a new key."
            )
        return saved

    def _fresh_request(
        self,
        service: ProjectService,
        *,
        project_id: str,
        graph_target: GraphTargetRef,
        child_episode_id: str,
        node_id: str,
        goal: str | None,
        invocation_limit: int | None,
        provider: str | None,
        model: str | None,
        reasoning: str | None,
        fast: bool = False,
    ) -> RunRequest:
        state = service.history.state()
        node = state.nodes.get(node_id)
        if not isinstance(node, Experiment):
            raise ValueError(f"Node {node_id!r} is not an Experiment.")
        # The same start rule as a human Run; the caller holds the operation lock.
        _runtime, control = ready_experiment_control(
            self.store,
            project_id,
            state,
            node_id,
            graph_target=graph_target,
        )
        supplied = RunRequest(
            chat_scope="node",
            node_id=node_id,
            message=goal,
            chat_id=child_episode_id,
            mode="work",
            trigger="orchestrator",
            patch_kind="experiment_loop",
            provider=provider,
            model=model,
            reasoning=reasoning,
            fast=fast,
        )
        return fresh_experiment_run_request(
            service,
            supplied,
            node=node,
            state_revision=state.revision,
            control=control,
            episode_id=child_episode_id,
            invocation_ceiling=invocation_limit,
            trigger="orchestrator",
        )

    def _parent(self, episode_id: str, operation_id: str):
        episode = self.store.episode(episode_id)
        task = self.store.agent_task(operation_id)
        if (
            episode is None
            or episode.mode != "auto_research"
            or task is None
            or task.episode_id != episode_id
            or task.project_id != episode.project_id
            or self.store.auto_research_invocation_role(operation_id) != "orchestrator"
        ):
            raise ValueError("Only the canonical Auto-research orchestrator can start a child.")
        return task

    def _child(
        self,
        auto_research_episode_id: str,
        child_episode_id: str,
    ) -> AutoResearchChildExperimentRecord:
        route = self.store.auto_research_child_experiment(child_episode_id)
        if route is None or route.auto_research_episode_id != auto_research_episode_id:
            raise ValueError("Experiment control target is outside this Auto-research episode.")
        return route

    def _cancel_unreferenced_admission(self, admission_id: str) -> None:
        admission = self.store.auto_research_child_admission(admission_id)
        if admission is not None and admission.state == "accepted":
            self.store.cancel_auto_research_child_admission(admission_id)
