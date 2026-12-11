from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from rcp.api.experiment_controls import _experiment_control_response
from rcp.core.models import Experiment, GraphState
from rcp.limits import WATCHER_MAX_WAIT_SECONDS
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.storage import (
    AppStore,
    AutoResearchExperimentAllowanceReached,
    EpisodeInvocationCeilingReached,
    EpisodeNotRunning,
)
from rcp.watchers import WatcherPoller

from .helpers import _TracingAppStore
from .test_auto_research_child_work_watchers_storage import armed_watcher
from .test_auto_research_children_storage import (
    _auto_parent,
    _experiment_route,
    _experiment_task,
    _project,
)
from .test_watchers import _delivery, _result


def _waiting_child(tmp_path, *, child_ceiling=10):
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    parent, root = _auto_parent(store, ceiling=1)
    task = _experiment_task(
        store,
        str(uuid.uuid4()),
        parent.authorized_by,
        node_id="exp/waiting",
        ceiling=child_ceiling,
        session_id="child-session",
        stage_root=str(tmp_path),
    )
    store.create_experiment_episode_with_invocation(
        task, auto_research_route=_experiment_route(store, parent, root, task)
    )
    store.commit_experiment_episode_turn(
        episode_id=task.episode_id,
        project_id=task.project_id,
        control_node_id=task.request["control_node_id"],
        provider="codex",
        machine_id=BACKEND_MACHINE_ID,
        native_session_id=task.native_session_id,
        stage_machine_id=None,
        stage_root=task.stage_root,
        chat_id=task.request["chat_id"],
        operation_id=task.operation_id,
        invocation=1,
        graph_result="no_patch",
        watcher_ids=[],
        context_baseline={},
    )
    store.complete_agent_task(task.operation_id, applied_revision=None, result={})
    watcher = armed_watcher(
        store,
        "child-watcher",
        agent_id=task.request["chat_id"],
        origin_turn_id=task.operation_id,
        project_id=task.project_id,
    )
    claimed = []

    def deliver():
        """Offer the child agent's ready watchers to its Experiment wake claim once."""

        ids = [item.watcher_id for item in store.ready_watchers()]
        if not ids:
            return
        wake = task.model_copy(
            update={
                "operation_id": str(uuid.uuid4()),
                "stage_machine_id": None,
                "created_at": store.now(),
                "updated_at": store.now(),
                "request": {
                    **task.request,
                    "trigger": "watcher",
                    "watcher_ids": ids,
                    "control_invocation": 2,
                },
            }
        )
        try:
            stored = store.create_experiment_watcher_invocation(wake, ids)
        except (
            AutoResearchExperimentAllowanceReached,
            EpisodeInvocationCeilingReached,
            EpisodeNotRunning,
        ):
            return
        if stored is not None:
            claimed.append(stored.operation_id)

    return store, parent, root, task, watcher, claimed, deliver


def test_parent_wake_diagnostics_use_a_constant_number_of_projection_reads(tmp_path):
    store = _TracingAppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    parent, root = _auto_parent(store, ceiling=1)
    allowance = store.auto_research_experiment_allowance(parent.episode_id)
    select_counts = []
    for index in range(allowance.remaining):
        task = _experiment_task(
            store, str(uuid.uuid4()), parent.authorized_by, node_id=f"exp/child-{index}"
        )
        store.create_experiment_episode_with_invocation(
            task, auto_research_route=_experiment_route(store, parent, root, task)
        )
        store.select_count = 0
        runtimes = store.experiment_loop_runtimes(
            parent.project_id,
            [f"exp/child-{child_index}" for child_index in range(index + 1)],
            graph_target=parent.graph_target,
        )
        select_counts.append(store.select_count)
        assert len(runtimes) == index + 1
        exhausted = index + 1 == allowance.remaining
        assert all(
            bool(runtime.watcher_delivery_diagnostic) == exhausted for runtime in runtimes.values()
        )
    assert len(set(select_counts)) == 1


@pytest.mark.parametrize(
    "fence", ["exhausted", "failed", "human_pause", "completed", "shared_E", "child_ceiling"]
)
def test_child_experiment_watcher_refusal_retains_completion_without_callback_error(
    tmp_path, caplog, fence
):
    store, parent, root, child, watcher, claimed, deliver = _waiting_child(
        tmp_path, child_ceiling=1 if fence == "child_ceiling" else 10
    )
    if fence == "shared_E":
        remaining = store.auto_research_experiment_allowance(parent.episode_id).remaining
        for index in range(remaining):
            task = _experiment_task(
                store,
                str(uuid.uuid4()),
                parent.authorized_by,
                node_id=f"exp/other-{index}",
            )
            store.create_experiment_episode_with_invocation(
                task, auto_research_route=_experiment_route(store, parent, root, task)
            )
    elif fence != "child_ceiling":
        store.fence_auto_research_ending_and_settle_watchers(parent.episode_id, fence)
    allowance = store.auto_research_experiment_allowance(parent.episode_id)
    child_budget = store.episode_budget_meter(child.episode_id)
    task_ids = [task.operation_id for task in store.agent_tasks(parent.project_id)]

    for _ in range(2):
        deliver()

    retained = store.watcher(watcher.watcher_id)
    assert retained.ready
    assert store.auto_research_experiment_allowance(parent.episode_id) == allowance
    assert store.episode_budget_meter(child.episode_id) == child_budget
    assert [task.operation_id for task in store.agent_tasks(parent.project_id)] == task_ids
    assert claimed == []
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)
    runtime = store.experiment_loop_runtime(
        child.project_id, str(child.request["control_node_id"]), graph_target=child.graph_target
    )
    node = Experiment(
        type="experiment",
        id=child.request["control_node_id"],
        title="Waiting child",
        objective="Inspect the completed observation.",
        completion_criteria=["The result is inspected."],
    )
    control = _experiment_control_response(
        GraphState(nodes={node.id: node}), node.id, runtime, None
    )
    if fence == "child_ceiling":
        assert control.health == "paused_at_limit"
        assert runtime.watcher_delivery_diagnostic is None
    else:
        assert control.health == "needs_action"
        assert control.recommendation == "stop_and_restart"
        assert runtime.watcher_delivery_diagnostic in control.reasons
        assert "Auto-research parent" in runtime.watcher_delivery_diagnostic


def test_running_parent_child_experiment_watcher_claims_once(tmp_path):
    store, parent, _root, child, watcher, claimed, deliver = _waiting_child(tmp_path)
    before = store.auto_research_experiment_allowance(parent.episode_id).used
    runtime = store.experiment_loop_runtime(
        child.project_id, str(child.request["control_node_id"]), graph_target=child.graph_target
    )
    assert runtime.watcher_delivery_diagnostic is None

    deliver()
    deliver()

    assert len(claimed) == 1
    assert store.watcher(watcher.watcher_id).wake_turn_id == claimed[0]
    assert store.agent_task(claimed[0]).native_session_id == child.native_session_id
    assert store.auto_research_experiment_allowance(parent.episode_id).used == before + 1
    assert store.episode_budget_meter(child.episode_id).invocations_used == 2


def _free_child_wake(store, child):
    now = store.now()
    return child.model_copy(
        update={
            "operation_id": str(uuid.uuid4()),
            "stage_machine_id": None,
            "created_at": now,
            "updated_at": now,
            "request": {
                **child.request,
                "trigger": "watcher",
                "watcher_ids": [],
                "control_invocation": 2,
                "charge_turn": False,
                "chat_wake": {"kind": "episode_mail", "item_ids": [], "chains": []},
            },
        }
    )


def test_free_child_wake_spends_no_allowance_and_parent_stop_refuses_it(tmp_path):
    store, parent, _root, child, _watcher, _claimed, _deliver = _waiting_child(tmp_path)
    allowance = store.auto_research_experiment_allowance(parent.episode_id)
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET stop_requested_at=? WHERE episode_id=?",
            (store.now(), parent.episode_id),
        )
    refused = _free_child_wake(store, child)

    with pytest.raises(EpisodeNotRunning):
        store.create_experiment_watcher_invocation(refused, [])
    assert store.agent_task(refused.operation_id) is None

    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET stop_requested_at=NULL WHERE episode_id=?", (parent.episode_id,)
        )
    admitted = store.create_experiment_watcher_invocation(_free_child_wake(store, child), [])

    assert admitted is not None
    assert store.auto_research_experiment_allowance(parent.episode_id) == allowance
    assert store.episode_budget_meter(child.episode_id).invocations_used == 1


def test_paused_parent_holds_child_watchers_until_it_runs_then_expires(tmp_path):
    store, parent, _root, child, fired, _claimed, _deliver = _waiting_child(tmp_path)
    chat_id = str(child.request["chat_id"])
    pending = armed_watcher(
        store,
        "child-pending",
        agent_id=chat_id,
        origin_turn_id=child.operation_id,
        project_id=child.project_id,
        completed=False,
    )
    store.fence_auto_research_ending_and_settle_watchers(parent.episode_id, "exhausted")
    woken, checked = [], []
    delivery = _delivery(
        store,
        lambda *_: None,
        owners={"experiment_loop": lambda _agent, _episode, ready, _fence: woken.append(ready)},
    )
    poller = WatcherPoller(
        store,
        on_poll_completed=lambda: delivery.deliver_ready_watchers(source="test"),
        check_runner=lambda *args: checked.append(args) or _result("active", 1),
        clock=lambda: (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )

    def set_parent(status, ending, ended_at):
        with store.connection() as connection:
            connection.execute(
                "UPDATE episodes SET status = ?, ending = ?, ended_at = ? WHERE episode_id = ?",
                (status, ending, ended_at, parent.episode_id),
            )

    for _ in range(3):
        poller.poll_once()
    assert woken == [] and len(checked) == 3
    assert all(
        (watcher := store.watcher(item.watcher_id)) is not None and watcher.open
        for item in (fired, pending)
    )

    set_parent("running", None, None)
    poller.poll_once()
    assert [[item.watcher_id for item in ready] for ready in woken] == [[fired.watcher_id]]
    assert len(checked) == 4

    week_ago = (datetime.now(UTC) - timedelta(seconds=WATCHER_MAX_WAIT_SECONDS + 60)).isoformat()
    set_parent("needs_action", "exhausted", week_ago)
    poller.poll_once()
    for watcher_id in (fired.watcher_id, pending.watcher_id):
        closed = store.watcher(watcher_id)
        assert closed is not None and not closed.open and closed.delivery_closed_at is not None
    assert len(woken) == 1 and len(checked) == 4
