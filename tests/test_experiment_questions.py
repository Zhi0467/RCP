from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

import rcp.storage.experiments as experiments_storage
from rcp.background import BackgroundAgentTasks
from rcp.core.transition_models import GraphTargetRef
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.experiment_questions import reconcile_experiment_question_answers
from rcp.runs.provider_login import MachineDependenciesMissing
from rcp.runs.question_snapshots import question_snapshot
from rcp.service import RunRequest, resolve_dispatch_authority
from rcp.storage import AppStore, EpisodeInvocationCeilingReached
from rcp.storage.question_models import QuestionOrigin, question_followup_operation_id

from .helpers import fake_launch_admitted
from .test_experiment_episode_storage import _admit_root, _bind, _identity, _task
from .test_experiment_loop_recorded_finalization import (
    _ANSWER,
    _EPISODE_ID,
    _finalize,
    _recorded_pass,
    _retained_loop_turn,
)


def _question(store, episode_id, operation_id="loop-root"):
    task = store.agent_task(operation_id)
    assert task is not None
    return store.create_or_get_question(
        origin=QuestionOrigin(
            owner_kind="episode",
            project_id=task.project_id,
            owner_id=episode_id,
            operation_id=operation_id,
            provider="codex",
            native_session_id="native-session",
            stage_root="/tmp/exact-experiment-stage",
            capability="work_auto",
            write_scope_fingerprint="a" * 64,
            graph_target=GraphTargetRef(),
        ),
        key="metric",
        question="Which metric?",
    )


@pytest.mark.asyncio
async def test_question_parks_empty_experiment_handoff_without_graph_pause(manifest, tmp_path):
    service, request, execution, _ = await _retained_loop_turn(manifest, tmp_path)
    _question(execution.store, _EPISODE_ID, execution.operation_id)
    events = await _finalize(
        service,
        request,
        execution,
        _recorded_pass(
            json.dumps({"summary": "Waiting for human input", "ops": []}),
            _ANSWER,
            json.dumps({"external": [], "graph": []}),
        ),
    )
    assert not [item for item in events if item["event"] == "error"]
    assert execution.store.episode(_EPISODE_ID).ending is None
    assert execution.store.experiment_has_question_continuation(
        execution.store.agent_task(execution.operation_id).project_id, _EPISODE_ID
    )


def _admit_any(*_args, **_kwargs) -> None:
    return None


async def _no_provider(*_args, **_kwargs):
    raise AssertionError("Question reconciliation tests never start a provider.")
    yield


def _recording_tasks(monkeypatch, store, launches, admit=_admit_any):
    tasks = BackgroundAgentTasks(store, _no_provider)
    monkeypatch.setattr(tasks, "admit_provider_task", admit)
    fake_launch_admitted(monkeypatch, tasks, launches.append)
    return tasks


def _ready_answer(tmp_path: Path, *, ceiling=2):
    store = AppStore(tmp_path / "rcp.sqlite3")
    episode_id, root = _admit_root(store, ceiling=ceiling)
    _bind(store, episode_id, root.operation_id, invocation=1)
    authority = resolve_dispatch_authority("node_chat", RunRequest.model_validate(root.request))
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET write_scope_fingerprint=?, dispatch_authority_json=? "
            "WHERE operation_id=?",
            ("a" * 64, authority.model_dump_json(), root.operation_id),
        )
    store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    question = _question(store, episode_id)
    store.answer_question(question.question_id, answer="Accuracy", resolved_by=_identity(store))
    record = _task(
        store,
        "answer-wake",
        episode_id,
        invocation=2,
        ceiling=ceiling,
        trigger="watcher",
        session_id="native-session",
        stage_root="/tmp/exact-experiment-stage",
    ).model_copy(update={"dispatch_authority": authority})
    record.request["charge_turn"] = False
    return store, episode_id, question, record


def test_answer_wake_claims_once_and_spends_no_experiment_budget(tmp_path):
    store, episode_id, question, record = _ready_answer(tmp_path)
    admitted = store.create_experiment_question_invocation(
        record, question_id=question.question_id, answer_revision=1
    )
    assert admitted is not None
    assert admitted.native_session_id == question.origin.native_session_id
    assert admitted.episode_id == episode_id
    assert store.episode(episode_id).invocations_used == 1
    assert store.get_question(question.question_id).followup_operation_id == record.operation_id
    assert (
        store.create_experiment_question_invocation(
            record.model_copy(update={"operation_id": "duplicate"}),
            question_id=question.question_id,
            answer_revision=1,
        )
        is None
    )
    assert store.episode(episode_id).invocations_used == 1


def test_answer_wake_requires_reauthorization_at_ceiling(tmp_path):
    store, episode_id, question, record = _ready_answer(tmp_path, ceiling=1)
    with pytest.raises(EpisodeInvocationCeilingReached):
        store.create_experiment_question_invocation(
            record, question_id=question.question_id, answer_revision=1
        )
    assert store.episode(episode_id).invocations_used == 1
    assert store.get_question(question.question_id).followup_operation_id is None


def test_continuation_reopens_predecessor_question_without_moving_origin(tmp_path):
    store = AppStore(tmp_path / "rcp.sqlite3")
    episode_id, _ = _admit_root(store)
    question = _question(store, episode_id)
    store.complete_agent_task("loop-root", applied_revision=None, result={})
    store.end_episode_without_report(episode_id, ending="exhausted")
    assert not store.get_question(question.question_id).withdrawn_readonly
    continued_id = str(uuid.uuid4())
    store.create_experiment_episode_with_invocation(
        _task(store, "continued-root", continued_id),
        continues_episode_id=episode_id,
        continuation_request_id=str(uuid.uuid4()),
    )
    reopened = store.get_question(question.question_id)
    assert not reopened.withdrawn_readonly
    assert reopened.origin == question.origin
    assert store.experiment_question_owner_ids(continued_id) == [continued_id, episode_id]
    store.request_episode_stop(continued_id)
    assert store.get_question(question.question_id).withdrawn_readonly


@pytest.mark.parametrize(
    "changed_binding",
    [None, "provider", "run_on", "run_truth_scope", "session", "stage", "origin_authority"],
)
def test_continuation_claims_answer_in_first_snapshot_at_ceiling(tmp_path, changed_binding):
    store, episode_id, question, _ = _ready_answer(tmp_path, ceiling=1)
    store.end_episode_without_report(episode_id, ending="exhausted")
    assert not store.get_question(question.question_id).withdrawn_readonly
    continued_id = str(uuid.uuid4())
    continued = _task(
        store,
        "continued-root",
        continued_id,
        ceiling=1,
        session_id="native-session",
        stage_root="/tmp/exact-experiment-stage",
    )
    if changed_binding in {"provider", "run_on", "run_truth_scope"}:
        value = ["repo-b"] if changed_binding == "run_truth_scope" else "changed"
        continued = continued.model_copy(
            update={"request": {**continued.request, changed_binding: value}}
        )
    elif changed_binding == "session":
        continued = continued.model_copy(update={"native_session_id": "another-session"})
    elif changed_binding == "stage":
        continued = continued.model_copy(update={"stage_root": None})
    elif changed_binding == "origin_authority":
        with store.connection() as connection:
            connection.execute(
                "UPDATE graph_runs SET dispatch_authority_json=NULL WHERE operation_id=?",
                (question.origin.operation_id,),
            )
    store.create_experiment_episode_with_invocation(
        continued,
        continues_episode_id=episode_id,
        continuation_request_id=str(uuid.uuid4()),
    )
    reopened = store.get_question(question.question_id)
    snapshot = question_snapshot(
        store,
        project_id="project",
        owner_kind="episode",
        owner_ids=store.experiment_question_owner_ids(continued_id),
        operation_id=continued.operation_id,
    )
    entries = json.loads(snapshot.text)["questions"]
    if changed_binding is None:
        assert not reopened.withdrawn_readonly
        assert reopened.followup_operation_id == continued.operation_id
        assert [(entry["question_id"], entry["answer"]) for entry in entries] == [
            (question.question_id, "Accuracy")
        ]
    else:
        assert reopened.withdrawn_readonly
        assert reopened.followup_operation_id is None
        assert entries == []
    assert reopened.origin == question.origin
    assert reopened.client_receipt_revision is None
    assert store.episode(continued_id).invocations_used == 1


def test_continuation_claims_only_answers_its_snapshot_carries(tmp_path, monkeypatch):
    store, episode_id, question, _ = _ready_answer(tmp_path, ceiling=1)
    store.end_episode_without_report(episode_id, ending="exhausted")
    monkeypatch.setattr(experiments_storage, "QUESTION_SNAPSHOT_MAX_RECORDS", 0)
    continued_id = str(uuid.uuid4())
    continued = _task(
        store,
        "continued-root",
        continued_id,
        ceiling=2,
        session_id="native-session",
        stage_root="/tmp/exact-experiment-stage",
    )
    store.create_experiment_episode_with_invocation(
        continued,
        continues_episode_id=episode_id,
        continuation_request_id=str(uuid.uuid4()),
    )
    assert store.get_question(question.question_id).followup_operation_id is None
    assert store.experiment_has_question_continuation("project", continued_id)


@pytest.mark.parametrize("projection_failed", [False, True])
def test_continuation_keeps_human_prompt_and_claimed_answer_distinct(
    manifest, tmp_path, monkeypatch, projection_failed
):
    from rcp.runs.chat import _append_chat_exchange, reconcile_chat_question_answers
    from tests.helpers import create_named_app

    service = create_named_app(str(manifest.path), data_dir=tmp_path / "app-data").state.service
    store, episode_id, question, _ = _ready_answer(tmp_path, ceiling=1)
    chat_id = str(uuid.uuid4())
    origin = store.agent_task(question.origin.operation_id)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=? WHERE operation_id=?",
            (json.dumps({**origin.request, "chat_id": chat_id}), origin.operation_id),
        )
    store.end_episode_without_report(episode_id, ending="exhausted")
    continued_id = str(uuid.uuid4())
    continued = _task(
        store,
        "continued-root",
        continued_id,
        ceiling=1,
        session_id="native-session",
        stage_root="/tmp/exact-experiment-stage",
    )
    continued = continued.model_copy(update={"request": {**continued.request, "chat_id": chat_id}})
    store.create_experiment_episode_with_invocation(
        continued,
        continues_episode_id=episode_id,
        continuation_request_id=str(uuid.uuid4()),
    )
    assert store.get_question(question.question_id).followup_operation_id == continued.operation_id

    def reconcile():
        return reconcile_chat_question_answers(store, None, lambda _project: service)

    def fail_projection(*args, **kwargs):
        raise OSError("projection unavailable")

    with monkeypatch.context() as patch:
        if projection_failed:
            patch.setattr("rcp.runs.chat._append_chat_records", fail_projection)
        assert reconcile()[question.question_id] == (
            "projection unavailable" if projection_failed else "projected"
        )
    request = RunRequest.model_validate(continued.request)
    _append_chat_exchange(
        service,
        request,
        "Continuing with accuracy",
        "native-session",
        None,
        execution=SimpleNamespace(store=store, operation_id=continued.operation_id),
    )
    assert reconcile() == ({question.question_id: "projected"} if projection_failed else {})
    assert reconcile() == {}
    path = service.chat_path(chat_id, chat_scope=request.chat_scope, node_id=request.node_id)
    messages = [json.loads(line) for line in path.read_text().splitlines()]
    human_messages = [item for item in messages if item["role"] == "user"]
    assert sorted(item["text"] for item in human_messages) == sorted([request.message, "Accuracy"])
    prompt = next(item for item in human_messages if item["text"] == request.message)
    answer = next(item for item in human_messages if item["text"] == "Accuracy")
    assert prompt["operationId"] == continued.operation_id
    assert answer["questionId"] == question.question_id
    assert answer["uuid"] == str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:question:{question.question_id}:answer:1")
    )
    assert prompt["uuid"] != answer["uuid"]
    assert store.episode(continued_id).invocations_used == 1


def test_reconcile_restarts_claimed_queued_answer_without_admitting_twice(tmp_path, monkeypatch):
    store, episode_id, question, _ = _ready_answer(tmp_path)
    launches = []
    tasks = _recording_tasks(monkeypatch, store, launches)
    first = reconcile_experiment_question_answers(tasks)
    claimed = store.get_question(question.question_id).followup_operation_id
    assert claimed is not None and first[question.question_id] == claimed
    restarted = _recording_tasks(monkeypatch, AppStore(tmp_path / "rcp.sqlite3"), launches)
    assert reconcile_experiment_question_answers(restarted)[question.question_id] == claimed
    assert launches == [claimed, claimed]
    assert len(store.episode_invocations(episode_id)) == 2


@pytest.mark.parametrize("invocation_kind", ["official", "provider"])
def test_experiment_answer_clears_the_asking_turns_skill_invocations(
    manifest, tmp_path, monkeypatch, invocation_kind
):
    from rcp.skill_registry import SkillDefaults, official_registry
    from tests.helpers import create_named_app
    from tests.test_api import _persist_skill_defaults

    service = create_named_app(str(manifest.path), data_dir=tmp_path / "service").state.service
    _persist_skill_defaults(service, SkillDefaults(workflow_ids=[], skill_ids=["evidence-triage"]))
    store, episode_id, question, _ = _ready_answer(tmp_path)
    origin = store.agent_task("loop-root")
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
    with pytest.raises(ValueError):
        service.resolve_skill_request(RunRequest.model_validate({**origin.request, **invocations}))
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=? WHERE operation_id='loop-root'",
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
    launches = []
    admitted = []

    def admit(_project, request, **kwargs):
        admitted.append(service.resolve_skill_request(request))

    tasks = _recording_tasks(monkeypatch, store, launches, admit)
    result = reconcile_experiment_question_answers(tasks)
    operation_id = store.get_question(question.question_id).followup_operation_id
    assert operation_id is not None and result[question.question_id] == operation_id
    followup = store.agent_task(operation_id)
    assert followup.native_session_id == question.origin.native_session_id
    assert followup.stage_root == question.origin.stage_root
    assert followup.graph_target == origin.graph_target
    assert admitted[0].skill_ids == ["evidence-triage"]
    assert [item.id for item in admitted[0].resolved_skill_packages] == ["evidence-triage"]
    for field in invocations:
        assert followup.request[field] == [] and getattr(admitted[0], field) == []
        assert store.agent_task("loop-root").request[field] == invocations[field]
    store.mark_agent_task_running(operation_id)
    store.complete_agent_task(operation_id, applied_revision=None, result={})
    assert reconcile_experiment_question_answers(tasks) == {}
    assert launches == [operation_id] and len(store.episode_invocations(episode_id)) == 2


def test_refused_admission_leaves_answer_unclaimed_and_unadmitted(tmp_path, monkeypatch):
    store, episode_id, question, _ = _ready_answer(tmp_path)
    followup = question_followup_operation_id(question.question_id, question.answer_revision)
    launches = []

    def refuse(*_args, **_kwargs):
        raise MachineDependenciesMissing("missing")

    tasks = _recording_tasks(monkeypatch, store, launches, refuse)
    reconcile_experiment_question_answers(tasks)
    assert launches == []
    assert store.get_question(question.question_id).followup_operation_id is None
    assert store.agent_task(followup) is None
    assert len(store.episode_invocations(episode_id)) == 1
    monkeypatch.setattr(tasks, "admit_provider_task", _admit_any)
    claimed = reconcile_experiment_question_answers(tasks)[question.question_id]
    assert launches == [claimed]
    assert len(store.episode_invocations(episode_id)) == 2


def test_settlement_reconcile_scans_only_live_answers_in_its_project(tmp_path, monkeypatch):
    """A succeeded follow-up whose receipt was never recorded is swept again to replay it."""
    store, _, question, _ = _ready_answer(tmp_path)
    launches = []
    tasks = _recording_tasks(monkeypatch, store, launches)
    assert reconcile_experiment_question_answers(tasks, project_id="other-project") == {}
    assert launches == []
    project_id = question.origin.project_id
    claimed = reconcile_experiment_question_answers(tasks, project_id=project_id)
    assert launches == [claimed[question.question_id]]
    store.mark_agent_task_running(launches[0])
    assert store.questions_needing_experiment_reconciliation(project_id=project_id) == []
    assert reconcile_experiment_question_answers(tasks) == {}
    store.complete_agent_task(launches[0], applied_revision=None, result={})
    (pending,) = store.questions_needing_experiment_reconciliation()
    assert pending.question_id == question.question_id


def test_experiment_answer_cannot_change_origin_scope(tmp_path):
    store, _, question, record = _ready_answer(tmp_path)
    changed = record.model_copy(
        update={"request": {**record.request, "run_truth_scope": ["repo-b"]}}
    )
    with pytest.raises(ValueError):
        store.create_experiment_question_invocation(
            changed, question_id=question.question_id, answer_revision=1
        )
    assert store.get_question(question.question_id).followup_operation_id is None


def test_human_experiment_serves_ask_and_continuation_reuses_question_key(tmp_path, monkeypatch):
    from rcp.agents import AgentProcessControl
    from rcp.agents.command_mailbox import CommandTurnIdentity
    from rcp.background import AgentTaskExecution
    from rcp.runs.questions import work_command_handler

    from .test_ask_protocol import ask_request

    store, episode_id, _, _ = _ready_answer(tmp_path)
    store.checkpoint_agent_task(
        "loop-root", native_session_id="native-session", stage_root="/tmp/exact-experiment-stage"
    )
    execution = AgentTaskExecution(
        operation_id="loop-root", store=store, control=AgentProcessControl()
    )
    handler = work_command_handler(execution, None)
    identity = CommandTurnIdentity(
        episode_id=episode_id, task_id="loop-root", turn_id="one", authority="broker"
    )
    assert "ask" in handler.allowed_verbs
    first = handler(ask_request(), identity)
    assert first.status == "ok" and first.result["state"] == "pending"
    store.end_episode_without_report(episode_id, ending="exhausted")
    continued_id = str(uuid.uuid4())
    continued = _task(store, "continued-root", continued_id)
    authority = resolve_dispatch_authority(
        "node_chat", RunRequest.model_validate(continued.request)
    )
    store.create_experiment_episode_with_invocation(
        continued.model_copy(update={"dispatch_authority": authority}),
        continues_episode_id=episode_id,
        continuation_request_id=str(uuid.uuid4()),
    )
    store.checkpoint_agent_task(
        "continued-root",
        native_session_id="native-session",
        stage_root="/tmp/exact-experiment-stage",
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET write_scope_fingerprint=? WHERE operation_id=?",
            ("a" * 64, "continued-root"),
        )
    continuation = AgentTaskExecution(
        operation_id="continued-root", store=store, control=AgentProcessControl()
    )
    repeated = work_command_handler(continuation, None)(
        ask_request(),
        CommandTurnIdentity(
            episode_id=continued_id, task_id="continued-root", turn_id="two", authority="broker"
        ),
    )
    assert repeated.status == "ok"
    assert repeated.result["question_id"] == first.result["question_id"]
    assert store.get_question(repeated.result["question_id"]).origin.owner_id == episode_id
    question_id = first.result["question_id"]
    store.answer_question(question_id, answer="Accuracy", resolved_by=_identity(store))
    answered_request = ask_request(request_id="e" * 32)
    answered = work_command_handler(continuation, None)(
        answered_request,
        CommandTurnIdentity(
            episode_id=continued_id, task_id="continued-root", turn_id="two", authority="broker"
        ),
    )
    assert answered.result["state"] == "answered"
    assert not store.record_question_continuation_receipt(
        question_id,
        answer_revision=1,
        operation_id="continued-root",
        request_id=answered_request.request_id,
    )
    acknowledged = work_command_handler(continuation, None)(
        ask_request(request_id="f" * 32, receipt_token=answered.result["receipt_token"]),
        CommandTurnIdentity(
            episode_id=continued_id, task_id="continued-root", turn_id="two", authority="broker"
        ),
    )
    assert acknowledged.status == "ok"
    store.complete_agent_task("continued-root", applied_revision=None, result={})
    assert not store.record_question_continuation_receipt(
        question_id, answer_revision=1, operation_id="continued-root", request_id="not-offered"
    )
    restarted_store = AppStore(tmp_path / "rcp.sqlite3")
    assert restarted_store.question_receipt_candidate_operations(question_id) == ["continued-root"]
    launches = []
    assert question_id not in reconcile_experiment_question_answers(
        _recording_tasks(monkeypatch, restarted_store, launches)
    )
    received = store.get_question(question_id)
    assert received.client_receipt_operation_id == "continued-root"
    assert received.client_receipt_revision == 1
    assert received.origin.owner_id == episode_id
    assert question_id not in reconcile_experiment_question_answers(
        _recording_tasks(monkeypatch, store, launches)
    )
    assert launches == []


def test_orchestrator_child_experiment_refuses_ask(tmp_path):
    from rcp.agents import AgentProcessControl
    from rcp.agents.command_mailbox import CommandTurnIdentity
    from rcp.background import AgentTaskExecution
    from rcp.runs.questions import work_command_handler

    from .test_ask_protocol import ask_request
    from .test_auto_research_children_storage import (
        _experiment_route,
        _experiment_task,
        _setup_parent,
    )

    store, parent, root = _setup_parent(tmp_path)
    episode_id = str(uuid.uuid4())
    task = _experiment_task(store, episode_id, parent.authorized_by, node_id="exp-child")
    task = task.model_copy(
        update={
            "dispatch_authority": resolve_dispatch_authority(
                "node_chat", RunRequest.model_validate(task.request)
            )
        }
    )
    store.create_experiment_episode_with_invocation(
        task, auto_research_route=_experiment_route(store, parent, root, task)
    )
    execution = AgentTaskExecution(
        operation_id=task.operation_id, store=store, control=AgentProcessControl()
    )
    handler = work_command_handler(execution, None)
    assert "ask" not in handler.allowed_verbs
    assert (
        handler(
            ask_request(),
            CommandTurnIdentity(
                episode_id=episode_id, task_id=task.operation_id, turn_id="one", authority="broker"
            ),
        ).status
        == "invalid"
    )
    assert store.list_questions() == []


@pytest.mark.parametrize("acknowledged", [False, True])
def test_only_acknowledged_answer_removes_experiment_continuation(tmp_path, acknowledged):
    store, episode_id, question, _ = _ready_answer(tmp_path)
    assert store.experiment_has_question_continuation(
        "project", episode_id, operation_id="loop-root"
    )
    store.record_agent_task_receipt(
        "loop-root",
        "question_answer_acknowledged" if acknowledged else "question_answer_offered",
        {
            "question_id": question.question_id,
            "answer_revision": 1,
            "request_id": "answered",
        },
    )
    assert store.experiment_has_question_continuation(
        "project", episode_id, operation_id="loop-root"
    ) is (not acknowledged)
    assert store.get_question(question.question_id).client_receipt_revision is None


def _assert_repaired_answer_resumes_once(monkeypatch, store, question_id):
    question = store.get_question(question_id)
    episode_id = question.origin.owner_id
    used = len(store.episode_invocations(episode_id))
    assert question.state == "answered" and question.answer_revision == 1
    assert question.followup_operation_id is None
    assert question.client_receipt_revision is None
    assert question.origin.stage_machine_id == BACKEND_MACHINE_ID
    with store.connection() as connection:
        task_count = connection.execute("SELECT COUNT(*) FROM graph_runs").fetchone()[0]
    launches = []
    admissions = []
    tasks = _recording_tasks(
        monkeypatch, store, launches, admit=lambda *a, **kw: admissions.append((a, kw))
    )

    def launch(operation_id):
        assert store.mark_agent_task_running(operation_id)
        launches.append(operation_id)

    fake_launch_admitted(monkeypatch, tasks, launch)
    result = reconcile_experiment_question_answers(tasks)
    operation_id = question_followup_operation_id(question_id, 1)
    assert result[question_id] == operation_id
    assert launches == [operation_id]
    assert len(admissions) == 1
    assert admissions[0][1]["machine_id"] == BACKEND_MACHINE_ID
    followup = store.agent_task(operation_id)
    assert followup.native_session_id == question.origin.native_session_id
    assert followup.stage_root == question.origin.stage_root
    assert followup.stage_machine_id == BACKEND_MACHINE_ID
    assert followup.request["session_id"] == question.origin.native_session_id
    assert followup.episode_id == episode_id
    assert len(store.episode_invocations(episode_id)) == used + 1
    claimed = store.get_question(question_id)
    assert claimed.followup_operation_id == operation_id
    assert claimed.followup_claimed_at is not None
    assert claimed.origin == question.origin
    assert reconcile_experiment_question_answers(tasks) == {}
    assert launches == [operation_id] and len(admissions) == 1
    assert len(store.episode_invocations(episode_id)) == used + 1
    assert store.get_question(question_id) == claimed
    with store.connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM graph_runs").fetchone()[0] == task_count + 1


def test_already_upgraded_local_null_answer_resumes_original_experiment_once(tmp_path, monkeypatch):
    store, episode_id, pending, _ = _ready_answer(tmp_path)
    question = store.get_question(pending.question_id)
    store.checkpoint_agent_task(
        question.origin.operation_id,
        native_session_id=question.origin.native_session_id,
        stage_machine_id=BACKEND_MACHINE_ID,
        stage_root=question.origin.stage_root,
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE experiment_episode_state SET stage_machine_id=? WHERE episode_id=?",
            (BACKEND_MACHINE_ID, episode_id),
        )
        connection.execute("DELETE FROM storage_schema_migrations WHERE migration_version > 77")
    store.close()
    upgraded = AppStore(tmp_path / "rcp.sqlite3")
    repaired = upgraded.get_question(question.question_id)
    assert repaired == question.model_copy(
        update={
            "origin": question.origin.model_copy(update={"stage_machine_id": BACKEND_MACHINE_ID})
        }
    )
    _assert_repaired_answer_resumes_once(monkeypatch, upgraded, question.question_id)
    upgraded.close()


def test_a_runners_question_lists_in_the_chat_its_turn_ran_in(tmp_path):
    store = AppStore(tmp_path / "rcp.sqlite3")
    episode_id, root = _admit_root(store)
    question = _question(store, episode_id, root.operation_id)
    chat_id = root.request["chat_id"]

    asked = store.episode_questions_asked_in_chat(root.project_id, chat_id)

    assert [item.question_id for item in asked] == [question.question_id]
    assert store.episode_questions_asked_in_chat(root.project_id, "another-chat") == []
