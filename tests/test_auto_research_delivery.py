from __future__ import annotations

import hashlib
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

import rcp.runs.auto_research_delivery as delivery_module
from rcp.agents import AgentEvent, AgentProcessControl
from rcp.agents.command_protocol import MessageArguments, MessageCommandRequest
from rcp.background import AgentTaskExecution, BackgroundAgentTasks
from rcp.core.models import Blocker, GraphState
from rcp.core.transition_models import GraphHeadRef
from rcp.limits import AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.auto_research import (
    AutoResearchRunRequest,
    AutoResearchStartRequest,
)
from rcp.runs.auto_research_admission import (
    start_auto_research,
    start_auto_research_child_work,
    start_auto_research_turn,
)
from rcp.runs.auto_research_delivery import (
    deliver_auto_research_watchers,
    deliver_pending_auto_research_lifecycle,
    deliver_pending_auto_research_mail,
    pending_auto_research_lifecycle_episodes,
    pending_auto_research_mail_recipients,
    reconcile_pending_auto_research_lifecycle,
    reconcile_pending_auto_research_mail,
    record_auto_research_message,
)
from rcp.runs.tasks.auto_research_child_work import _dispatch_auto_research_child_reply
from rcp.service import RunRequest
from rcp.storage import (
    AgentTaskRecord,
    AppStore,
    AutoResearchLifecycleNoticeRecord,
    EpisodeRecord,
    NodeStatusGraphCondition,
    ProjectRecord,
    WatcherRecord,
)
from rcp.storage.models import _required_timestamp
from rcp.watcher_folder import WatcherFile, reconcile_watcher_files
from rcp.watchers import WatcherBinding

from .helpers import (
    async_wait_until,
    fabricated_authorizer,
    wait_for_task,
    write_local_test_manifest,
)


def _sse(event: AgentEvent) -> str:
    return f"data: {event.model_dump_json()}\n\n"


def _store(tmp_path) -> AppStore:
    store = AppStore(tmp_path / "rcp.sqlite3")
    store.upsert_project(
        ProjectRecord(
            project_id="project",
            locator=str(write_local_test_manifest(tmp_path)),
            name="project",
            state_machine_id=BACKEND_MACHINE_ID,
            state_path="/tmp/project/.research",
            added_at=store.now(),
        )
    )
    return store


def test_committed_wake_reconciliation_is_bounded_and_isolates_bad_rows(monkeypatch) -> None:
    bad = SimpleNamespace(
        operation_id="bad-wake",
        status="queued",
        request={"wake_cause": "watcher"},
    )
    good = SimpleNamespace(
        operation_id="good-wake",
        status="queued",
        request={"wake_cause": "watcher"},
    )

    class Store:
        def projects(self):
            raise AssertionError("reconciliation must not scan every project")

        def auto_research_episode_ids(self, episode_id=None):
            assert episode_id is None
            return ["bad-episode", "good-episode"]

        def episode(self, episode_id):
            return SimpleNamespace(episode_id=episode_id, mode="auto_research")

        def auto_research_tasks(self, episode_id):
            return [bad if episode_id == "bad-episode" else good]

    def spawn(_background, episode_id, *, operation_id):
        if episode_id == "bad-episode":
            raise ValueError("corrupt durable wake")
        assert operation_id == "good-wake"

    monkeypatch.setattr(
        delivery_module,
        "reconcile_committed_auto_research_dispatches",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(delivery_module, "ensure_auto_research_wake_spawned", spawn)
    monkeypatch.setattr(
        delivery_module.AutoResearchRunRequest,
        "model_validate",
        lambda value: SimpleNamespace(wake_cause=value["wake_cause"]),
    )

    started = delivery_module._reconcile_committed_auto_research_wakes(
        SimpleNamespace(store=Store()),
        episode_id=None,
        wake_causes={"watcher"},
        include_child_work=False,
    )

    assert started == ["good-wake"]


def _start_auto_research(
    tasks: BackgroundAgentTasks,
    *,
    invocation_ceiling: int = 6,
    browser_requested: bool = False,
    invoked: bool = False,
) -> tuple[EpisodeRecord, AgentTaskRecord]:
    from rcp.providers import ProviderSkillReference

    auto_research, root = start_auto_research(
        tasks,
        "project",
        AutoResearchStartRequest(
            browser_requested=browser_requested,
            invocation_ceiling=invocation_ceiling,
            provider="codex",
            run_on="backend",
            run_truth_scope=["repo-a"],
            invoked_skill_ids=["graph-audit"] if invoked else [],
            invoked_provider_skill_names=["native-review"] if invoked else [],
            resolved_provider_skills=[
                ProviderSkillReference(
                    provider="codex",
                    machine="backend",
                    provider_version="old",
                    inventory_hash="old",
                    name="native-review",
                    label="Native review",
                    description="Earlier turn only",
                )
            ]
            if invoked
            else [],
        ),
        authorized_by=fabricated_authorizer(),
        graph_base_head=GraphHeadRef(revision=0),
        ensure_graph_target=lambda _episode: None,
        episode_id="auto_research",
        operation_id="root",
    )
    assert auto_research.graph_target.kind == "branch"
    assert auto_research.graph_target.branch_id is not None
    assert (
        tasks.store.branch_owner(auto_research.project_id, auto_research.graph_target.branch_id)
        == auto_research.episode_id
    )
    assert auto_research.graph_base_head == GraphHeadRef(revision=0)
    assert root.graph_target == auto_research.graph_target
    return auto_research, wait_for_task(tasks.store, root.operation_id, expect="succeeded")


def _arm_completed_graph_condition(
    store: AppStore,
    auto_research: EpisodeRecord,
    origin: AgentTaskRecord,
    *,
    watcher_id: str = "auto_research-watcher",
) -> WatcherRecord:
    condition = NodeStatusGraphCondition(node_id="blk/result", status_in=["resolved"])
    blocker = Blocker(
        id="blk/result",
        type="blocker",
        title="Wait for the result",
        description="The auto_research continues after this blocker resolves.",
        status="resolved",
    )
    (watcher,) = reconcile_watcher_files(
        store,
        WatcherBinding(
            project_id=origin.project_id,
            agent_id=auto_research.episode_id,
            origin_turn_id=origin.operation_id,
            graph_target=origin.graph_target,
            machine_id=origin.stage_machine_id or "backend",
        ),
        {},
        {
            f"{watcher_id}.json": WatcherFile(
                purpose="Wait for the result", graph=condition
            ).model_dump_json(exclude_none=True)
        },
        state=GraphState(revision=2, nodes={blocker.id: blocker}),
    )
    assert watcher.ready
    return watcher


def _deliver(tasks: BackgroundAgentTasks, watcher: WatcherRecord) -> str | None:
    """Run the Auto-research wake owner and return the turn that claimed the watcher."""

    store = tasks.store
    episode = store.auto_research_agent_episode(watcher.agent_id)
    assert episode is not None
    deliver_auto_research_watchers(tasks, watcher.agent_id, episode, [watcher], None)
    claimed = store.watcher(watcher.watcher_id)
    assert claimed is not None
    return claimed.wake_turn_id


def test_auto_research_message_keeps_its_planned_identity(tmp_path) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    message = record_auto_research_message(
        store,
        message_id="planned-message",
        episode_id=auto_research.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=auto_research.authorized_by,
        recipient_task_id=root.operation_id,
        body="Persist this under the command's planned identity.",
    )
    assert message.message_id == "planned-message"
    assert store.auto_research_message("planned-message") == message


def test_auto_research_graph_watcher_wake_is_one_atomic_paid_actor_continuation(tmp_path) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    observed: list[tuple[str, str, str | None]] = []

    async def stream(_project_id, _kind, request, execution):
        observed.append((execution.operation_id, execution.continuation, request.session_id))
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks, invoked=True)
    watcher = _arm_completed_graph_condition(store, auto_research, root)
    before = store.episode_budget_meter(auto_research.episode_id)

    wake_id = _deliver(tasks, watcher)

    assert root.request["invoked_skill_ids"] == ["graph-audit"]
    assert wake_id is not None
    wake = wait_for_task(store, wake_id, expect="succeeded")
    assert store.episode_budget_meter(auto_research.episode_id).invocations_used == (
        before.invocations_used + 1
    )
    assert store.auto_research_invocation_role(wake.operation_id) == "orchestrator"
    assert wake.request["invoked_skill_ids"] == []
    assert wake.request["invoked_workflow_ids"] == []
    assert wake.request["actor_operation_id"] == root.operation_id
    assert wake.request["role"] == "orchestrator"
    assert wake.request["control_node_id"] is None
    assert wake.request["wake_cause"] == "graph_condition"
    assert wake.request["invoked_provider_skill_names"] == []
    assert wake.request["resolved_provider_skills"] == []
    assert wake.request["watcher_ids"] == [watcher.watcher_id]
    assert wake.graph_target == auto_research.graph_target
    assert wake.native_session_id == root.native_session_id == "orchestrator-session"
    assert wake.stage_machine_id == root.stage_machine_id == "execution-host"
    assert wake.stage_root == root.stage_root == str(stage)
    assert store.agent_task_continuation_cause(wake.operation_id) == "graph_condition_wake"
    assert observed == [
        (root.operation_id, "fresh", None),
        (wake.operation_id, "graph_condition_wake", "orchestrator-session"),
    ]
    assert store.agent_task(root.operation_id).request == root.request


def test_auto_research_watcher_wake_waits_while_every_login_is_limited(
    tmp_path, monkeypatch
) -> None:
    from rcp.agents.provider_accounts import ProviderAccounts

    store = _store(tmp_path)
    stage = tmp_path / "stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(stage))
        yield _sse(AgentEvent(event="session", session_id=request.session_id or "root-session"))
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    episode, root = _start_auto_research(tasks)
    watcher = _arm_completed_graph_condition(store, episode, root)
    before = store.episode_budget_meter(episode.episode_id)
    monkeypatch.setattr(ProviderAccounts, "automatic_launch_wait", lambda *_args: 60.0)

    assert _deliver(tasks, watcher) is None
    assert store.episode_budget_meter(episode.episode_id) == before

    monkeypatch.setattr(ProviderAccounts, "automatic_launch_wait", lambda *_args: 0.0)
    wake_id = _deliver(tasks, watcher)
    assert wake_id is not None
    wait_for_task(store, wake_id, expect="succeeded")


@pytest.mark.parametrize("wake_source", ["graph_condition", "lifecycle"])
def test_root_wake_coalesces_notices_and_mail_with_lifecycle_grace(
    tmp_path, monkeypatch, wake_source
) -> None:
    """Root mail waits with the notice instead of spending its own allocation."""
    store = _store(tmp_path)
    clock = _required_timestamp(store.now())
    monkeypatch.setattr(store, "now", lambda: clock.isoformat())
    stage = tmp_path / "stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(stage))
        yield _sse(AgentEvent(event="session", session_id=request.session_id or "root-session"))
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    episode, root = _start_auto_research(tasks)
    watcher = _arm_completed_graph_condition(store, episode, root)
    notices = []
    for index in range(2):
        notices.append(
            store.record_auto_research_lifecycle_notice(
                AutoResearchLifecycleNoticeRecord(
                    notice_id=f"notice-{index}",
                    episode_id=episode.episode_id,
                    source_kind="worker",
                    source_id=f"worker-{index}",
                    source_event="succeeded",
                    payload={},
                    created_at=store.now(),
                )
            )
        )
        if index == 0:
            clock += timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS / 2)
    mail = record_auto_research_message(
        store,
        episode_id=episode.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=episode.authorized_by,
        recipient_task_id=root.operation_id,
        body="Inspect both results.",
    )
    before = store.episode_budget_meter(episode.episode_id)
    task_ids_before = [task.operation_id for task in store.auto_research_tasks(episode.episode_id)]

    assert deliver_pending_auto_research_lifecycle(tasks, episode_id=episode.episode_id) is None
    assert (
        deliver_pending_auto_research_mail(
            tasks, episode_id=episode.episode_id, recipient_task_id=root.operation_id
        )
        is None
    )
    assert store.pending_auto_research_messages(episode.episode_id, root.operation_id) == [mail]
    assert store.episode_budget_meter(episode.episode_id) == before
    assert [
        task.operation_id for task in store.auto_research_tasks(episode.episode_id)
    ] == task_ids_before
    assert store.pending_auto_research_lifecycle_notices(episode.episode_id) == notices
    if wake_source == "graph_condition":
        wake_id = _deliver(tasks, watcher)
    else:
        clock += timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS + 1)
        wake_id = deliver_pending_auto_research_lifecycle(tasks, episode_id=episode.episode_id)

    assert wake_id is not None
    wake = wait_for_task(store, wake_id, expect="succeeded")
    assert wake.native_session_id == root.native_session_id
    assert wake.stage_root == root.stage_root
    assert [notice.notice_id for notice in store.auto_research_lifecycle_delivery(wake_id)] == [
        notice.notice_id for notice in notices
    ]
    assert all(
        notice.delivery_operation_id == wake_id
        for notice in store.auto_research_lifecycle_delivery(wake_id)
    )
    assert store.auto_research_message(mail.message_id).delivery_operation_id == wake_id
    clock += timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS + 1)
    assert deliver_pending_auto_research_lifecycle(tasks, episode_id=episode.episode_id) is None
    assert store.pending_auto_research_lifecycle_notices(episode.episode_id) == []
    assert store.pending_auto_research_messages(episode.episode_id, root.operation_id) == []
    assert (
        store.episode_budget_meter(episode.episode_id).invocations_used
        == before.invocations_used + 1
    )


def test_a_member_answer_wakes_the_root_without_the_lifecycle_grace(tmp_path, monkeypatch) -> None:
    from rcp.storage import AutoResearchMessageRecord

    store = _store(tmp_path)
    clock = _required_timestamp(store.now())
    monkeypatch.setattr(store, "now", lambda: clock.isoformat())
    stage = tmp_path / "stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(stage))
        yield _sse(AgentEvent(event="session", session_id=request.session_id or "root-session"))
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    episode, root = _start_auto_research(tasks)
    notice = store.record_auto_research_lifecycle_notice(
        AutoResearchLifecycleNoticeRecord(
            notice_id="notice",
            episode_id=episode.episode_id,
            source_kind="worker",
            source_id="worker",
            source_event="succeeded",
            payload={},
            created_at=store.now(),
        )
    )
    answer = store.record_auto_research_message(
        AutoResearchMessageRecord(
            message_id="question:asked:answer:1",
            episode_id=episode.episode_id,
            sender_role="human",
            authorized_by=episode.authorized_by,
            recipient_task_id=root.operation_id,
            body="Use dataset A.",
            created_at=store.now(),
        )
    )

    wake_id = deliver_pending_auto_research_mail(
        tasks, episode_id=episode.episode_id, recipient_task_id=root.operation_id
    )

    assert wake_id is not None
    wait_for_task(store, wake_id, expect="succeeded")
    assert [item.notice_id for item in store.auto_research_lifecycle_delivery(wake_id)] == [
        notice.notice_id
    ]
    claimed = store.auto_research_message(answer.message_id)
    assert claimed is not None and claimed.delivery_operation_id == wake_id


@pytest.mark.parametrize("changed_input", ["notice", "mail", "newer-notice", "newer-mail"])
def test_watcher_wake_prefix_race_rolls_back_allocation_and_claims(
    tmp_path, monkeypatch, changed_input
) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(stage))
        yield _sse(AgentEvent(event="session", session_id=request.session_id or "root-session"))
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    episode, root = _start_auto_research(tasks)
    watcher = _arm_completed_graph_condition(store, episode, root)
    notice = store.record_auto_research_lifecycle_notice(
        AutoResearchLifecycleNoticeRecord(
            notice_id="notice",
            episode_id=episode.episode_id,
            source_kind="worker",
            source_id="worker",
            source_event="succeeded",
            payload={},
            created_at=store.now(),
        )
    )
    mail = record_auto_research_message(
        store,
        episode_id=episode.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=episode.authorized_by,
        recipient_task_id=root.operation_id,
        body="Result.",
    )
    before = store.episode_budget_meter(episode.episode_id)
    real_admit = store.create_auto_research_watcher_wake_task
    attempted_ids = []

    def change_prefix(record, agent_id, watcher_ids, **kwargs):
        """A newer row sorts after the snapshot prefix and must still refuse the claim."""
        attempted_ids.append(record.operation_id)
        offset = timedelta(seconds=1 if changed_input.startswith("newer") else -1)
        changed_at = (_required_timestamp(notice.created_at) + offset).isoformat()
        if changed_input.endswith("notice"):
            store.record_auto_research_lifecycle_notice(
                notice.model_copy(
                    update={
                        "notice_id": "changed-notice",
                        "source_id": "changed-worker",
                        "created_at": changed_at,
                    }
                )
            )
        else:
            store.record_auto_research_message(
                mail.model_copy(
                    update={
                        "message_id": "changed-mail",
                        "created_at": changed_at,
                    }
                )
            )
        return real_admit(record, agent_id, watcher_ids, **kwargs)

    monkeypatch.setattr(store, "create_auto_research_watcher_wake_task", change_prefix)
    assert _deliver(tasks, watcher) is None
    assert len(attempted_ids) == 1
    assert store.agent_task(attempted_ids[0]) is None
    assert store.episode_budget_meter(episode.episode_id) == before
    assert notice in store.pending_auto_research_lifecycle_notices(episode.episode_id)
    assert store.auto_research_message(mail.message_id).delivery_operation_id is None

    monkeypatch.setattr(store, "create_auto_research_watcher_wake_task", real_admit)
    wake_id = _deliver(tasks, watcher)
    assert wake_id is not None
    wait_for_task(store, wake_id, expect="succeeded")
    assert store.pending_auto_research_lifecycle_notices(episode.episode_id) == []
    assert store.pending_auto_research_messages(episode.episode_id, root.operation_id) == []
    assert (
        store.episode_budget_meter(episode.episode_id).invocations_used
        == before.invocations_used + 1
    )


def test_committed_watcher_wake_reconciles_after_thread_start_failure(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    executions: list[str] = []

    async def stream(_project_id, _kind, request, execution):
        executions.append(execution.operation_id)
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    watcher = _arm_completed_graph_condition(store, auto_research, root)
    before = store.episode_budget_meter(auto_research.episode_id)
    real_start = threading.Thread.start
    failed = False

    def fail_once(thread: threading.Thread) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("simulated Thread.start failure")
        real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", fail_once)
    with pytest.raises(RuntimeError, match="Thread.start failure"):
        _deliver(tasks, watcher)
    monkeypatch.setattr(threading.Thread, "start", real_start)

    wake_id = store.watcher(watcher.watcher_id).wake_turn_id
    assert wake_id is not None
    queued = store.agent_task(wake_id)
    assert queued is not None and queued.status == "queued"
    after_claim = store.episode_budget_meter(auto_research.episode_id)
    assert after_claim.invocations_used == before.invocations_used + 1

    assert reconcile_pending_auto_research_lifecycle(
        tasks,
        episode_id=auto_research.episode_id,
    ) == [wake_id]
    wait_for_task(store, wake_id, expect="succeeded")

    assert store.watcher(watcher.watcher_id).wake_turn_id == wake_id
    assert store.episode_budget_meter(auto_research.episode_id) == after_claim
    assert executions.count(wake_id) == 1
    assert (
        sum(
            receipt.category == "operation_created"
            for receipt in store.agent_task_receipts(wake_id)
        )
        == 1
    )


def test_busy_auto_research_actor_leaves_completed_watcher_unclaimed_and_unspent(tmp_path) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    busy_entered = threading.Event()
    release_busy = threading.Event()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        if execution.operation_id == "busy-turn":
            busy_entered.set()
            await async_wait_until(release_busy.is_set)
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    watcher = _arm_completed_graph_condition(store, auto_research, root)
    busy = start_auto_research_turn(
        tasks,
        auto_research.episode_id,
        AutoResearchRunRequest(
            episode_id=auto_research.episode_id,
            role="orchestrator",
            provider="codex",
            run_on="backend",
            instruction="Keep the actor occupied while delivery races.",
        ),
        parent_operation_id=root.operation_id,
        operation_id="busy-turn",
    )
    assert busy is not None
    assert busy_entered.wait(timeout=2)
    before = store.episode_budget_meter(auto_research.episode_id)
    task_ids_before = [
        task.operation_id for task in store.auto_research_tasks(auto_research.episode_id)
    ]

    try:
        assert _deliver(tasks, watcher) is None
        assert store.episode_budget_meter(auto_research.episode_id) == before
        assert [
            task.operation_id for task in store.auto_research_tasks(auto_research.episode_id)
        ] == task_ids_before
    finally:
        release_busy.set()
        wait_for_task(store, busy.operation_id, expect="succeeded")


def test_pending_auto_research_mail_coalesces_into_one_paid_message_wake(tmp_path) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks, invoked=True)
    messages = [
        record_auto_research_message(
            store,
            episode_id=auto_research.episode_id,
            sender_role="human",
            sender_task_id=None,
            authorized_by=auto_research.authorized_by,
            recipient_task_id=root.operation_id,
            body=body,
        )
        for body in ("Review the new evidence.", "Also resolve the blocker.")
    ]
    before = store.episode_budget_meter(auto_research.episode_id)

    wake_id = deliver_pending_auto_research_mail(
        tasks,
        episode_id=auto_research.episode_id,
        recipient_task_id=root.operation_id,
    )

    assert root.request["invoked_skill_ids"] == ["graph-audit"]
    assert wake_id is not None
    wake = wait_for_task(store, wake_id, expect="succeeded")
    claimed = {
        message.message_id: message
        for message in store.auto_research_messages(auto_research.episode_id)
    }
    assert {claimed[message.message_id].delivery_operation_id for message in messages} == {
        wake.operation_id
    }
    assert all(claimed[message.message_id].delivered_at is not None for message in messages)
    assert store.pending_auto_research_messages(auto_research.episode_id, root.operation_id) == []
    assert store.episode_budget_meter(auto_research.episode_id).invocations_used == (
        before.invocations_used + 1
    )
    assert store.auto_research_invocation_role(wake.operation_id) == "orchestrator"
    assert wake.request["wake_cause"] == "message"
    assert wake.request["invoked_provider_skill_names"] == []
    assert wake.request["resolved_provider_skills"] == []
    assert wake.request["invoked_skill_ids"] == []
    assert wake.request["invoked_workflow_ids"] == []
    assert wake.request["actor_operation_id"] == root.operation_id
    assert wake.native_session_id == root.native_session_id == "orchestrator-session"
    assert wake.stage_machine_id == root.stage_machine_id == "execution-host"
    assert wake.stage_root == root.stage_root == str(stage)
    assert store.agent_task_continuation_cause(wake.operation_id) == "message_wake"
    assert len(store.auto_research_tasks(auto_research.episode_id)) == 2


def test_committed_root_mail_wake_reconciles_without_reclaim_or_respend(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    executions: list[str] = []

    async def stream(_project_id, _kind, request, execution):
        executions.append(execution.operation_id)
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=auto_research.authorized_by,
        recipient_task_id=root.operation_id,
        body="Continue from this exact mail allocation.",
    )
    before = store.episode_budget_meter(auto_research.episode_id)
    real_spawn_record = tasks._spawn_record

    def crash_after_commit(*_args, **_kwargs):
        raise RuntimeError("simulated crash after root mail commit")

    monkeypatch.setattr(tasks, "_spawn_record", crash_after_commit)
    with pytest.raises(RuntimeError, match="after root mail commit"):
        deliver_pending_auto_research_mail(
            tasks,
            episode_id=auto_research.episode_id,
            recipient_task_id=root.operation_id,
        )
    monkeypatch.setattr(tasks, "_spawn_record", real_spawn_record)

    claimed = store.auto_research_message(message.message_id)
    assert claimed is not None
    wake_id = claimed.delivery_operation_id
    assert wake_id is not None
    assert store.agent_task(wake_id).status == "queued"  # type: ignore[union-attr]
    after_claim = store.episode_budget_meter(auto_research.episode_id)
    assert after_claim.invocations_used == before.invocations_used + 1

    assert reconcile_pending_auto_research_mail(
        tasks,
        episode_id=auto_research.episode_id,
    ) == [wake_id]
    wait_for_task(store, wake_id, expect="succeeded")

    delivered = store.auto_research_message(message.message_id)
    assert delivered is not None and delivered.delivery_operation_id == wake_id
    assert store.episode_budget_meter(auto_research.episode_id) == after_claim
    assert executions.count(wake_id) == 1


def test_root_mail_wakes_the_exact_routed_ordinary_child_work_session(tmp_path) -> None:
    store = _store(tmp_path)
    root_stage = tmp_path / "auto_research-stage"
    child_stage = tmp_path / "child-work-stage"
    root_stage.mkdir()
    child_stage.mkdir()
    observed: list[tuple[str, str, str | None]] = []

    async def stream(_project_id, kind, request, execution):
        observed.append((kind, execution.continuation, request.session_id))
        if kind == "auto_research" and execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(root_stage))
        elif kind == "node_chat" and execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(child_stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id
                or ("child-session" if kind == "node_chat" else "orchestrator-session"),
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    worker_id = "00000000-0000-4000-8000-000000000411"
    instruction = "Recheck the bounded runtime evidence and report back."
    child = start_auto_research_child_work(
        tasks,
        auto_research.episode_id,
        RunRequest(
            provider="codex",
            run_on="backend",
            run_truth_scope=["repo-a"],
            chat_scope="node",
            node_id="blk/result",
            chat_id=worker_id,
            message=instruction,
            mode="work",
            trigger="orchestrator",
            patch_kind="work",
        ),
        admitted_by_operation_id=root.operation_id,
        worker_id=worker_id,
        instruction=instruction,
        instruction_sha256=hashlib.sha256(instruction.encode()).hexdigest(),
    )
    child = wait_for_task(store, child.operation_id, expect="succeeded")
    message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="orchestrator",
        sender_task_id=root.operation_id,
        authorized_by=None,
        recipient_task_id=worker_id,
        control_node_id="blk/result",
        body="The graph moved; check the new observation.",
    )
    before = store.episode_budget_meter(auto_research.episode_id)

    assert pending_auto_research_mail_recipients(
        store,
        episode_id=auto_research.episode_id,
    ) == [(auto_research.episode_id, worker_id)]
    wake_id = deliver_pending_auto_research_mail(
        tasks,
        episode_id=auto_research.episode_id,
        recipient_task_id=worker_id,
    )

    assert wake_id is not None
    wake = wait_for_task(store, wake_id, expect="succeeded")
    delivered = store.auto_research_message(message.message_id)
    assert delivered is not None and delivered.delivery_operation_id == wake.operation_id
    assert wake.kind == "node_chat"
    assert wake.parent_operation_id == child.operation_id
    assert wake.native_session_id == child.native_session_id == "child-session"
    assert wake.stage_root == child.stage_root == str(child_stage)
    assert wake.request["message"] is None
    assert store.agent_task_continuation_cause(wake.operation_id) == "message_wake"
    assert store.episode_budget_meter(auto_research.episode_id).invocations_used == (
        before.invocations_used
    )
    assert observed[-1] == ("node_chat", "message_wake", "child-session")

    route = store.auto_research_child_work(worker_id)
    assert route is not None
    reply_request = MessageCommandRequest(
        verb="message",
        mailbox_id="a" * 32,
        request_id="b" * 32,
        credential="c" * 64,
        idempotency_key="reply-after-recheck",
        arguments=MessageArguments(body="The recheck is complete; inspect the task result."),
    )
    task_count = len(store.episode_tasks(auto_research.episode_id))
    reply = _dispatch_auto_research_child_reply(
        AgentTaskExecution(
            operation_id=wake.operation_id,
            store=store,
            control=AgentProcessControl(),
        ),
        route,
        reply_request,
    )
    replay = _dispatch_auto_research_child_reply(
        AgentTaskExecution(
            operation_id=wake.operation_id,
            store=store,
            control=AgentProcessControl(),
        ),
        route,
        reply_request.model_copy(update={"request_id": "d" * 32}),
    )

    assert reply.status == replay.status == "ok"
    assert reply.result == replay.result
    assert reply.result["delivery"] == "pending"
    pending_root_mail = store.pending_auto_research_messages(
        auto_research.episode_id,
        root.operation_id,
    )
    assert [item.message_id for item in pending_root_mail] == [reply.result["message_id"]]
    assert pending_root_mail[0].sender_role == "worker"
    assert pending_root_mail[0].sender_task_id == wake.operation_id
    assert len(store.episode_tasks(auto_research.episode_id)) == task_count


def test_committed_child_work_mail_wake_reconciles_the_same_operation(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    root_stage = tmp_path / "auto_research-stage"
    child_stage = tmp_path / "child-work-stage"
    root_stage.mkdir()
    child_stage.mkdir()
    executions: list[tuple[str, str]] = []

    async def stream(_project_id, kind, request, execution):
        executions.append((execution.operation_id, execution.continuation))
        if kind == "auto_research" and execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(root_stage))
        elif kind == "node_chat" and execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(child_stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id
                or ("child-session" if kind == "node_chat" else "orchestrator-session"),
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    worker_id = "00000000-0000-4000-8000-000000000419"
    instruction = "Recheck the bounded runtime evidence and report back."
    child = start_auto_research_child_work(
        tasks,
        auto_research.episode_id,
        RunRequest(
            provider="codex",
            run_on="backend",
            run_truth_scope=["repo-a"],
            chat_scope="node",
            node_id="blk/result",
            chat_id=worker_id,
            message=instruction,
            mode="work",
            trigger="orchestrator",
            patch_kind="work",
        ),
        admitted_by_operation_id=root.operation_id,
        worker_id=worker_id,
        instruction=instruction,
        instruction_sha256=hashlib.sha256(instruction.encode()).hexdigest(),
    )
    child = wait_for_task(store, child.operation_id, expect="succeeded")
    message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="orchestrator",
        sender_task_id=root.operation_id,
        authorized_by=None,
        recipient_task_id=worker_id,
        control_node_id="blk/result",
        body="Continue from this exact child mail allocation.",
    )
    before = store.episode_budget_meter(auto_research.episode_id)
    real_spawn_record = tasks._spawn_record

    def crash_after_commit(*_args, **_kwargs):
        raise RuntimeError("simulated crash after child mail commit")

    monkeypatch.setattr(tasks, "_spawn_record", crash_after_commit)
    with pytest.raises(RuntimeError, match="after child mail commit"):
        deliver_pending_auto_research_mail(
            tasks,
            episode_id=auto_research.episode_id,
            recipient_task_id=worker_id,
        )
    monkeypatch.setattr(tasks, "_spawn_record", real_spawn_record)

    claimed = store.auto_research_message(message.message_id)
    assert claimed is not None
    wake_id = claimed.delivery_operation_id
    assert wake_id is not None
    route = store.auto_research_child_work(worker_id)
    assert route is not None and route.current_operation_id == wake_id
    after_claim = store.episode_budget_meter(auto_research.episode_id)
    assert after_claim.invocations_used == before.invocations_used

    assert reconcile_pending_auto_research_mail(
        tasks,
        episode_id=auto_research.episode_id,
    ) == [wake_id]
    wake = wait_for_task(store, wake_id, expect="succeeded")

    delivered = store.auto_research_message(message.message_id)
    assert delivered is not None and delivered.delivery_operation_id == wake_id
    assert wake.parent_operation_id == child.operation_id
    assert wake.native_session_id == child.native_session_id == "child-session"
    assert store.episode_budget_meter(auto_research.episode_id) == after_claim
    assert executions.count((wake_id, "message_wake")) == 1


def test_child_work_mail_claims_only_the_bounded_wire_prefix(tmp_path) -> None:
    store = _store(tmp_path)
    root_stage = tmp_path / "auto_research-stage"
    child_stage = tmp_path / "child-work-stage"
    root_stage.mkdir()
    child_stage.mkdir()

    async def stream(_project_id, kind, request, execution):
        if kind == "auto_research" and execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(root_stage))
        elif kind == "node_chat" and execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(child_stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id
                or ("child-session" if kind == "node_chat" else "orchestrator-session"),
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    worker_id = "00000000-0000-4000-8000-000000000412"
    instruction = "Review the bounded mail batch."
    child = start_auto_research_child_work(
        tasks,
        auto_research.episode_id,
        RunRequest(
            provider="codex",
            run_on="backend",
            run_truth_scope=["repo-a"],
            chat_scope="node",
            node_id="blk/result",
            chat_id=worker_id,
            message=instruction,
            mode="work",
            trigger="orchestrator",
            patch_kind="work",
        ),
        admitted_by_operation_id=root.operation_id,
        worker_id=worker_id,
        instruction=instruction,
        instruction_sha256=hashlib.sha256(instruction.encode()).hexdigest(),
    )
    wait_for_task(store, child.operation_id, expect="succeeded")
    messages = [
        record_auto_research_message(
            store,
            message_id=f"large-{index:03d}-{'x' * 256}",
            episode_id=auto_research.episode_id,
            sender_role="orchestrator",
            sender_task_id=root.operation_id,
            authorized_by=None,
            recipient_task_id=worker_id,
            control_node_id="blk/result",
            body="y" * 16_000,
        )
        for index in range(64)
    ]
    before = store.episode_budget_meter(auto_research.episode_id)

    wake_id = deliver_pending_auto_research_mail(
        tasks,
        episode_id=auto_research.episode_id,
        recipient_task_id=worker_id,
    )

    assert wake_id is not None
    wait_for_task(store, wake_id, expect="succeeded")
    claimed = [
        message
        for message in store.auto_research_messages(auto_research.episode_id)
        if message.delivery_operation_id == wake_id
    ]
    pending = store.pending_auto_research_messages(auto_research.episode_id, worker_id)
    assert 0 < len(claimed) < len(messages)
    assert [message.message_id for message in claimed] == [
        message.message_id for message in messages[: len(claimed)]
    ]
    assert [message.message_id for message in pending] == [
        message.message_id for message in messages[len(claimed) :]
    ]
    assert store.episode_budget_meter(auto_research.episode_id).invocations_used == (
        before.invocations_used
    )


@pytest.mark.parametrize("suppressed", [None, "self_caused", "provider_auth"])
def test_lifecycle_notice_and_root_mail_share_one_paid_wake(tmp_path, suppressed) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    observed: list[tuple[str, str, str | None]] = []

    async def stream(_project_id, _kind, request, execution):
        observed.append((execution.operation_id, execution.continuation, request.wake_cause))
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks, invoked=True)
    notice = store.record_auto_research_lifecycle_notice(
        AutoResearchLifecycleNoticeRecord(
            notice_id="worker-finished",
            episode_id=auto_research.episode_id,
            source_kind="worker",
            source_id="worker-one",
            source_event="succeeded",
            wake_suppressed=suppressed,
            payload={"kind": "work", "status": "succeeded"},
            created_at=(
                _required_timestamp(store.now())
                - timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS + 1)
            ).isoformat(),
        )
    )
    message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=auto_research.authorized_by,
        recipient_task_id=root.operation_id,
        body="Also inspect the human's pending note.",
    )
    before = store.episode_budget_meter(auto_research.episode_id)

    assert pending_auto_research_lifecycle_episodes(
        store,
        episode_id=auto_research.episode_id,
    ) == ([] if suppressed else [auto_research.episode_id])
    if suppressed:
        assert (
            reconcile_pending_auto_research_lifecycle(tasks, episode_id=auto_research.episode_id)
            == []
        )
        assert store.episode_budget_meter(auto_research.episode_id) == before
    reconcile = (
        reconcile_pending_auto_research_mail
        if suppressed
        else reconcile_pending_auto_research_lifecycle
    )
    wake_ids = reconcile(
        tasks,
        episode_id=auto_research.episode_id,
    )

    assert len(wake_ids) == 1
    wake = wait_for_task(store, wake_ids[0], expect="succeeded")
    assert [
        item.notice_id for item in store.auto_research_lifecycle_delivery(wake.operation_id)
    ] == ([] if suppressed else [notice.notice_id])
    claimed_message = store.auto_research_message(message.message_id)
    assert claimed_message is not None
    assert claimed_message.delivery_operation_id == wake.operation_id
    assert store.pending_auto_research_lifecycle_notices(auto_research.episode_id) == []
    assert store.pending_auto_research_messages(auto_research.episode_id, root.operation_id) == []
    assert store.episode_budget_meter(auto_research.episode_id).invocations_used == (
        before.invocations_used + 1
    )
    cause = "message" if suppressed else "lifecycle"
    assert wake.request["wake_cause"] == cause
    assert wake.request["invoked_provider_skill_names"] == []
    assert wake.request["resolved_provider_skills"] == []
    if suppressed:
        remaining = store.auto_research_lifecycle_notices(auto_research.episode_id)
        assert remaining == [notice]
        assert remaining[0].state == "pending"
    assert wake.request["role"] == "orchestrator"
    assert wake.request["invoked_skill_ids"] == []
    assert wake.request["invoked_workflow_ids"] == []
    assert wake.request["actor_operation_id"] == root.operation_id
    assert store.agent_task_continuation_cause(wake.operation_id) == f"{cause}_wake"
    assert observed == [
        (root.operation_id, "fresh", None),
        (wake.operation_id, f"{cause}_wake", cause),
    ]


def test_terminal_parent_keeps_pending_lifecycle_notice_without_repolling(tmp_path) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, _root = _start_auto_research(tasks)
    notice = store.record_auto_research_lifecycle_notice(
        AutoResearchLifecycleNoticeRecord(
            notice_id="terminal-parent-notice",
            episode_id=auto_research.episode_id,
            source_kind="worker",
            source_id="worker-one",
            source_event="succeeded",
            payload={"kind": "work", "status": "succeeded"},
            created_at=store.now(),
        )
    )

    assert pending_auto_research_lifecycle_episodes(store) == [auto_research.episode_id]

    store.fence_episode_ending(auto_research.episode_id, "completed")

    assert pending_auto_research_lifecycle_episodes(store) == []
    assert store.pending_auto_research_lifecycle_notices(auto_research.episode_id) == [notice]


def test_committed_lifecycle_wake_reconciles_after_dispatch_preparation_failure(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    executions: list[str] = []

    async def stream(_project_id, _kind, request, execution):
        executions.append(execution.operation_id)
        if execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, _root = _start_auto_research(tasks)
    notice = store.record_auto_research_lifecycle_notice(
        AutoResearchLifecycleNoticeRecord(
            notice_id="committed-lifecycle-notice",
            episode_id=auto_research.episode_id,
            source_kind="worker",
            source_id="worker-one",
            source_event="succeeded",
            payload={"kind": "work", "status": "succeeded"},
            created_at=(
                _required_timestamp(store.now())
                - timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS + 1)
            ).isoformat(),
        )
    )
    before = store.episode_budget_meter(auto_research.episode_id)
    real_prepare = tasks._record_spawn_dispatch
    failed = False

    def fail_once(record, request, *, continuation, parent):
        nonlocal failed
        if not failed and isinstance(request, AutoResearchRunRequest):
            failed = True
            raise RuntimeError("simulated dispatch preparation failure")
        real_prepare(
            record,
            request,
            continuation=continuation,
            parent=parent,
        )

    monkeypatch.setattr(tasks, "_record_spawn_dispatch", fail_once)
    with pytest.raises(RuntimeError, match="dispatch preparation failure"):
        deliver_pending_auto_research_lifecycle(
            tasks,
            episode_id=auto_research.episode_id,
        )
    monkeypatch.setattr(tasks, "_record_spawn_dispatch", real_prepare)

    claimed = store.auto_research_lifecycle_notices(auto_research.episode_id)[0]
    wake_id = claimed.delivery_operation_id
    assert claimed.notice_id == notice.notice_id
    assert wake_id is not None
    assert store.agent_task(wake_id).status == "queued"  # type: ignore[union-attr]
    after_claim = store.episode_budget_meter(auto_research.episode_id)
    assert after_claim.invocations_used == before.invocations_used + 1

    assert reconcile_pending_auto_research_lifecycle(
        tasks,
        episode_id=auto_research.episode_id,
    ) == [wake_id]
    wait_for_task(store, wake_id, expect="succeeded")

    delivered = store.auto_research_lifecycle_delivery(wake_id)
    assert [item.notice_id for item in delivered] == [notice.notice_id]
    assert store.episode_budget_meter(auto_research.episode_id) == after_claim
    assert executions.count(wake_id) == 1


@pytest.mark.parametrize("graph_wake_while_child_runs", [False, True])
def test_active_child_reply_waits_and_coalesces_with_its_lifecycle_notice(
    tmp_path, monkeypatch, graph_wake_while_child_runs
) -> None:
    """A root graph-condition wake must not carry the running child's reply."""
    store = _store(tmp_path)
    root_stage = tmp_path / "auto_research-stage"
    child_stage = tmp_path / "child-work-stage"
    root_stage.mkdir()
    child_stage.mkdir()
    reply_written = threading.Event()
    release_child = threading.Event()
    message_id = "reply-before-child-settlement"

    async def stream(_project_id, kind, request, execution):
        if kind == "auto_research" and execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(root_stage))
        elif kind == "node_chat" and execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(child_stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id
                or ("child-session" if kind == "node_chat" else "orchestrator-session"),
            )
        )
        if kind == "node_chat":
            route = store.auto_research_child_work_for_operation(execution.operation_id)
            assert route is not None
            record_auto_research_message(
                store,
                message_id=message_id,
                episode_id=route.episode_id,
                sender_role="worker",
                sender_task_id=execution.operation_id,
                authorized_by=None,
                recipient_task_id=root.operation_id,
                control_node_id=route.control_node_id,
                body="The delegated result is ready.",
            )
            reply_written.set()
            await async_wait_until(release_child.is_set)
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    worker_id = "00000000-0000-4000-8000-000000000413"
    instruction = "Produce one bounded result and reply."
    child = start_auto_research_child_work(
        tasks,
        auto_research.episode_id,
        RunRequest(
            provider="codex",
            run_on="backend",
            run_truth_scope=["repo-a"],
            chat_scope="node",
            node_id="blk/result",
            chat_id=worker_id,
            message=instruction,
            mode="work",
            trigger="orchestrator",
            patch_kind="work",
        ),
        admitted_by_operation_id=root.operation_id,
        worker_id=worker_id,
        instruction=instruction,
        instruction_sha256=hashlib.sha256(instruction.encode()).hexdigest(),
    )
    deadline = time.monotonic() + 5
    while not reply_written.wait(timeout=0.05) and time.monotonic() < deadline:
        current = store.agent_task(child.operation_id)
        if current is not None and current.status in {"failed", "paused", "interrupted"}:
            raise AssertionError(current.error or current.status_message)
    assert reply_written.is_set()
    before = store.episode_budget_meter(auto_research.episode_id)

    assert (
        pending_auto_research_mail_recipients(
            store,
            episode_id=auto_research.episode_id,
        )
        == []
    )
    assert (
        reconcile_pending_auto_research_mail(
            tasks,
            episode_id=auto_research.episode_id,
        )
        == []
    )
    assert store.episode_budget_meter(auto_research.episode_id) == before
    assert store.auto_research_message(message_id).delivered_at is None  # type: ignore[union-attr]
    spent_before_settlement = 0
    if graph_wake_while_child_runs:
        watcher = _arm_completed_graph_condition(store, auto_research, root)
        graph_wake_id = _deliver(tasks, watcher)
        assert graph_wake_id is not None
        wait_for_task(store, graph_wake_id, expect="succeeded")
        assert store.auto_research_message(message_id).delivered_at is None  # type: ignore[union-attr]
        spent_before_settlement = 1

    release_child.set()
    wait_for_task(store, child.operation_id, expect="succeeded")
    after_grace = (
        _required_timestamp(store.now())
        + timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS + 1)
    ).isoformat()
    monkeypatch.setattr(store, "now", lambda: after_grace)
    wake_ids = reconcile_pending_auto_research_lifecycle(
        tasks,
        episode_id=auto_research.episode_id,
    )

    assert len(wake_ids) == 1
    wake = wait_for_task(store, wake_ids[0], expect="succeeded")
    delivered_message = store.auto_research_message(message_id)
    assert delivered_message is not None
    assert delivered_message.delivery_operation_id == wake.operation_id
    lifecycle = store.auto_research_lifecycle_delivery(wake.operation_id)
    assert len(lifecycle) == 1
    assert lifecycle[0].source_id == worker_id
    assert store.episode_budget_meter(auto_research.episode_id).invocations_used == (
        before.invocations_used + 1 + spent_before_settlement
    )


def test_busy_root_leaves_lifecycle_and_mail_unclaimed(tmp_path) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    busy_entered = threading.Event()
    release_busy = threading.Event()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        if execution.operation_id == "busy-turn":
            busy_entered.set()
            await async_wait_until(release_busy.is_set)
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    busy = start_auto_research_turn(
        tasks,
        auto_research.episode_id,
        AutoResearchRunRequest(
            episode_id=auto_research.episode_id,
            role="orchestrator",
            provider="codex",
            run_on="backend",
            instruction="Keep the root actor busy.",
        ),
        parent_operation_id=root.operation_id,
        operation_id="busy-turn",
    )
    assert busy is not None
    assert busy_entered.wait(timeout=2)
    notice = store.record_auto_research_lifecycle_notice(
        AutoResearchLifecycleNoticeRecord(
            notice_id="busy-worker-finished",
            episode_id=auto_research.episode_id,
            source_kind="worker",
            source_id="worker-two",
            source_event="succeeded",
            payload={"kind": "work", "status": "succeeded"},
            created_at=(
                _required_timestamp(store.now())
                - timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS + 1)
            ).isoformat(),
        )
    )
    message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=auto_research.authorized_by,
        recipient_task_id=root.operation_id,
        body="Keep this mail pending with the notice.",
    )
    before = store.episode_budget_meter(auto_research.episode_id)

    try:
        assert (
            deliver_pending_auto_research_lifecycle(
                tasks,
                episode_id=auto_research.episode_id,
            )
            is None
        )
        assert store.episode_budget_meter(auto_research.episode_id) == before
        assert store.pending_auto_research_lifecycle_notices(auto_research.episode_id) == [notice]
        assert store.pending_auto_research_messages(
            auto_research.episode_id,
            root.operation_id,
        ) == [message]
    finally:
        release_busy.set()
        wait_for_task(store, busy.operation_id, expect="succeeded")


def test_uncheckpointed_root_leaves_lifecycle_notice_unclaimed(tmp_path) -> None:
    store = _store(tmp_path)

    async def stream(_project_id, _kind, request, _execution):
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    assert root.native_session_id == "orchestrator-session"
    assert root.stage_root is None
    notice = store.record_auto_research_lifecycle_notice(
        AutoResearchLifecycleNoticeRecord(
            notice_id="uncheckpointed-worker-finished",
            episode_id=auto_research.episode_id,
            source_kind="worker",
            source_id="worker-three",
            source_event="succeeded",
            payload={"kind": "work", "status": "succeeded"},
            created_at=(
                _required_timestamp(store.now())
                - timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS + 1)
            ).isoformat(),
        )
    )
    before = store.episode_budget_meter(auto_research.episode_id)

    assert (
        deliver_pending_auto_research_lifecycle(
            tasks,
            episode_id=auto_research.episode_id,
        )
        is None
    )
    assert store.episode_budget_meter(auto_research.episode_id) == before
    assert store.pending_auto_research_lifecycle_notices(auto_research.episode_id) == [notice]


def test_reconciliation_retries_every_pending_canonical_actor(tmp_path) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        """Distinct sessions never share a workspace; one shared stage made the two concurrent wakes
        refuse each other.
        """
        if execution.continuation == "fresh":
            own_stage = stage / execution.operation_id
            own_stage.mkdir()
            execution.checkpoint_stage("execution-host", str(own_stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or f"{execution.operation_id}-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    worker = start_auto_research_turn(
        tasks,
        auto_research.episode_id,
        AutoResearchRunRequest(
            episode_id=auto_research.episode_id,
            role="worker",
            control_node_id="blk/check-result",
            provider="codex",
            run_on="backend",
            instruction="Check the result and report back.",
        ),
        parent_operation_id=root.operation_id,
        operation_id="worker",
    )
    assert worker is not None
    worker = wait_for_task(store, worker.operation_id, expect="succeeded")
    root_message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=auto_research.authorized_by,
        recipient_task_id=root.operation_id,
        body="Review the worker result.",
    )
    worker_message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="orchestrator",
        sender_task_id=root.operation_id,
        authorized_by=None,
        recipient_task_id=worker.operation_id,
        body="Re-check the canonical blocker.",
    )

    assert pending_auto_research_mail_recipients(
        store,
        episode_id=auto_research.episode_id,
    ) == [
        (auto_research.episode_id, root.operation_id),
        (auto_research.episode_id, worker.operation_id),
    ]
    wake_ids = reconcile_pending_auto_research_mail(
        tasks,
        episode_id=auto_research.episode_id,
    )

    assert len(wake_ids) == 2
    for wake_id in wake_ids:
        wait_for_task(store, wake_id, expect="succeeded")
    claimed = {
        message.message_id: message
        for message in store.auto_research_messages(auto_research.episode_id)
    }
    assert claimed[root_message.message_id].delivery_operation_id in wake_ids
    assert claimed[worker_message.message_id].delivery_operation_id in wake_ids
    assert (
        claimed[root_message.message_id].delivery_operation_id
        != claimed[worker_message.message_id].delivery_operation_id
    )
    assert (
        pending_auto_research_mail_recipients(
            store,
            episode_id=auto_research.episode_id,
        )
        == []
    )


def test_bounded_mail_overflow_stays_pending_for_the_next_paid_retry(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr("rcp.runs.auto_research_mail.AUTO_RESEARCH_MAIL_MAX_MESSAGES", 2)
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    messages = [
        record_auto_research_message(
            store,
            episode_id=auto_research.episode_id,
            sender_role="human",
            sender_task_id=None,
            authorized_by=auto_research.authorized_by,
            recipient_task_id=root.operation_id,
            body=f"Bounded message {index}.",
        )
        for index in range(3)
    ]

    first_wake_id = deliver_pending_auto_research_mail(
        tasks,
        episode_id=auto_research.episode_id,
        recipient_task_id=root.operation_id,
    )

    assert first_wake_id is not None
    wait_for_task(store, first_wake_id, expect="succeeded")
    first_batch = [
        message
        for message in store.auto_research_messages(auto_research.episode_id)
        if message.delivery_operation_id == first_wake_id
    ]
    assert [message.message_id for message in first_batch] == [
        messages[0].message_id,
        messages[1].message_id,
    ]
    assert store.pending_auto_research_messages(auto_research.episode_id, root.operation_id) == [
        messages[2]
    ]

    retry_wake_id = deliver_pending_auto_research_mail(
        tasks,
        episode_id=auto_research.episode_id,
        recipient_task_id=root.operation_id,
    )

    assert retry_wake_id is not None
    wait_for_task(store, retry_wake_id, expect="succeeded")
    retried = store.auto_research_message(messages[2].message_id)
    assert retried is not None
    assert retried.delivery_operation_id == retry_wake_id
    assert store.pending_auto_research_messages(auto_research.episode_id, root.operation_id) == []


def test_busy_auto_research_actor_leaves_pending_mail_unclaimed_and_unspent(tmp_path) -> None:
    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    busy_entered = threading.Event()
    release_busy = threading.Event()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        if execution.operation_id == "busy-turn":
            busy_entered.set()
            await async_wait_until(release_busy.is_set)
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    busy = start_auto_research_turn(
        tasks,
        auto_research.episode_id,
        AutoResearchRunRequest(
            episode_id=auto_research.episode_id,
            role="orchestrator",
            provider="codex",
            run_on="backend",
            instruction="Keep the actor occupied while mail arrives.",
        ),
        parent_operation_id=root.operation_id,
        operation_id="busy-turn",
    )
    assert busy is not None
    assert busy_entered.wait(timeout=2)
    message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=auto_research.authorized_by,
        recipient_task_id=root.operation_id,
        body="Wait until the current turn settles.",
    )
    before = store.episode_budget_meter(auto_research.episode_id)

    try:
        assert (
            deliver_pending_auto_research_mail(
                tasks,
                episode_id=auto_research.episode_id,
                recipient_task_id=root.operation_id,
            )
            is None
        )
        assert store.episode_budget_meter(auto_research.episode_id) == before
        assert store.pending_auto_research_messages(
            auto_research.episode_id, root.operation_id
        ) == [message]
        assert store.auto_research_messages(auto_research.episode_id) == [message]
    finally:
        release_busy.set()
        wait_for_task(store, busy.operation_id, expect="succeeded")


def test_not_yet_checkpointed_auto_research_actor_leaves_mail_pending(tmp_path) -> None:
    store = _store(tmp_path)

    async def stream(_project_id, _kind, request, _execution):
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    assert root.native_session_id == "orchestrator-session"
    assert root.stage_root is None
    message = record_auto_research_message(
        store,
        episode_id=auto_research.episode_id,
        sender_role="human",
        sender_task_id=None,
        authorized_by=auto_research.authorized_by,
        recipient_task_id=root.operation_id,
        body="Deliver this after a stage checkpoint exists.",
    )
    before = store.episode_budget_meter(auto_research.episode_id)

    assert (
        deliver_pending_auto_research_mail(
            tasks,
            episode_id=auto_research.episode_id,
            recipient_task_id=root.operation_id,
        )
        is None
    )
    assert store.episode_budget_meter(auto_research.episode_id) == before
    assert store.pending_auto_research_messages(auto_research.episode_id, root.operation_id) == [
        message
    ]
    assert store.auto_research_messages(auto_research.episode_id) == [message]


def test_lifecycle_wake_orchestrator_retry_dispatches_through_plain_launcher(tmp_path) -> None:
    """A retry keeps its parent's wake_cause but is not itself a wake admission."""

    store = _store(tmp_path)
    stage = tmp_path / "auto_research-stage"
    stage.mkdir()
    failed_wake = False

    async def stream(_project_id, _kind, request, execution):
        nonlocal failed_wake
        if execution.continuation == "fresh":
            execution.checkpoint_stage("backend", str(stage))
        yield _sse(
            AgentEvent(
                event="session",
                session_id=request.session_id or "orchestrator-session",
            )
        )
        if request.wake_cause == "lifecycle" and not failed_wake:
            failed_wake = True
            yield _sse(AgentEvent(event="error", text="provider unavailable"))
            return
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    wait_for_task(store, root.operation_id, expect="succeeded")
    store.record_auto_research_lifecycle_notice(
        AutoResearchLifecycleNoticeRecord(
            notice_id="retry-lifecycle-notice",
            episode_id=auto_research.episode_id,
            source_kind="worker",
            source_id="worker-one",
            source_event="succeeded",
            payload={"kind": "work", "status": "succeeded"},
            created_at=(
                _required_timestamp(store.now())
                - timedelta(seconds=AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS + 1)
            ).isoformat(),
        )
    )
    wake_id = deliver_pending_auto_research_lifecycle(
        tasks,
        episode_id=auto_research.episode_id,
    )
    assert wake_id is not None
    wait_for_task(store, wake_id, expect="failed")

    retried = tasks.retry(wake_id)
    assert retried.request["wake_cause"] == "lifecycle"
    wait_for_task(store, retried.operation_id, expect="succeeded")
    categories = [receipt.category for receipt in store.agent_task_receipts(retried.operation_id)]
    assert "operation_dispatch_started" in categories


def test_newest_notices_and_messages_are_a_bounded_suffix_in_order(tmp_path):
    store = _store(tmp_path)

    async def stream(_project_id, _kind, request, _execution):
        yield _sse(AgentEvent(event="session", session_id=request.session_id or "root-session"))
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    episode, root = _start_auto_research(tasks)
    for index in range(3):
        store.record_auto_research_lifecycle_notice(
            AutoResearchLifecycleNoticeRecord(
                notice_id=f"notice-{index}",
                episode_id=episode.episode_id,
                source_kind="worker",
                source_id=f"worker-{index}",
                source_event="succeeded",
                payload={},
                created_at=f"2026-09-14T10:00:0{index}+00:00",
            )
        )
        record_auto_research_message(
            store,
            message_id=f"message-{index}",
            episode_id=episode.episode_id,
            sender_role="human",
            sender_task_id=None,
            authorized_by=episode.authorized_by,
            recipient_task_id=root.operation_id,
            body=f"mail {index}",
        )

    notices = store.auto_research_lifecycle_notices(episode.episode_id, newest=2)
    assert [notice.notice_id for notice in notices] == ["notice-1", "notice-2"]
    assert [n.notice_id for n in store.auto_research_lifecycle_notices(episode.episode_id)] == [
        "notice-0",
        "notice-1",
        "notice-2",
    ]
    messages = store.auto_research_messages(episode.episode_id, newest=2)
    assert [message.message_id for message in messages] == ["message-1", "message-2"]
    assert len(store.auto_research_messages(episode.episode_id)) == 3


@pytest.mark.asyncio
async def test_an_orchestrator_arms_a_watcher_from_its_folder_and_the_wake_continues_it(
    tmp_path,
) -> None:
    import json

    from rcp.runs.tasks.auto_research_stream import (
        _reconcile_orchestrator_watchers,
        _stage_orchestrator_watchers,
    )

    store = _store(tmp_path)
    stage_root = tmp_path / "auto_research-stage"
    stage_root.mkdir()

    async def stream(_project_id, _kind, request, execution):
        if execution.continuation == "fresh":
            execution.checkpoint_stage("execution-host", str(stage_root))
        yield _sse(
            AgentEvent(event="session", session_id=request.session_id or "orchestrator-session")
        )
        yield _sse(AgentEvent(event="done"))

    tasks = BackgroundAgentTasks(store, stream)
    auto_research, root = _start_auto_research(tasks)
    workspace = stage_root / "workspace"
    workspace.mkdir()
    execution = SimpleNamespace(
        store=store, operation_id=root.operation_id, armed_graph_watchers=False
    )
    turn = SimpleNamespace(
        task=root,
        request=SimpleNamespace(episode_id=auto_research.episode_id),
        recovering_allocation=False,
    )
    stage = SimpleNamespace(
        workspace=workspace, remote=None, machine=SimpleNamespace(machine_id=BACKEND_MACHINE_ID)
    )
    _stage_orchestrator_watchers(execution, turn, stage)
    (tmp_path / "job.log").write_text("done\n")
    (workspace / "watchers" / "job.json").write_text(
        json.dumps(
            {
                "purpose": "Training job finishes",
                "checks": [
                    {
                        "check_command": "true",
                        "log_path": str(tmp_path / "job.log"),
                        "cwd": str(tmp_path),
                    }
                ],
            }
        )
    )

    await _reconcile_orchestrator_watchers(SimpleNamespace(), execution, turn, stage)

    (watcher,) = store.agent_watchers(auto_research.episode_id)
    assert watcher.ready and watcher.origin_turn_id == root.operation_id
    before = store.episode_budget_meter(auto_research.episode_id).invocations_used
    wake_id = _deliver(tasks, watcher)
    assert wake_id is not None
    wake = wait_for_task(store, wake_id, expect="succeeded")
    assert store.auto_research_invocation_role(wake.operation_id) == "orchestrator"
    assert wake.request["actor_operation_id"] == root.operation_id
    assert wake.native_session_id == root.native_session_id
    assert store.episode_budget_meter(auto_research.episode_id).invocations_used == before + 1
