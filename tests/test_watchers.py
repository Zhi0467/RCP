from __future__ import annotations

import fcntl
import json
import logging
import os
import shlex
import signal
import subprocess
import sys
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from rcp.api.watchers import watcher_check_views
from rcp.background import BackgroundAgentTasks
from rcp.core.models import AuthorizedHuman
from rcp.limits import (
    WATCHER_ERROR_STREAK_WAKE_SECONDS,
    WATCHER_GROUP_DIAGNOSTIC_ERROR_COUNT,
    WATCHER_MAX_WAIT_SECONDS,
)
from rcp.runs.watcher_admission import start_plain_watcher_wake
from rcp.storage import AgentTaskRecord, AppStore, WatcherRecord, watcher_next_check_at
from rcp.storage import watchers as storage_watchers
from rcp.storage.models import AgentTaskAdmissionConflict, WatcherCheckRecord
from rcp.watcher_folder import WatcherFile, reconcile_watcher_files
from rcp.watchers import (
    AgentWatchSpec,
    GraphWatcherRetryRegistry,
    WatcherBinding,
    WatcherCheckResult,
    WatcherDelivery,
    WatcherInitialCheckError,
    WatcherPoller,
    WatchSpec,
    run_watcher_check,
    watcher_check_in_message,
    watcher_wake_message,
)

from .helpers import (
    fabricated_authorizer,
    fake_launch_admitted,
    traced_connection,
    wait_until,
)


@pytest.fixture
def store(tmp_path) -> AppStore:
    return AppStore(tmp_path / "rcp.sqlite3")


def armed(
    store: AppStore,
    watcher_id: str,
    *,
    agent_id: str = "chat",
    origin_turn_id: str = "origin",
    project_id: str = "project",
    completed: bool = False,
    cwd: str = "/tmp",
    machine_id: str = "backend",
    expected_hours: float | None = None,
    check_in_at: tuple[int, ...] = (),
) -> WatcherRecord:
    """Arm one watcher with one external check, optionally already finished."""

    now = store.now()
    return store.arm_watcher(
        WatcherRecord(
            watcher_id=watcher_id,
            agent_id=agent_id,
            project_id=project_id,
            purpose="Job finishes",
            origin_turn_id=origin_turn_id,
            created_at=now,
            expected_hours=expected_hours,
            check_in_at=list(check_in_at),
            checks=[
                WatcherCheckRecord(
                    check_id=watcher_id,
                    watcher_id=watcher_id,
                    machine_id=machine_id,
                    definition="external",
                    check_command="true",
                    log_path=f"{cwd}/{watcher_id}.log",
                    cwd=cwd,
                    created_at=now,
                    completed_at=now if completed else None,
                )
            ],
        )
    )


def _binding() -> WatcherBinding:
    return WatcherBinding(
        project_id="project", agent_id="chat", origin_turn_id="origin", machine_id="backend"
    )


def _chat_turn(
    store: AppStore,
    operation_id: str,
    *,
    authorized_by: AuthorizedHuman | None = None,
    session_id: str | None = "chat-session",
    status: str = "succeeded",
    kind: str = "node_chat",
    **request: object,
) -> AgentTaskRecord:
    now = store.now()
    store.create_agent_task(
        AgentTaskRecord(
            operation_id=operation_id,
            project_id="project",
            kind=kind,
            status="queued",
            request={
                "chat_id": "chat",
                "node_id": "exp-one" if kind == "node_chat" else None,
                "chat_scope": "node" if kind == "node_chat" else "project",
                "provider": "codex",
                "model": "gpt-5",
                "reasoning": "medium",
                "run_on": "backend",
                "run_truth_scope": ["state"],
                "mode": "work",
                "trigger": "human",
                "patch_kind": "work",
                "message": "Run the job.",
                **request,
            },
            created_at=now,
            updated_at=now,
            status_message="Queued.",
            authorized_by=authorized_by,
        )
    )
    if status == "queued":
        return store.agent_task(operation_id)
    store.mark_agent_task_running(operation_id)
    if session_id is not None:
        store.checkpoint_agent_task(
            operation_id,
            native_session_id=session_id,
            stage_machine_id="",
            stage_root=str(store.path.parent / "chat-stage"),
        )
    if status == "succeeded":
        store.complete_agent_task(operation_id, applied_revision=None, result={})
    return store.agent_task(operation_id)


def _delivery(
    store: AppStore, plain, owners=None, plain_check_in=None, experiment_check_in=None
) -> WatcherDelivery:
    return WatcherDelivery(
        store,
        retry=GraphWatcherRetryRegistry(),
        graph_project_service=lambda *_: None,
        episode_owners=owners or {},
        plain_wake=plain,
        plain_check_in=plain_check_in or (lambda *_: None),
        experiment_check_in=experiment_check_in or (lambda *_: None),
        state_unavailable=lambda _exc: False,
        task_graph_capable=lambda *_: False,
        task_experiment_episode_id=lambda _request: None,
        reconcile_experiment_episode=lambda *_, **__: None,
        reconcile_graph_boundaries=lambda *_, **__: None,
        logger=logging.getLogger("test"),
        launch_wait=lambda: 0,
    )


def _result(state: str, exit_code: int | None, error: str | None = None) -> WatcherCheckResult:
    return WatcherCheckResult(
        state=state, checked_at="2026-08-01T00:01:00+00:00", exit_code=exit_code, error=error
    )


def test_a_watcher_file_is_strict_and_has_exactly_one_definition() -> None:
    check = {"check_command": "squeue -h -j 4471 >/dev/null", "log_path": "/logs/4471.log"}
    parsed = WatcherFile.model_validate(
        {"purpose": "job finishes", "checks": [check | {"cwd": "/work"}]}
    )
    assert parsed.checks[0].cwd == "/work"
    cancellable = WatcherFile.model_validate(
        {
            "purpose": "job finishes",
            "checks": [check | {"cwd": "/work", "cancel_command": "scancel 1"}],
        }
    )
    assert cancellable.checks[0].cancel_command == "scancel 1"
    graph = WatcherFile.model_validate(
        {"purpose": "node resolves", "graph": {"node_id": "blk/waiting", "status_in": ["resolved"]}}
    )
    assert graph.graph is not None and graph.graph.node_id == "blk/waiting"
    for payload in (
        {"purpose": "job finishes"},
        {"purpose": "job finishes", "checks": []},
        {"purpose": "job finishes", "checks": [check | {"cwd": "relative"}]},
        {"purpose": "job finishes", "checks": [check | {"cwd": "/work", "host": "bad"}]},
        {
            "purpose": "job finishes",
            "checks": [check | {"cwd": "/work", "cancel_command": " "}],
        },
        {"purpose": " ", "checks": [check | {"cwd": "/work"}]},
        {
            "purpose": "both",
            "checks": [check | {"cwd": "/work"}],
            "graph": {"node_id": "blk/waiting", "status_in": ["resolved"]},
        },
        {"purpose": "job finishes", "graph": {"node_id": "blk/waiting", "standing": "accepted"}},
    ):
        with pytest.raises(ValidationError):
            WatcherFile.model_validate(payload)


def test_check_runs_from_declared_cwd_and_uses_exit_table(tmp_path) -> None:
    cwd = str(tmp_path)
    common = {"log_path": str(tmp_path / "job.log"), "cwd": cwd}

    complete = run_watcher_check(
        AgentWatchSpec(
            purpose="job finishes", check_command=f'test "$PWD" = {shlex.quote(cwd)}', **common
        )
    )
    active = run_watcher_check(
        AgentWatchSpec(purpose="job finishes", check_command="exit 1", **common)
    )
    error = run_watcher_check(
        AgentWatchSpec(purpose="job finishes", check_command="echo broken >&2; exit 9", **common)
    )

    assert (complete.state, complete.exit_code) == ("complete", 0)
    assert (active.state, active.exit_code) == ("active", 1)
    assert (error.state, error.exit_code) == ("error", 9)


def test_check_has_a_hard_timeout(tmp_path) -> None:
    result = run_watcher_check(
        AgentWatchSpec(
            purpose="job finishes",
            check_command="sleep 1",
            log_path=str(tmp_path / "job.log"),
            cwd=str(tmp_path),
        ),
        timeout=0.01,
    )

    assert result.state == "error"
    assert result.exit_code is None
    assert result.error


def test_remote_check_uses_existing_ssh_login_shell(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr("rcp.watchers.run_check_process", fake_run)

    result = run_watcher_check(
        AgentWatchSpec(
            purpose="job finishes",
            check_command="squeue -h -j 4471",
            log_path="/logs/job",
            cwd="/work/a b",
        ),
        "gpu.example",
    )

    command = seen["command"]
    assert isinstance(command, list)
    assert command[0] == "ssh"
    assert command[-2] == "gpu.example"
    remote_command = shlex.split(command[-1])
    assert remote_command[:2] == ["python3", "-c"]
    assert remote_command[3:] == ["/work/a b", "15", "squeue -h -j 4471"]
    assert seen["kwargs"]["cwd"] is None
    assert result.state == "active"


@pytest.mark.parametrize("remote", [False, True])
def test_timeout_kills_check_children_without_stopping_observed_job(tmp_path, monkeypatch, remote):
    """Runs the exact shipped SSH payload locally; the remote watchdog must clean up
    after the transport client times out.
    """
    if remote:

        def ssh_bridge(_host, command):
            return [
                sys.executable,
                "-c",
                "import subprocess, sys; "
                f"child = subprocess.Popen({shlex.split(command)!r}, start_new_session=True); "
                "sys.exit(child.wait())",
            ]

        monkeypatch.setattr("rcp.watchers.ssh_arguments", ssh_bridge)
    child_pid_path = tmp_path / "check-child.pid"
    child_lock_path = tmp_path / "check-child.lock"
    child_code = (
        "import fcntl, os, time; from pathlib import Path; "
        f"lease = open({str(child_lock_path)!r}, 'w'); "
        "fcntl.flock(lease, fcntl.LOCK_EX); "
        f"Path({str(child_pid_path)!r}).write_text(str(os.getpid())); time.sleep(60)"
    )
    check_command = shlex.join([sys.executable, "-c", child_code]) + " & wait"
    child_pid = None
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as observed:
        try:
            result = run_watcher_check(
                AgentWatchSpec(
                    purpose="job finishes",
                    check_command=check_command,
                    log_path=str(tmp_path / "log"),
                    cwd=str(tmp_path),
                ),
                "fixture-host" if remote else "",
                timeout=2,
            )
            assert result.state == "error"
            child_pid = int(child_pid_path.read_text())

            def child_stopped():
                """Process exit releases the lease before the zombie is reaped."""
                with child_lock_path.open("a") as lease:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return False
                    return True

            wait_until(child_stopped, detail="the timed-out check left its child running")
            assert observed.poll() is None
        finally:
            observed.kill()
            observed.wait()
            if child_pid is None and child_pid_path.exists():
                child_pid = int(child_pid_path.read_text())
            if child_pid is not None:
                with suppress(ProcessLookupError):
                    os.kill(child_pid, signal.SIGKILL)


def test_check_schedule_backs_off_on_errors_and_resets_after_a_healthy_check(store) -> None:
    armed(store, "scheduled")
    check = store.watcher("scheduled").checks[0]
    assert store.due_external_checks(as_of=check.created_at) == []
    assert [item.check_id for item in store.due_external_checks(as_of=check.next_check_at)] == [
        "scheduled"
    ]

    checked_at = "2026-08-01T00:00:00+00:00"
    for error_count, minutes in enumerate((2, 4, 8, 15, 30, 30), start=1):
        store.record_watcher_check(
            "scheduled", status="degraded", exit_code=255, error="ssh down", checked_at=checked_at
        )
        check = store.watcher("scheduled").checks[0]
        assert check.consecutive_error_count == error_count
        delay = datetime.fromisoformat(check.next_check_at) - datetime.fromisoformat(checked_at)
        assert minutes * 60 * 0.9 <= delay.total_seconds() <= minutes * 60 * 1.1
        checked_at = check.next_check_at
    early = (datetime.fromisoformat(checked_at) - timedelta(seconds=1)).isoformat()
    assert AppStore(store.path).due_external_checks(as_of=early) == []

    store.record_watcher_check(
        "scheduled", status="active", exit_code=1, error=None, checked_at=checked_at
    )
    healthy = store.watcher("scheduled").checks[0]
    assert healthy.consecutive_error_count == 0
    assert healthy.last_error is None
    assert healthy.next_check_at == watcher_next_check_at("scheduled", checked_at, 0)


def test_poll_records_each_check_then_hands_off_to_delivery_once(store) -> None:
    armed(store, "bad")
    armed(store, "done")
    handed_off: list[list[str]] = []

    def first(spec: WatchSpec, _host: str, _timeout: float) -> WatcherCheckResult:
        if spec.log_path.endswith("bad.log"):
            return _result("error", 255, "ssh unavailable")
        return _result("complete", 0)

    def hand_off() -> None:
        handed_off.append([item.watcher_id for item in store.ready_watchers()])
        raise RuntimeError("a failed delivery pass never breaks polling")

    poller = WatcherPoller(
        store, check_runner=first, on_poll_completed=hand_off, clock=lambda: "9999-01-01"
    )
    poller.poll_once()

    assert handed_off == [["done"]]
    bad = store.watcher("bad")
    assert bad.state == "check_failing"
    assert bad.checks[0].last_error == "ssh unavailable"
    assert store.watcher("done").state == "fired"

    poller.check_runner = lambda *_: _result("active", 1)
    poller.poll_once()

    assert store.watcher("bad").state == "watching"
    assert store.watcher("bad").checks[0].last_error is None
    assert [item.check_id for item in store.due_external_checks(as_of="9999-01-01")] == ["bad"]


def test_an_unobservable_check_still_wakes_its_agent(store) -> None:
    armed(store, "lost")
    for _ in range(WATCHER_GROUP_DIAGNOSTIC_ERROR_COUNT - 1):
        store.record_watcher_check("lost", status="degraded", exit_code=255, error="ssh down")
    assert store.ready_watchers() == []

    store.record_watcher_check("lost", status="degraded", exit_code=255, error="ssh down")

    (ready,) = store.ready_watchers()
    assert ready.watcher_id == "lost"
    assert ready.checks[0].unobservable


def test_initial_error_arms_none_then_corrected_folder_persists_atomically(store) -> None:
    _chat_turn(store, "origin")
    files = {
        f"{name}.json": WatcherFile.model_validate(
            {
                "purpose": "job finishes",
                "checks": [{"check_command": name, "log_path": f"/tmp/{name}.log", "cwd": "/tmp"}],
            }
        ).model_dump_json()
        for name in ("one", "two")
    }

    def one_bad(spec: WatchSpec, _host: str, _timeout: float) -> WatcherCheckResult:
        return (
            _result("error", 2, "exit 2") if spec.check_command == "two" else _result("active", 1)
        )

    with pytest.raises(WatcherInitialCheckError):
        reconcile_watcher_files(store, _binding(), {}, files, check_runner=one_bad)
    assert store.agent_watchers("chat") == []

    def corrected(spec: WatchSpec, _host: str, _timeout: float) -> WatcherCheckResult:
        return _result("complete", 0) if spec.check_command == "two" else _result("active", 1)

    records = reconcile_watcher_files(store, _binding(), {}, files, check_runner=corrected)

    assert {record.name: record.state for record in records} == {
        "one": "watching",
        "two": "fired",
    }
    assert {record.watcher_id for record in AppStore(store.path).agent_watchers("chat")} == {
        record.watcher_id for record in records
    }


def test_plain_delivery_is_authorized_by_the_arming_turns_human(store) -> None:
    human = fabricated_authorizer("Researcher")
    _chat_turn(store, "origin", authorized_by=human)
    armed(store, "done", completed=True)
    calls = []

    _delivery(store, lambda *args: calls.append(args)).deliver_ready_watchers(source="test")

    ((agent_id, ready, authorized_by, fence),) = calls
    assert (agent_id, [item.watcher_id for item in ready], authorized_by, fence) == (
        "chat",
        ["done"],
        human,
        None,
    )


@pytest.mark.parametrize("case", ["missing", "unattributed"])
def test_unprovable_authorizer_closes_delivery_without_a_wake(store, case) -> None:
    if case == "unattributed":
        _chat_turn(store, "origin")
    armed(store, "done", completed=True)
    calls = []

    _delivery(store, lambda *args: calls.append(args)).deliver_ready_watchers(source="test")

    assert calls == []
    assert store.ready_watchers() == []
    closed = store.agent_watchers("chat")
    assert closed and all(item.delivery_closed_at and item.cancel_reason for item in closed)


def test_thread_closure_cancels_its_watchers_and_refuses_later_wakes(store) -> None:
    human = fabricated_authorizer("Researcher")
    _chat_turn(store, "origin", authorized_by=human)
    armed(store, "live")
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO agent_threads(thread_id,user_id,kind,project_id,created_at) "
            "VALUES('chat','member','project','project',?)",
            (store.now(),),
        )
    store.close_agent_thread("chat", reason="access_lost")
    assert store.watcher("live").cancelled_by == "rcp"

    armed(store, "late", completed=True)
    calls = []
    _delivery(store, lambda *args: calls.append(args)).deliver_ready_watchers(source="test")

    assert calls == []
    assert store.watcher("late").state == "cancelled"
    assert store.agent_watchers("chat", open_only=True) == []


def _task_count(store: AppStore) -> int:
    with store.connection() as connection:
        return connection.execute("SELECT COUNT(*) FROM graph_runs").fetchone()[0]


def _plain_tasks(store: AppStore) -> BackgroundAgentTasks:
    tasks = BackgroundAgentTasks(store, None)
    tasks.admit_provider_task = lambda *_args, **_kwargs: None
    fake_launch_admitted(pytest.MonkeyPatch(), tasks)
    return tasks


@pytest.mark.parametrize("kind", ["node_chat", "project_chat", "space_chat"])
def test_plain_wake_continues_the_newest_turn_and_claims_its_watchers_once(store, kind) -> None:
    human = fabricated_authorizer("Researcher")
    _chat_turn(store, "origin", kind=kind, authorized_by=human, session_id="old-session")
    newest = _chat_turn(
        store,
        "newest",
        kind=kind,
        authorized_by=human,
        session_id="new-session",
        provider="claude",
        model="m",
        sent_comments={"message": "Why?", "quotes": []},
    )
    watcher = armed(store, "done", completed=True)
    tasks = _plain_tasks(store)

    wake = start_plain_watcher_wake(tasks, "chat", [watcher], human)

    assert wake is not None and wake.status == "queued"
    assert (wake.request["provider"], wake.request["model"]) == ("claude", "m")
    assert wake.request.get("sent_comments") is None
    assert wake.kind == kind
    assert wake.request["trigger"] == "watcher"
    assert wake.request["watcher_ids"] == ["done"]
    assert wake.authorized_by == human
    assert wake.native_session_id == newest.native_session_id
    assert store.agent_task_continuation_cause(wake.operation_id) == "watcher_wake"
    assert store.watcher("done").wake_turn_id == wake.operation_id
    assert start_plain_watcher_wake(tasks, "chat", [watcher], human) is None


def test_plain_wake_skips_a_newer_experiment_turn_in_the_same_chat(store) -> None:
    human = fabricated_authorizer("Researcher")
    origin = _chat_turn(store, "origin", authorized_by=human)
    _chat_turn(store, "episode-turn", authorized_by=human, session_id=None)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,"
            "'$.control_episode_id','episode','$.patch_kind','experiment_loop') "
            "WHERE operation_id='episode-turn'"
        )
    watcher = armed(store, "done", completed=True)

    wake = start_plain_watcher_wake(_plain_tasks(store), "chat", [watcher], human)

    assert wake is not None and wake.status == "queued"
    assert wake.request.get("control_episode_id") is None
    assert wake.native_session_id == origin.native_session_id


@pytest.mark.parametrize("blocker", ["live_turn", "shutdown"])
def test_plain_wake_waits_without_claiming(store, blocker) -> None:
    human = fabricated_authorizer("Researcher")
    _chat_turn(store, "origin", authorized_by=human)
    watcher = armed(store, "done", completed=True)
    tasks = _plain_tasks(store)
    if blocker == "live_turn":
        _chat_turn(store, "live", authorized_by=human, status="running")
    else:
        tasks.shutdown()
    before = _task_count(store)

    assert start_plain_watcher_wake(tasks, "chat", [watcher], human) is None

    assert _task_count(store) == before
    assert [item.watcher_id for item in store.ready_watchers()] == ["done"]


def _episode_and_member_watchers(store: AppStore) -> AuthorizedHuman:
    human = fabricated_authorizer("Researcher")
    _chat_turn(store, "episode-turn", authorized_by=human)
    _chat_turn(store, "member-turn", authorized_by=human)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET episode_id = 'episode' WHERE operation_id = 'episode-turn'"
        )
    armed(store, "episode-armed", origin_turn_id="episode-turn", completed=True)
    armed(store, "member-armed", origin_turn_id="member-turn", completed=True)
    return human


def test_only_an_episode_turns_watchers_wake_through_its_live_owner(store, monkeypatch) -> None:
    human = _episode_and_member_watchers(store)
    episode = SimpleNamespace(mode="experiment_loop")
    monkeypatch.setattr(store, "live_experiment_episode_for_chat", lambda *_: episode)
    monkeypatch.setattr(storage_watchers, "_owner_standing", lambda *_: ("live", ""))
    owned, plain = [], []

    _delivery(
        store,
        lambda *args: plain.append(args),
        owners={"experiment_loop": lambda *args: owned.append(args)},
    ).deliver_ready_watchers(source="test")

    assert [(agent, found, [w.watcher_id for w in ready]) for agent, found, ready, _ in owned] == [
        ("chat", episode, ["episode-armed"])
    ]
    assert [(agent, [w.watcher_id for w in ready], by) for agent, ready, by, _ in plain] == [
        ("chat", ["member-armed"], human)
    ]


def test_an_ended_runs_watchers_cancel_visibly_and_member_watchers_wake_plainly(
    store,
) -> None:
    human = _episode_and_member_watchers(store)
    plain = []

    store.settle_run_watchers()
    _delivery(store, lambda *args: plain.append(args)).deliver_ready_watchers(source="test")

    assert [(agent, [w.watcher_id for w in ready], by) for agent, ready, by, _ in plain] == [
        ("chat", ["member-armed"], human)
    ]
    closed = store.watcher("episode-armed")
    assert not closed.open and closed.wake_turn_id is None
    assert closed.cancelled_by == "rcp" and closed.cancel_reason
    assert [item.watcher_id for item in store.ready_watchers()] == ["member-armed"]


def _wake_into(store: AppStore, wakes: list[str]) -> WatcherDelivery:
    tasks = _plain_tasks(store)

    def plain(agent_id, ready, authorized_by, fence) -> None:
        wake = start_plain_watcher_wake(tasks, agent_id, ready, authorized_by, fence)
        if wake is not None:
            wakes.append(wake.operation_id)

    return _delivery(store, plain)


def _later(store: AppStore, monkeypatch, seconds: int) -> None:
    later = (datetime.fromisoformat(store.now()) + timedelta(seconds=seconds)).isoformat()
    monkeypatch.setattr(store, "now", lambda: later)


def test_an_expired_watcher_wakes_its_agent_with_the_reason_then_stops_blocking_archive(
    store, monkeypatch
) -> None:
    _chat_turn(store, "origin", authorized_by=fabricated_authorizer("Researcher"))
    armed(store, "slow")
    with pytest.raises(AgentTaskAdmissionConflict):
        store.set_chat_archived("project", "chat", "member", archived=True)
    wakes: list[str] = []
    delivery = _wake_into(store, wakes)
    poller = WatcherPoller(
        store,
        check_runner=lambda *_: _result("active", 1),
        on_poll_completed=lambda: delivery.deliver_ready_watchers(source="test"),
    )

    _later(store, monkeypatch, WATCHER_MAX_WAIT_SECONDS - 60)
    poller.poll_once()
    assert wakes == []

    _later(store, monkeypatch, 120)
    poller.poll_once()

    (wake,) = wakes
    (check,) = store.watcher("slow").checks
    assert check.last_error and check.last_error in store.agent_task(wake).request["message"]
    assert store.watcher("slow").state == "finished"
    store.mark_agent_task_running(wake)
    store.complete_agent_task(wake, applied_revision=None, result={})
    store.set_chat_archived("project", "chat", "member", archived=True)


def test_a_stall_sweep_with_nothing_due_takes_no_write_lock(store, monkeypatch) -> None:
    _chat_turn(store, "origin", authorized_by=fabricated_authorizer("Researcher"))
    armed(store, "slow")
    statements: list[str] = []
    monkeypatch.setattr(store, "connection", traced_connection(store.connection, statements.append))
    store.end_stalled_watchers()
    assert "BEGIN IMMEDIATE" not in statements
    _later(store, monkeypatch, WATCHER_MAX_WAIT_SECONDS + 60)
    store.end_stalled_watchers()
    assert "BEGIN IMMEDIATE" in statements
    (check,) = store.watcher("slow").checks
    assert check.last_error


def test_a_check_failing_for_the_error_streak_wakes_its_group_with_the_error(store) -> None:
    _chat_turn(store, "origin", authorized_by=fabricated_authorizer("Researcher"))
    watcher = armed(store, "pair")
    healthy = watcher.checks[0].model_copy(update={"check_id": "healthy", "log_path": "/tmp/b"})
    with store.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        store.revise_watcher(
            connection,
            "pair",
            purpose=watcher.purpose,
            expected_hours=None,
            check_in_at=[],
            removed_check_ids=[],
            new_checks=[healthy],
            at=store.now(),
        )
    started = datetime.fromisoformat(store.now())
    checked_at = started

    def fail_for(hours: int) -> None:
        nonlocal checked_at
        while checked_at - started < timedelta(hours=hours):
            at = checked_at.isoformat()
            store.record_watcher_check(
                "pair", status="degraded", exit_code=255, error="disk quota", checked_at=at
            )
            store.record_watcher_check(
                "healthy", status="active", exit_code=1, error=None, checked_at=at
            )
            (failing,) = [c for c in store.watcher("pair").checks if c.check_id == "pair"]
            checked_at = datetime.fromisoformat(failing.next_check_at)
        store.end_stalled_watchers()

    fail_for(12)
    assert store.ready_watchers() == []
    fail_for(WATCHER_ERROR_STREAK_WAKE_SECONDS // 3600 + 4)
    wakes: list[str] = []

    _wake_into(store, wakes).deliver_ready_watchers(source="test")

    (wake,) = wakes
    assert "disk quota" in store.agent_task(wake).request["message"]
    assert store.watcher("pair").state == "finished"


def test_removing_every_check_cancels_the_watcher_instead_of_leaving_it_empty(store) -> None:
    watcher = armed(store, "pair")
    second = watcher.checks[0].model_copy(update={"check_id": "pair-second", "log_path": "/tmp/b"})
    with store.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        store.revise_watcher(
            connection,
            "pair",
            purpose=watcher.purpose,
            expected_hours=None,
            check_in_at=[],
            removed_check_ids=[],
            new_checks=[second],
            at=store.now(),
        )
    for check_id in ("pair", "pair-second"):
        with store.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            store.revise_watcher(
                connection,
                "pair",
                purpose=watcher.purpose,
                expected_hours=None,
                check_in_at=[],
                removed_check_ids=[check_id],
                new_checks=[],
                at=store.now(),
            )

    stopped = store.watcher("pair")
    assert stopped.state == "cancelled" and stopped.cancelled_by == "agent"
    assert store.agent_watchers("chat", open_only=True) == []


def test_two_members_watchers_on_one_shared_chat_each_wake_in_turn(store) -> None:
    first_member = fabricated_authorizer("One")
    second_member = fabricated_authorizer("Two")
    _chat_turn(store, "origin", authorized_by=first_member)
    _chat_turn(store, "other", authorized_by=second_member)
    armed(store, "first", completed=True)
    armed(store, "second", origin_turn_id="other", completed=True)
    renamed = first_member.model_copy(update={"display_name": "One, renamed"})
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET authorized_display_name = ? WHERE operation_id = 'origin'",
            (renamed.display_name,),
        )
    _chat_turn(store, "third", authorized_by=first_member)
    armed(store, "third-watch", origin_turn_id="third", completed=True)
    calls: list[tuple[list[str], str]] = []

    def plain(agent_id, ready, authorized_by, _fence) -> None:
        ids = [item.watcher_id for item in ready]
        calls.append((ids, authorized_by.user_id))
        with store.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            store.claim_watcher_wake(connection, agent_id, ids, f"wake-{len(calls)}")

    delivery = _delivery(store, plain)
    delivery.deliver_ready_watchers(source="test")
    assert calls == [(["first", "third-watch"], first_member.user_id)]
    assert [item.watcher_id for item in store.ready_watchers()] == ["second"]

    delivery.deliver_ready_watchers(source="test")
    assert calls[1] == (["second"], second_member.user_id)
    assert store.ready_watchers() == []


def test_a_due_check_in_wakes_once_keeps_the_watcher_open_then_completion_closes_it(
    store, monkeypatch
) -> None:
    human = fabricated_authorizer("Researcher")
    origin = _chat_turn(store, "origin", authorized_by=human)
    armed(store, "train", expected_hours=10, check_in_at=(10, 20, 50))
    tasks = _plain_tasks(store)
    check_ins: list[AgentTaskRecord] = []

    def plain_check_in(agent_id, due, authorized_by):
        wake = start_plain_watcher_wake(tasks, agent_id, due, authorized_by, check_in=True)
        if wake is not None:
            check_ins.append(wake)

    delivery = _delivery(store, lambda *_: None, plain_check_in=plain_check_in)
    delivery.deliver_check_ins()
    assert check_ins == []

    _later(store, monkeypatch, 3 * 3600)
    delivery.deliver_check_ins()
    delivery.deliver_check_ins()

    (wake,) = check_ins
    assert wake.request["check_in_watcher_ids"] == ["train"]
    assert wake.request["watcher_ids"] == []
    assert wake.native_session_id == origin.native_session_id
    watcher = store.watcher("train")
    assert watcher.open and watcher.checked_in_through == 20
    (view,) = watcher_check_views(store, [watcher])
    assert (view["expected_hours"], view["check_in_at"], view["checked_in_through"]) == (
        10,
        [10, 20, 50],
        20,
    )
    store.mark_agent_task_running(wake.operation_id)
    store.complete_agent_task(wake.operation_id, applied_revision=None, result={})
    delivery.deliver_check_ins()
    assert len(check_ins) == 1

    store.record_watcher_check("train", status="completed", exit_code=0, error=None)
    _later(store, monkeypatch, 3 * 3600)
    delivery.deliver_check_ins()
    assert len(check_ins) == 1
    wakes: list[str] = []
    _wake_into(store, wakes).deliver_ready_watchers(source="test")
    (completion,) = wakes
    assert store.watcher("train").wake_turn_id == completion


def test_wake_prompts_keep_the_list_lines_the_chat_reads(store):
    """web/tests/agentThreads.test.mjs reads the same fixture."""
    lines = json.loads(
        (Path(__file__).parent / "fixtures" / "watcher_wake_lines.json").read_text(encoding="utf-8")
    )

    def named(name: str, purpose: str, log: str, **check: object) -> WatcherRecord:
        watcher = armed(store, name, expected_hours=4, check_in_at=(50, 90))
        checks = [watcher.checks[0].model_copy(update={"log_path": log, **check})]
        return watcher.model_copy(update={"purpose": purpose, "checks": checks})

    def listed(message: str) -> list[str]:
        return [line for line in message.splitlines() if line.lstrip().startswith("- ")]

    ready = [
        named(
            "score-shards",
            "Score 2 of 3 shards: report recovery. See scratch/notes.md.",
            "/scratch/run/score-0.log",
            completed_at=store.now(),
        ),
        named(
            "eval-host",
            "Evaluation finishes",
            "/scratch/run/eval.log",
            last_error="SSH exited 255",
        ),
    ]
    assert listed(watcher_wake_message(ready)) == lines["ready"]
    due = named("train-long", "Train the long run", "/scratch/run/train.log")
    halfway = (datetime.fromisoformat(due.created_at) + timedelta(hours=2)).isoformat()
    assert listed(watcher_check_in_message([due], halfway)) == lines["check_in"]
