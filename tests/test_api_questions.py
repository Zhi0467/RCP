from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, call

import pytest
from fastapi import HTTPException

from rcp.storage.question_models import QuestionOrigin
from tests.helpers import signed_in_client

from .helpers import create_named_app
from .test_episode_storage import _episode


@pytest.fixture
def questions_api(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    app.state.reconcile_question_answers = Mock()
    return (
        app,
        signed_in_client(app),
        app.state.background_tasks.store,
        app.state.default_project_id,
    )


def _question(
    store, project_id, *, owner_kind="chat", owner_id="chat", key="ask", capability="work_auto"
):
    return store.create_or_get_question(
        origin=QuestionOrigin(
            project_id=project_id,
            owner_kind=owner_kind,
            owner_id=owner_id,
            operation_id="origin",
            provider="codex",
            native_session_id="session",
            stage_root="/stage",
            capability=capability,
            write_scope_fingerprint=None if capability == "discuss" else "scope",
            graph_target={"kind": "main"},
        ),
        key=key,
        question="Choose a dataset",
        choices=["a", "b"],
    )


def _child_of_chat(store, project_id, chat_id, episode_id="child"):
    from rcp.storage import AgentTaskRecord

    now = store.now()
    for operation_id, request in (
        ("kickoff", {"chat_id": chat_id, "message": "go"}),
        ("root", {"started_from_operation_id": "kickoff"}),
    ):
        store.create_agent_task(
            AgentTaskRecord(
                operation_id=operation_id,
                project_id=project_id,
                kind="project_chat",
                status="failed",
                request=request,
                created_at=now,
                updated_at=now,
                status_message="failed",
            )
        )
    store.create_episode(_episode(store, episode_id, project_id=project_id))
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET root_operation_id='root' WHERE episode_id=?", (episode_id,)
        )


@pytest.mark.parametrize("capability", ["work_auto", "discuss"])
def test_list_answer_retry_conflict_and_dismiss(questions_api, capability):
    app, client, store, project_id = questions_api
    question = _question(store, project_id, capability=capability)
    base = f"/api/projects/{project_id}"
    listed = client.get(f"{base}/chats/chat/questions")
    assert listed.status_code == 200
    assert listed.json()[0]["capability"] == capability
    assert [(q["question_id"], q["can_answer"], q["state"]) for q in listed.json()] == [
        (question.question_id, True, "parked")
    ]
    url = f"{base}/questions/{question.question_id}/answer"
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(url, json={"choices": ["a"]}), range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    assert app.state.reconcile_question_answers.call_args_list == [call(project_id)] * 2
    answer = responses[0].json()
    assert answer["chosen_choices"] == ["a"]
    assert answer["resolved_by"]["user_id"] == store.local_owner.user_id
    assert answer["resolved_at"] and not answer["can_answer"]
    assert client.post(url, json={"answer": "different"}).status_code == 409
    dismissed = _question(store, project_id, key="dismiss")
    dismiss_url = f"{base}/questions/{dismissed.question_id}/dismiss"
    assert client.post(dismiss_url, json={}).json()["state"] == "dismissed"
    assert client.post(dismiss_url, json={}).status_code == 200
    assert app.state.reconcile_question_answers.call_args_list == [call(project_id)] * 2


def test_answer_cannot_supply_authority(questions_api):
    app, client, store, project_id = questions_api
    question = _question(store, project_id)
    response = client.post(
        f"/api/projects/{project_id}/questions/{question.question_id}/answer",
        json={"answer": "ok", "resolved_by": "changed"},
    )
    assert response.status_code == 422
    assert store.get_question(question.question_id) == question
    app.state.reconcile_question_answers.assert_not_called()


def test_store_validates_answer(questions_api):
    app, client, store, project_id = questions_api
    question = _question(store, project_id)
    response = client.post(
        f"/api/projects/{project_id}/questions/{question.question_id}/answer",
        json={"choices": ["a", "b"]},
    )
    assert response.status_code == 422
    app.state.reconcile_question_answers.assert_not_called()


def test_ended_episode_last_card_answers_with_turns(questions_api, monkeypatch):
    """A failed continuation leaves the card open to retry, and only Stop withdraws cards."""
    from rcp.api import questions

    app, client, store, project_id = questions_api
    base = f"/api/projects/{project_id}"
    continued = []
    failures = []

    def continue_ended_episode(source, **kw):
        if failures:
            raise HTTPException(status_code=409, detail=failures.pop())
        continued.append((source, kw))

    monkeypatch.setattr(questions, "continue_ended_episode", continue_ended_episode)
    store.create_episode(_episode(store, "first", project_id=project_id))
    held, last = (
        _question(store, project_id, owner_kind="episode", owner_id="first", key=key)
        for key in ("held", "last")
    )
    store.end_episode_without_report("first", ending="exhausted", diagnostic=None)

    def card(question):
        cards = client.get(f"{base}/episodes/first/questions").json()
        return next(item for item in cards if item["question_id"] == question.question_id)

    def answer(question, **body):
        return client.post(
            f"{base}/questions/{question.question_id}/answer", json={"answer": "a", **body}
        )

    assert card(held)["can_answer"] and card(held)["answer_continues"] is None
    assert answer(held).status_code == 200 and continued == []
    assert card(last)["answer_continues"] == "turns"
    refused = answer(last)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "question_continuation_required"
    request_id = "6f0c4f5e-2b7a-4bd4-9b0a-2f9f1d2c3e4a"
    failures.append("provider signed out")
    assert answer(last, invocation_ceiling=2, request_id=request_id).status_code == 409
    assert card(last)["can_answer"] and card(last)["answer_continues"] == "turns"
    assert answer(last, invocation_ceiling=2, request_id=request_id).status_code == 200
    [(source, kwargs)] = continued
    assert source.episode_id == "first"
    assert (kwargs["invocation_ceiling"], kwargs["request_id"]) == (2, request_id)
    store.create_episode(
        _episode(store, "second", project_id=project_id).model_copy(
            update={"continues_episode_id": "first"}
        )
    )
    store.fence_episode_ending("second", "exhausted")
    assert answer(last, invocation_ceiling=2, request_id=request_id).status_code == 200
    store.end_episode_without_report("second", ending="exhausted", diagnostic=None)
    assert answer(last, invocation_ceiling=2, request_id=request_id).status_code == 200
    assert len(continued) == 1

    store.create_episode(_episode(store, "solo", project_id=project_id))
    solo = _question(store, project_id, owner_kind="episode", owner_id="solo", key="solo")
    assert answer(solo).status_code == 200
    store.end_episode_without_report("solo", ending="exhausted", diagnostic=None)
    assert answer(solo).status_code == 200
    assert len(continued) == 1

    store.create_episode(_episode(store, "stopped", project_id=project_id))
    stopped = _question(store, project_id, owner_kind="episode", owner_id="stopped", key="s")
    store.mark_episode_stop_skipped("stopped")
    assert answer(stopped).status_code == 409
    assert store.get_question(stopped.question_id).withdrawn_readonly
    store.create_episode(_episode(store, "ending", project_id=project_id))
    waiting = _question(store, project_id, owner_kind="episode", owner_id="ending", key="w")
    store.fence_episode_ending("ending", "exhausted")
    assert answer(waiting).json()["detail"]["code"] == "episode_still_ending"


def test_nonmember_and_cross_project_refused(questions_api, monkeypatch):
    _, client, store, project_id = questions_api
    question = _question(store, project_id)
    other = _question(store, "other-project")
    base = f"/api/projects/{project_id}"
    assert (
        client.post(
            f"{base}/questions/{other.question_id}/answer", json={"answer": "a"}
        ).status_code
        == 404
    )
    monkeypatch.setattr(store, "is_project_member", lambda *args: False)
    for path in ["chats/chat/questions", "episodes/unknown/questions"]:
        assert client.get(f"{base}/{path}").status_code == 404
    for action in ["answer", "dismiss"]:
        assert (
            client.post(f"{base}/questions/{question.question_id}/{action}", json={}).status_code
            == 404
        )


def test_orchestrator_answer_retry_records_and_delivers_mail(questions_api, monkeypatch):
    from types import SimpleNamespace

    from rcp.api import questions

    app, client, store, project_id = questions_api
    store.create_episode(_episode(store, "auto", project_id=project_id, mode="auto_research"))
    question = _question(store, project_id, owner_kind="episode", owner_id="auto")
    calls = []

    def record(candidate_store, question_id):
        assert candidate_store.get_question(question_id).state == "answered"
        calls.append(("record", question_id))
        return SimpleNamespace(episode_id="auto", recipient_task_id="root")

    monkeypatch.setattr(questions, "record_auto_research_question_answer", record)
    monkeypatch.setattr(
        questions,
        "deliver_pending_auto_research_mail",
        lambda *args, **kwargs: calls.append(("deliver", kwargs)),
    )
    for _ in range(2):
        assert (
            client.post(
                f"/api/projects/{project_id}/questions/{question.question_id}/answer",
                json={"answer": "a"},
            ).status_code
            == 200
        )
    expected_delivery = [
        ("record", question.question_id),
        ("deliver", {"episode_id": "auto", "recipient_task_id": "root"}),
    ]
    assert calls == expected_delivery * 2
    app.state.reconcile_question_answers.assert_not_called()


def test_delivery_failure_retains_answer_and_exact_retry_delivers(questions_api, caplog):
    app, client, store, project_id = questions_api
    question = _question(store, project_id)
    app.state.reconcile_question_answers.side_effect = [OSError("delivery unavailable"), None]
    url = f"/api/projects/{project_id}/questions/{question.question_id}/answer"
    first = client.post(url, json={"answer": "a"})
    assert first.status_code == 200
    assert store.get_question(question.question_id).state == "answered"
    assert any(
        record.name == "rcp.api.questions" and record.levelname == "ERROR" and record.exc_info
        for record in caplog.records
    )
    assert client.post(url, json={"answer": "a"}).json() == first.json()
    assert app.state.reconcile_question_answers.call_args_list == [call(project_id)] * 2
    assert store.get_question(question.question_id).answer_revision == 1


def test_legacy_project_alias_reaches_canonical_questions(manifest, tmp_path):
    """Reopening loads the durable alias into the catalog's request-path snapshot."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    question = _question(store, project_id)
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO project_aliases(alias_id, canonical_project_id) VALUES (?, ?)",
            ("legacy-project-url", project_id),
        )
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    app.state.reconcile_question_answers = Mock()
    base = "/api/projects/legacy-project-url"
    with signed_in_client(app) as client:
        listed = client.get(f"{base}/chats/chat/questions")
        assert [item["question_id"] for item in listed.json()] == [question.question_id]
        answered = client.post(
            f"{base}/questions/{question.question_id}/answer", json={"choices": ["a"]}
        )
        assert answered.status_code == 200
    assert app.state.reconcile_question_answers.call_args_list == [call(project_id)]


def test_answer_in_archived_chat_is_refused_unstored(questions_api):
    app, client, store, project_id = questions_api
    question = _question(store, project_id)
    store.set_chat_archived(project_id, "chat", store.local_owner.user_id, archived=True)
    response = client.post(
        f"/api/projects/{project_id}/questions/{question.question_id}/answer",
        json={"choices": ["a"]},
    )
    assert response.status_code == 409
    assert store.get_question(question.question_id) == question
    app.state.reconcile_question_answers.assert_not_called()


def _plan_card(store, project_id, *, key="plan"):
    return store.create_or_get_question(
        origin=_question(store, project_id, key=f"{key}-origin").origin,
        key=key,
        question="Start this plan?",
        choices=["Approve", "Decline"],
        card={
            "action": {"kind": "experiment_start", "project_id": project_id, "node_id": "node"},
            "pinned": {},
        },
    )


def test_plan_card_names_its_started_and_current_episode(questions_api):
    _app, client, store, project_id = questions_api
    question = _plan_card(store, project_id)
    open_card = _plan_card(store, project_id, key="open")
    store.create_episode(_episode(store, "started", project_id=project_id))
    assert store.claim_approval_card(question.question_id)
    store.settle_approval_card(
        question.question_id, {"outcome": "approved", "result": {"episode_id": "started"}}
    )

    def cards():
        listed = client.get(f"/api/projects/{project_id}/chats/chat/questions").json()
        return {item["question_id"]: item["card"] for item in listed if item["card"]}

    shown = cards()
    assert shown[open_card.question_id]["started_episode_id"] is None
    assert shown[open_card.question_id]["current_episode_id"] is None
    assert shown[question.question_id]["started_episode_id"] == "started"
    assert shown[question.question_id]["current_episode_id"] == "started"
    assert "result" not in shown[question.question_id]["result"]

    store.end_episode_without_report("started", ending="exhausted", diagnostic=None)
    store.create_episode(_episode(store, "continued", project_id=project_id))
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET continues_episode_id='started' WHERE episode_id='continued'"
        )

    shown = cards()
    assert shown[question.question_id]["started_episode_id"] == "started"
    assert shown[question.question_id]["current_episode_id"] == "continued"


def test_parent_holder_is_hidden_and_cannot_be_answered_by_human(questions_api):
    _, client, store, project_id = questions_api
    store.create_episode(_episode(store, "child", project_id=project_id))
    question = _question(store, project_id, owner_kind="episode", owner_id="child")
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET held_by='parent', held_at=? WHERE question_id=?",
            (store.now(), question.question_id),
        )
    base = f"/api/projects/{project_id}"
    assert client.get(f"{base}/episodes/child/questions").json() == []
    for action, body in (("answer", {"answer": "a"}), ("dismiss", {})):
        response = client.post(f"{base}/questions/{question.question_id}/{action}", json=body)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "question_with_agent"


def test_question_projection_preserves_original_and_answer_provenance(questions_api):
    _, client, store, project_id = questions_api
    question = _question(store, project_id)
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET shown_question=?, details=?, shown_details=? WHERE question_id=?",
            (
                "Which dataset best measures recall?",
                "Original context",
                "Reviewed context",
                question.question_id,
            ),
        )
    response = client.get(f"/api/projects/{project_id}/chats/chat/questions").json()[0]
    assert response["question"] == "Which dataset best measures recall?"
    assert response["asked_question"] == question.question
    assert response["details"] == "Reviewed context"
    assert response["asked_details"] == "Original context"
    assert response["held_by"] == "human"
    assert response["answered_by"] is None
    assert not response["can_send_back"]
    answered = client.post(
        f"/api/projects/{project_id}/questions/{question.question_id}/answer", json={"answer": "a"}
    )
    assert answered.json()["answered_by"] == "human"


def test_send_back_refuses_non_child_question(questions_api):
    _, client, store, project_id = questions_api
    question = _question(store, project_id)
    response = client.post(
        f"/api/projects/{project_id}/questions/{question.question_id}/send-back", json={}
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "question_not_child"


def test_send_back_gates_live_parent_chat_and_legacy_child(manifest, tmp_path, monkeypatch):
    from .helpers import wait_for_task
    from .test_episode_mailbox_relay import _orchestrator_question, _started
    from .test_work_episode_controls import _Member

    member = _Member(manifest, tmp_path, monkeypatch)
    member.provider_ready()
    member.settling_orchestrator()
    store = member.store
    episode_id = _started(member)
    episode = store.episode(episode_id)
    assert episode is not None and episode.root_operation_id is not None
    wait_for_task(store, episode.root_operation_id, expect="succeeded")
    member.turn("busy-parent-turn")
    question = _orchestrator_question(member, episode_id, episode.root_operation_id, "gates")
    route = f"/api/projects/{member.project_id}/questions/{question.question_id}/send-back"

    def refused(code):
        response = member.client.post(route, json={})
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == code

    refused("question_with_agent")
    store.escalate_question(question.question_id)
    parent = next(
        thread
        for thread in store.ensure_agent_threads(
            store.local_owner.user_id, [member.project_id], default_names=("Agent",)
        )
        if thread.project_id == member.project_id
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,'$.chat_id',?) WHERE operation_id='kickoff-turn'",
            (parent.thread_id,),
        )
    store.close_agent_thread(parent.thread_id, reason="test")
    refused("thread_closed")
    store.ensure_agent_threads(
        store.local_owner.user_id, [member.project_id], default_names=("Agent",)
    )
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO chat_display(project_id,chat_id,archived_at) VALUES(?,?,?) "
            "ON CONFLICT(project_id,chat_id) DO UPDATE SET archived_at=excluded.archived_at",
            (member.project_id, parent.thread_id, store.now()),
        )
    refused("chat_archived")
    store.set_chat_archived(
        member.project_id, parent.thread_id, store.local_owner.user_id, archived=False
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET held_at=NULL WHERE question_id=?", (question.question_id,)
        )
    sent_back = member.client.post(route, json={})
    assert sent_back.status_code == 200, sent_back.text
    assert sent_back.json()["held_by"] == "parent"
    retried = member.client.post(route, json={})
    assert retried.status_code == 200, retried.text
    assert retried.json()["held_at"] == sent_back.json()["held_at"]
    with store.connection() as connection:
        senders = connection.execute(
            "SELECT sender_task_id FROM auto_research_messages "
            "WHERE source_ref=? AND item_kind='question'",
            (question.question_id,),
        ).fetchall()
    assert senders and {row[0] for row in senders} == {question.origin.operation_id}
    from rcp.storage.questions import migrate_parent_mail_senders

    with store.connection() as connection:
        connection.execute(
            "UPDATE auto_research_messages SET sender_task_id=NULL WHERE source_ref=?",
            (question.question_id,),
        )
        migrate_parent_mail_senders(connection)
        repaired = connection.execute(
            "SELECT DISTINCT sender_task_id FROM auto_research_messages WHERE source_ref=?",
            (question.question_id,),
        ).fetchall()
    assert [row[0] for row in repaired] == [question.origin.operation_id]
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET held_by='human' WHERE question_id=?", (question.question_id,)
        )
    refused("question_sent_back")
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET sent_back=0 WHERE question_id=?", (question.question_id,)
        )
    store.end_episode_without_report(episode_id, ending="exhausted")
    refused("question_needs_continuation")


def test_parent_held_question_prevents_ended_chain_continuation(questions_api, monkeypatch):
    from unittest.mock import Mock

    from rcp.api import questions

    _, client, store, project_id = questions_api
    continuation = Mock()
    monkeypatch.setattr(questions, "continue_ended_episode", continuation)
    store.create_episode(_episode(store, "mixed", project_id=project_id))
    parent, human = (
        _question(store, project_id, owner_kind="episode", owner_id="mixed", key=key)
        for key in ("parent", "human")
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET held_by='parent',held_at=? WHERE question_id=?",
            (store.now(), parent.question_id),
        )
    store.end_episode_without_report("mixed", ending="exhausted")
    base = f"/api/projects/{project_id}"
    [card] = client.get(f"{base}/episodes/mixed/questions").json()
    assert card["question_id"] == human.question_id
    assert card["answer_continues"] is None
    answered = client.post(f"{base}/questions/{human.question_id}/answer", json={"answer": "a"})
    assert answered.status_code == 200, answered.text
    continuation.assert_not_called()


@pytest.mark.parametrize("archived", [False, True])
def test_child_question_goes_to_the_human_when_its_parent_cannot_take_a_turn(
    questions_api, archived
):
    _, _client, store, project_id = questions_api
    _child_of_chat(store, project_id, "parent-chat")
    if archived:
        with store.connection() as connection:
            connection.execute(
                "INSERT INTO chat_display(project_id,chat_id,archived_at) VALUES(?,?,?) "
                "ON CONFLICT(project_id,chat_id) DO UPDATE SET archived_at=excluded.archived_at",
                (project_id, "parent-chat", store.now()),
            )
    question = _question(store, project_id, owner_kind="episode", owner_id="child")
    assert question.held_by == ("human" if archived else "parent")
