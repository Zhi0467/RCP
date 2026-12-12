from __future__ import annotations

import sqlite3
from concurrent.futures import Future
from datetime import datetime, timedelta
from typing import Any, cast

import pytest

from rcp.agents import AgentProcessControl
from rcp.limits import CHAT_WAKE_MIN_SECONDS, PARENT_QUESTION_HOLD_SECONDS
from rcp.providers import ProviderSteeringState, ProviderSteerReceipt
from rcp.runs.episode_mailbox import (
    reconcile_chat_mail_recipient,
    reconcile_parent_holds,
    reconcile_pending_chat_mail,
)
from rcp.storage import AppStore, AutoResearchMessageRecord
from tests.test_auto_research_questions import _question
from tests.test_episode_mail_storage import _mail, _mailbox


class _Background:
    def __init__(self, store: AppStore):
        self.store = store
        self.launched: list[str] = []
        self.failure: Exception | None = None
        self.deferred: dict[str, tuple[float, object]] = {}
        self.controls: dict[str, AgentProcessControl] = {}

    def launch_admitted(self, operation_id):
        if self.failure is not None:
            raise self.failure
        self.launched.append(operation_id)
        self.store.mark_agent_task_running(operation_id)
        return self.store.agent_task(operation_id)

    def schedule_deferred_pass(self, key, delay, dispatch):
        self.deferred.setdefault(key, (delay, dispatch))

    def live_control(self, operation_id):
        return self.controls.get(operation_id)

    def steerable(self, operation_id) -> list[str]:
        """Make the running turn a live provider turn that takes every steer."""
        self.store.checkpoint_agent_task_runtime(
            operation_id, provider="codex", runtime_id="codex.app-server-stdio.v1"
        )
        sent: list[str] = []

        class Control(AgentProcessControl):
            def steering_state(self) -> ProviderSteeringState:
                return ProviderSteeringState(True, None, "live-turn")

            def steer(self, expected_turn_id, message_id, text) -> Future[ProviderSteerReceipt]:
                sent.append(text)
                future: Future[ProviderSteerReceipt] = Future()
                future.set_result(ProviderSteerReceipt("delivered", None))
                return future

        self.controls[operation_id] = Control()
        return sent


def _parented(store, root):
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,"
            "'$.started_from_operation_id','origin') WHERE operation_id=?",
            (root.operation_id,),
        )


def _woken(store, operation_id):
    return store.agent_task(operation_id).request["chat_wake"]["item_ids"]


def test_suppressed_backlog_never_hides_a_newer_ending(tmp_path):
    store, episode, root = _mailbox(tmp_path)
    for index in range(70):
        _mail(store, episode, root, f"old-{index:03d}", item_kind="question", source_ref="gone")
    _mail(store, episode, root, "zz-ending", item_kind="ending", source_ref=episode.episode_id)
    background = _Background(store)
    operation_id = reconcile_chat_mail_recipient(background, "project", "chat")
    assert background.launched == [operation_id]
    assert _woken(store, operation_id) == ["zz-ending"]
    assert len(store.pending_episode_mail("chat", "chat")) == 64


def test_global_pass_reaches_a_wakeable_chat_behind_unwakeable_ones(tmp_path, monkeypatch):
    store, episode, root = _mailbox(tmp_path)
    monkeypatch.setattr("rcp.limits.CHAT_MAIL_RECONCILE_LIMIT", 1)
    for chat_id in ("ghost-a", "ghost-b"):
        store.record_episode_message(
            AutoResearchMessageRecord(
                message_id=f"to-{chat_id}",
                episode_id=episode.episode_id,
                sender_role="orchestrator",
                sender_task_id=root.operation_id,
                recipient_kind="chat",
                recipient_chat_id=chat_id,
                body="Result",
                created_at="2000-01-01T00:00:00+00:00",
            )
        )
    _mail(store, episode, root)
    background = _Background(store)
    statuses = reconcile_pending_chat_mail(background)
    assert statuses["ghost-a"] == statuses["ghost-b"] == "chat_wake_binding_unavailable"
    [launched] = background.launched
    assert _woken(store, launched) == ["mail"]


def test_wake_caused_and_parent_caused_items_never_wake(tmp_path):
    store, episode, root = _mailbox(tmp_path)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,'$.wake_cause','message') "
            "WHERE operation_id=?",
            (root.operation_id,),
        )
    _mail(store, episode, root)
    _mail(store, episode, store.agent_task("origin"), "from-parent")
    background = _Background(store)
    assert reconcile_chat_mail_recipient(background, "project", "chat") == "chat_wake_ineligible"
    assert background.launched == []
    assert store.wake_eligible_chat_mail("project", "chat") == (
        [],
        {"mail": "chat_wake_self_caused", "from-parent": "chat_wake_self_caused"},
    )


def test_a_stop_the_parent_chat_sent_does_not_wake_it(tmp_path):
    store, episode, root = _mailbox(tmp_path)
    _parented(store, root)
    store.request_episode_stop(episode.episode_id, initiated_by="agent:origin")
    store.mark_episode_stop_skipped(episode.episode_id)
    [ending] = store.pending_episode_mail("chat", "chat")
    assert (ending.item_kind, ending.sender_task_id) == ("ending", "origin")
    assert store.wake_eligible_chat_mail("project", "chat")[0] == []


def test_failed_launch_is_kept_once_with_the_parents_child_status(tmp_path):
    store, episode, root = _mailbox(tmp_path)
    _parented(store, root)
    _mail(store, episode, root)
    background = _Background(store)
    background.failure = OSError("ssh: connect to host refused")
    assert reconcile_chat_mail_recipient(background, "project", "chat") == (
        "chat_wake_launch_failed"
    )
    assert reconcile_chat_mail_recipient(background, "project", "chat") == (
        "chat_wake_launch_failed"
    )
    [child] = store.chat_child_episode_status("chat", "project")
    assert child["undelivered_mail"] == [{"code": "chat_wake_launch_failed", "items": 1}]
    background.failure = None
    assert background.launched == [reconcile_chat_mail_recipient(background, "project", "chat")]
    [child] = store.chat_child_episode_status("chat", "project")
    assert "undelivered_mail" not in child


def test_spent_chain_is_reported_as_a_cap(tmp_path, monkeypatch):
    store, episode, root = _mailbox(tmp_path, ceiling=1)
    _parented(store, root)
    _mail(store, episode, root)
    background = _Background(store)
    operation_id = reconcile_chat_mail_recipient(background, "project", "chat")
    assert background.launched == [operation_id]
    store.complete_agent_task(operation_id, applied_revision=None, result={})
    later = (datetime.fromisoformat(store.now()) + timedelta(minutes=1)).isoformat()
    monkeypatch.setattr(store, "now", lambda: later)
    _mail(store, episode, root, "second")
    assert reconcile_chat_mail_recipient(background, "project", "chat") == "chat_wake_ineligible"
    [child] = store.chat_child_episode_status("chat", "project")
    assert child["undelivered_mail"] == [{"code": "chat_wake_chain_limit", "items": 1}]
    question = _question(store, episode, root)
    assert question.held_by == "parent"
    woken = reconcile_chat_mail_recipient(background, "project", "chat")
    assert background.launched[-1] == woken


def _clock(store, monkeypatch) -> list[datetime]:
    clock = [datetime.fromisoformat(store.now())]
    monkeypatch.setattr(store, "now", lambda: clock[0].isoformat())
    return clock


def test_cooldown_arms_one_later_pass_for_the_time_left(tmp_path, monkeypatch):
    store, episode, root = _mailbox(tmp_path)
    clock = _clock(store, monkeypatch)
    _mail(store, episode, root)
    background = _Background(store)
    reconcile_chat_mail_recipient(background, "project", "chat")
    [operation_id] = background.launched
    store.complete_agent_task(operation_id, applied_revision=None, result={})
    clock[0] += timedelta(seconds=10)
    _mail(store, episode, root, "second")
    assert reconcile_chat_mail_recipient(background, "project", "chat") == "chat_wake_cooldown"
    [(key, (delay, later_pass))] = background.deferred.items()
    assert delay == CHAT_WAKE_MIN_SECONDS - 10
    assert not key.startswith("chat_mail:")
    clock[0] += timedelta(seconds=delay)
    later_pass()  # type: ignore[operator]
    assert _woken(store, background.launched[-1]) == ["second"]


@pytest.mark.parametrize("item_kind", ["question", "ending"])
def test_question_and_ending_mail_skip_the_cooldown(tmp_path, monkeypatch, item_kind):
    from tests.test_auto_research_questions import _question

    store, episode, root = _mailbox(tmp_path, ceiling=3)
    _parented(store, root)
    _clock(store, monkeypatch)
    _mail(store, episode, root)
    background = cast(Any, _Background(store))
    reconcile_chat_mail_recipient(background, "project", "chat")
    store.complete_agent_task(background.launched[0], applied_revision=None, result={})
    if item_kind == "question":
        _question(store, episode, root)
    else:
        _mail(store, episode, root, "ending", item_kind="ending", source_ref=episode.episode_id)
    operation_id = reconcile_chat_mail_recipient(background, "project", "chat")
    assert background.launched == [background.launched[0], operation_id]


def test_a_parent_turn_that_read_the_question_holds_it_until_it_settles(tmp_path, monkeypatch):
    from tests.test_auto_research_questions import _question

    store, episode, root = _mailbox(tmp_path)
    _parented(store, root)
    clock = _clock(store, monkeypatch)
    _mail(store, episode, root)
    busy = store.admit_chat_wake("project", "chat", "episode_mail", ["mail"])
    assert busy is not None
    store.mark_agent_task_running(busy.operation_id)
    background = cast(Any, _Background(store))
    sent = background.steerable(busy.operation_id)

    question = _question(store, episode, root)

    assert reconcile_chat_mail_recipient(background, "project", "chat") == "chat_mail_steered"
    assert background.launched == []
    [text] = sent
    assert question.question_id in text and episode.episode_id in text
    assert question.question_id in {
        item.source_ref for item in store.claimed_episode_mail(busy.operation_id)
    }
    clock[0] += timedelta(seconds=PARENT_QUESTION_HOLD_SECONDS * 10)
    assert store.hand_over_expired(store.now()) == []
    assert store.next_parent_question_deadline() is None
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status='succeeded' WHERE operation_id=?", (busy.operation_id,)
        )
    [released] = store.hand_over_expired(store.now())
    assert (released.question_id, released.held_by, released.handed_by) == (
        question.question_id,
        "human",
        "parent",
    )


def test_an_unread_hold_ends_at_the_bound_as_not_reviewed(tmp_path, monkeypatch):
    from tests.test_auto_research_questions import _question

    store, episode, root = _mailbox(tmp_path)
    _parented(store, root)
    clock = _clock(store, monkeypatch)
    question = _question(store, episode, root)
    clock[0] += timedelta(seconds=PARENT_QUESTION_HOLD_SECONDS - 1)
    assert store.hand_over_expired(store.now()) == []
    clock[0] += timedelta(seconds=1)
    [released] = store.hand_over_expired(store.now())
    assert (released.question_id, released.handed_by) == (question.question_id, "rcp")


def test_a_member_answer_reaches_the_parent_without_a_wake(tmp_path):
    from tests.test_auto_research_children_storage import _identity
    from tests.test_auto_research_questions import _question

    store, episode, root = _mailbox(tmp_path)
    _parented(store, root)
    question = _question(store, episode, root)
    store.escalate_question(question.question_id)
    store.answer_question(question.question_id, answer="Use A.", resolved_by=_identity(store))
    [answer] = [
        item for item in store.pending_episode_mail("chat", "chat") if item.item_kind == "answer"
    ]
    assert (answer.source_ref, answer.sender_role) == (question.question_id, "human")
    assert "Use A." in answer.body
    background = cast(Any, _Background(store))
    reconcile_chat_mail_recipient(background, "project", "chat")
    assert background.launched == []
    claimed = store.claim_episode_mail("chat", "chat", ["next"])
    assert answer.message_id in {item.message_id for item in claimed}


def test_restart_preserves_an_admitted_wake_before_its_first_dispatch(tmp_path, monkeypatch):
    from rcp.background import BackgroundAgentTasks

    store, episode, root = _mailbox(tmp_path)
    _mail(store, episode, root)
    wake = store.admit_chat_wake("project", "chat", "episode_mail", ["mail"])
    engine = BackgroundAgentTasks(AppStore(store.path), lambda *args: None)
    monkeypatch.setattr(engine, "_schedule_remote_reconciliation", lambda **kwargs: None)
    engine.recover_at_startup()
    assert engine.store.agent_task(wake.operation_id).status == "queued"
    assert [task.operation_id for task in engine.store.pending_chat_wakes()] == [wake.operation_id]
    assert [item.message_id for item in engine.store.claimed_episode_mail(wake.operation_id)] == [
        "mail"
    ]


def test_restart_preserves_and_launches_an_admitted_wake_past_the_first_page(tmp_path, monkeypatch):
    from rcp.background import BackgroundAgentTasks

    monkeypatch.setattr("rcp.limits.CHAT_MAIL_RECONCILE_LIMIT", 1)
    store, episode, root = _mailbox(tmp_path)
    _mail(store, episode, root)
    wake = store.admit_chat_wake("project", "chat", "episode_mail", ["mail"])
    with store.connection() as connection:
        connection.execute(
            "CREATE TEMP TABLE older AS SELECT * FROM graph_runs WHERE operation_id=?",
            (wake.operation_id,),
        )
        connection.execute(
            "UPDATE older SET operation_id='older',created_at='2000-01-01T00:00:00+00:00',"
            "native_session_id=NULL,request_json=json_set(request_json,'$.chat_id','elsewhere')"
        )
        connection.execute("INSERT INTO graph_runs SELECT * FROM older")
    engine = BackgroundAgentTasks(AppStore(store.path), lambda *args: None)
    monkeypatch.setattr(engine, "_schedule_remote_reconciliation", lambda **kwargs: None)
    engine.recover_at_startup()
    assert engine.store.agent_task(wake.operation_id).status == "queued"
    background = _Background(engine.store)
    reconcile_pending_chat_mail(background)
    assert wake.operation_id in background.launched


def test_a_withdrawn_child_question_never_wakes_the_parent(tmp_path):
    from tests.test_api_questions import _question

    store, episode, root = _mailbox(tmp_path)
    question = _question(
        store, "project", owner_kind="episode", owner_id=episode.episode_id, key="seed"
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET withdrawn_readonly=1 WHERE question_id=?",
            (question.question_id,),
        )
    _mail(store, episode, root, "withdrawn", item_kind="question", source_ref=question.question_id)
    background = _Background(store)
    reconcile_chat_mail_recipient(background, "project", "chat")
    assert background.launched == []


def test_a_wake_that_fails_before_staging_gives_its_mail_back(tmp_path):
    from rcp.runs.episode_mailbox import reconcile_settled_chat_mail

    store, episode, root = _mailbox(tmp_path)
    _mail(store, episode, root)
    wake = store.admit_chat_wake("project", "chat", "episode_mail", ["mail"])
    assert store.pending_episode_mail("chat", "chat") == []
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status='failed' WHERE operation_id=?", (wake.operation_id,)
        )
    reconcile_settled_chat_mail(_Background(store), wake.operation_id)
    assert [item.message_id for item in store.pending_episode_mail("chat", "chat")] == ["mail"]


def test_wake_caused_orchestrator_question_wakes_parent_but_human_hold_does_not(tmp_path):
    from typing import cast

    from rcp.background import BackgroundAgentTasks
    from tests.test_auto_research_questions import _question

    store, episode, root = _mailbox(tmp_path)
    _parented(store, root)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,'$.wake_cause','message') WHERE operation_id=?",
            (root.operation_id,),
        )
    question = _question(store, episode, root)
    assert question.held_by == "parent"
    message_id = f"episode:{episode.episode_id}:question:{question.question_id}"
    assert store.wake_eligible_chat_mail("project", "chat")[0] == [message_id]
    background = _Background(store)
    operation_id = reconcile_chat_mail_recipient(
        cast(BackgroundAgentTasks, background), "project", "chat"
    )
    assert background.launched == [operation_id]
    assert _woken(store, operation_id) == [message_id]
    store.complete_agent_task(operation_id, applied_revision=None, result={})
    human_held = _question(store, episode, root, key="human-held")
    store.escalate_question(human_held.question_id)
    assert store.wake_eligible_chat_mail("project", "chat")[0] == []


def test_a_failed_parent_hold_pass_arms_a_retry(tmp_path):
    store = AppStore(tmp_path / "rcp.sqlite3")
    background = _Background(store)

    def busy(_now):
        raise sqlite3.OperationalError("database is locked")

    store.hand_over_expired = busy  # type: ignore[method-assign]
    with pytest.raises(sqlite3.OperationalError):
        reconcile_parent_holds(background)

    [(_delay, retry)] = background.deferred.values()
    del store.hand_over_expired
    retry()  # type: ignore[operator]
