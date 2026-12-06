from __future__ import annotations

from copy import deepcopy

import pytest

from rcp.control import (
    ExperimentOperationalState,
    admit_experiment_watcher_invocation,
    derive_experiment_control_state,
    governing_decision_bundle,
)
from rcp.core.materialize import apply_valid_patch
from rcp.core.models import (
    Blocker,
    Decision,
    Edge,
    Experiment,
    ExperimentAttempt,
    ExperimentDecisionPin,
    GatedCard,
    GraphState,
    Hypothesis,
    Patch,
    Proposal,
)
from rcp.core.operations import adapt_persisted_patch_document
from rcp.core.validation import ValidationContext, validate_patch

EXPERIMENT_ID = "exp/control-loop"
DECISION_ID = "dec/resource-shape"
PIN = ExperimentDecisionPin(
    decision_id=DECISION_ID,
    decision_revision=3,
    selected_option="4xA100",
)


def _state(
    *,
    attempts: list[ExperimentAttempt] | None = None,
    ceiling: int = 5,
    status: str = "proposed",
) -> GraphState:
    experiment = Experiment(
        id=EXPERIMENT_ID,
        type="experiment",
        title="Control loop",
        objective="Test the loop.",
        invocation_ceiling=ceiling,
        attempts=attempts or [],
        status=status,
    )
    decision = Decision(
        id=DECISION_ID,
        type="decision",
        title="Resource shape",
        question="Which resource shape?",
        options=["4xA100", "8xA100"],
        selected_option="4xA100",
        status="decided",
        updated_rev=3,
    )
    blocker = Blocker(
        id="blk/capacity",
        type="blocker",
        title="Capacity",
        description="Wait for capacity.",
        status="resolved",
    )
    hypothesis = Hypothesis(
        id="hyp/target",
        type="hypothesis",
        title="Target",
        statement="The intervention helps.",
    )
    return GraphState(
        revision=3,
        project_truth_scope=["repo"],
        nodes={node.id: node for node in (experiment, decision, blocker, hypothesis)},
        edges={
            "governed": Edge(
                id="governed",
                source=EXPERIMENT_ID,
                target=DECISION_ID,
                relation="governed_by",
                layer="action",
            ),
            "blocked": Edge(
                id="blocked",
                source=EXPERIMENT_ID,
                target=blocker.id,
                relation="blocked_by",
                layer="action",
            ),
            "tests": Edge(
                id="tests",
                source=EXPERIMENT_ID,
                target=hypothesis.id,
                relation="tests",
                layer="seam",
            ),
        },
    )


def _attempt(
    *,
    attempt_id: str = "attempt-1",
    status: str = "running",
    selected_option: str = "4xA100",
    attempt_kind: str = "external_run",
) -> ExperimentAttempt:
    return ExperimentAttempt.model_validate(
        {
            "id": attempt_id,
            "sequence": 1,
            "purpose": "Run the configured experiment.",
            "attempt_kind": attempt_kind,
            "decision_bundle": [
                {
                    "decision_id": DECISION_ID,
                    "decision_revision": 3,
                    "selected_option": selected_option,
                }
            ],
            "status": status,
            "job_refs": ["4471"],
        }
    )


def _patch(ops: list[dict], *, stamp: bool = True) -> Patch:
    return Patch(
        revision=4,
        kind="experiment_loop",
        author="agent",
        summary="Reflect the bounded experiment loop.",
        ops=ops,
        run_truth_scope=["repo"],
        repositories_read=[],
        experiment_control_node_id=EXPERIMENT_ID if stamp else None,
        experiment_decision_bundle=[PIN] if stamp else [],
    )


def _codes(report) -> set[str]:
    return {message.code for message in report.messages if message.level == "reject"}


def test_readiness_is_derived_from_decisions_proposals_blockers_and_ceiling() -> None:
    state = _state()
    ready = derive_experiment_control_state(state, EXPERIMENT_ID)
    assert ready.ready
    assert ready.reasons == []
    assert ready.governing_decisions == [PIN]

    decision = state.nodes[DECISION_ID]
    state.nodes[DECISION_ID] = decision.model_copy(
        update={"status": "open", "selected_option": None}
    )
    state.proposals["proposal/resource"] = Proposal(
        id="proposal/resource",
        title="Change resources",
        card=GatedCard(),
        ops=[
            {
                "op": "update_nodes",
                "intent": "content_change",
                "nodes": [{"id": DECISION_ID, "changes": {"selected_option": "8xA100"}}],
            }
        ],
        related_node_ids=[DECISION_ID],
        base_rev=3,
    )
    blocker = state.nodes["blk/capacity"]
    state.nodes[blocker.id] = blocker.model_copy(update={"status": "open"})
    experiment = state.nodes[EXPERIMENT_ID]
    state.nodes[EXPERIMENT_ID] = experiment.model_copy(
        update={"invocation_ceiling": 1, "attempts": [_attempt(status="completed")]}
    )

    gated = derive_experiment_control_state(state, EXPERIMENT_ID)
    assert not gated.ready
    assert len(gated.reasons) == 3
    assert gated.invocations_used == 0
    assert gated.invocation_ceiling == 1


def test_only_an_open_blocker_is_overridable_and_only_for_the_episode_that_overrode_it() -> None:
    state = _state()
    blocker = state.nodes["blk/capacity"]
    state.nodes[blocker.id] = blocker.model_copy(update={"status": "open"})

    blocked = derive_experiment_control_state(state, EXPERIMENT_ID)
    assert not blocked.ready
    assert blocked.ready_with_override
    assert blocked.blocker_ids == ["blk/capacity"]
    overridden = derive_experiment_control_state(
        state, EXPERIMENT_ID, overridden_blocker_ids=["blk/capacity"]
    )
    assert overridden.ready
    assert overridden.isolated_start_reasons == blocked.reasons

    def wake(overridden: tuple[str, ...]):
        return admit_experiment_watcher_invocation(
            state,
            EXPERIMENT_ID,
            episode_id="episode",
            invocations_used=1,
            last_invocation=1,
            invocation_ceiling=3,
            decision_bundle=[PIN],
            overridden_blocker_ids=overridden,
        )

    assert wake(()) is None
    assert wake(("blk/capacity",)) is not None
    assert wake(("blk/other",)) is None

    del state.nodes[blocker.id]
    dangling = derive_experiment_control_state(state, EXPERIMENT_ID)
    assert not dangling.ready_with_override
    assert dangling.blocker_ids == []
    assert wake(("blk/capacity",)) is None

    state.nodes[blocker.id] = blocker.model_copy(update={"status": "open"})
    state.nodes[DECISION_ID] = state.nodes[DECISION_ID].model_copy(
        update={"status": "open", "selected_option": None}
    )
    undecided = derive_experiment_control_state(state, EXPERIMENT_ID)
    assert not undecided.ready_with_override


@pytest.mark.parametrize("source", ["hyp/target", EXPERIMENT_ID])
def test_only_experiment_input_decisions_gate_readiness(source) -> None:
    state = _state()
    state.nodes[DECISION_ID] = state.nodes[DECISION_ID].model_copy(
        update={"status": "open", "selected_option": None}
    )
    state.edges["governed"] = Edge(
        id="governed",
        source=source,
        target=DECISION_ID,
        relation="has_decision" if source == "hyp/target" else "governed_by",
    )
    control = derive_experiment_control_state(state, EXPERIMENT_ID)
    assert control.ready == (source == "hyp/target")


def test_closed_experiment_blocks_only_a_fresh_episode_until_the_human_reopens_it() -> None:
    state = _state(status="completed")

    closed = derive_experiment_control_state(state, EXPERIMENT_ID)

    assert not closed.ready
    assert len(closed.reasons) == 1
    assert closed.graph_reasons == []

    experiment = state.nodes[EXPERIMENT_ID]
    state.nodes[EXPERIMENT_ID] = experiment.model_copy(update={"status": "running"})

    reopened = derive_experiment_control_state(state, EXPERIMENT_ID)
    assert reopened.ready
    assert reopened.reasons == []


def test_an_open_episode_gates_readiness_and_publishes_the_graph_reasons_apart() -> None:
    """Readiness carries what admission enforces, and names its own two kinds.

    `create_experiment_episode_with_invocation` refuses a second live parent for
    one Experiment. A turn that settles below the ceiling without arming an
    observer leaves that parent live with nothing to wake it, so the loop reads
    as inactive while a new episode is still impossible. Readers must not have to
    tell that operational reason from a graph gate by matching its prose.

    A narrower operational reason says more, so the open parent stays quiet rather than restating
    it.
    """

    state = _state()
    open_episode = ExperimentOperationalState(episode_live=True)

    gated = derive_experiment_control_state(state, EXPERIMENT_ID, operational=open_episode)
    assert not gated.ready
    assert not gated.active
    assert len(gated.reasons) == 1
    assert gated.graph_reasons == []

    blocker = state.nodes["blk/capacity"]
    state.nodes[blocker.id] = blocker.model_copy(update={"status": "open"})
    both = derive_experiment_control_state(state, EXPERIMENT_ID, operational=open_episode)
    assert len(both.graph_reasons) == 1
    assert len(both.reasons) == 2

    active = derive_experiment_control_state(
        state,
        EXPERIMENT_ID,
        [EXPERIMENT_ID],
        operational=open_episode,
    )
    assert len(active.reasons) == 2


def test_a_half_completed_watcher_group_reads_unready_while_the_episode_is_closed() -> None:
    """Pin the transient a poll pass exposes between its own two watcher writes.

    The poller persists each watcher check as its own future returns, so a group
    at the ceiling passes through one watcher completed and one still active.
    `detached_work_active` is true for that instant while the episode has already
    exited, which clears `ready` and leaves `paused` alone. A test that waits for
    the rows to agree and then reads this projection in a second request can land
    here, so the shape is worth naming rather than rediscovering.
    """

    state = _state(ceiling=1)
    mid_poll = ExperimentOperationalState(
        detached_work_active=True,
        watcher_completion_pending=True,
        episode_exited=True,
        episode_live=False,
    )

    split = derive_experiment_control_state(
        state,
        EXPERIMENT_ID,
        episode_id="4f1e0f8a-6c8e-4d9f-9a4b-2c7d3e5f8a91",
        invocations_used=1,
        invocation_ceiling=1,
        detached_work_active=True,
        episode_decision_bundle=[PIN],
        operational=mid_poll,
    )

    assert split.ready is False
    assert split.paused is False
    assert len(split.reasons) == 1
    assert split.graph_reasons == []

    settled = derive_experiment_control_state(
        state,
        EXPERIMENT_ID,
        episode_id="4f1e0f8a-6c8e-4d9f-9a4b-2c7d3e5f8a91",
        invocations_used=1,
        invocation_ceiling=1,
        detached_work_active=False,
        episode_decision_bundle=[PIN],
        operational=mid_poll.model_copy(update={"detached_work_active": False}),
    )

    assert settled.ready is True
    assert settled.paused is False
    assert settled.reasons == []


def _belief_patch_ops(
    *,
    relation: str = "weakens",
    changes: dict[str, object] | None = None,
    cause: dict[str, object] | None = None,
    target: str = "hyp/target",
) -> list[dict[str, object]]:
    return [
        {
            "op": "create_nodes",
            "nodes": [
                {
                    "id": "ev/result",
                    "type": "evidence",
                    "title": "Result",
                    "observation": "Val perplexity rose by 1.5.",
                    "origin": "internal_run",
                }
            ],
        },
        {
            "op": "create_edges",
            "edges": [
                {"source": EXPERIMENT_ID, "target": "ev/result", "relation": "produces"},
                {
                    "source": "ev/result",
                    "target": "hyp/target",
                    "relation": relation,
                    "assessment": {
                        "relevance": "direct",
                        "weight": "moderate",
                        "qualifications": [],
                    },
                },
            ],
        },
        {
            "op": "create_proposals",
            "proposals": [
                {
                    "id": "proposal/belief",
                    "title": "Weaken the target hypothesis",
                    "card": {"decision_needed": "Accept this belief change?"},
                    "related_node_ids": [target],
                    "base_rev": 3,
                    "ops": [
                        {
                            "op": "update_nodes",
                            "intent": "status_change",
                            "nodes": [
                                {
                                    "id": target,
                                    "changes": changes or {"status": "weakened"},
                                    "cause": (
                                        cause
                                        if cause is not None
                                        else {
                                            "kind": "evidence_edge",
                                            "ref_id": "ev/result::weakens::hyp/target",
                                        }
                                    ),
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    ]


def test_a_loop_proposes_the_belief_change_its_own_evidence_implies() -> None:
    """The status move is the only thing the human is asked to accept. Approval authorizes it, while
    the scientific cause stays the same-patch evidence edge, and a hypothesis this experiment does
    not test is refused as a target.
    """
    state = _state()
    assert not validate_patch(
        state, _patch(_belief_patch_ops()), ValidationContext(["repo"])
    ).rejected

    wider = _belief_patch_ops(changes={"status": "rejected", "scope": "Narrower."})
    assert "experiment-loop-belief-proposal-operations" in _codes(
        validate_patch(state, _patch(wider), ValidationContext(["repo"]))
    )

    approval_as_cause = _belief_patch_ops(
        cause={"kind": "proposal_resolution", "ref_id": "proposal/belief"}
    )
    assert "experiment-loop-belief-cause" in _codes(
        validate_patch(state, _patch(approval_as_cause), ValidationContext(["repo"]))
    )

    borrowed = _belief_patch_ops(
        cause={"kind": "evidence_edge", "ref_id": "ev/other::weakens::hyp/target"}
    )
    assert "experiment-loop-belief-cause" in _codes(
        validate_patch(state, _patch(borrowed), ValidationContext(["repo"]))
    )

    ungrounded = deepcopy(_belief_patch_ops())
    ungrounded[1]["edges"] = [
        {"source": EXPERIMENT_ID, "target": "ev/result", "relation": "produces"}
    ]
    assert "experiment-loop-belief-grounding" in _codes(
        validate_patch(state, _patch(ungrounded), ValidationContext(["repo"]))
    )

    foreign = _belief_patch_ops(target="hyp/unrelated")
    assert "experiment-loop-proposal-operations" in _codes(
        validate_patch(state, _patch(foreign), ValidationContext(["repo"]))
    )


def test_a_proposal_that_only_references_a_decision_does_not_gate_the_run() -> None:
    """A seed may name a decision it merely read while raising this."""
    state = _state()
    state.proposals["proposal/elsewhere"] = Proposal(
        id="proposal/elsewhere",
        title="Split a hypothesis",
        card=GatedCard(),
        ops=[
            {
                "op": "update_nodes",
                "intent": "content_change",
                "nodes": [{"id": "hyp/target", "changes": {"scope": "Narrower."}}],
            }
        ],
        related_node_ids=[DECISION_ID, "hyp/target"],
        base_rev=3,
    )
    assert derive_experiment_control_state(state, EXPERIMENT_ID).ready


def test_decision_drift_reports_a_moved_or_contested_pin_without_gating() -> None:
    state = _state(attempts=[_attempt(status="completed")])
    assert derive_experiment_control_state(state, EXPERIMENT_ID).decision_drift == []

    decision = state.nodes[DECISION_ID]
    state.nodes[DECISION_ID] = decision.model_copy(
        update={"selected_option": "8xA100", "updated_rev": 7}
    )
    moved = derive_experiment_control_state(
        state,
        EXPERIMENT_ID,
        episode_id="episode-1",
        invocations_used=1,
        invocation_ceiling=5,
        episode_decision_bundle=[PIN],
    )
    assert moved.ready
    assert [item.decision_id for item in moved.decision_drift] == [DECISION_ID]
    assert moved.decision_drift[0].pinned_option == "4xA100"
    assert moved.decision_drift[0].current_option == "8xA100"


def test_active_loop_marker_uses_control_runtime_not_semantic_attempts() -> None:
    state = _state()
    operation_active = derive_experiment_control_state(
        state, EXPERIMENT_ID, active_control_node_ids=[EXPERIMENT_ID]
    )
    assert operation_active.active
    assert len(operation_active.reasons) == 1

    state = _state(attempts=[_attempt()])
    attempt_active = derive_experiment_control_state(state, EXPERIMENT_ID)
    assert not attempt_active.active
    assert attempt_active.ready


def test_run_pins_the_governing_decision_bundle_in_stable_order() -> None:
    state = _state()
    second = Decision(
        id="dec/analysis",
        type="decision",
        title="Analysis",
        question="Which analysis?",
        selected_option="paired",
        status="decided",
        updated_rev=2,
    )
    state.nodes[second.id] = second
    state.edges["second"] = Edge(
        id="second",
        source=EXPERIMENT_ID,
        target=second.id,
        relation="governed_by",
        layer="action",
    )
    assert [item.decision_id for item in governing_decision_bundle(state, EXPERIMENT_ID)] == [
        "dec/analysis",
        DECISION_ID,
    ]


def test_loop_patch_can_append_and_close_its_own_attempt() -> None:
    """Lowering the human-owned ceiling stops new attempts but must not prevent the watcher turn
    from closing already launched work.
    """
    state = _state()
    append = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": EXPERIMENT_ID,
                        "changes": {"status": "running", "attempts": [_attempt()]},
                    }
                ],
            }
        ]
    )
    assert not validate_patch(state, append, ValidationContext(["repo"])).rejected

    state = _state(attempts=[_attempt()])
    closed = _attempt(status="completed").model_copy(update={"outcome": "Finished."})
    close = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [{"id": EXPERIMENT_ID, "changes": {"attempts": [closed]}}],
            }
        ]
    )
    assert not validate_patch(state, close, ValidationContext(["repo"])).rejected

    first = _attempt(status="completed")
    second = _attempt(attempt_id="attempt-2").model_copy(update={"sequence": 2})
    state = _state(attempts=[first, second], ceiling=1)
    closed_second = second.model_copy(update={"status": "completed", "outcome": "Finished."})
    close_after_lowering = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": EXPERIMENT_ID,
                        "changes": {"attempts": [first, closed_second]},
                    }
                ],
            }
        ]
    )
    assert not validate_patch(state, close_after_lowering, ValidationContext(["repo"])).rejected


def test_loop_patch_may_append_multiple_semantically_meaningful_attempts() -> None:
    state = _state()
    first = _attempt(status="completed")
    second = _attempt(attempt_id="attempt-2").model_copy(update={"sequence": 2})
    patch = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": EXPERIMENT_ID,
                        "changes": {"attempts": [first, second]},
                    }
                ],
            }
        ]
    )

    assert "experiment-loop-multiple-attempts" not in _codes(
        validate_patch(state, patch, ValidationContext(["repo"]))
    )


def test_loop_patch_may_refresh_summary_and_next_action_on_its_experiment() -> None:
    running = _attempt()
    state = _state(attempts=[running])
    closed = running.model_copy(update={"status": "completed", "outcome": "Finished."})
    patch = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": EXPERIMENT_ID,
                        "changes": {
                            "attempts": [closed],
                            "current_summary": "The configured run finished successfully.",
                            "next_action": None,
                        },
                    }
                ],
            }
        ]
    )

    report = validate_patch(state, patch, ValidationContext(["repo"]))
    assert not report.rejected
    updated = apply_valid_patch(state, patch).nodes[EXPERIMENT_ID]
    assert isinstance(updated, Experiment)
    assert updated.attempts == [closed]
    assert updated.current_summary == "The configured run finished successfully."
    assert updated.next_action is None


def test_replaying_a_legacy_loop_patch_accepts_the_fields_its_own_migration_added() -> None:
    """Loading a pre-generation-2 Patch retires `blocked` and marks guidance stale.

    Those two system fields are added in memory by `adapt_persisted_patch_document`,
    never by the original write. Refusing them halted canonical history at the
    first legacy Experiment-loop Patch and left the whole graph read-only.

    A live write still may not set these fields.
    """

    document = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": EXPERIMENT_ID,
                        "changes": {
                            "status": "blocked",
                            "current_summary": "The pinned server crashed.",
                            "next_action": "Reproduce under Slurm.",
                        },
                    }
                ],
            }
        ]
    ).model_dump(mode="json")
    document.pop("schema_generation", None)

    adapted = Patch.model_validate(adapt_persisted_patch_document(document))
    changes = adapted.ops[0].nodes[0].changes
    assert adapted.schema_generation == 1
    assert changes["status"] == "unspecified"
    assert changes["current_summary_stale"] is True
    assert changes["next_action_stale"] is True

    state = _state()
    assert not _codes(validate_patch(state, adapted, ValidationContext(["repo"], mode="replay")))
    assert "experiment-loop-experiment-field" in _codes(
        validate_patch(state, adapted, ValidationContext(["repo"], mode="admission"))
    )


def test_loop_summary_authority_does_not_allow_other_fields_or_foreign_nodes() -> None:
    patch = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {"id": EXPERIMENT_ID, "changes": {"objective": "Broadened authority."}},
                    {"id": "hyp/target", "changes": {"current_summary": "Foreign prose."}},
                ],
            }
        ]
    )

    codes = _codes(validate_patch(_state(), patch, ValidationContext(["repo"])))
    assert "experiment-loop-experiment-field" in codes
    assert "experiment-loop-foreign-update" in codes


def test_loop_patch_cannot_edit_the_pinned_bundle_or_other_graph_authority() -> None:
    state = _state(attempts=[_attempt()])
    rewritten = _attempt(status="completed", selected_option="8xA100")
    operations = [
        {
            "op": "update_nodes",
            "nodes": [
                {"id": EXPERIMENT_ID, "changes": {"attempts": [rewritten]}},
                {"id": "blk/capacity", "changes": {"status": "open"}},
            ],
        },
        {"op": "set_standing", "node_id": EXPERIMENT_ID, "standing": "accepted"},
    ]
    codes = _codes(validate_patch(state, _patch(operations), ValidationContext(["repo"])))
    assert "experiment-loop-attempt-mutation" in codes
    assert "experiment-loop-foreign-update" in codes
    assert "experiment-loop-operation" in codes


def test_loop_patch_can_queue_a_pinned_decision_but_cannot_decide_it() -> None:
    state = _state()
    for status in ("open", "ready", "revisit"):
        patch = _patch(
            [
                {
                    "op": "update_nodes",
                    "nodes": [{"id": DECISION_ID, "changes": {"status": status}}],
                }
            ]
        )
        assert not validate_patch(state, patch, ValidationContext(["repo"])).rejected

    decide = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": DECISION_ID,
                        "changes": {"status": "decided", "selected_option": "8xA100"},
                    }
                ],
            }
        ]
    )
    codes = _codes(validate_patch(state, decide, ValidationContext(["repo"])))
    assert "experiment-loop-decision-action" in codes
    assert "decision-action-refused" in codes


def test_loop_patch_cannot_mutate_completion_criteria_but_attempts_do_not_spend_budget() -> None:
    state = _state(attempts=[_attempt(status="completed")], ceiling=1)
    second = _attempt(attempt_id="attempt-2", status="running").model_copy(update={"sequence": 2})
    patch = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": EXPERIMENT_ID,
                        "changes": {
                            "completion_criteria": ["Never agent editable."],
                            "attempts": [
                                *_state(attempts=[_attempt(status="completed")])
                                .nodes[EXPERIMENT_ID]
                                .attempts,
                                second,
                            ],
                        },
                    }
                ],
            }
        ]
    )
    codes = _codes(validate_patch(state, patch, ValidationContext(["repo"])))
    assert "experiment-loop-experiment-field" in codes
    assert "experiment-loop-attempt-ceiling" not in codes


def test_loop_patch_may_create_evidence_blockers_and_scoped_evidence_edges() -> None:
    state = _state()
    evidence = {
        "id": "ev/result",
        "type": "evidence",
        "title": "Result",
        "observation": "The run completed.",
        "origin": "internal_run",
    }
    valid_ops = [
        {"op": "create_nodes", "nodes": [evidence]},
        {
            "op": "create_edges",
            "edges": [
                {
                    "source": evidence["id"],
                    "target": "hyp/target",
                    "relation": "supports",
                    "assessment": {
                        "relevance": "direct",
                        "weight": "moderate",
                        "qualifications": [],
                    },
                }
            ],
        },
    ]
    valid = _patch(valid_ops)
    assert not validate_patch(state, valid, ValidationContext(["repo"])).rejected

    invalid = deepcopy(valid_ops)
    invalid[0]["nodes"] = [
        {
            "id": "hyp/new",
            "type": "hypothesis",
            "title": "New",
            "statement": "New hypothesis.",
        }
    ]
    invalid[1]["edges"] = [
        {
            "source": EXPERIMENT_ID,
            "target": "hyp/target",
            "relation": "tests",
        }
    ]
    codes = _codes(validate_patch(state, _patch(invalid), ValidationContext(["repo"])))
    assert "experiment-loop-created-node" in codes
    assert "experiment-loop-edge-layer" in codes


def test_loop_may_hand_new_evidence_to_existing_decisions_and_blockers() -> None:
    state = _state()
    evidence = {
        "id": "ev/result",
        "type": "evidence",
        "title": "Result",
        "observation": "The run completed.",
        "origin": "internal_run",
    }
    handoff_ops = [
        {"op": "create_nodes", "nodes": [evidence]},
        {
            "op": "create_edges",
            "edges": [
                {"source": EXPERIMENT_ID, "target": evidence["id"], "relation": "produces"},
                {"source": evidence["id"], "target": DECISION_ID, "relation": "informs"},
                {
                    "source": evidence["id"],
                    "target": "blk/capacity",
                    "relation": "addresses",
                },
            ],
        },
    ]
    handoffs = _patch(handoff_ops)
    assert not validate_patch(state, handoffs, ValidationContext(["repo"])).rejected

    wrong_source = deepcopy(handoff_ops)
    wrong_source[1]["edges"][1] = {
        "source": EXPERIMENT_ID,
        "target": DECISION_ID,
        "relation": "informs",
    }
    assert "experiment-loop-evidence-handoff" in _codes(
        validate_patch(state, _patch(wrong_source), ValidationContext(["repo"]))
    )

    wrong_target = deepcopy(handoff_ops)
    wrong_target[1]["edges"][2] = {
        "source": evidence["id"],
        "target": "hyp/target",
        "relation": "addresses",
    }
    assert "experiment-loop-evidence-handoff" in _codes(
        validate_patch(state, _patch(wrong_target), ValidationContext(["repo"]))
    )


def test_loop_attaches_its_own_evidence_and_blockers_to_its_experiment() -> None:
    """Attaching a node the patch did not create would let the loop claim someone else's evidence or
    block on an unrelated blocker, and it may attach only to its own experiment.
    """
    state = _state()
    evidence = {
        "id": "ev/result",
        "type": "evidence",
        "title": "Result",
        "observation": "The run completed.",
        "origin": "internal_run",
    }
    blocker = {
        "id": "blk/exhausted",
        "type": "blocker",
        "title": "Exhausted",
        "description": "The attempt ceiling was reached.",
    }
    attached_ops = [
        {"op": "create_nodes", "nodes": [evidence, blocker]},
        {
            "op": "create_edges",
            "edges": [
                {"source": EXPERIMENT_ID, "target": "ev/result", "relation": "produces"},
                {"source": EXPERIMENT_ID, "target": "blk/exhausted", "relation": "blocked_by"},
            ],
        },
    ]
    attached = _patch(attached_ops)
    assert not validate_patch(state, attached, ValidationContext(["repo"])).rejected

    foreign = deepcopy(attached_ops)
    foreign[1]["edges"] = [
        {"source": EXPERIMENT_ID, "target": "blk/capacity", "relation": "blocked_by"}
    ]
    assert "experiment-loop-self-attachment" in _codes(
        validate_patch(state, _patch(foreign), ValidationContext(["repo"]))
    )

    foreign_source = deepcopy(attached_ops)
    foreign_source[1]["edges"] = [
        {"source": "exp/other", "target": "ev/result", "relation": "produces"}
    ]
    assert "experiment-loop-self-attachment" in _codes(
        validate_patch(state, _patch(foreign_source), ValidationContext(["repo"]))
    )


def test_proposal_only_iteration_is_typed_and_scoped_to_a_tested_hypothesis() -> None:
    """Proposal dependencies are RCP bookkeeping, not an authority input; the semantic target
    controls scope.
    """
    state = _state()
    proposal = {
        "id": "prop/activate-target",
        "title": "Activate the tested hypothesis",
        "card": {
            "situation_cold": "The new result supports the tested hypothesis.",
            "why_human_now": "Only the human controls the belief transition.",
            "consequences": "The hypothesis becomes active.",
            "decision_needed": "Approve or reject this belief transition.",
        },
        "ops": [
            {
                "op": "update_nodes",
                "intent": "status_change",
                "nodes": [
                    {
                        "id": "hyp/target",
                        "changes": {"status": "active"},
                        "cause": {
                            "kind": "evidence_edge",
                            "ref_id": "ev/proposal::supports::hyp/target",
                        },
                    }
                ],
            }
        ],
        "related_node_ids": ["hyp/target"],
        "base_rev": 3,
    }
    evidence_ops = [
        {
            "op": "create_nodes",
            "nodes": [
                {
                    "id": "ev/proposal",
                    "type": "evidence",
                    "title": "Proposal evidence",
                    "observation": "The experiment supported the target.",
                    "origin": "internal_run",
                }
            ],
        },
        {
            "op": "create_edges",
            "edges": [
                {
                    "source": "ev/proposal",
                    "target": "hyp/target",
                    "relation": "supports",
                    "assessment": {
                        "relevance": "direct",
                        "weight": "moderate",
                        "qualifications": [],
                    },
                }
            ],
        },
    ]
    proposal_attempt = _attempt(attempt_kind="proposal_only", status="completed").model_copy(
        update={"job_refs": []}
    )
    valid = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [{"id": EXPERIMENT_ID, "changes": {"attempts": [proposal_attempt]}}],
            },
            *evidence_ops,
            {"op": "create_proposals", "proposals": [proposal]},
        ]
    )
    assert not validate_patch(state, valid, ValidationContext(["repo"])).rejected

    running_state = _state(attempts=[_attempt()])
    closed_attempt = _attempt(status="completed").model_copy(update={"outcome": "Needs change."})
    close_and_propose = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [{"id": EXPERIMENT_ID, "changes": {"attempts": [closed_attempt]}}],
            },
            *evidence_ops,
            {"op": "create_proposals", "proposals": [proposal]},
        ]
    )
    assert not validate_patch(
        running_state, close_and_propose, ValidationContext(["repo"])
    ).rejected

    stale_bookkeeping = deepcopy(proposal)
    stale_bookkeeping["related_node_ids"] = [DECISION_ID]
    codes = _codes(
        validate_patch(
            state,
            _patch([*evidence_ops, {"op": "create_proposals", "proposals": [stale_bookkeeping]}]),
            ValidationContext(["repo"]),
        )
    )
    assert "experiment-loop-proposal-scope" not in codes
    assert "experiment-loop-proposal-operations" not in codes

    hidden_foreign_update = deepcopy(proposal)
    hidden_foreign_update["ops"] = [
        {
            "op": "update_nodes",
            "intent": "content_change",
            "nodes": [{"id": "blk/capacity", "changes": {"status": "resolved"}}],
        }
    ]
    hidden_foreign_update["related_node_ids"] = [DECISION_ID]
    codes = _codes(
        validate_patch(
            state,
            _patch(
                [
                    {
                        "op": "update_nodes",
                        "nodes": [
                            {
                                "id": EXPERIMENT_ID,
                                "changes": {"attempts": [proposal_attempt]},
                            }
                        ],
                    },
                    {"op": "create_proposals", "proposals": [hidden_foreign_update]},
                ]
            ),
            ValidationContext(["repo"]),
        )
    )
    assert "experiment-loop-proposal-operations" in codes


def test_proposal_only_attempt_requires_a_proposal_in_the_same_patch() -> None:
    attempt = _attempt(attempt_kind="proposal_only", status="completed").model_copy(
        update={"job_refs": []}
    )
    patch = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [{"id": EXPERIMENT_ID, "changes": {"attempts": [attempt]}}],
            }
        ]
    )
    assert "experiment-loop-proposal-attempt" in _codes(
        validate_patch(_state(), patch, ValidationContext(["repo"]))
    )

    launched_proposal_attempt = _attempt(attempt_kind="proposal_only", status="completed")
    launched_ops = [
        {
            "op": "update_nodes",
            "nodes": [
                {
                    "id": EXPERIMENT_ID,
                    "changes": {"attempts": [launched_proposal_attempt]},
                }
            ],
        },
        {
            "op": "create_proposals",
            "proposals": [
                {
                    "id": "prop/with-job",
                    "title": "Change resources",
                    "card": {},
                    "ops": [
                        {
                            "op": "update_nodes",
                            "intent": "content_change",
                            "nodes": [{"id": DECISION_ID, "changes": {"status": "revisit"}}],
                        }
                    ],
                    "related_node_ids": [DECISION_ID],
                    "base_rev": 3,
                }
            ],
        },
    ]
    launched = _patch(launched_ops)
    assert "experiment-loop-proposal-job" in _codes(
        validate_patch(_state(), launched, ValidationContext(["repo"]))
    )

    nonterminal_attempt = attempt.model_copy(update={"status": "running"})
    nonterminal_ops = deepcopy(launched_ops)
    nonterminal_ops[0]["nodes"][0]["changes"]["attempts"] = [nonterminal_attempt]
    nonterminal = _patch(nonterminal_ops)
    assert "experiment-loop-proposal-status" in _codes(
        validate_patch(_state(), nonterminal, ValidationContext(["repo"]))
    )


def test_loop_patch_requires_persisted_rcp_control_binding() -> None:
    report = validate_patch(_state(), _patch([], stamp=False), ValidationContext(["repo"]))
    assert "experiment-loop-control-node" in _codes(report)


def test_old_attempts_load_with_backward_compatible_control_defaults() -> None:
    attempt = ExperimentAttempt(id="old", sequence=1, purpose="Legacy attempt")
    assert attempt.attempt_kind == "external_run"
    assert attempt.decision_bundle == []
    assert attempt.debug is None


def test_experiment_loop_may_queue_its_pinned_decision_but_never_decide_it() -> None:
    """A queue and a decision share one operation shape, an update_nodes changing only "status", so
    the rule must read the requested status rather than the shape.
    """
    state = _state()

    for queued in ("open", "ready", "revisit"):
        allowed = _patch(
            [{"op": "update_nodes", "nodes": [{"id": DECISION_ID, "changes": {"status": queued}}]}]
        )
        assert "experiment-loop-decision-action" not in _codes(
            validate_patch(state, allowed, ValidationContext(["repo"]))
        )

    decided = _patch(
        [{"op": "update_nodes", "nodes": [{"id": DECISION_ID, "changes": {"status": "decided"}}]}]
    )
    assert "experiment-loop-decision-action" in _codes(
        validate_patch(state, decided, ValidationContext(["repo"]))
    )


def test_experiment_loop_may_restate_the_ballot_it_reopens_but_not_edit_it_quietly() -> None:
    """Queueing a pinned Decision returns it to human attention as a ballot, so the loop may add the
    option its evidence raises, even in a later turn. Editing it without queueing would rewrite a
    settled choice under the human. An agent may reword an option but never write `selected_option`.
    """
    state = _state()

    restated = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": DECISION_ID,
                        "changes": {
                            "status": "revisit",
                            "question": "Which resource shape survives the observed overflow?",
                            "options": ["4xA100", "8xA100", "4xA100 with earlier compaction"],
                            "rationale": "The pinned shape exhausted context before an action.",
                            "consequences": ["Recovery changes the shared instrument."],
                        },
                    }
                ],
            }
        ]
    )
    assert not validate_patch(state, restated, ValidationContext(["repo"])).rejected

    smuggled = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": DECISION_ID,
                        "changes": {"status": "revisit", "selected_option": "8xA100"},
                    }
                ],
            }
        ]
    )
    assert "experiment-loop-decision-action" in _codes(
        validate_patch(state, smuggled, ValidationContext(["repo"]))
    )

    unqueued = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [{"id": DECISION_ID, "changes": {"rationale": "Quietly rewritten."}}],
            }
        ]
    )
    assert "experiment-loop-decision-action" in _codes(
        validate_patch(state, unqueued, ValidationContext(["repo"]))
    )

    reworded = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": DECISION_ID,
                        "changes": {
                            "status": "revisit",
                            "options": ["4xA100 with earlier compaction", "8xA100"],
                        },
                    }
                ],
            }
        ]
    )
    assert not validate_patch(state, reworded, ValidationContext(["repo"])).rejected

    queued = _state()
    queued.nodes[DECISION_ID] = queued.nodes[DECISION_ID].model_copy(update={"status": "revisit"})
    later_option = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": DECISION_ID,
                        "changes": {
                            "status": "revisit",
                            "options": ["4xA100", "8xA100", "4xA100 with earlier compaction"],
                        },
                    }
                ],
            }
        ]
    )
    assert not validate_patch(queued, later_option, ValidationContext(["repo"])).rejected


def test_experiment_loop_cannot_rewrite_an_attempt_it_already_closed() -> None:
    """Reopening an attempt is caught elsewhere; rewriting a closed attempt into another closed
    state leaves fixed fields untouched and so reaches the close check.
    """
    closed = _attempt(status="completed")
    state = _state(attempts=[closed])

    rewritten = closed.model_dump(mode="json") | {
        "status": "failed",
        "failure_reason": "Rewriting history after the fact.",
    }
    patch = _patch(
        [
            {
                "op": "update_nodes",
                "nodes": [{"id": EXPERIMENT_ID, "changes": {"attempts": [rewritten]}}],
            }
        ]
    )

    codes = _codes(validate_patch(state, patch, ValidationContext(["repo"])))
    assert "experiment-loop-attempt-close" in codes
    assert "experiment-loop-attempt-mutation" not in codes


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("graph_gated", [False, True])
def test_isolated_start_reasons_keep_graph_and_closed_node_gates_only(closed, graph_gated):
    state = _state(status="completed" if closed else "proposed")
    if graph_gated:
        state.nodes["blk/capacity"] = state.nodes["blk/capacity"].model_copy(
            update={"status": "open"}
        )
    fresh = derive_experiment_control_state(state, EXPERIMENT_ID)
    busy = derive_experiment_control_state(
        state,
        EXPERIMENT_ID,
        active_control_node_ids=[EXPERIMENT_ID],
        operational=ExperimentOperationalState(episode_live=True, stop_requested=True),
    )
    assert busy.isolated_start_reasons == fresh.reasons
    assert len(busy.isolated_start_reasons) == int(closed) + int(graph_gated)
    assert len(busy.reasons) > len(busy.isolated_start_reasons)
