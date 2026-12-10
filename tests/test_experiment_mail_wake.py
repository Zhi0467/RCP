"""An idle Experiment episode wakes once for new mail or a Bulletin mention."""

from __future__ import annotations

import uuid
from concurrent.futures import Future
from pathlib import Path
from typing import Any, cast

import pytest

from rcp.agents.launcher import AgentProcessControl
from rcp.background import BackgroundAgentTasks
from rcp.core.transition_models import GraphTargetRef
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.providers import ProviderSteeringState, ProviderSteerReceipt
from rcp.runs.episode_mailbox import wake_bulletin_mentions
from rcp.runs.experiment_loop import (
    check_in_experiment,
    experiment_loop_phase,
    wake_experiment_for_mail,
)
from rcp.service import RunRequest
from rcp.storage import AppStore
from rcp.storage.models import AutoResearchMessageRecord

from .helpers import fake_launch_admitted
from .test_auto_research_children_storage import _project
from .test_experiment_episode_storage import _admit_root, _identity


async def _no_provider(*_args, **_kwargs):
    raise AssertionError("Mail wake tests never start a provider.")
    yield


def _idle_episode(tmp_path: Path, *, ceiling: int = 3, settled: bool = True):
    store = AppStore(tmp_path / "rcp.sqlite3")
    episode_id, root = _admit_root(store, ceiling=ceiling)
    stage = tmp_path / "stage"
    stage.mkdir()
    store.commit_experiment_episode_turn(
        episode_id=episode_id,
        project_id="project",
        control_node_id="exp-one",
        provider="codex",
        machine_id=BACKEND_MACHINE_ID,
        native_session_id="native-session",
        stage_machine_id=BACKEND_MACHINE_ID,
        stage_root=str(stage),
        chat_id="episode-chat",
        operation_id=root.operation_id,
        invocation=1,
        graph_result="no graph change",
        watcher_ids=[],
        context_baseline={},
    )
    if settled:
        store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    return store, episode_id


def _used(store: AppStore, episode_id: str) -> int:
    episode = store.episode(episode_id)
    assert episode is not None
    return episode.invocations_used


def _tasks(monkeypatch, store: AppStore, launches: list[str]) -> BackgroundAgentTasks:
    tasks = BackgroundAgentTasks(store, _no_provider)
    monkeypatch.setattr(tasks, "admit_provider_task", lambda *_args, **_kwargs: None)
    fake_launch_admitted(monkeypatch, tasks, launches.append)
    return tasks


def _mail(store: AppStore, episode_id: str, body: str = "Try the smaller batch.") -> str:
    message_id = str(uuid.uuid4())
    store.record_episode_message(
        AutoResearchMessageRecord(
            message_id=message_id,
            episode_id=episode_id,
            sender_role="human",
            authorized_by=_identity(store),
            recipient_kind="episode",
            body=body,
            created_at=store.now(),
        )
    )
    return message_id


def test_idle_episode_wakes_once_and_the_wake_claims_the_mail(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    message_id = _mail(store, episode_id)

    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "now"
    [wake] = launches
    task = store.agent_task(wake)
    assert task is not None and task.episode_id == episode_id
    assert task.native_session_id == "native-session"
    cause = store.agent_task_continuation_cause(wake)
    assert cause == "watcher_wake"
    assert experiment_loop_phase(RunRequest.model_validate(task.request), cause) == "mail_wake"
    assert _used(store, episode_id) == 1
    assert [
        item.message_id for item in store.claim_episode_mail("episode", episode_id, [wake])
    ] == [message_id]
    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "next_turn"
    assert len(launches) == 1


def test_busy_episode_reads_mail_at_its_next_turn(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path, settled=False)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    _mail(store, episode_id)

    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "next_turn"
    assert launches == []
    assert _used(store, episode_id) == 1


def _running_turn(
    store: AppStore, tasks: BackgroundAgentTasks, episode_id: str, receipt: str
) -> list[str]:
    [root] = store.episode_tasks(episode_id)
    assert store.mark_agent_task_running(root.operation_id)
    store.checkpoint_agent_task_runtime(
        root.operation_id, provider="codex", runtime_id="codex.app-server-stdio.v1"
    )
    sent: list[str] = []

    class Control(AgentProcessControl):
        def steering_state(self) -> ProviderSteeringState:
            return ProviderSteeringState(True, None, "live-turn")

        def steer(self, expected_turn_id, message_id, text) -> Future[ProviderSteerReceipt]:
            assert expected_turn_id == "live-turn"
            sent.append(text)
            future: Future[ProviderSteerReceipt] = Future()
            future.set_result(ProviderSteerReceipt(receipt, None))
            return future

    tasks._controls[root.operation_id] = Control()
    return sent


def test_mail_to_a_running_turn_steers_into_it(tmp_path, monkeypatch):
    from rcp.api.episode_routes import send_episode_message_as
    from rcp.api.episodes import EpisodeMessageBody

    store, episode_id = _idle_episode(tmp_path, settled=False)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    sent = _running_turn(store, tasks, episode_id, "delivered")
    episode = store.episode(episode_id)
    assert episode is not None

    message = send_episode_message_as(
        episode,
        EpisodeMessageBody(body="Use the corrected labels."),
        authorized_by=_identity(store),
        catalog=cast(Any, None),
        background_tasks=tasks,
    )

    [root] = store.episode_tasks(episode_id)
    assert message.record.delivery_operation_id == root.operation_id
    assert not message.woke and launches == [] and _used(store, episode_id) == 1
    [text] = sent
    assert "Use the corrected labels." in text and _identity(store).display_name in text
    assert store.pending_episode_mail("episode", episode_id) == []


def test_a_refused_steer_leaves_the_mail_for_the_next_turn(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path, settled=False)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    sent = _running_turn(store, tasks, episode_id, "refused")
    message_id = _mail(store, episode_id)

    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "next_turn"
    assert len(sent) == 1 and launches == []
    assert [item.message_id for item in store.pending_episode_mail("episode", episode_id)] == [
        message_id
    ]


def test_episode_at_its_ceiling_is_not_woken(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path, ceiling=1)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    _mail(store, episode_id)

    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "next_turn"
    assert launches == []
    assert [item.delivered_at for item in store.pending_episode_mail("episode", episode_id)] == [
        None
    ]


def test_mail_from_a_mail_woken_turn_does_not_wake(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    message_id = _mail(store, episode_id)
    with store.connection() as connection:
        connection.execute(
            "UPDATE auto_research_messages SET sender_task_id='loop-root' WHERE message_id=?",
            (message_id,),
        )
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,'$.chat_wake',"
            'json(\'{"kind":"episode_mail","item_ids":[],"chains":[]}\')) '
            "WHERE operation_id='loop-root'"
        )

    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "next_turn"
    assert launches == []


def _mention(store: AppStore) -> str:
    user_id = _identity(store).user_id
    store.on_wake_input = lambda *_args: None
    _project(store)
    if not store.is_project_member("project", user_id):
        store.seat_project_member("project", user_id)
    return store.mutate_bulletin_post(
        "project",
        GraphTargetRef().key,
        user_id=user_id,
        key="mention",
        text="<@agent:chat:episode-chat> the data moved",
    )["post_id"]


def test_a_mention_wakes_the_idle_experiment_once(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    post = _mention(store)

    assert wake_bulletin_mentions(tasks, "project", post) == {"chat:episode-chat": "now"}
    [wake] = launches
    woken = store.agent_task(wake)
    assert woken is not None and woken.episode_id == episode_id
    cause = store.agent_task_continuation_cause(wake)
    assert cause == "watcher_wake"
    assert experiment_loop_phase(RunRequest.model_validate(woken.request), cause) == (
        "mention_wake"
    )
    assert wake_bulletin_mentions(tasks, "project", post) == {"chat:episode-chat": "next_turn"}
    assert len(launches) == 1


def test_a_sender_can_queue_mail_without_waking(tmp_path, monkeypatch):
    from rcp.api.episode_routes import send_episode_message_as
    from rcp.api.episodes import EpisodeMessageBody

    store, episode_id = _idle_episode(tmp_path)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    episode = store.episode(episode_id)
    assert episode is not None

    def send(wake: bool):
        return send_episode_message_as(
            episode,
            EpisodeMessageBody(body="Check the queue.", wake=wake),
            authorized_by=_identity(store),
            catalog=cast(Any, None),
            background_tasks=tasks,
        )

    queued = send(wake=False)
    assert not queued.woke and launches == [] and _used(store, episode_id) == 1
    woken = send(wake=True)
    assert woken.woke and len(launches) == 1 and _used(store, episode_id) == 1


def test_a_mention_refused_by_cooldown_is_retried_later(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path, ceiling=4)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    retries: list[str] = []
    monkeypatch.setattr(tasks, "schedule_deferred_pass", lambda key, *_: retries.append(key))
    _mail(store, episode_id)
    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "now"
    for task_id in launches:
        store.complete_agent_task(task_id, applied_revision=None, result={})

    post = _mention(store)

    assert wake_bulletin_mentions(tasks, "project", post) == {
        "chat:episode-chat": "chat_wake_cooldown"
    }
    assert retries == ["bulletin:project:chat:episode-chat"]
    assert len(launches) == 1


def test_mail_refused_by_cooldown_is_retried_later(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path, ceiling=4)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    retries: list[str] = []
    monkeypatch.setattr(tasks, "schedule_deferred_pass", lambda key, *_: retries.append(key))
    _mail(store, episode_id)
    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "now"
    for task_id in launches:
        store.complete_agent_task(task_id, applied_revision=None, result={})

    _mail(store, episode_id, "One more thing.")

    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "next_turn"
    assert retries == [f"experiment-mail:{episode_id}"]
    assert len(launches) == 1


def test_a_mention_of_an_ended_experiments_chat_wakes_the_chat(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path)
    store.fence_episode_ending(episode_id, "completed")
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET status = 'completed' WHERE episode_id = ?", (episode_id,)
        )
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    admitted: list[tuple[str, str, str, list[str]]] = []
    admit = store.admit_chat_wake

    def recorded(project_id, chat_id, cause, items):
        admitted.append((project_id, chat_id, cause, list(items)))
        return admit(project_id, chat_id, cause, items)

    monkeypatch.setattr(store, "admit_chat_wake", recorded)
    post = _mention(store)

    wake_bulletin_mentions(tasks, "project", post)

    assert admitted == [("project", "episode-chat", "bulletin_mention", [post])]
    assert _used(store, episode_id) == 1


def _settle_wake(store: AppStore, operation_id: str, invocation: int) -> None:
    task = store.agent_task(operation_id)
    assert task is not None and task.stage_root is not None
    store.commit_experiment_episode_turn(
        episode_id=task.episode_id,
        project_id="project",
        control_node_id="exp-one",
        provider="codex",
        machine_id=BACKEND_MACHINE_ID,
        native_session_id="native-session",
        stage_machine_id=BACKEND_MACHINE_ID,
        stage_root=task.stage_root,
        chat_id="episode-chat",
        operation_id=operation_id,
        invocation=invocation,
        graph_result="no graph change",
        watcher_ids=[],
        context_baseline={},
    )
    store.complete_agent_task(operation_id, applied_revision=None, result={})
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET created_at='2000-01-01T00:00:00+00:00' WHERE operation_id=?",
            (operation_id,),
        )


def _runtime(store: AppStore):
    return store.experiment_loop_runtime("project", "exp-one", graph_target=GraphTargetRef())


def test_free_wakes_take_turn_numbers_and_a_watcher_wake_spends_the_budget(tmp_path, monkeypatch):
    from .test_experiment_episode_storage import _task, _watcher

    store, episode_id = _idle_episode(tmp_path, ceiling=2)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)

    for number in (2, 3):
        _mail(store, episode_id, f"Note {number}.")
        assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "now"
        woken = store.agent_task(launches[-1])
        assert woken is not None
        assert woken.request["control_invocation"] == number
        assert woken.request["charge_turn"] is False
        assert _used(store, episode_id) == 1
        _settle_wake(store, launches[-1], number)
    assert _runtime(store).last_invocation == 3
    assert [item.invocation_number for item in store.episode_invocations(episode_id)] == [1, 2, 3]

    store.arm_watcher(_watcher(store, "evaluation-done"))
    wake = _task(
        store,
        "watcher-wake",
        episode_id,
        invocation=4,
        ceiling=2,
        trigger="watcher",
        watcher_ids=["evaluation-done"],
        session_id="native-session",
        stage_root=str(tmp_path / "stage"),
    ).model_copy(update={"stage_machine_id": BACKEND_MACHINE_ID})
    assert store.create_experiment_watcher_invocation(wake, ["evaluation-done"]) is not None
    assert _used(store, episode_id) == 2
    runtime = _runtime(store)
    assert (runtime.last_invocation, runtime.invocations_used) == (4, 2)


def test_a_recovered_free_wake_stays_free(tmp_path, monkeypatch):
    store, episode_id = _idle_episode(tmp_path, ceiling=2)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    _mail(store, episode_id)
    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "now"
    [wake] = launches
    store.fail_agent_task(wake, "provider failed")
    failed = store.agent_task(wake)
    assert failed is not None
    now = store.now()
    recovery = failed.model_copy(
        update={
            "operation_id": "free-retry",
            "parent_operation_id": wake,
            "attempt": 2,
            "status": "queued",
            "created_at": now,
            "updated_at": now,
            "error": None,
        }
    )

    flipped = recovery.model_copy(
        update={"operation_id": "paid-retry", "request": {**recovery.request, "charge_turn": True}}
    )
    with pytest.raises(ValueError, match="control binding"):
        store.create_experiment_recovery_task(flipped)

    stored = store.create_experiment_recovery_task(recovery)

    assert stored.request["charge_turn"] is False
    assert stored.request["control_invocation"] == 2
    assert _used(store, episode_id) == 1


def test_mail_left_during_a_turn_wakes_the_episode_when_the_turn_settles(tmp_path, monkeypatch):
    from rcp.runs.episode_mailbox import reconcile_settled_chat_mail

    store, episode_id = _idle_episode(tmp_path, settled=False)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    message_id = _mail(store, episode_id)
    assert wake_experiment_for_mail(tasks, episode_id, cause="mail") == "next_turn"
    [turn] = store.episode_tasks(episode_id)
    store.complete_agent_task(turn.operation_id, applied_revision=None, result={})

    reconcile_settled_chat_mail(tasks, turn.operation_id)

    [wake] = launches
    assert [
        item.message_id for item in store.claim_episode_mail("episode", episode_id, [wake])
    ] == [message_id]


def test_startup_wakes_an_idle_episode_with_waiting_mail(tmp_path, monkeypatch):
    from rcp.runs.episode_mailbox import reconcile_pending_chat_mail

    store, episode_id = _idle_episode(tmp_path)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    _mail(store, episode_id)

    assert reconcile_pending_chat_mail(tasks)[episode_id] == "now"
    assert len(launches) == 1


def test_a_members_own_turn_in_the_runner_chat_reads_its_waiting_mail(tmp_path):
    from rcp.background import AgentTaskExecution
    from rcp.runs.operational_context import stage_episode_mail_pointer
    from rcp.storage import AgentTaskRecord

    store, episode_id = _idle_episode(tmp_path)
    message_id = _mail(store, episode_id)
    now = store.now()
    turn = store.create_agent_task(
        AgentTaskRecord(
            operation_id=str(uuid.uuid4()),
            project_id="project",
            kind="node_chat",
            status="running",
            request={"chat_id": "episode-chat", "message": "What is going on?"},
            created_at=now,
            updated_at=now,
            status_message="",
            authorized_by=_identity(store),
        )
    )
    execution = AgentTaskExecution(turn.operation_id, store, AgentProcessControl())

    assert stage_episode_mail_pointer(execution, tmp_path / "member-stage", None)
    assert store.auto_research_message(message_id).delivery_operation_id == turn.operation_id


def test_a_due_check_in_wakes_the_idle_experiment_free_and_keeps_its_watcher(tmp_path, monkeypatch):
    from datetime import datetime, timedelta

    from .test_watchers import armed

    store, episode_id = _idle_episode(tmp_path)
    launches: list[str] = []
    tasks = _tasks(monkeypatch, store, launches)
    [root] = store.episode_tasks(episode_id)
    armed(
        store,
        "train",
        agent_id="episode-chat",
        origin_turn_id=root.operation_id,
        expected_hours=2,
        check_in_at=(50,),
    )
    later = (datetime.fromisoformat(store.now()) + timedelta(hours=1)).isoformat()
    monkeypatch.setattr(store, "now", lambda: later)
    episode = store.episode(episode_id)
    assert episode is not None

    check_in_experiment(tasks, "episode-chat", episode, store.due_watcher_check_ins())

    [wake] = launches
    task = store.agent_task(wake)
    assert task is not None and task.request["check_in_watcher_ids"] == ["train"]
    cause = store.agent_task_continuation_cause(wake)
    assert experiment_loop_phase(RunRequest.model_validate(task.request), cause) == "check_in"
    assert _used(store, episode_id) == 1
    watcher = store.watcher("train")
    assert watcher is not None and watcher.open and watcher.checked_in_through == 50
    assert store.due_watcher_check_ins() == []
