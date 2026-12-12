"""A Work chat's child episodes write to it, and the chat answers them like the human."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from rcp.agents.command_mailbox import CommandTurnIdentity
from rcp.agents.command_protocol import AskCommandRequest
from rcp.limits import PARENT_QUESTION_HOLD_SECONDS
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.agent_threads import chat_states
from rcp.runs.questions import work_command_handler
from rcp.storage import AutoResearchMessageRecord, EpisodeNotRunning, EpisodeRecord
from rcp.storage.question_models import QuestionOrigin
from rcp.transport.workspace_mailbox import RunStageMailbox

from .helpers import signed_in_client, wait_for_task, wait_until
from .test_work_episode_controls import THREAD_CHAT, _Member


def _orchestrator_question(member: _Member, episode_id: str, root_id: str, key: str):
    root = member.store.agent_task(root_id)
    assert root is not None
    return member.store.create_or_get_question(
        origin=QuestionOrigin(
            owner_kind="episode",
            project_id=member.project_id,
            owner_id=episode_id,
            operation_id=root_id,
            provider="codex",
            native_session_id="orchestrator-session",
            stage_root=str(member.stage),
            stage_machine_id=BACKEND_MACHINE_ID,
            capability="orchestrate",
            write_scope_fingerprint="a" * 64,
            graph_target=root.graph_target,
        ),
        key=key,
        question="Which dataset?",
    )


def _started(member: _Member) -> str:
    member.turn("kickoff-turn")
    assert member.propose("kickoff-turn") is None
    tapped = member.start(member.land("kickoff-turn"))
    assert tapped.status_code == 200, tapped.text
    return str(tapped.json()["result"]["episode_id"])


def test_orchestrator_question_relays_once_and_the_first_answer_wins(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    act = member.turn("answer-turn")
    root_id = store.episode(episode_id).root_operation_id  # type: ignore[union-attr]
    assert root_id is not None
    wait_for_task(store, root_id, expect="succeeded")

    question = _orchestrator_question(member, episode_id, root_id, "dataset")
    replayed = _orchestrator_question(member, episode_id, root_id, "dataset")
    assert replayed.question_id == question.question_id
    [item] = store.pending_episode_mail("chat", THREAD_CHAT)
    assert (item.item_kind, item.source_ref, item.recipient_task_id) == (
        "question",
        question.question_id,
        None,
    )
    [child] = store.chat_child_episode_status(THREAD_CHAT, member.project_id)
    assert child["episode_id"] == episode_id
    assert [open_["question_id"] for open_ in child["open_questions"]] == [  # type: ignore[union-attr]
        question.question_id
    ]
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET shown_question='Reworded' WHERE question_id=?",
            (question.question_id,),
        )
    [child] = store.chat_child_episode_status(THREAD_CHAT, member.project_id)
    [open_question] = child["open_questions"]  # type: ignore[misc]
    assert (open_question["question"], open_question["shown_question"]) == (
        question.question,
        "Reworded",
    )
    stale = _orchestrator_question(member, episode_id, root_id, "stale")
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET withdrawn_readonly=1 WHERE question_id=?", (stale.question_id,)
        )
    [child] = store.chat_child_episode_status(THREAD_CHAT, member.project_id)
    assert [open_["question_id"] for open_ in child["open_questions"]] == [  # type: ignore[union-attr]
        question.question_id
    ]

    answered = act(
        "answer",
        {"action": "answer", "question_id": question.question_id, "answer_file": "note.md"},
    )
    assert answered.status == "ok", answered.message
    assert store.get_question(question.question_id).state == "answered"  # type: ignore[union-attr]
    again = act(
        "answer",
        {"action": "answer", "question_id": question.question_id, "answer_file": "note.md"},
    )
    assert again.status == "ok", again.message

    human = signed_in_client(member.app).post(
        f"/api/projects/{member.project_id}/questions/{question.question_id}/answer",
        json={"answer": "A different dataset"},
    )
    assert human.status_code == 409, human.text
    assert human.json()["detail"]["code"] == "question_already_answered"
    late = act(
        "late", {"action": "answer", "question_id": question.question_id, "answer_file": "goal.md"}
    )
    assert (late.status, late.result["code"]) == ("invalid", "question_already_answered")


def test_stopped_orchestrator_ending_reaches_its_chat_and_the_parent_cannot_spend_turns(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    act = member.turn("control-turn")
    root_id = store.episode(episode_id).root_operation_id  # type: ignore[union-attr]
    assert root_id is not None
    wait_for_task(store, root_id, expect="succeeded")
    stopped = act("stop", {"action": "stop", "episode_id": episode_id})
    assert stopped.status == "ok", stopped.message
    wait_until(lambda: store.episode(episode_id).status == "stopped")  # type: ignore[union-attr]

    endings = [
        item
        for item in store.pending_episode_mail("chat", THREAD_CHAT)
        if item.item_kind == "ending"
    ]
    assert [(item.source_ref, item.sender_role) for item in endings] == [
        (episode_id, "orchestrator")
    ]
    [child] = store.chat_child_episode_status(THREAD_CHAT, member.project_id)
    assert (child["status"], child["open_questions"]) == ("stopped", [])


def test_experiment_mail_waits_for_the_next_invocation_and_an_ended_chain_refuses(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    now = store.now()
    episode = store.create_episode(
        EpisodeRecord(
            episode_id="experiment",
            project_id=member.project_id,
            mode="experiment_loop",
            control_node_id="node-1",
            status="queued",
            invocation_ceiling=2,
            authorized_by=member.human,
            created_at=now,
            updated_at=now,
        )
    )

    def mail(message_id: str) -> AutoResearchMessageRecord:
        return store.record_episode_message(
            AutoResearchMessageRecord(
                message_id=message_id,
                episode_id=episode.episode_id,
                sender_role="human",
                authorized_by=member.human,
                recipient_kind="episode",
                body="Use the smaller batch.",
                created_at=store.now(),
            )
        )

    sent = mail("steer")
    assert sent.delivered_at is None and sent.recipient_task_id is None
    [claimed] = store.claim_episode_mail("episode", episode.episode_id, ["invocation-2"])
    assert claimed.delivery_operation_id == "invocation-2"
    assert store.claim_episode_mail("episode", episode.episode_id, ["invocation-3"]) == []
    [again] = store.claim_episode_mail(
        "episode", episode.episode_id, ["invocation-2-retry", "invocation-2"]
    )
    assert again.message_id == "steer"

    store.end_episode_without_report(episode.episode_id, ending="failed")
    with pytest.raises(EpisodeNotRunning):
        mail("late")
    assert store.auto_research_message("late") is None


def _settled(member: _Member) -> None:
    workers = list(member.background._workers.values())
    wait_until(lambda: not any(worker.is_alive() for worker in workers))


def _chat_wakes(store, chat_id: str) -> list[dict]:
    with store.connection() as connection:
        return [
            {"operation_id": row[0], "item_ids": json.loads(row[1])}
            for row in connection.execute(
                "SELECT operation_id,json_extract(request_json,'$.chat_wake.item_ids') "
                "FROM graph_runs WHERE json_extract(request_json,'$.chat_id')=? "
                "AND json_extract(request_json,'$.chat_wake') IS NOT NULL",
                (chat_id,),
            )
        ]


def test_a_child_question_wakes_the_idle_parent_chat_once(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    root_id = store.episode(episode_id).root_operation_id  # type: ignore[union-attr]
    assert root_id is not None
    wait_for_task(store, root_id, expect="succeeded")
    _settled(member)

    question = _orchestrator_question(member, episode_id, root_id, "dataset")
    item_id = f"episode:{episode_id}:question:{question.question_id}"
    wait_until(lambda: _chat_wakes(store, THREAD_CHAT))
    [wake] = _chat_wakes(store, THREAD_CHAT)
    assert wake["item_ids"] == [item_id]
    assert store.pending_episode_mail("chat", THREAD_CHAT) == []
    _orchestrator_question(member, episode_id, root_id, "dataset")
    assert len(_chat_wakes(store, THREAD_CHAT)) == 1


def test_a_child_pause_wakes_the_idle_parent_chat(manifest, tmp_path: Path, monkeypatch) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    root_id = store.episode(episode_id).root_operation_id  # type: ignore[union-attr]
    assert root_id is not None
    wait_for_task(store, root_id, expect="succeeded")
    _settled(member)
    assert _chat_wakes(store, THREAD_CHAT) == []

    store.end_episode_without_report(episode_id, ending="human_pause")
    wait_until(lambda: _chat_wakes(store, THREAD_CHAT))
    [wake] = _chat_wakes(store, THREAD_CHAT)
    assert wake["item_ids"] == [f"episode:{episode_id}:pause:{episode_id}"]


def _parent_versions(connection, chat_id: str, user_id: str) -> tuple[int, ...]:
    return tuple(
        connection.execute(
            "SELECT coalesce(max(generation),0) FROM resource_versions "
            "WHERE resource=? AND entity=?",
            key,
        ).fetchone()[0]
        for key in (("chat", chat_id), ("agent_threads", f"member:{user_id}"))
    )


def test_a_child_pause_shows_in_the_parent_chat_and_needs_its_member(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    root_id = store.episode(episode_id).root_operation_id  # type: ignore[union-attr]
    assert root_id is not None
    wait_for_task(store, root_id, expect="succeeded")
    _settled(member)
    parent = (member.project_id, THREAD_CHAT)
    assert chat_states(store, [(*parent, "project_chat")]) != {parent: "needs_you"}
    thread = next(
        thread
        for thread in store.ensure_agent_threads(
            member.human.user_id, [member.project_id], default_names=("Pip",)
        )
        if thread.project_id
    )
    with store.connection() as connection:
        connection.execute("BEGIN")
        before = _parent_versions(connection, thread.thread_id, member.human.user_id)
        connection.execute(
            "INSERT INTO auto_research_messages (message_id,episode_id,sender_role,"
            "recipient_kind,recipient_chat_id,item_kind,source_ref,body,created_at) "
            "VALUES ('probe',?,'worker','chat',?,'ending','probe','{}',?)",
            (episode_id, thread.thread_id, store.now()),
        )
        after = _parent_versions(connection, thread.thread_id, member.human.user_id)
        connection.execute("ROLLBACK")
    assert all(moved > was for moved, was in zip(after, before, strict=True))

    store.end_episode_without_report(episode_id, ending="human_pause")
    messages = member.client.get(f"/api/projects/{member.project_id}/chats/{THREAD_CHAT}").json()[
        "messages"
    ]
    [notice] = [message for message in messages if message.get("source") == "episode"]
    assert notice["episode"]["episode_id"] == episode_id
    assert notice["episode"]["kind"] == "pause"
    assert notice["episode"]["ending"] == "human_pause"
    assert episode_id in notice["episode"]["link"]
    assert chat_states(store, [(*parent, "project_chat")]) == {parent: "needs_you"}


def _chat_ask(member: _Member, operation_id: str, key: str, **arguments: object):
    member.turn(operation_id)
    handler = work_command_handler(
        member.executions[operation_id],
        None,
        mailbox=RunStageMailbox(member.workspace, None),
    )
    request = AskCommandRequest.model_validate(
        {
            "mailbox_id": "a" * 32,
            "request_id": uuid.uuid4().hex,
            "credential": "b" * 64,
            "verb": "ask",
            "idempotency_key": key,
            "arguments": arguments,
        }
    )
    identity = CommandTurnIdentity(
        episode_id=None, task_id=operation_id, turn_id="turn", authority="broker"
    )
    response = handler(request, identity)
    member.store.complete_agent_task(operation_id, applied_revision=None, result={"messages": []})
    return response


def test_the_client_has_no_relay_option(tmp_path: Path) -> None:
    from rcp.agents.staged_command_client import ClientInputError, _parser

    args = ["--broker", "broker", "--timeout", "1", "--workspace", str(tmp_path), "ask"]
    with pytest.raises(ClientInputError):
        _parser().parse_args([*args, "--key", "relay", "--question", "Which?", "--relays", "q1"])


def test_parent_hold_uses_the_production_deferred_pass(manifest, tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from threading import Timer

    from rcp.runs.episode_mailbox import reconcile_parent_holds
    from rcp.runs.questions import handle_ask

    member = _Member(manifest, tmp_path, monkeypatch)
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    store = member.store
    root_id = store.episode(episode_id).root_operation_id
    wait_for_task(store, root_id, expect="succeeded")
    _settled(member)
    member.turn("busy-parent")
    clock = datetime.fromisoformat(store.now())
    monkeypatch.setattr(store, "now", lambda: clock.isoformat())
    monkeypatch.setattr(Timer, "start", lambda self: None)
    origin = QuestionOrigin(
        owner_kind="episode",
        project_id=member.project_id,
        owner_id=episode_id,
        operation_id=root_id,
        provider="codex",
        native_session_id="orchestrator-session",
        stage_root=str(member.stage),
        stage_machine_id=BACKEND_MACHINE_ID,
        capability="orchestrate",
        write_scope_fingerprint="a" * 64,
        graph_target=store.agent_task(root_id).graph_target,
    )
    request = AskCommandRequest.model_validate(
        {
            "mailbox_id": "a" * 32,
            "request_id": uuid.uuid4().hex,
            "credential": "b" * 64,
            "verb": "ask",
            "idempotency_key": "bounded",
            "arguments": {"question": "Which dataset?"},
        }
    )
    response = handle_ask(store, request, origin)
    question_id = response.result["question_id"]
    assert store.get_question(question_id).held_by == "parent"
    assert question_id not in {
        q.question_id for q in store.list_questions(project_id=member.project_id, open_only=True)
    }
    timers = member.background._deferred_pass_timers
    [key] = [key for key in timers if key.startswith("parent_question_holds:")]
    timer = timers[key]
    assert timer.interval == PARENT_QUESTION_HOLD_SECONDS
    clock += timedelta(seconds=PARENT_QUESTION_HOLD_SECONDS)
    timer.function()
    question = store.get_question(question_id)
    assert (question.held_by, question.handed_by) == ("human", "rcp")
    assert key not in timers
    reconcile_parent_holds(member.background)
    assert not any(key.startswith("parent_question_holds:") for key in timers)


@pytest.mark.parametrize(
    "elapsed", [PARENT_QUESTION_HOLD_SECONDS // 2, PARENT_QUESTION_HOLD_SECONDS + 1]
)
def test_continuation_rearms_a_restored_parent_hold(manifest, tmp_path, monkeypatch, elapsed):
    from datetime import datetime, timedelta
    from threading import Timer

    member = _Member(manifest, tmp_path, monkeypatch)
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    store = member.store
    episode = store.episode(episode_id)
    wait_for_task(store, episode.root_operation_id, expect="succeeded")
    _settled(member)
    member.turn("busy-parent")
    clock = datetime.fromisoformat(store.now())
    monkeypatch.setattr(store, "now", lambda: clock.isoformat())
    monkeypatch.setattr(Timer, "start", lambda self: None)
    question = _orchestrator_question(member, episode_id, episode.root_operation_id, "restore")
    store.request_episode_stop(episode_id)
    store.mark_episode_stop_skipped(episode_id)
    assert store.get_question(question.question_id).withdrawn_readonly
    member.background._deferred_pass_timers.clear()
    clock += timedelta(seconds=elapsed)
    store.create_episode(
        episode.model_copy(
            update={
                "episode_id": "continued-hold",
                "continues_episode_id": episode_id,
                "status": "queued",
                "root_operation_id": None,
                "invocations_used": 0,
                "created_at": store.now(),
                "updated_at": store.now(),
            }
        )
    )
    restored = store.get_question(question.question_id)
    assert not restored.withdrawn_readonly
    timers = member.background._deferred_pass_timers
    if elapsed > PARENT_QUESTION_HOLD_SECONDS:
        assert (restored.held_by, restored.handed_by) == ("human", "rcp")
        assert not any(key.startswith("parent_question_holds:") for key in timers)
    else:
        assert restored.held_by == "parent"
        [timer] = [
            timer for key, timer in timers.items() if key.startswith("parent_question_holds:")
        ]
        assert timer.interval == PARENT_QUESTION_HOLD_SECONDS - elapsed
        clock += timedelta(seconds=PARENT_QUESTION_HOLD_SECONDS - elapsed)
        timer.function()
        assert store.get_question(question.question_id).held_by == "human"


def test_restart_and_earlier_restored_hold_arm_distinct_deadlines(manifest, tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from threading import Timer

    from rcp.runs.episode_mailbox import reconcile_parent_holds
    from rcp.storage import AppStore

    member = _Member(manifest, tmp_path, monkeypatch)
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    store = member.store
    root_id = store.episode(episode_id).root_operation_id
    wait_for_task(store, root_id, expect="succeeded")
    _settled(member)
    member.turn("busy-parent")
    clock = datetime.fromisoformat(store.now())
    monkeypatch.setattr(store, "now", lambda: clock.isoformat())
    monkeypatch.setattr(Timer, "start", lambda self: None)
    earlier = _orchestrator_question(member, episode_id, root_id, "earlier")
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET withdrawn_readonly=1 WHERE question_id=?", (earlier.question_id,)
        )
    member.background._deferred_pass_timers.clear()
    gap = PARENT_QUESTION_HOLD_SECONDS // 10
    clock += timedelta(seconds=gap)
    later = _orchestrator_question(member, episode_id, root_id, "later")
    member.background._deferred_pass_timers.clear()
    restarted = AppStore(store.path)
    restarted.on_wake_input = store.on_wake_input
    monkeypatch.setattr(restarted, "now", lambda: clock.isoformat())
    monkeypatch.setattr(member.background, "store", restarted)
    store = restarted
    reconcile_parent_holds(member.background)
    timers = member.background._deferred_pass_timers
    [later_key] = [key for key in timers if key.startswith("parent_question_holds:")]
    with store.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        store.set_episode_chain_questions_withdrawn_in_connection(
            connection, episode_id, withdrawn=False
        )
    keys = [key for key in timers if key.startswith("parent_question_holds:")]
    assert len(keys) == 2
    earlier_key = min(keys)
    assert earlier_key != later_key
    clock += timedelta(seconds=PARENT_QUESTION_HOLD_SECONDS - gap)
    timers[earlier_key].function()
    assert store.get_question(earlier.question_id).held_by == "human"
    assert store.get_question(later.question_id).held_by == "parent"
    clock += timedelta(seconds=gap)
    timers[later_key].function()
    assert store.get_question(later.question_id).held_by == "human"
