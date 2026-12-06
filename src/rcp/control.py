from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any, TypeAlias

from pydantic import BaseModel, ConfigDict, Field

from rcp.core.models import (
    ACTIVE_EXPERIMENT_ATTEMPT_STATUSES,
    CLOSED_EXPERIMENT_STATUSES,
    Blocker,
    Decision,
    Experiment,
    ExperimentDecisionPin,
    GraphState,
    ProjectNode,
    Proposal,
    utc_now,
)
from rcp.core.operations import (
    ProposalContentChangeOperation,
    ProposalMergeOperation,
    ProposalOperation,
    ProposalStatusChangeOperation,
    ProposalSupersedeOperation,
)
from rcp.storage.models import AgentFailureKind

# The node model the bounded Experiment loop drives. Kernel modules that carry
# the whole node, such as a response model, name it through this alias.
ExperimentNode: TypeAlias = Experiment


def experiment_node(state: GraphState, node_id: str | None) -> Experiment | None:
    """The Experiment ``node_id`` names in ``state``, or ``None``."""

    node = state.nodes.get(node_id) if node_id is not None else None
    return node if isinstance(node, Experiment) else None


def released_attempts(node: ProjectNode, attempt_ids: list[str]) -> list[dict[str, Any]]:
    """Close the named open attempts, leaving every other attempt untouched.

    The human releases an attempt whose watcher can no longer answer. Only an
    open attempt can be released — this never rewrites a finished record.
    """

    if not isinstance(node, Experiment):
        raise ValueError(f"{node.id} has no attempts to release.")
    open_ids = {
        attempt.id
        for attempt in node.attempts
        if attempt.status in ACTIVE_EXPERIMENT_ATTEMPT_STATUSES
    }
    unknown = sorted(set(attempt_ids) - open_ids)
    if unknown:
        raise ValueError(f"{node.id} has no open attempt named: {', '.join(unknown)}.")
    finished_at = utc_now()
    return [
        (
            attempt.model_copy(
                update={
                    "status": "cancelled",
                    "finished_at": finished_at,
                    "failure_reason": "Released by the human.",
                }
            )
            if attempt.id in set(attempt_ids)
            else attempt
        ).model_dump(mode="json")
        for attempt in node.attempts
    ]


class DecisionDrift(BaseModel):
    """A governing decision that moved since the loop episode pinned it."""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    pinned_option: str
    pinned_revision: int
    current_option: str | None = None
    current_status: str | None = None


class ExperimentSessionBinding(BaseModel):
    """What the human can see of the episode's pinned execution and session.

    The native session id itself never leaves the backend; whether one is bound
    is the only part of it the operational surface needs.
    """

    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    model: str | None = None
    reasoning: str | None = None
    fast: bool = False
    run_on: str | None = None
    run_truth_scope: list[str] | None = None
    native_session_bound: bool = False
    diagnostic: str | None = None


class ExperimentOperationalState(BaseModel):
    """Live loop lifecycle for the Runs surface, separate from graph meaning."""

    model_config = ConfigDict(extra="forbid")

    task_active: bool = False
    detached_work_active: bool = False
    watcher_degraded: bool = False
    watcher_completion_pending: bool = False
    watcher_delivery_diagnostic: str | None = None
    episode_exited: bool = False
    episode_live: bool = False
    stop_requested: bool = False
    stop_settled: bool = False
    chat_id: str | None = None
    current_operation_id: str | None = None
    current_status: str | None = None
    # The same lifecycle answers a task carries, for the turn this loop is on, so
    # no surface reads `current_status` and decides for itself.
    current_queued: bool = False
    current_active: bool = False
    current_awaiting_human: bool = False
    current_phase: str | None = None
    current_status_message: str | None = None
    # Why the turn failed, so the projection can offer the right next step
    # rather than offering Retry for a login no retry will fix.
    current_failure_kind: AgentFailureKind | None = None
    current_last_activity_at: str | None = None
    current_invocation: int | None = Field(default=None, ge=1)
    session: ExperimentSessionBinding = Field(default_factory=ExperimentSessionBinding)

    @property
    def stopping(self) -> bool:
        return self.stop_requested and not self.stop_settled


class ExperimentControlState(BaseModel):
    """Whether an episode may start or continue, and whether a member's override would let it.

    ``blocker_ids`` are the open Blockers among ``reasons``. ``ready_with_override`` is
    ``ready`` without them: a member's continuation that overrides those Blockers may run,
    never past a Decision or operational gate.
    """

    model_config = ConfigDict(extra="forbid")

    ready: bool
    reasons: list[str] = Field(default_factory=list)
    blocker_ids: list[str] = Field(default_factory=list)
    ready_with_override: bool = False
    # The subset of `reasons` a human resolves in the graph, published so no
    # reader has to tell graph gates from operational ones by matching prose.
    graph_reasons: list[str] = Field(default_factory=list)
    isolated_start_reasons: list[str] = Field(default_factory=list)
    invocations_used: int = Field(ge=0)
    invocation_ceiling: int = Field(ge=1)
    invocations_remaining: int = Field(ge=0)
    episode_id: str | None = None
    paused: bool
    active: bool
    governing_decisions: list[ExperimentDecisionPin] = Field(default_factory=list)
    decision_drift: list[DecisionDrift] = Field(default_factory=list)
    operational: ExperimentOperationalState = Field(default_factory=ExperimentOperationalState)


class ExperimentGraphControl(BaseModel):
    """The graph-only part of Experiment control for one canonical state."""

    model_config = ConfigDict(extra="forbid")

    ready: bool
    reasons: list[str] = Field(default_factory=list)


class GoverningDecisionDependency(BaseModel):
    """Decision fields consumed by Experiment control and authored guidance."""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    status: str | None = None
    selected_option: str | None = None
    pending_proposal: bool = False


class BlockerDependency(BaseModel):
    """A Blocker relation and status consumed by Experiment control."""

    model_config = ConfigDict(extra="forbid")

    blocker_id: str
    status: str | None = None


class ExperimentControlDependencies(BaseModel):
    """Stable graph dependencies shared by control and guidance invalidation."""

    model_config = ConfigDict(extra="forbid")

    gate_reasons: list[str] = Field(default_factory=list)
    governing_decisions: list[GoverningDecisionDependency] = Field(default_factory=list)
    blockers: list[BlockerDependency] = Field(default_factory=list)


class ActiveFlowProjection(BaseModel):
    """Identifiers visible in the current flow without changing canonical truth."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=0)
    node_ids: list[str] = Field(default_factory=list)
    edge_ids: list[str] = Field(default_factory=list)


class ExperimentInvocationAdmission(BaseModel):
    """The current episode binding for one newly admitted watcher invocation."""

    model_config = ConfigDict(extra="forbid")

    episode_id: str
    invocation: int = Field(ge=1)
    invocation_ceiling: int = Field(ge=1)
    decision_bundle: list[ExperimentDecisionPin] = Field(default_factory=list)


def decision_drift(state: GraphState, pins: Iterable[ExperimentDecisionPin]) -> list[DecisionDrift]:
    """Report which pinned decisions no longer match the graph.

    Drift never gates anything. It is the fact RCP hands to a woken loop turn and
    shows beside a finished experiment, so nobody has to notice it themselves.
    """

    drifted: list[DecisionDrift] = []
    for pin in pins:
        node = state.nodes.get(pin.decision_id)
        decision = node if isinstance(node, Decision) else None
        moved = (
            decision is None
            or decision.status != "decided"
            or decision.selected_option != pin.selected_option
            or decision.updated_rev != pin.decision_revision
        )
        if not moved:
            continue
        drifted.append(
            DecisionDrift(
                decision_id=pin.decision_id,
                pinned_option=pin.selected_option,
                pinned_revision=pin.decision_revision,
                current_option=decision.selected_option if decision else None,
                current_status=decision.status if decision else None,
            )
        )
    return drifted


def governing_decision_bundle(state: GraphState, experiment_id: str) -> list[ExperimentDecisionPin]:
    """Return the experiment's decided governing choices in stable order."""

    bundle: list[ExperimentDecisionPin] = []
    for decision_id in _related_targets(state, experiment_id, "governed_by"):
        node = state.nodes.get(decision_id)
        if not isinstance(node, Decision) or node.status != "decided" or not node.selected_option:
            continue
        bundle.append(
            ExperimentDecisionPin(
                decision_id=node.id,
                decision_revision=node.updated_rev,
                selected_option=node.selected_option,
            )
        )
    return bundle


def governing_links(state: GraphState, experiment_id: str) -> tuple[tuple[str, str | None], ...]:
    """Every governing link and its decided choice, None while undecided, in stable order.

    A plan card pins these and Start rechecks them, so adding, removing, or deciding a
    governing link after the card was raised marks the plan changed.
    """

    links: list[tuple[str, str | None]] = []
    for decision_id in _related_targets(state, experiment_id, "governed_by"):
        node = state.nodes.get(decision_id)
        choice = (
            node.selected_option
            if isinstance(node, Decision) and node.status == "decided"
            else None
        )
        links.append((decision_id, choice or None))
    return tuple(links)


def derive_experiment_control_state(
    state: GraphState,
    experiment_id: str,
    active_control_node_ids: Iterable[str] = (),
    *,
    episode_id: str | None = None,
    invocations_used: int = 0,
    invocation_ceiling: int | None = None,
    paused: bool = False,
    detached_work_active: bool = False,
    episode_decision_bundle: Iterable[ExperimentDecisionPin] | None = None,
    operational: ExperimentOperationalState | None = None,
    overridden_blocker_ids: Iterable[str] = (),
) -> ExperimentControlState:
    node = state.nodes.get(experiment_id)
    if not isinstance(node, Experiment):
        raise ValueError(f"Node {experiment_id!r} is not an Experiment.")

    overridden = set(overridden_blocker_ids)
    gates = [
        (reason, blocker_id)
        for reason, blocker_id in _blocker_gates(state, experiment_id)
        if blocker_id is None or blocker_id not in overridden
    ]
    fixed_graph_reasons = [
        *experiment_decision_reasons(state, experiment_id),
        *(reason for reason, blocker_id in gates if blocker_id is None),
    ]
    blocker_ids = [blocker_id for _, blocker_id in gates if blocker_id is not None]
    graph_reasons = experiment_graph_precondition_reasons(
        state, experiment_id, overridden_blocker_ids=overridden
    )
    governing = governing_decision_bundle(state, experiment_id)

    fresh_start_reasons: list[str] = []
    if node.status in CLOSED_EXPERIMENT_STATUSES:
        fresh_start_reasons.append(
            f"This Experiment is {node.status}. Edit its status before starting a new episode."
        )

    operational_reasons: list[str] = []
    active = experiment_id in set(active_control_node_ids)
    if active:
        operational_reasons.append("An experiment loop is already active.")
    if operational is not None and operational.stopping:
        # Stop is graceful: the already-authorized turn finishes, and only then
        # may a human cross the authority boundary with a fresh Run.
        operational_reasons.append("A graceful stop is finishing the current loop turn.")

    if episode_id is None:
        if (
            invocation_ceiling is not None
            or invocations_used != 0
            or episode_decision_bundle is not None
        ):
            raise ValueError("Loop runtime fields require an episode id.")
        ceiling = node.invocation_ceiling
        pins: list[ExperimentDecisionPin] = []
    else:
        if invocation_ceiling is None:
            raise ValueError("An active loop episode must retain its pinned invocation ceiling.")
        if invocations_used < 1:
            raise ValueError("An active loop episode must have at least one invocation.")
        if episode_decision_bundle is None:
            raise ValueError("An active loop episode must retain its pinned decision bundle.")
        ceiling = invocation_ceiling
        pins = list(episode_decision_bundle)
    if detached_work_active and invocations_used >= ceiling:
        operational_reasons.append("Detached Experiment work is still running.")
    if operational is not None and operational.episode_live and not operational_reasons:
        # Admission refuses a second live parent for one Experiment, so readiness
        # must carry that. It is wider than every reason above: a turn that settles
        # below the ceiling without arming an observer leaves the parent live with
        # nothing to wake it, and only the human's next control closes it. The
        # narrower reasons say more, so this one speaks only when they do not.
        operational_reasons.append("A previous episode is still open on this Experiment.")
    if (
        operational is not None
        and operational.watcher_completion_pending
        and not operational.detached_work_active
        and operational.watcher_delivery_diagnostic
    ):
        operational_reasons.append(operational.watcher_delivery_diagnostic)
    reasons = [*graph_reasons, *fresh_start_reasons, *operational_reasons]
    return ExperimentControlState(
        ready=not reasons,
        reasons=reasons,
        blocker_ids=blocker_ids,
        ready_with_override=not (fixed_graph_reasons or fresh_start_reasons or operational_reasons),
        graph_reasons=graph_reasons,
        isolated_start_reasons=[
            *experiment_graph_precondition_reasons(state, experiment_id),
            *fresh_start_reasons,
        ],
        invocations_used=invocations_used,
        invocation_ceiling=ceiling,
        invocations_remaining=max(ceiling - invocations_used, 0),
        episode_id=episode_id,
        paused=paused,
        active=active,
        governing_decisions=governing,
        decision_drift=decision_drift(state, pins),
        operational=operational or ExperimentOperationalState(),
    )


def experiment_graph_precondition_reasons(
    state: GraphState,
    experiment_id: str,
    *,
    overridden_blocker_ids: Collection[str] = (),
) -> list[str]:
    """Return only graph facts that gate a new or automatic loop invocation.

    ``overridden_blocker_ids`` are the open Blockers a member overrode for the
    episode asking; a missing Blocker is never overridden.
    """

    return [
        *experiment_decision_reasons(state, experiment_id),
        *(
            reason
            for reason, blocker_id in _blocker_gates(state, experiment_id)
            if blocker_id not in overridden_blocker_ids
        ),
    ]


def experiment_decision_reasons(state: GraphState, experiment_id: str) -> list[str]:
    """Governing-Decision gates, which every invocation honors, an override too."""

    node = state.nodes.get(experiment_id)
    if not isinstance(node, Experiment):
        raise ValueError(f"Node {experiment_id!r} is not an Experiment.")

    reasons: list[str] = []
    for decision_id in _related_targets(state, experiment_id, "governed_by"):
        decision = state.nodes.get(decision_id)
        if not isinstance(decision, Decision):
            reasons.append(f"Governing decision {decision_id} is missing.")
        elif decision.status != "decided" or not decision.selected_option:
            reasons.append(f"Decision {decision_id} is not decided with a selected option.")
        if _has_pending_proposal(state, decision_id):
            reasons.append(f"Decision {decision_id} has a pending proposal.")
    return reasons


def _blocker_gates(state: GraphState, experiment_id: str) -> list[tuple[str, str | None]]:
    """Each Blocker gate's reason, with the id of the open Blocker an override may skip."""

    gates: list[tuple[str, str | None]] = []
    for blocker_id in _related_targets(state, experiment_id, "blocked_by"):
        blocker = state.nodes.get(blocker_id)
        if not isinstance(blocker, Blocker):
            gates.append((f"Blocker {blocker_id} is missing.", None))
        elif blocker.status == "open":
            gates.append((f"Blocker {blocker_id} is open.", blocker_id))
    return gates


def blocker_override_offer(control: ExperimentControlState, *, stage_reachable: bool) -> list[str]:
    """The open Blockers a member's override would carry a continuation past.

    Empty when the override would not succeed or is not needed: the episode is ready,
    a Decision or operational gate refuses, or the saved stage is out of reach.
    """
    if control.ready or not control.ready_with_override or not stage_reachable:
        return []
    return list(control.blocker_ids)


def experiment_graph_control(state: GraphState, experiment_id: str) -> ExperimentGraphControl:
    """Project graph-derived readiness, independent of intrinsic Experiment phase.

    In particular, the compatibility-only ``unspecified`` phase has no control
    meaning. Open graph gates alone determine whether this projection is ready.
    """

    reasons = experiment_graph_precondition_reasons(state, experiment_id)
    return ExperimentGraphControl(ready=not reasons, reasons=reasons)


def experiment_control_dependencies(
    state: GraphState,
    experiment_id: str,
) -> ExperimentControlDependencies:
    """Return the exact graph facts control consumes for an Experiment.

    Guidance invalidation can add causal Evidence dependencies to this shared
    control projection without maintaining a second definition of graph gates.
    Selected governing choices are included even when both choices leave the
    Experiment ready, because authored guidance may depend on the chosen option.
    """

    reasons = experiment_graph_precondition_reasons(state, experiment_id)
    decisions: list[GoverningDecisionDependency] = []
    for decision_id in _related_targets(state, experiment_id, "governed_by"):
        node = state.nodes.get(decision_id)
        decision = node if isinstance(node, Decision) else None
        decisions.append(
            GoverningDecisionDependency(
                decision_id=decision_id,
                status=decision.status if decision is not None else None,
                selected_option=decision.selected_option if decision is not None else None,
                pending_proposal=_has_pending_proposal(state, decision_id),
            )
        )
    blockers: list[BlockerDependency] = []
    for blocker_id in _related_targets(state, experiment_id, "blocked_by"):
        node = state.nodes.get(blocker_id)
        blocker = node if isinstance(node, Blocker) else None
        blockers.append(
            BlockerDependency(
                blocker_id=blocker_id,
                status=blocker.status if blocker is not None else None,
            )
        )
    return ExperimentControlDependencies(
        gate_reasons=reasons,
        governing_decisions=decisions,
        blockers=blockers,
    )


def is_active_flow_node(node: object, *, include_resolved_blockers: bool = False) -> bool:
    """Whether a canonical node belongs in the current-flow projection."""

    return not (
        isinstance(node, Blocker) and node.status == "resolved" and not include_resolved_blockers
    )


def active_flow_projection(
    state: GraphState,
    *,
    include_resolved_blockers: bool = False,
) -> ActiveFlowProjection:
    """Project active node/edge ids while retaining every canonical object."""

    node_ids = sorted(
        node_id
        for node_id, node in state.nodes.items()
        if is_active_flow_node(node, include_resolved_blockers=include_resolved_blockers)
    )
    visible = set(node_ids)
    return ActiveFlowProjection(
        revision=state.revision,
        node_ids=node_ids,
        edge_ids=sorted(
            edge_id
            for edge_id, edge in state.edges.items()
            if edge.source in visible and edge.target in visible
        ),
    )


def admit_experiment_watcher_invocation(
    state: GraphState,
    experiment_id: str,
    *,
    episode_id: str | None,
    invocations_used: int,
    last_invocation: int,
    invocation_ceiling: int | None,
    decision_bundle: Iterable[ExperimentDecisionPin] | None,
    task_active: bool = False,
    episode_exited: bool = False,
    stop_requested: bool = False,
    overridden_blocker_ids: Collection[str] = (),
) -> ExperimentInvocationAdmission | None:
    """Admit the next automatic wake, or leave its watcher completion pending.

    ``overridden_blocker_ids`` are the open Blockers a member overrode when
    starting this episode; any other open Blocker still holds the wake.
    """

    if episode_id is None:
        raise ValueError("An Experiment watcher cannot wake without an authorized episode.")
    if invocation_ceiling is None:
        raise ValueError("An Experiment watcher cannot wake without its pinned ceiling.")
    if invocations_used < 1:
        raise ValueError("An Experiment watcher cannot wake before invocation 1.")
    if decision_bundle is None:
        raise ValueError("An Experiment watcher cannot wake without pinned decisions.")
    if task_active or episode_exited or stop_requested:
        return None
    if invocations_used >= invocation_ceiling:
        return None
    if experiment_graph_precondition_reasons(
        state, experiment_id, overridden_blocker_ids=overridden_blocker_ids
    ):
        return None
    return ExperimentInvocationAdmission(
        episode_id=episode_id,
        invocation=last_invocation + 1,
        invocation_ceiling=invocation_ceiling,
        decision_bundle=list(decision_bundle),
    )


def _related_targets(state: GraphState, source_id: str, relation: str) -> list[str]:
    return sorted(
        {
            edge.target
            for edge in state.edges.values()
            if edge.source == source_id and edge.relation == relation
        }
    )


def _has_pending_proposal(state: GraphState, decision_id: str) -> bool:
    """True when a pending proposal would actually change this decision.

    `related_node_ids` is a see-also list — a seed proposal may name a decision it
    merely referenced. Only the operations a proposal would replay decide whether
    approving it changes the decision, so only those gate the experiment.
    """

    return any(
        proposal.status == "pending" and _proposal_changes(proposal, decision_id)
        for proposal in state.proposals.values()
    )


def _proposal_changes(proposal: Proposal, decision_id: str) -> bool:
    return any(decision_id in _op_target_ids(op) for op in proposal.ops)


def _op_target_ids(op: ProposalOperation) -> set[str]:
    targets: set[str] = set()
    if isinstance(op, (ProposalContentChangeOperation, ProposalStatusChangeOperation)):
        targets.update(item.id for item in op.nodes)
    elif isinstance(op, ProposalSupersedeOperation):
        for item in op.nodes:
            targets.add(item.id)
            if item.superseded_by is not None:
                targets.add(item.superseded_by)
    elif isinstance(op, ProposalMergeOperation):
        for item in op.merges:
            targets.update((item.duplicate, item.canonical))
    return targets
