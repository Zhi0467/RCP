"""A Work turn resumes the Experiment that paused for its human, once the turn ends."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from rcp.agents import AgentProcessControl
from rcp.agents.command_mailbox import CommandTurnIdentity
from rcp.agents.command_protocol import (
    EpisodeCommandRequest,
    EpisodeControlArguments,
    WorkEpisodeControlArguments,
)
from rcp.agents.staged_command_client import EPISODE_OVERRIDE_BLOCKERS
from rcp.background import AgentTaskExecution
from rcp.core.models import Patch
from rcp.runs.episode_mailbox import reconcile_settled_chat_mail
from rcp.runs.experiment_admission import CONTINUATION_BLOCKED
from rcp.runs.questions import work_command_handler
from rcp.runs.work_episode_controls import OVERRIDE_NEEDS_MEMBER_TURN
from rcp.runs.work_experiment_commands import start_scheduled_experiment_resumes
from rcp.service import RunRequest, resolve_dispatch_authority
from rcp.storage import AgentTaskRecord
from rcp.storage.models import EpisodeEnding
from rcp.transport.workspace_mailbox import RunStageMailbox

from .helpers import append_fixture_patch, create_named_app, wait_for_task, wait_until
from .lifecycles.episode import BLOCKER_ID, open_gate_patch
from .test_episode_continuation import _session_resuming_stream
from .test_experiment_stop import EXPERIMENT_ID, _Loop

WORK_TURN = "work-reply"


def _resume(episode_id: str, key: str, *, override: bool = False) -> EpisodeCommandRequest:
    return EpisodeCommandRequest(
        mailbox_id="a" * 32,
        request_id=uuid.uuid4().hex,
        credential="b" * 64,
        verb="episode",
        idempotency_key=key,
        arguments=EpisodeControlArguments(
            action="resume", episode_id=episode_id, override_blockers=override
        ),
    )


def _paused_loop(manifest, tmp_path: Path, *gates: Patch):
    return _ended_loop(manifest, tmp_path, "human_pause", *gates)


def _ended_loop(manifest, tmp_path: Path, ending: EpisodeEnding, *gates: Patch):
    loop, tasks, stage, seen = _live_loop(manifest, tmp_path, "succeeded", *gates)
    loop.settle_exhausted_ending(ending=ending)
    return loop, tasks, stage, seen


def _live_loop(manifest, tmp_path: Path, status: str, *gates: Patch):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app, invocation_ceiling=3)
    for gate in gates:
        append_fixture_patch(loop.service, gate)
    loop.start_episode(status="running")
    loop.store.checkpoint_agent_task(
        "loop-root",
        native_session_id="native-session-abc",
        stage_machine_id="backend",
        stage_root=str(tmp_path / "loop-stage"),
    )
    if status == "failed":
        loop.store.fail_agent_task("loop-root", "The provider stopped.")
    elif status == "paused":
        loop.store.pause_agent_task("loop-root")
    else:
        loop.store.complete_agent_task("loop-root", applied_revision=None, result={"messages": []})
    stage = tmp_path / "loop-stage"
    loop.bind_session(stage, native_session_id="native-session-abc")
    tasks = app.state.background_tasks
    seen: list[tuple[str | None, str | None]] = []
    tasks.stream = _session_resuming_stream(
        kind="node_chat", session_id="native-session-abc", stage_root=str(stage), seen=seen
    )
    return loop, tasks, stage, seen


def _work_turn(
    loop: _Loop,
    tasks,
    operation_id: str,
    chat_id: str | None = None,
    session_id: str | None = "native-session-abc",
    trigger: str = "human",
    mailbox: RunStageMailbox | None = None,
):
    store = tasks.store
    now = store.now()
    turn = RunRequest(
        provider="codex",
        run_on="backend",
        run_truth_scope=["repo-a"],
        chat_scope="node",
        node_id=EXPERIMENT_ID,
        chat_id=chat_id or loop.chat_id,
        session_id=session_id,
        message="Signed in again; carry on.",
        mode="work",
        trigger=trigger,
    )
    store.create_agent_task(
        AgentTaskRecord(
            operation_id=operation_id,
            project_id=loop.project_id,
            kind="node_chat",
            status="running",
            request=turn.model_dump(mode="json"),
            created_at=now,
            updated_at=now,
            status_message="Working.",
            stage_machine_id="backend",
            authorized_by=loop.authorizer,
            dispatch_authority=resolve_dispatch_authority("node_chat", turn),
        )
    )
    execution = AgentTaskExecution(
        operation_id=operation_id,
        store=store,
        control=AgentProcessControl(),
        experiment_card_raiser=tasks.experiment_card_raiser,
        episode_controls=tasks.episode_controls,
    )
    handler = work_command_handler(execution, None, mailbox=mailbox)
    assert "episode" in handler.allowed_verbs
    identity = CommandTurnIdentity(
        episode_id=None, task_id=operation_id, turn_id="turn", authority="broker"
    )
    return lambda command: handler(command, identity)


def test_work_reply_resumes_a_paused_experiment_with_its_unused_turns(
    manifest, tmp_path: Path
) -> None:
    loop, tasks, stage, seen = _paused_loop(manifest, tmp_path)
    store = tasks.store

    elsewhere = _work_turn(loop, tasks, "work-elsewhere", chat_id="another-chat", session_id=None)
    assert elsewhere(_resume(loop.episode_id, "resume")).result == {
        "code": "episode_not_started_here"
    }
    store.fail_agent_task("work-elsewhere", "Refused.")
    failed = _work_turn(loop, tasks, "work-failed")
    assert failed(_resume(loop.episode_id, "resume")).status == "ok"
    store.fail_agent_task("work-failed", "The provider stopped.")
    start_scheduled_experiment_resumes(store, "work-failed", tasks.experiment_resumer)
    assert store.episode_continuation(loop.episode_id) is None

    reply = _work_turn(loop, tasks, WORK_TURN)
    assert reply(_resume("no-such-episode", "missing")).status == "invalid"
    scheduled = reply(_resume(loop.episode_id, "resume"))
    assert scheduled.status == "ok", scheduled.message
    assert (scheduled.result["disposition"], scheduled.result["turns"]) == ("scheduled", 2)
    assert store.episode_continuation(loop.episode_id) is None

    store.complete_agent_task(WORK_TURN, applied_revision=None, result={"messages": []})
    start_scheduled_experiment_resumes(store, WORK_TURN, tasks.experiment_resumer)
    continuation = store.episode_continuation(loop.episode_id)
    assert continuation is not None
    assert continuation.invocation_ceiling == 2
    assert continuation.authorized_by == loop.authorizer
    root = wait_for_task(store, continuation.root_operation_id or "", expect="succeeded")
    assert root.native_session_id == "native-session-abc"
    assert seen == [("native-session-abc", str(stage))]

    start_scheduled_experiment_resumes(store, WORK_TURN, tasks.experiment_resumer)
    assert store.episode_continuation(loop.episode_id) == store.episode(continuation.episode_id)
    loops = [
        item.episode_id
        for item in store.episodes(loop.project_id, limit=None)
        if item.mode == "experiment_loop"
    ]
    assert sorted(loops) == sorted([loop.episode_id, continuation.episode_id])

    first = loop.episode_id
    loop.episode_id = continuation.episode_id
    loop.bind_session(stage, operation_id=continuation.root_operation_id or "")
    loop.settle_exhausted_ending(
        ending="human_pause", concluding_operation_id=continuation.root_operation_id or ""
    )
    again = _work_turn(loop, tasks, "work-again", session_id=None)(_resume(first, "resume-again"))
    assert again.status == "ok", again.message
    assert again.result["episode_id"] == continuation.episode_id


def test_an_open_blocker_refuses_the_resume_unless_the_command_overrides_it(
    manifest, tmp_path: Path
) -> None:
    loop, tasks, _stage, _seen = _paused_loop(manifest, tmp_path, open_gate_patch(blocker=True))
    store = tasks.store
    reply = _work_turn(loop, tasks, WORK_TURN)

    refused = reply(_resume(loop.episode_id, "plain"))
    assert refused.status == "invalid"
    assert refused.result == {"code": CONTINUATION_BLOCKED}
    assert EPISODE_OVERRIDE_BLOCKERS[1] in (refused.message or "")

    scheduled = reply(_resume(loop.episode_id, "override", override=True))
    assert scheduled.status == "ok", scheduled.message
    store.complete_agent_task(WORK_TURN, applied_revision=None, result={"messages": []})
    start_scheduled_experiment_resumes(store, WORK_TURN, tasks.experiment_resumer)

    continuation = store.episode_continuation(loop.episode_id)
    assert continuation is not None
    root = wait_for_task(store, continuation.root_operation_id or "", expect="succeeded")
    request = RunRequest.model_validate(root.request)
    assert request.control_overridden_blocker_ids == [BLOCKER_ID]
    assert BLOCKER_ID in request.message
    runtime = store.experiment_loop_runtime(
        loop.project_id, EXPERIMENT_ID, graph_target=continuation.graph_target
    )
    assert runtime.overridden_blocker_ids == [BLOCKER_ID]


def test_only_a_turn_the_member_started_may_override_blockers(manifest, tmp_path: Path) -> None:
    loop, tasks, _stage, _seen = _paused_loop(manifest, tmp_path, open_gate_patch(blocker=True))
    woken = _work_turn(loop, tasks, "work-woken", trigger="watcher")

    refused = woken(_resume(loop.episode_id, "override", override=True))
    assert refused.status == "invalid"
    assert refused.result == {"code": OVERRIDE_NEEDS_MEMBER_TURN}
    plain = woken(_resume(loop.episode_id, "plain"))
    assert plain.result == {"code": CONTINUATION_BLOCKED}
    assert EPISODE_OVERRIDE_BLOCKERS[1] not in (plain.message or "")


def test_a_blocker_added_after_the_override_refuses_the_resume_at_settlement(
    manifest, tmp_path: Path
) -> None:
    loop, tasks, _stage, _seen = _paused_loop(manifest, tmp_path, open_gate_patch(blocker=True))
    store = tasks.store

    scheduled = _work_turn(loop, tasks, WORK_TURN)(_resume(loop.episode_id, "o", override=True))
    assert scheduled.status == "ok", scheduled.message
    append_fixture_patch(loop.service, open_gate_patch(blocker=True, blocker_id="blk/new"))
    store.complete_agent_task(WORK_TURN, applied_revision=None, result={"messages": []})
    start_scheduled_experiment_resumes(store, WORK_TURN, tasks.experiment_resumer)

    assert store.episode_continuation(loop.episode_id) is None


def test_an_undecided_decision_refuses_the_resume_even_with_the_override(
    manifest, tmp_path: Path
) -> None:
    loop, tasks, _stage, _seen = _paused_loop(
        manifest, tmp_path, open_gate_patch(blocker=True, decision=True)
    )
    store = tasks.store

    refused = _work_turn(loop, tasks, WORK_TURN)(_resume(loop.episode_id, "resume", override=True))

    assert refused.status == "invalid"
    assert refused.result == {"code": "episode_not_resumable"}
    store.complete_agent_task(WORK_TURN, applied_revision=None, result={"messages": []})
    start_scheduled_experiment_resumes(store, WORK_TURN, tasks.experiment_resumer)
    assert store.episode_continuation(loop.episode_id) is None


def _command(key: str, action: str, episode_id: str, **fields) -> EpisodeCommandRequest:
    return EpisodeCommandRequest(
        mailbox_id="a" * 32,
        request_id=uuid.uuid4().hex,
        credential="b" * 64,
        verb="episode",
        idempotency_key=key,
        arguments=WorkEpisodeControlArguments(action=action, episode_id=episode_id, **fields),
    )


def _land(tasks, operation_id: str = WORK_TURN) -> None:
    tasks.store.complete_agent_task(operation_id, applied_revision=None, result={"messages": []})
    tasks.restart_scheduled_episodes(operation_id)


def _status_patch(status: str) -> Patch:
    return Patch(
        kind="refresh",
        author="agent",
        summary="Changed the Experiment's status.",
        run_truth_scope=["repo-a"],
        repositories_read=["repo-a"],
        ops=[
            {"op": "update_nodes", "nodes": [{"id": EXPERIMENT_ID, "changes": {"status": status}}]}
        ],
    )


@pytest.mark.parametrize("ending", ["exhausted", "completed", "failed", "human_pause"])
@pytest.mark.parametrize("trigger", ["human", "watcher"])
def test_a_chat_adds_turns_to_its_own_ended_experiment_when_its_turn_ends(
    manifest, tmp_path: Path, ending, trigger
) -> None:
    loop, tasks, stage, seen = _ended_loop(manifest, tmp_path, ending)
    store = tasks.store
    reply = _work_turn(loop, tasks, WORK_TURN, trigger=trigger)

    scheduled = reply(_command("more", "add_turns", loop.episode_id, invocation_limit=20))

    assert scheduled.status == "ok", scheduled.message
    assert (scheduled.result["disposition"], scheduled.result["turns"]) == ("scheduled", 20)
    assert store.episode_continuation(loop.episode_id) is None
    _land(tasks)
    continuation = store.episode_continuation(loop.episode_id)
    assert continuation is not None and continuation.invocation_ceiling == 20
    root = wait_for_task(store, continuation.root_operation_id or "", expect="succeeded")
    assert root.request["chat_id"] == loop.chat_id
    assert seen == [("native-session-abc", str(stage))]


@pytest.mark.parametrize("reopens", [True, False])
def test_a_turn_reopens_and_restarts_its_completed_experiment(
    manifest, tmp_path: Path, reopens
) -> None:
    loop, tasks, _stage, _seen = _ended_loop(manifest, tmp_path, "completed")
    store = tasks.store
    append_fixture_patch(loop.service, _status_patch("completed"))
    reply = _work_turn(loop, tasks, WORK_TURN)

    scheduled = reply(_command("more", "add_turns", loop.episode_id, invocation_limit=2))

    assert scheduled.status == "ok", scheduled.message
    assert scheduled.result["patch_must_reopen"] == EXPERIMENT_ID
    if reopens:
        append_fixture_patch(loop.service, _status_patch("running"))
    _land(tasks)
    continuation = store.episode_continuation(loop.episode_id)
    assert (continuation is not None) is reopens
    assert store.pending_episode_restart_tasks() == []
    if continuation is not None:
        wait_for_task(store, continuation.root_operation_id or "", expect="succeeded")


def test_a_restart_waits_while_another_task_holds_the_session(manifest, tmp_path: Path) -> None:
    loop, tasks, _stage, seen = _ended_loop(manifest, tmp_path, "exhausted")
    store = tasks.store
    reply = _work_turn(loop, tasks, WORK_TURN)
    assert reply(_command("more", "add_turns", loop.episode_id, invocation_limit=2)).status == "ok"
    store.complete_agent_task(WORK_TURN, applied_revision=None, result={"messages": []})
    _work_turn(loop, tasks, "work-next")

    tasks.restart_scheduled_episodes(WORK_TURN)

    assert store.episode_continuation(loop.episode_id) is None and seen == []
    assert [task.operation_id for task in store.pending_episode_restart_tasks()] == [WORK_TURN]
    store.complete_agent_task("work-next", applied_revision=None, result={"messages": []})
    tasks.restart_pending_episodes()
    continuation = store.episode_continuation(loop.episode_id)
    assert continuation is not None
    wait_for_task(store, continuation.root_operation_id or "", expect="succeeded")
    assert store.pending_episode_restart_tasks() == []


def test_the_last_restart_of_a_turn_wins_and_carries_its_note(manifest, tmp_path: Path) -> None:
    loop, tasks, _stage, _seen = _ended_loop(manifest, tmp_path, "exhausted")
    store = tasks.store
    (tmp_path / "note.md").write_text("Use the broad dataset.", encoding="utf-8")
    reply = _work_turn(loop, tasks, WORK_TURN, mailbox=RunStageMailbox(tmp_path, None))
    assert reply(_command("a", "add_turns", loop.episode_id, invocation_limit=2)).status == "ok"
    second = _command("b", "add_turns", loop.episode_id, invocation_limit=5, body_file="note.md")
    assert reply(second).status == "ok"

    _land(tasks)

    continuation = store.episode_continuation(loop.episode_id)
    assert continuation is not None and continuation.invocation_ceiling == 5
    root = wait_for_task(store, continuation.root_operation_id or "", expect="succeeded")
    assert root.request["message"].endswith("Use the broad dataset.")
    assert store.pending_episode_restart_tasks() == []


@pytest.mark.parametrize(("status", "action"), [("failed", "retry"), ("paused", "resume")])
def test_a_chat_restarts_the_stopped_turn_of_its_own_live_experiment(
    manifest, tmp_path: Path, status, action
) -> None:
    loop, tasks, stage, seen = _live_loop(manifest, tmp_path, status)
    store = tasks.store
    reply = _work_turn(loop, tasks, WORK_TURN)

    request = (
        _resume(loop.episode_id, "again")
        if action == "resume"
        else _command("again", "retry", loop.episode_id)
    )
    scheduled = reply(request)

    assert scheduled.status == "ok", scheduled.message
    assert scheduled.result["disposition"] == "scheduled"
    assert seen == []
    _land(tasks)
    wait_until(lambda: len(seen) == 1)
    assert store.pending_episode_restart_tasks() == []


def test_mail_to_a_chats_own_idle_experiment_wakes_it_when_the_turn_ends(
    manifest, tmp_path: Path
) -> None:
    loop, tasks, _stage, seen = _live_loop(manifest, tmp_path, "succeeded")
    store = tasks.store
    (tmp_path / "note.md").write_text("Carry on.", encoding="utf-8")
    reply = _work_turn(loop, tasks, WORK_TURN, mailbox=RunStageMailbox(tmp_path, None))

    sent = reply(_command("go", "message", loop.episode_id, body_file="note.md"))

    assert sent.status == "ok", sent.message
    assert seen == []
    store.complete_agent_task(WORK_TURN, applied_revision=None, result={"messages": []})
    reconcile_settled_chat_mail(tasks, WORK_TURN)
    wait_until(lambda: len(seen) == 1)


def test_a_chat_stops_its_own_idle_experiment_and_restarts_it_in_one_turn(
    manifest, tmp_path: Path
) -> None:
    loop, tasks, _stage, seen = _live_loop(manifest, tmp_path, "succeeded")
    store = tasks.store
    reply = _work_turn(loop, tasks, WORK_TURN)

    stop = EpisodeControlArguments(action="stop", episode_id=loop.episode_id)
    stopped = reply(_resume(loop.episode_id, "stop").model_copy(update={"arguments": stop}))
    assert (stopped.status, stopped.result["disposition"]) == ("ok", "stopped")
    more = reply(_command("more", "add_turns", loop.episode_id, invocation_limit=2))
    assert more.status == "ok", more.message

    _land(tasks)
    continuation = store.episode_continuation(loop.episode_id)
    assert continuation is not None
    wait_for_task(store, continuation.root_operation_id or "", expect="succeeded")
    assert len(seen) == 1
