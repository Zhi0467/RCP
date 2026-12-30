from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from rcp.api.tasks import _agent_task_response
from rcp.background import BackgroundAgentTasks
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.service import MESSAGE_INPUT_FIELDS, RunRequest, resolve_dispatch_authority
from rcp.storage import AgentTaskRecord, AppStore
from rcp.storage.question_models import QuestionOrigin
from tests.test_auto_research_children_storage import _identity, _project


def _task(store: AppStore, operation_id: str, watcher_ids: list[str]) -> AgentTaskRecord:
    now = store.now()
    return AgentTaskRecord(
        operation_id=operation_id,
        project_id="project",
        kind="node_chat",
        status="queued",
        request={
            "chat_id": "chat",
            "node_id": "exp-one",
            "provider": "codex",
            "model": "gpt-5",
            "reasoning": "medium",
            "run_on": "backend",
            "run_truth_scope": ["state"],
            "mode": "work",
            "trigger": "watcher",
            "patch_kind": "work",
            "control_node_id": None,
            "workflow_ids": [],
            "skill_ids": [],
            "invoked_workflow_ids": [],
            "invoked_skill_ids": [],
            "resolved_skill_packages": [],
            "watcher_ids": watcher_ids,
        },
        created_at=now,
        updated_at=now,
        status_message="Queued watcher wake.",
    )


def _completed_chat_turn(store, operation_id, session_id, *, request_updates=None):
    task = _task(store, operation_id, [])
    task.request.update({"trigger": "human", **(request_updates or {})})
    task = AgentTaskRecord.model_validate(task.model_dump(exclude={"runtime_id"}))
    store.create_agent_task(task)
    store.mark_agent_task_running(operation_id)
    store.checkpoint_agent_task(
        operation_id,
        native_session_id=session_id,
        stage_machine_id="",
        stage_root=str(store.path.parent / "chat-stage"),
    )
    store.complete_agent_task(operation_id, applied_revision=None, result={})
    return store.agent_task(operation_id)


def _answered(store, *, mode="work"):
    _project(store)
    record = _task(store, "origin", []).model_copy(
        update={
            "request": {
                **_task(store, "origin", []).request,
                "trigger": "human",
                "mode": mode,
            }
        }
    )
    record = record.model_copy(
        update={
            "authorized_by": _identity(store),
            "dispatch_authority": resolve_dispatch_authority(
                record.kind, RunRequest.model_validate(record.request)
            ),
        }
    )
    store.create_agent_task(record)
    store.mark_agent_task_running("origin")
    store.checkpoint_agent_task(
        "origin",
        native_session_id="origin-session",
        stage_machine_id=BACKEND_MACHINE_ID,
        stage_root=str(store.path.parent / "chat-stage"),
    )
    store.complete_agent_task("origin", applied_revision=None, result={})
    task = store.agent_task("origin")
    if mode == "work":
        store.bind_agent_task_write_scope(
            task.operation_id,
            project_id=task.project_id,
            stage_machine_id=task.stage_machine_id or "",
            stage_root=task.stage_root,
            fingerprint="a" * 64,
        )
    question = store.create_or_get_question(
        origin=QuestionOrigin(
            owner_kind="chat",
            project_id="project",
            owner_id="chat",
            operation_id="origin",
            provider="codex",
            native_session_id="origin-session",
            stage_root=task.stage_root,
            stage_machine_id=task.stage_machine_id,
            capability=task.dispatch_authority.task_contract,
            write_scope_fingerprint="a" * 64 if mode == "work" else None,
            graph_target=task.graph_target,
        ),
        key="choice",
        question="Which route?",
    )
    return store.answer_question(
        question.question_id, answer="Use route A", resolved_by=_identity(store)
    )


def test_answer_uses_origin_binding_despite_new_chat_settings(tmp_path, monkeypatch):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    latest = _completed_chat_turn(
        store,
        "latest",
        "different-session",
        request_updates={
            "provider": "claude",
            "model": "different-model",
            "run_truth_scope": [],
        },
    )
    task = store.admit_chat_question_followup(question.question_id)
    assert task.native_session_id == "origin-session" != latest.native_session_id
    assert task.request["provider"] == "codex"
    assert task.request["run_truth_scope"] == ["state"]
    assert task.request["mode"] == "work"
    assert task.request["message"] == "Use route A"
    assert task.graph_target == question.origin.graph_target
    assert task.stage_root == question.origin.stage_root
    assert task.dispatch_authority == store.agent_task("origin").dispatch_authority
    assert store.agent_task_continuation_cause(task.operation_id) == "message_wake"
    assert store.get_question(question.question_id).followup_operation_id == task.operation_id
    from rcp.background import BackgroundAgentTasks

    launches = []
    engine = BackgroundAgentTasks(store, lambda *args: None)
    monkeypatch.setattr(engine, "admit_provider_task", lambda *args, **kwargs: None)

    def capture(record, request, **kwargs):
        launches.append((record, request, kwargs))
        return record

    monkeypatch.setattr(engine, "_spawn_record", capture)
    engine.launch_admitted(task.operation_id)
    launched, request, binding = launches[0]
    assert request.session_id == question.origin.native_session_id
    assert request.provider == question.origin.provider
    assert request.run_truth_scope == ["state"]
    assert launched.graph_target == question.origin.graph_target
    assert launched.dispatch_authority.task_contract == question.origin.capability
    assert binding["continuation"] == "message_wake"


@pytest.mark.parametrize("gone", [False, True])
def test_answer_to_a_commented_turn_is_an_ordinary_turn(tmp_path, gone):
    """Every turn end versions its session's changed artifacts, so the answer needs no comment
    binding and an artifact gone since the comment never refuses it.
    """
    from rcp.service import ArtifactContextRequest
    from rcp.storage import Artifact

    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    if not gone:
        store.create_artifact(
            Artifact(
                artifact_id="a" * 24,
                project_id="project",
                supplier="turn",
                supplier_id="origin",
                source_name="page.html",
                media_type="text/html",
                created_at=store.now(),
                origin_operation_id="origin",
                chat_id="chat",
            ),
            data=b"<p>v1</p>",
        )
    context = ArtifactContextRequest(operation_id="origin", artifact_id="a" * 24)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json = json_set(request_json, "
            "'$.artifact_context', json(?)) WHERE operation_id = 'origin'",
            (context.model_dump_json(),),
        )
    followup = store.admit_chat_question_followup(question.question_id)
    carried = RunRequest.model_validate(followup.request)
    assert carried.artifact_context is None
    assert carried.artifact_edit is None


@pytest.mark.parametrize("browser_requested", [True, False])
def test_answer_turn_takes_the_chat_browser_choice_at_admission(tmp_path, browser_requested):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json = json_set(request_json, "
            "'$.browser_requested', json(?)) WHERE operation_id = 'origin'",
            ("false" if browser_requested else "true",),
        )
    store.set_chat_browser_requested("project", "chat", browser_requested=browser_requested)
    task = store.admit_chat_question_followup(question.question_id)
    assert task.request["browser_requested"] is browser_requested


@pytest.mark.parametrize("mode", ["work", "discuss"])
def test_answer_claim_is_atomic_under_duplicate_and_restart_admission(tmp_path, mode):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store, mode=mode)
    reopened = AppStore(store.path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = list(
            pool.map(
                lambda _: reopened.admit_chat_question_followup(question.question_id), range(2)
            )
        )
    admitted = [task for task in tasks if task is not None]
    assert len(admitted) == 1
    followup = admitted[0]
    assert followup.dispatch_authority is not None
    assert followup.request["mode"] == mode
    assert followup.dispatch_authority.task_contract == question.origin.capability
    if mode == "discuss":
        assert followup.dispatch_authority.scope.patch_kind is None
        assert followup.write_scope_fingerprint is None
    assert AppStore(store.path).admit_chat_question_followup(question.question_id) is None


def test_answer_waits_for_settlement_and_receipt_prevents_followup(tmp_path):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    with store.connection() as connection:
        connection.execute("UPDATE graph_runs SET status='running' WHERE operation_id='origin'")
    with pytest.raises(ValueError, match="question_origin_unsettled"):
        store.admit_chat_question_followup(question.question_id)
    assert store.get_question(question.question_id).followup_operation_id is None
    store.record_question_receipt(
        question.question_id, answer_revision=1, operation_id="origin", request_id="next"
    )
    assert store.admit_chat_question_followup(question.question_id) is None


def test_failed_insert_rolls_back_answer_claim(tmp_path, monkeypatch):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)

    def refuse(*args, **kwargs):
        raise ValueError("admission_refused")

    monkeypatch.setattr(store, "_insert_agent_task", refuse)
    with pytest.raises(ValueError, match="admission_refused"):
        store.admit_chat_question_followup(question.question_id)
    assert store.get_question(question.question_id).followup_operation_id is None


def _project_chat_question(manifest, tmp_path, *, mode="work"):
    import json
    from uuid import uuid4

    from tests.helpers import create_named_app

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "app-data")
    service = app.state.service
    store = AppStore(tmp_path / "question-store.sqlite3")
    question = _answered(store, mode=mode)
    chat_id = str(uuid4())
    task = store.agent_task("origin")
    request = {**task.request, "chat_id": chat_id, "chat_scope": "project", "node_id": None}
    request["message"] = "Pick a route"
    origin = question.origin.model_copy(update={"owner_id": chat_id})
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET kind='project_chat',request_json=? WHERE operation_id='origin'",
            (json.dumps(request),),
        )
        connection.execute(
            "UPDATE questions SET owner_id=?,origin_json=? WHERE question_id=?",
            (chat_id, origin.model_dump_json(), question.question_id),
        )
    return service, store, store.get_question(question.question_id), chat_id


def test_projection_retries_once_and_followup_exchange_does_not_duplicate_answer(
    manifest, tmp_path, monkeypatch
):
    """A second settlement still retries admission without reopening publication. Publication is
    simulated as succeeding before the SQLite marker committed, and the answer projected before
    admission already names its follow-up's turn.
    """
    from types import SimpleNamespace

    from rcp.runs.chat import (
        _append_chat_exchange,
        project_chat_question_answer,
        reconcile_chat_question_answers,
    )

    service, store, question, chat_id = _project_chat_question(manifest, tmp_path)
    project_chat_question_answer(service, store, question)
    assert store.get_question(question.question_id).answer_projected_revision == 1

    def unexpected_publication(*args, **kwargs):
        raise AssertionError("already projected answer opened a workspace transaction")

    with monkeypatch.context() as patch:
        patch.setattr(service.history.workspace, "transaction", unexpected_publication)
        with store.connection() as connection:
            connection.execute("UPDATE graph_runs SET status='running' WHERE operation_id='origin'")
        statuses = reconcile_chat_question_answers(
            AppStore(store.path),
            SimpleNamespace(admit_provider_task=lambda *_args, **_kwargs: None),
            lambda _: service,
        )
        assert statuses == {question.question_id: "question_origin_unsettled"}
        project_chat_question_answer(service, AppStore(store.path), question)
    store.complete_agent_task("origin", applied_revision=None, result={})

    with store.connection() as connection:
        connection.execute("UPDATE questions SET answer_projected_revision=0")
    with monkeypatch.context() as patch:
        patch.setattr(service.history.workspace, "publish", unexpected_publication)
        project_chat_question_answer(service, AppStore(store.path), question)
    assert store.get_question(question.question_id).answer_projected_revision == 1
    followup = store.admit_chat_question_followup(question.question_id)
    prompt, answer = service.chat_transcript(chat_id).messages
    assert prompt.operation_id == "origin"
    assert answer.operation_id == followup.operation_id
    _append_chat_exchange(
        service,
        RunRequest.model_validate(followup.request),
        "Understood",
        "origin-session",
        None,
        execution=SimpleNamespace(store=store, operation_id=followup.operation_id),
    )
    store.mark_agent_task_running(followup.operation_id)
    store.complete_agent_task(followup.operation_id, applied_revision=None, result={})
    with monkeypatch.context() as patch:
        patch.setattr(service.history.workspace, "transaction", unexpected_publication)
        assert reconcile_chat_question_answers(AppStore(store.path), None, lambda _: service) == {}
    transcript = service.chat_transcript(chat_id)
    assert [(item.role, item.text) for item in transcript.messages] == [
        ("user", "Pick a route"),
        ("user", "Use route A"),
        ("assistant", "Understood"),
    ]


def test_answer_admission_continues_the_origin_session(manifest, tmp_path, monkeypatch):
    """A first-turn origin request has no session, yet login selection must still see the bound
    session the follow-up continues.
    """
    from rcp.background import BackgroundAgentTasks
    from rcp.runs.chat import reconcile_chat_question_answers

    from .helpers import fake_launch_admitted

    service, store, question, _ = _project_chat_question(manifest, tmp_path)
    admitted = []
    tasks = BackgroundAgentTasks(store, lambda *_args: pytest.fail("no provider starts"))
    monkeypatch.setattr(
        tasks, "admit_provider_task", lambda _project, request, **_: admitted.append(request)
    )
    fake_launch_admitted(monkeypatch, tasks)
    reconcile_chat_question_answers(AppStore(store.path), tasks, lambda _: service)
    assert store.agent_task("origin").request.get("session_id") is None
    assert [request.session_id for request in admitted] == ["origin-session"]


@pytest.mark.parametrize("mode", ["work", "discuss"])
@pytest.mark.parametrize("invocation_kind", ["official", "provider"])
def test_answer_does_not_reinvoke_a_now_disabled_origin_skill(
    manifest, tmp_path, monkeypatch, mode, invocation_kind
):
    import json

    from rcp.background import BackgroundAgentTasks
    from rcp.runs.chat import reconcile_chat_question_answers
    from rcp.skill_registry import SkillDefaults, official_registry
    from tests.helpers import fake_launch_admitted
    from tests.test_api import _persist_skill_defaults

    service, store, question, _ = _project_chat_question(manifest, tmp_path, mode=mode)
    invocations = {
        "invoked_workflow_ids": ["research-graph-audit"],
        "invoked_skill_ids": ["graph-audit"],
        "invoked_provider_skill_names": ["native-note"],
        "resolved_provider_skills": [
            {
                "provider": "codex",
                "machine": "backend",
                "provider_version": "1",
                "inventory_hash": "old",
                "name": "native-note",
                "label": "Native note",
                "description": "A previous turn's native invocation",
            }
        ],
    }
    for field in invocations:
        if ("provider" in field) != (invocation_kind == "provider"):
            invocations[field] = []
    origin = store.agent_task("origin")
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=? WHERE operation_id='origin'",
            (
                json.dumps(
                    {
                        **origin.request,
                        **official_registry()
                        .resolve(skill_ids=["graph-audit"])
                        .model_dump(mode="json"),
                        **invocations,
                    }
                ),
            ),
        )
    _persist_skill_defaults(service, SkillDefaults(workflow_ids=[], skill_ids=["evidence-triage"]))
    with pytest.raises(ValueError):
        service.resolve_skill_request(RunRequest.model_validate({**origin.request, **invocations}))
    admitted = []
    launched = []
    tasks = BackgroundAgentTasks(store, lambda *_: pytest.fail("No provider starts"))

    def admit(_project, request, **kwargs):
        admitted.append(service.resolve_skill_request(request))

    monkeypatch.setattr(tasks, "admit_provider_task", admit)
    fake_launch_admitted(monkeypatch, tasks, launched.append)
    result = reconcile_chat_question_answers(store, tasks, lambda _: service)
    assert result == {question.question_id: "admitted"}
    operation_id = store.get_question(question.question_id).followup_operation_id
    followup = store.agent_task(operation_id)
    assert launched == [operation_id]
    assert followup.native_session_id == origin.native_session_id
    assert followup.stage_root == origin.stage_root
    assert followup.dispatch_authority == origin.dispatch_authority
    assert admitted[0].session_id == origin.native_session_id
    assert admitted[0].skill_ids == ["evidence-triage"]
    assert [item.id for item in admitted[0].resolved_skill_packages] == ["evidence-triage"]
    for field in invocations:
        assert followup.request[field] == [] and getattr(admitted[0], field) == []
        assert store.agent_task("origin").request[field] == invocations[field]
    store.mark_agent_task_running(operation_id)
    store.complete_agent_task(operation_id, applied_revision=None, result={})
    assert reconcile_chat_question_answers(store, tasks, lambda _: service) == {}
    assert launched == [operation_id]


@pytest.mark.parametrize("projection_first", [False, True])
def test_approval_answer_keeps_question_identity_through_followup(
    manifest, tmp_path, projection_first
):
    from types import SimpleNamespace

    from rcp.runs.chat import _append_chat_exchange, project_chat_question_answer

    service, store, original, chat_id = _project_chat_question(manifest, tmp_path)
    question = store.create_or_get_question(
        origin=original.origin,
        key="approval",
        question="Allow?",
        choices=["Approve", "Decline"],
        card={
            "action": {
                "kind": "truth_scope",
                "project_id": "project",
                "alias": "state",
                "writable": True,
            },
            "pinned": {"writable": False},
        },
    )
    store.settle_approval_card(question.question_id, {"outcome": "declined"})
    question = store.get_question(question.question_id)
    if projection_first:
        project_chat_question_answer(service, store, question)
    followup = store.admit_chat_question_followup(question.question_id)
    assert followup.request["message"] == "declined"
    _append_chat_exchange(
        service,
        RunRequest.model_validate(followup.request),
        "Understood",
        "origin-session",
        None,
        execution=SimpleNamespace(store=store, operation_id=followup.operation_id),
    )
    project_chat_question_answer(service, store, question)
    messages = service.chat_transcript(chat_id).messages
    answers = [item for item in messages if item.question_id == question.question_id]
    assert len(answers) == 1
    assert (answers[0].role, answers[0].text) == ("user", "declined")
    assert answers[0].operation_id == followup.operation_id
    assert all(item.question_id is None for item in messages if item.role == "assistant")


@pytest.mark.parametrize("question_id", [None, "older-question"])
def test_old_transcript_records_preserve_optional_question_identity(question_id):
    """The old writer recorded questionId on projected answers and omitted it on ordinary messages;
    both keep their original meaning.
    """
    from rcp.service import _chat_message_from_record, _StoredChatRecord

    record = _StoredChatRecord.model_validate(
        {
            "sessionId": "chat",
            "chatScope": "project",
            "timestamp": "2026-01-01T00:00:00Z",
            "uuid": "message",
            "type": "user",
            "role": "user",
            "text": "declined",
            **({"questionId": question_id} if question_id else {}),
        }
    )
    message = _chat_message_from_record(record)
    assert message.question_id == question_id
    assert ("question_id" in message.model_dump()) == (question_id is not None)


@pytest.mark.parametrize("recovery", [False, True])
def test_task_projection_identifies_answer_before_transcript_refresh(tmp_path, recovery):
    from rcp.api.tasks import _agent_task_response
    from rcp.background import BackgroundAgentTasks

    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    task = store.admit_chat_question_followup(question.question_id)
    if recovery:
        store.fail_agent_task(task.operation_id, "Provider interrupted")
        task = task.model_copy(
            update={
                "operation_id": "answer-recovery",
                "parent_operation_id": task.operation_id,
                "attempt": 2,
            }
        )
        store.create_agent_task(task, continuation_cause="retry")
    background = BackgroundAgentTasks(store, lambda *_args: None)
    response = _agent_task_response(store, task, background)
    assert response["question_id"] == question.question_id
    assert "question_id" not in response["request"]
    assert "question_id" not in _agent_task_response(store, store.agent_task("origin"), background)


@pytest.mark.parametrize("recovery", [False, True])
def test_task_list_batches_question_bindings(tmp_path, monkeypatch, recovery):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from rcp.api.tasks import agent_tasks
    from rcp.background import BackgroundAgentTasks

    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    followup = store.admit_chat_question_followup(question.question_id)
    answer_ids = {followup.operation_id}
    if recovery:
        store.fail_agent_task(followup.operation_id, "Provider interrupted")
        child = followup.model_copy(
            update={
                "operation_id": "answer-recovery",
                "parent_operation_id": followup.operation_id,
                "attempt": 2,
            }
        )
        store.create_agent_task(child, continuation_cause="retry")
        answer_ids.add(child.operation_id)
    background = BackgroundAgentTasks(store, lambda *_args: None)
    monkeypatch.setattr("rcp.api.tasks.require_registered_project", lambda *_args: None)
    monkeypatch.setattr(
        "rcp.api.tasks.get_identity_access",
        lambda _: SimpleNamespace(acting_user=lambda _: _identity(store)),
    )
    connection_factory = store.connection
    queries = []

    @contextmanager
    def traced_connection():
        with connection_factory() as connection:
            connection.set_trace_callback(queries.append)
            yield connection

    monkeypatch.setattr(store, "connection", traced_connection)
    rows = agent_tasks("project", None, catalog=None, store=store, background_tasks=background)
    assert {row["operation_id"]: row.get("question_id") for row in rows} == {
        "origin": None,
        **dict.fromkeys(answer_ids, question.question_id),
    }
    assert len([sql for sql in queries if "JOIN lineage" in sql]) == 1
    queries.clear()
    assert store.questions_for_followups([]) == {}
    assert queries == []


def test_unclaimed_episode_answer_names_no_followup(manifest, tmp_path):
    """A continuation may claim an Experiment answer under its own id, so none is guessed."""
    from rcp.runs.chat import project_chat_question_answer

    service, store, question, chat_id = _project_chat_question(manifest, tmp_path)
    origin = question.origin.model_copy(update={"owner_kind": "episode"})
    project_chat_question_answer(service, store, question.model_copy(update={"origin": origin}))
    (answer,) = service.chat_transcript(chat_id).messages
    assert answer.operation_id is None


@pytest.mark.parametrize("mode", ["work", "discuss"])
def test_answer_follows_its_asking_prompt(manifest, tmp_path, mode):
    from types import SimpleNamespace

    from rcp.runs.chat import _append_chat_exchange, project_chat_question_answer

    service, store, question, chat_id = _project_chat_question(manifest, tmp_path, mode=mode)
    project_chat_question_answer(service, store, question)
    project_chat_question_answer(service, AppStore(store.path), question)
    request = RunRequest.model_validate(store.agent_task("origin").request)
    _append_chat_exchange(
        service,
        request,
        "Done",
        "origin-session",
        None,
        execution=SimpleNamespace(store=store, operation_id="origin"),
    )
    messages = service.chat_transcript(chat_id).messages
    assert all(item.mode == mode for item in messages)
    expected = [("user", request.message), ("user", "Use route A"), ("assistant", "Done")]
    assert [(item.role, item.text) for item in messages] == expected
    by_time = sorted(messages, key=lambda item: item.timestamp)
    assert [(item.role, item.text) for item in by_time] == expected
    assert store.get_question(question.question_id).answer_projected_revision == 1


@pytest.mark.parametrize(
    "state,code",
    [
        ("occupied", "question_session_occupied"),
        ("paused", "question_session_paused"),
        ("remote_unresolved", "question_provider_liveness_unresolved"),
    ],
)
def test_followup_defers_without_claim_while_original_binding_is_held(tmp_path, state, code):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    if state == "remote_unresolved":
        with store.connection() as connection:
            connection.execute(
                "UPDATE graph_runs SET stage_machine_id='worker' WHERE operation_id='origin'"
            )
            origin = question.origin.model_copy(update={"stage_machine_id": "worker"})
            connection.execute(
                "UPDATE questions SET origin_json=? WHERE question_id=?",
                (origin.model_dump_json(), question.question_id),
            )
        store.begin_remote_provider_pass(
            "origin",
            "worker",
            question.origin.stage_root,
            question.origin.stage_root + "/provider.pid",
        )
    else:
        task = _task(store, "held", []).model_copy(
            update={"request": {**_task(store, "held", []).request, "trigger": "human"}}
        )
        store.create_agent_task(task)
        if state == "paused":
            with store.connection() as connection:
                connection.execute(
                    "UPDATE graph_runs SET status='paused',native_session_id='origin-session' WHERE operation_id='held'"
                )
    with pytest.raises(ValueError, match=code):
        store.admit_chat_question_followup(question.question_id)
    assert store.get_question(question.question_id).followup_operation_id is None


@pytest.mark.parametrize("delivered", [False, True])
def test_restart_reconciliation_requires_client_acknowledgement(tmp_path, monkeypatch, delivered):
    from types import SimpleNamespace

    from rcp.agents import AgentProcessControl
    from rcp.agents.command_mailbox import CommandTurnIdentity
    from rcp.background import AgentTaskExecution, BackgroundAgentTasks
    from rcp.runs.chat import reconcile_chat_question_answers
    from rcp.runs.questions import work_command_handler

    from .helpers import fake_launch_admitted
    from .test_ask_protocol import ask_request

    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    with store.connection() as connection:
        connection.execute("UPDATE graph_runs SET status='running' WHERE operation_id='origin'")
    handler = work_command_handler(
        AgentTaskExecution(operation_id="origin", store=store, control=AgentProcessControl()),
        None,
    )
    identity = CommandTurnIdentity(
        episode_id=None, task_id="origin", turn_id="origin", authority="broker"
    )
    request = ask_request(arguments={"question": "Which route?"})
    offered = handler(request, identity)
    assert offered.result["state"] == "answered"
    if delivered:
        acknowledgement = handler(
            request.model_copy(
                update={"request_id": "d" * 32, "receipt_token": offered.result["receipt_token"]}
            ),
            identity,
        )
        assert acknowledgement.status == "ok"
    store.complete_agent_task("origin", applied_revision=None, result={})
    projections = []
    monkeypatch.setattr(
        "rcp.runs.chat.project_chat_question_answer",
        lambda service, store, question: projections.append(question.question_id),
    )
    launches = []
    restarted = AppStore(store.path)
    tasks = BackgroundAgentTasks(restarted, lambda *_args: pytest.fail("no provider starts"))
    monkeypatch.setattr(tasks, "admit_provider_task", lambda *_args, **_kwargs: None)
    fake_launch_admitted(monkeypatch, tasks, launches.append)
    statuses = reconcile_chat_question_answers(
        restarted,
        tasks,
        lambda _: SimpleNamespace(for_graph_target=lambda target: None),
    )
    assert statuses == {question.question_id: "received" if delivered else "admitted"}
    assert projections == [question.question_id]
    resolved = store.get_question(question.question_id)
    assert resolved.client_receipt_revision == (1 if delivered else None)
    if delivered:
        assert launches == []
        assert resolved.followup_operation_id is None
    else:
        assert resolved.followup_operation_id is not None
        assert launches == [resolved.followup_operation_id]


def test_restart_preserves_claimed_question_task_before_first_dispatch(tmp_path, monkeypatch):
    from rcp.background import BackgroundAgentTasks

    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    admitted = store.admit_chat_question_followup(question.question_id)
    engine = BackgroundAgentTasks(AppStore(store.path), lambda *args: None)
    monkeypatch.setattr(engine, "_schedule_remote_reconciliation", lambda **kwargs: None)
    engine.recover_at_startup()
    assert engine.store.agent_task(admitted.operation_id).status == "queued"
    assert (
        engine.store.get_question(question.question_id).followup_operation_id
        == admitted.operation_id
    )


def test_recovery_retains_answer_origin_before_scope_is_bound(tmp_path):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    admitted = store.admit_chat_question_followup(question.question_id)
    store.fail_agent_task(admitted.operation_id, "Provider stopped before scope binding.")
    recovery = admitted.model_copy(
        update={
            "operation_id": "answer-recovery",
            "parent_operation_id": admitted.operation_id,
            "attempt": 2,
            "status": "queued",
            "error": None,
            "finished_at": None,
        }
    )
    store.create_agent_task(recovery, continuation_cause="retry")
    assert store.agent_task(recovery.operation_id).write_scope_fingerprint is None
    inherited = store.question_for_followup(recovery.operation_id)
    assert inherited.question_id == question.question_id
    assert inherited.origin == question.origin


@pytest.mark.parametrize("mode", ["work", "discuss"])
def test_question_receipt_keeps_asking_mode(tmp_path, mode):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store, mode=mode)
    store.record_agent_task_receipt(
        "origin",
        "question_answer_acknowledged",
        {"question_id": question.question_id, "answer_revision": 1, "request_id": "client"},
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,'$.mode',?) "
            "WHERE operation_id='origin'",
            ("work" if mode == "discuss" else "discuss",),
        )
    assert not store.record_question_continuation_receipt(
        question.question_id, answer_revision=1, operation_id="origin", request_id="client"
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,'$.mode',?) "
            "WHERE operation_id='origin'",
            (mode,),
        )
    assert store.record_question_continuation_receipt(
        question.question_id, answer_revision=1, operation_id="origin", request_id="client"
    )


@pytest.mark.parametrize("refusal", ["chat_archived", "thread_closed"])
def test_archived_question_answer_creates_no_followup(tmp_path, refusal):
    from rcp.storage import AgentTaskAdmissionConflict

    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    if refusal == "chat_archived":
        store.set_chat_archived("project", "chat", "member", archived=True)
    else:
        with store.connection() as connection:
            connection.execute(
                "INSERT INTO agent_threads(thread_id,user_id,kind,project_id,created_at,closed_at) "
                "VALUES('chat','member','project','project',?,?)",
                (store.now(), store.now()),
            )
    with pytest.raises(AgentTaskAdmissionConflict, match=refusal):
        store.admit_chat_question_followup(question.question_id)
    assert store.get_question(question.question_id).followup_operation_id is None
    with store.connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM graph_runs").fetchone()[0] == 1


def test_followup_refuses_an_origin_session_the_sweep_marked(tmp_path):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    with store.connection() as connection:
        connection.execute("DELETE FROM graph_run_receipts WHERE operation_id = 'origin'")
        connection.execute(
            "INSERT INTO provider_session_sweeps "
            "(provider, execution_machine, native_session_id, marked_at) VALUES (?, ?, ?, ?)",
            ("codex", BACKEND_MACHINE_ID, "origin-session", store.now()),
        )
    with pytest.raises(ValueError, match="question_origin_session_unavailable"):
        store.admit_chat_question_followup(question.question_id)


_CARRIED_FIELDS = {
    "browser_requested",
    "timezone",
    "provider",
    "run_truth_scope",
    "model",
    "reasoning",
    "fast",
    "run_on",
    "chat_scope",
    "node_id",
    "chat_id",
    "session_id",
    "fork_session_id",
    "fork_source_cwd",
    "fork_source_machine_id",
    "fork_source_operation_id",
    "started_from_operation_id",
    "mode",
    "focus",
    "isolation_owner_episode_id",
    "code_worktree",
    "graph_isolation",
    "branch_name",
    "worktree",
    "worktree_integration",
    "worktree_integration_target",
    "trigger",
    "patch_kind",
    "control_node_id",
    "control_revision",
    "control_episode_id",
    "control_invocation",
    "control_invocation_ceiling",
    "charge_turn",
    "control_decision_bundle",
    "control_completion_criteria",
    "control_overridden_blocker_ids",
    "workflow_ids",
    "skill_ids",
    "resolved_skill_packages",
}


def test_every_request_field_is_either_carried_or_one_messages_own():
    """A new field must say whether a turn RCP starts later may copy it."""
    assert _CARRIED_FIELDS.isdisjoint(MESSAGE_INPUT_FIELDS)
    assert set(RunRequest.model_fields) == _CARRIED_FIELDS | MESSAGE_INPUT_FIELDS


def test_answer_turn_leaves_the_asking_messages_own_inputs_behind(tmp_path):
    store = AppStore(tmp_path / "store.sqlite3")
    question = _answered(store)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json = json_patch(request_json, ?) "
            "WHERE operation_id = 'origin'",
            (
                json.dumps(
                    {
                        "sent_comments": {"message": "v3 or v4?", "quotes": []},
                        "source": "voice",
                        "compact_first": True,
                    }
                ),
            ),
        )
    followup = RunRequest.model_validate(
        store.admit_chat_question_followup(question.question_id).request
    )
    assert followup.message == "Use route A"
    assert followup.sent_comments is None
    assert followup.source is None
    assert not followup.compact_first


def test_a_stored_answer_turn_never_shows_the_asking_messages_comments(tmp_path):
    """Answer turns admitted before the fix keep the copied comments on their request."""
    from rcp.api.chats import _sent_comments

    store = AppStore(tmp_path / "store.sqlite3")
    followup = store.admit_chat_question_followup(_answered(store).question_id)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json = json_set(request_json, "
            "'$.sent_comments', json(?))",
            (json.dumps({"message": "v3 or v4?", "quotes": []}),),
        )
    assert _sent_comments(store, store.agent_task("origin")).message == "v3 or v4?"
    assert _sent_comments(store, store.agent_task(followup.operation_id)) is None
    served = _agent_task_response(
        store,
        store.agent_task(followup.operation_id),
        BackgroundAgentTasks(store, lambda *args: None),
    )
    assert served["question_id"] is not None
    assert served["request"]["message"] == "Use route A"
    assert served["request"]["sent_comments"] is None
