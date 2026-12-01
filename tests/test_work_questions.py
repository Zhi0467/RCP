from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest

from rcp.agents import AgentLauncher, AgentProcessControl
from rcp.agents.command_mailbox import CommandTurnIdentity
from rcp.background import AgentTaskExecution
from rcp.core.models import AuthorizedHuman
from rcp.limits import AGENT_TASK_RECEIPT_LIST_LIMIT, ASK_MAX_ATTEMPTS, ASK_WAITING_FRESH_SECONDS
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.questions import (
    discuss_command_handler,
    record_work_question_receipts,
    work_command_handler,
)
from rcp.runs.tasks.work import _work_execution_instructions
from rcp.server_ops.maintenance import RuntimeAdmissionGate
from rcp.service import ProjectService, RunRequest, resolve_dispatch_authority
from rcp.storage import AgentTaskRecord, AppStore
from rcp.storage.question_activity import QuestionActivity
from tests.helpers import signed_in_client, wait_until

from .test_ask_protocol import ask_request


def work_execution(tmp_path, *, mode="work"):
    store = AppStore(tmp_path / "app.sqlite3")
    request = RunRequest(
        chat_scope="project", chat_id="chat", message="Choose", mode=mode, provider="codex"
    )
    human = AuthorizedHuman(space_id=str(uuid4()), user_id=str(uuid4()), display_name="Human")
    record = AgentTaskRecord(
        operation_id="turn",
        project_id="project",
        kind="project_chat",
        status="running",
        request=request.model_dump(mode="json"),
        created_at=store.now(),
        updated_at=store.now(),
        status_message="Running",
        authorized_by=human,
        dispatch_authority=resolve_dispatch_authority("project_chat", request),
        native_session_id="native",
        stage_root="/stage",
        write_scope_fingerprint="a" * 64 if mode == "work" else None,
    )
    store.create_agent_task(record)
    return AgentTaskExecution(
        operation_id="turn", store=store, control=AgentProcessControl()
    ), human


def identity(authority="broker", task_id="turn"):
    return CommandTurnIdentity(
        episode_id=None, task_id=task_id, turn_id="turn", authority=authority
    )


@pytest.mark.parametrize("resolution", ["answered", "dismissed"])
def test_pending_attempts_count_calls_not_rounds(tmp_path, resolution):
    execution, human = work_execution(tmp_path)
    handler = work_command_handler(execution, None)
    for call_id, attempt in [("first", 1), ("first", 1), ("second", 2), ("first", 1), (None, None)]:
        response = handler(ask_request(call_id=call_id), identity())
        assert response.result.get("attempt") == attempt
        assert ("attempt" in response.result) == (call_id is not None)
        assert response.result["max_attempts"] == ASK_MAX_ATTEMPTS
    question_id = response.result["question_id"]
    if resolution == "answered":
        execution.store.answer_question(question_id, answer="A", resolved_by=human)
    else:
        execution.store.dismiss_question(question_id, resolved_by=human)
    result = handler(ask_request(call_id="third"), identity()).result
    assert result["state"] == resolution
    assert "attempt" not in result and "max_attempts" not in result


def test_update_drain_parks_a_waiting_ask_instead_of_waiting_on_it(tmp_path):
    """Maintenance closes HTTP access before draining, so a turn waiting on an answer
    would hold the drain until its ask expired.
    """
    execution, _human = work_execution(tmp_path)
    admission = RuntimeAdmissionGate()
    execution.admission = admission
    handler = work_command_handler(execution, None)
    states = []

    def asking_turn():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = handler(ask_request(call_id="call"), identity()).result["state"]
            states.append(state)
            if state != "pending":
                return
            time.sleep(0.01)

    turn = threading.Thread(target=asking_turn, daemon=True)
    turn.start()
    wait_until(lambda: states, detail="the turn never asked")
    admission.close_and_wait(timeout=5, additional_idle=lambda: not turn.is_alive())
    assert states[0] == "pending" and states[-1] == "parked"
    question = execution.store.list_questions(
        project_id="project", owner_kind="chat", owner_id="chat"
    )
    assert [item.state for item in question] == ["pending"]
    assert not execution.store.question_activity.is_waiting(question[0].question_id)


def test_question_view_waiting_expires_and_resets_on_pending_round(tmp_path):
    from rcp.api.questions import _serialize

    execution, human = work_execution(tmp_path)
    elapsed = [0.0]
    execution.store.question_activity = QuestionActivity(clock=lambda: elapsed[0])
    handler = work_command_handler(execution, None)
    request = ask_request(call_id="first")
    question_id = handler(request, identity()).result["question_id"]

    def view():
        return _serialize(
            execution.store, execution.store.get_question(question_id), viewer_id=human.user_id
        )

    assert view().agent_waiting
    elapsed[0] = ASK_WAITING_FRESH_SECONDS
    assert not view().agent_waiting
    handler(request, identity())
    assert view().agent_waiting
    execution.store.answer_question(question_id, answer="A", resolved_by=human)
    assert not view().agent_waiting


def test_work_live_answer_receipt_requires_successful_settlement(tmp_path):
    execution, human = work_execution(tmp_path)
    handler = work_command_handler(execution, None)
    assert handler.allowed_verbs == {"validate", "ask", "bulletin", "name"}
    request = ask_request()
    pending = handler(request, identity())
    assert pending.result["state"] == "pending"
    question_id = pending.result["question_id"]
    record = execution.store.get_question(question_id)
    assert record.origin.operation_id == execution.operation_id
    assert record.origin.native_session_id == "native"
    assert record.origin.capability == "work_auto"
    execution.store.answer_question(question_id, answer="Use A", resolved_by=human)
    answered = handler(request.model_copy(update={"request_id": "d" * 32}), identity())
    assert answered.result["answer"] == "Use A"
    wrong_receipt = handler(ask_request(request_id="e" * 32, receipt_token="0" * 64), identity())
    assert wrong_receipt.status == "invalid"
    assert not any(
        receipt.category == "question_answer_acknowledged"
        for receipt in execution.store.agent_task_receipts("turn")
    )
    acknowledged = handler(
        ask_request(request_id="f" * 32, receipt_token=answered.result["receipt_token"]),
        identity(),
    )
    assert acknowledged.status == "ok"
    record_work_question_receipts(execution)
    assert execution.store.get_question(question_id).client_receipt_revision is None
    execution.store.complete_agent_task("turn", applied_revision=None, result={})
    record_work_question_receipts(execution)
    record = execution.store.get_question(question_id)
    assert record.client_receipt_revision == 1
    assert record.client_receipt_request_id == "d" * 32
    assert record.followup_operation_id is None


def test_question_receipts_beyond_display_cap_are_replayed(tmp_path):
    execution, human = work_execution(tmp_path)
    store = execution.store
    handler = work_command_handler(execution, None)
    request = ask_request()
    question_id = handler(request, identity()).result["question_id"]
    store.answer_question(question_id, answer="Use A", resolved_by=human)
    for index in range(AGENT_TASK_RECEIPT_LIST_LIMIT + 1):
        store.record_agent_task_receipt(
            "turn", "compute_command_result", {"command_id": str(index)}, tier="diagnostic"
        )
    offered = handler(request, identity())
    assert offered.status == "ok"
    token = offered.result["receipt_token"]
    assert handler(request, identity()).result["receipt_token"] == token
    acknowledged = ask_request(request_id="f" * 32, receipt_token=token)
    assert handler(acknowledged, identity()).status == "ok"
    assert handler(acknowledged, identity()).status == "ok"
    assert len(store.agent_task_receipts("turn")) == AGENT_TASK_RECEIPT_LIST_LIMIT
    assert not any(
        receipt.category.startswith("question_answer_")
        for receipt in store.agent_task_receipts("turn")
    )
    assert len(store.agent_task_receipts_by_category("turn", "question_answer_offered")) == 1
    assert len(store.agent_task_receipts_by_category("turn", "question_answer_acknowledged")) == 1
    store.complete_agent_task("turn", applied_revision=None, result={})
    record_work_question_receipts(execution)
    assert store.get_question(question_id).client_receipt_revision == 1


def test_offered_answer_without_acknowledgement_remains_eligible(tmp_path):
    execution, human = work_execution(tmp_path)
    handler = work_command_handler(execution, None)
    request = ask_request()
    question_id = handler(request, identity()).result["question_id"]
    execution.store.answer_question(question_id, answer="Use A", resolved_by=human)
    offered = handler(request.model_copy(update={"request_id": "d" * 32}), identity())
    assert offered.result["state"] == "answered"
    execution.store.complete_agent_task("turn", applied_revision=None, result={})
    record_work_question_receipts(execution)
    assert execution.store.get_question(question_id).client_receipt_revision is None


@pytest.mark.parametrize("authority,task_id", [("validate_only", "turn"), ("broker", "other")])
def test_work_ask_requires_own_broker(tmp_path, authority, task_id):
    execution, _ = work_execution(tmp_path)
    assert (
        work_command_handler(execution, None)(ask_request(), identity(authority, task_id)).status
        == "invalid"
    )
    assert execution.store.list_questions() == []


def test_discuss_resolves_ask_and_name(tmp_path):
    from rcp.agents.agent_profile import UsageContext
    from rcp.runs.agent_names import name_command_usage
    from rcp.runs.tasks.discuss import _discuss_execution_instructions

    execution, _ = work_execution(tmp_path, mode="discuss")
    handler = discuss_command_handler(execution)
    assert handler.allowed_verbs == {"ask", "name"}
    response = handler(ask_request(), identity())
    assert response.status == "ok"
    question_id = response.result["question_id"]
    assert isinstance(question_id, str)
    question = execution.store.get_question(question_id)
    assert question is not None
    origin = question.origin
    assert origin.capability == "discuss" and origin.write_scope_fingerprint is None
    for verb in ("lesson", "launch", "validate", "apply"):
        request = ask_request().model_copy(update={"verb": verb})
        assert handler(request, identity()).status == "invalid"
    work = work_command_handler(execution, None)
    assert work.allowed_verbs == {"validate", "name"}
    rendered = _work_execution_instructions(
        SimpleNamespace(
            execution=execution,
            compute_commands=None,
            service=None,
            graph_read_scope=None,
            patch_inputs=SimpleNamespace(patch_path="patch.json"),
        ),
        client="client",
    )
    assert rendered == work.profile.instructions(UsageContext(client="client"))
    assert name_command_usage("client") in rendered
    assert _discuss_execution_instructions(discuss_command_handler(None)) == ""


@pytest.mark.parametrize("origin_bound", [False, True])
def test_artifact_edit_discuss_ask_follows_chat_authority(tmp_path, origin_bound):
    import json

    execution, _ = work_execution(tmp_path, mode="discuss")
    task = execution.store.agent_task(execution.operation_id)
    assert task is not None
    request = dict(task.request)
    request["artifact_edit"] = {"artifact_id": "artifact"}
    with execution.store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=? WHERE operation_id=?",
            (json.dumps(request), task.operation_id),
        )
    if origin_bound:
        with execution.store.connection() as connection:
            connection.execute(
                "UPDATE graph_runs SET dispatch_authority_json=NULL WHERE operation_id=?",
                (task.operation_id,),
            )
    assert discuss_command_handler(execution).allowed_verbs == (
        {"name"} if origin_bound else {"ask", "name"}
    )


def test_human_work_prompt_includes_ask_without_compute(tmp_path, monkeypatch):
    from rcp.agents import prompts
    from rcp.agents.command_mailbox import stage_command_mailbox
    from rcp.agents.provider_accounts import ProviderAccounts
    from rcp.limits import ask_hold_seconds

    execution, _ = work_execution(tmp_path)
    store = execution.store
    store.backend_space_machine()
    store.update_space_machine(BACKEND_MACHINE_ID, provider_shell_timeout={"codex": "30"})
    launcher = AgentLauncher(accounts=ProviderAccounts.for_store(store))
    hold = ask_hold_seconds(launcher.shell_timeout_seconds("codex", BACKEND_MACHINE_ID))
    staged = stage_command_mailbox(
        local_stage=tmp_path,
        remote_stage=None,
        episode_id=None,
        task_id="work-task",
        turn_id="turn",
        ask_wait_seconds=hold,
    )
    rendered = []
    contract = prompts.live_ask_contract

    def render(wait):
        rendered.append(wait)
        return contract(wait)

    monkeypatch.setattr(prompts, "live_ask_contract", render)
    turn = SimpleNamespace(
        execution=execution,
        compute_commands=None,
        service=None,
        graph_read_scope=None,
        patch_inputs=SimpleNamespace(validator_staged=staged, patch_path="patch.json"),
    )
    prompt = _work_execution_instructions(turn, client="rcp-client")
    argv = staged.client_argv()
    assert rendered == [hold]
    assert float(argv[argv.index("--ask-wait") + 1]) == hold
    assert str(hold) in prompt
    staged.cleanup()


@pytest.mark.parametrize("session_drift", [False, True])
@pytest.mark.parametrize("mode", ["work", "discuss"])
def test_answer_followup_stream_preserves_origin_and_refuses_session_drift(
    manifest, tmp_path, session_drift, mode, monkeypatch
):
    import json

    from rcp.runs.tasks.discuss import stream_discuss_run
    from rcp.runs.tasks.work import stream_work_run
    from rcp.skill_registry import SkillDefaults
    from rcp.storage.question_models import QuestionOrigin
    from tests.helpers import (
        append_fixture_patch,
        changed_values,
        create_named_app,
        discuss_turn,
        seed_patch,
        wait_for_task_response,
    )
    from tests.test_api import _persist_skill_defaults
    from tests.test_chat_prompt_protocol import _RecordingLauncher

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    append_fixture_patch(service, seed_patch())
    tasks = app.state.background_tasks
    store = tasks.store
    project_id = app.state.default_project_id
    launcher = _RecordingLauncher("origin-native-session")

    async def stream(_project_id, kind, request, execution):
        run = stream_discuss_run if mode == "discuss" else stream_work_run
        async for frame in run(
            service, cast(AgentLauncher, launcher), request, tmp_path / "data", execution=execution
        ):
            yield frame

    tasks.stream = stream
    client = signed_in_client(app)
    url = f"/api/projects/{project_id}/tasks/project_chat"
    body = {
        "chat_id": str(uuid4()),
        "message": "Choose the next route.",
        "run_truth_scope": ["repo-a"],
        "invoked_skill_ids": ["graph-audit"],
    }
    response = (
        discuss_turn(client, url, body)
        if mode == "discuss"
        else client.post(url, json=body | {"mode": mode})
    )
    assert response.status_code == 202, response.text
    operation_id = response.json()["operation_id"]
    assert wait_for_task_response(client, project_id, operation_id)["status"] == "succeeded"
    origin = store.agent_task(operation_id)
    _persist_skill_defaults(service, SkillDefaults(skill_ids=["evidence-triage"]))
    question = store.create_or_get_question(
        origin=QuestionOrigin(
            owner_kind="chat",
            project_id=project_id,
            owner_id=origin.request["chat_id"],
            operation_id=origin.operation_id,
            provider=origin.request["provider"],
            native_session_id=origin.native_session_id,
            stage_root=origin.stage_root,
            stage_machine_id=origin.stage_machine_id,
            capability=origin.dispatch_authority.task_contract,
            write_scope_fingerprint=origin.write_scope_fingerprint,
            graph_target=origin.graph_target,
        ),
        key="route",
        question="Which route?",
    )
    store.answer_question(
        question.question_id, answer="Take route A", resolved_by=origin.authorized_by
    )
    if session_drift:
        launcher.native_session_id = "different-native-session"
    statuses = app.state.reconcile_question_answers(project_id)
    followup_id = store.get_question(question.question_id).followup_operation_id
    assert followup_id is not None, statuses
    result = wait_for_task_response(client, project_id, followup_id)
    followup = store.agent_task(followup_id)
    assert result["status"] == ("failed" if session_drift else "succeeded"), result.get("error")
    assert launcher.sessions == [None, origin.native_session_id]
    assert followup.native_session_id == origin.native_session_id
    assert followup.write_scope_fingerprint == origin.write_scope_fingerprint
    assert followup.graph_target == origin.graph_target
    assert launcher.launch_kwargs[1]["capability"] == question.origin.capability
    (recorded_prompt,) = store.agent_task_receipts_by_category(followup_id, "agent_prompt")
    launch_skills = json.loads(changed_values(recorded_prompt.payload["prompt"])["skills"])
    assert [item["id"] for item in launch_skills] == ["evidence-triage"]
    assert followup.request["invoked_skill_ids"] == []
    snapshot_line = next(
        line for line in launcher.prompts[1].split("\n") if line.startswith('{"questions":')
    )
    snapshot = json.loads(snapshot_line)
    assert [(item["question_id"], item["answer"]) for item in snapshot["questions"]] == [
        (question.question_id, "Take route A")
    ]

    if session_drift and mode == "discuss":
        from rcp.runs.tasks import discuss

        store.record_agent_task_receipt(
            followup_id, "provider_terminal_error", {"classification": "stale_session"}
        )
        monkeypatch.setattr(
            discuss,
            "_stage_chat_patch_inputs",
            lambda *_args, **_kwargs: pytest.fail(
                "A changed question origin must fail before staging"
            ),
        )
        retry_id = tasks.retry(followup_id, authorized_by=followup.authorized_by).operation_id
        retry_result = wait_for_task_response(client, project_id, retry_id)
        retry_task = store.agent_task(retry_id)
        assert retry_task is not None
        assert retry_task.request["session_id"] is None
        assert store.agent_task_continuation_cause(retry_id) == "handoff"
        assert retry_result["status"] == "failed"
        assert retry_result["error"] == "question_origin_binding_unavailable"
        assert len(launcher.prompts) == 2


def test_repeating_question_cannot_deliver_answer_to_changed_binding(tmp_path):
    execution, human = work_execution(tmp_path)
    handler = work_command_handler(execution, None)
    request = ask_request()
    question_id = handler(request, identity()).result["question_id"]
    execution.store.answer_question(question_id, answer="Use A", resolved_by=human)
    with execution.store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET native_session_id='different-session' WHERE operation_id='turn'"
        )
    response = handler(request.model_copy(update={"request_id": "e" * 32}), identity())
    assert response.status == "invalid"
    assert response.result == {}
    assert execution.store.get_question(question_id).client_receipt_revision is None


def test_episode_stop_racing_question_creation_leaves_readonly_card(tmp_path, monkeypatch):
    from tests.test_experiment_questions import _ready_answer

    store, episode_id, _, _ = _ready_answer(tmp_path)
    store.checkpoint_agent_task(
        "loop-root", native_session_id="native-session", stage_root="/tmp/exact-experiment-stage"
    )
    execution = AgentTaskExecution(
        operation_id="loop-root", store=store, control=AgentProcessControl()
    )
    handler = work_command_handler(execution, None)
    create = store.create_or_get_question

    def stop_then_create(**kwargs):
        store.request_episode_stop(episode_id)
        return create(**kwargs)

    monkeypatch.setattr(store, "create_or_get_question", stop_then_create)
    response = handler(
        ask_request(),
        CommandTurnIdentity(
            episode_id=episode_id, task_id="loop-root", turn_id="one", authority="broker"
        ),
    )
    assert response.status == "invalid"
    assert all(q.withdrawn_readonly for q in store.list_questions(owner_id=episode_id))


@pytest.mark.parametrize("mode", ["discuss", "work"])
@pytest.mark.parametrize("resume", [False, True])
def test_history_reads_keep_apply_revoked(tmp_path, monkeypatch, mode, resume):
    from rcp.agents.command_protocol import (
        ApplyCommandRequest,
        CommandResponse,
        GraphDiffCommandRequest,
    )
    from rcp.agents.graph_read_scope import GraphReadScope
    from rcp.core.transition_models import GraphTargetRef

    execution, _ = work_execution(tmp_path, mode=mode)
    execution.stage_root = str(tmp_path)
    scope = GraphReadScope(project_id="project", target=GraphTargetRef())
    service = cast(
        ProjectService,
        SimpleNamespace(resolve_project_service=lambda _: None, project_catalog=None),
    )
    calls = []

    def history(actual_service, actual_scope, request, *, resolve_project):
        calls.append((actual_service, actual_scope, request.verb))
        return CommandResponse(request_id=request.request_id, status="ok", result={"changes": []})

    monkeypatch.setattr("rcp.runs.questions.handle_graph_history_command", history)
    if resume:
        from rcp.runs.tasks import discuss, work

        if mode == "work":
            handler = work._resume_work_command_handler(
                execution,
                work._WorkMailboxContext(run_truth_scope=[], graph_read_scope=scope),
                lambda: service,
            )
        else:
            monkeypatch.setattr(
                discuss,
                "load_work_mailbox_context",
                lambda _: {
                    "ask_allowed": False,
                    "graph_read_scope": scope.model_dump(mode="json"),
                },
            )
            monkeypatch.setattr(
                discuss,
                "restore_work_validator_mailbox",
                lambda _, **kwargs: kwargs["command_handler"],
            )
            handler = discuss.resume_discuss_command_mailbox(lambda: service, execution)
    else:
        handler = (
            discuss_command_handler(execution, service=service, graph_read_scope=scope)
            if mode == "discuss"
            else work_command_handler(execution, None, service=service, graph_read_scope=scope)
        )
    request = GraphDiffCommandRequest(
        **{
            **ask_request().model_dump(exclude={"call_id", "receipt_token"}),
            "verb": "graph_diff",
            "arguments": {"from": "@0", "to": "@head"},
        }
    )
    assert scope.verbs <= handler.allowed_verbs
    assert ("ask" in handler.allowed_verbs) is not resume
    assert handler(request, identity()).result == {"changes": []}
    apply_request = ApplyCommandRequest.model_validate(
        {**request.model_dump(), "verb": "apply", "arguments": {"patch_file": "patch.json"}}
    )
    assert handler(apply_request, identity()).status == "invalid"
    assert handler(request, identity(task_id="other")).status == "invalid"
    assert calls == [(service, scope, "graph_diff")]


@pytest.mark.parametrize("source", ["member", "handoff"])
def test_a_project_thread_turn_is_told_how_to_raise_approval_cards(tmp_path, source):
    """The launched turn, with its validator lifecycle, offers cards to the thread's member."""
    import asyncio

    from rcp.agents.command_mailbox import stage_command_mailbox
    from rcp.runs.approval_cards import PROPOSAL_CARD_SHOWN, approval_card_usage
    from rcp.runs.tasks import work

    (tmp_path / "stage").mkdir()
    store = AppStore(tmp_path / "app.sqlite3")
    human = AuthorizedHuman(space_id=store.space_id, user_id=str(uuid4()), display_name="M")
    threads = store.ensure_agent_threads(human.user_id, ["project"], default_names=("Pip",))
    thread = next(item for item in threads if item.kind == "project")
    request = RunRequest(
        chat_scope="project",
        chat_id=thread.thread_id,
        message="Merge the branch",
        mode="work",
        provider="codex",
        **({"source": "handoff"} if source == "handoff" else {}),
    )
    store.create_agent_task(
        AgentTaskRecord(
            operation_id="turn",
            project_id="project",
            kind="project_chat",
            status="running",
            request=request.model_dump(mode="json"),
            created_at=store.now(),
            updated_at=store.now(),
            status_message="Running",
            authorized_by=human,
            dispatch_authority=resolve_dispatch_authority("project_chat", request),
            native_session_id="native",
            stage_root=str(tmp_path / "stage"),
            write_scope_fingerprint="a" * 64,
        )
    )
    execution = AgentTaskExecution(operation_id="turn", store=store, control=AgentProcessControl())
    staged = stage_command_mailbox(
        local_stage=tmp_path / "stage",
        remote_stage=None,
        episode_id=None,
        task_id="turn",
        turn_id="turn",
        ask_wait_seconds=30.0,
    )

    async def render() -> str:
        lifecycle = work._start_work_validator_mailbox(
            SimpleNamespace(project_catalog=None),
            staged,
            execution=execution,
            budget=None,
            run_truth_scope=[],
            read_scope=None,
        )
        try:
            turn = SimpleNamespace(
                execution=execution,
                compute_commands=None,
                service=None,
                graph_read_scope=None,
                patch_inputs=SimpleNamespace(validator_staged=staged, patch_path="patch.json"),
                validator_lifecycle=lifecycle,
            )
            return _work_execution_instructions(turn, client="rcp-client")
        finally:
            await lifecycle.close(primary_error=None)

    try:
        rendered = asyncio.run(render())
        assert approval_card_usage("rcp-client") in rendered
        assert PROPOSAL_CARD_SHOWN in rendered
    finally:
        staged.cleanup()


def test_a_resumed_shared_turn_without_a_graph_scope_keeps_projects(tmp_path):
    from rcp.runs.tasks import work

    execution, _ = work_execution(tmp_path)
    execution.stage_root = str(tmp_path)
    service = cast(ProjectService, SimpleNamespace(project_catalog=object()))
    handler = work._resume_work_command_handler(
        execution,
        work._WorkMailboxContext(run_truth_scope=[], graph_read_scope=None),
        lambda: service,
    )
    assert handler is not None and "projects" in handler.allowed_verbs
    assert handler.service is None and handler.open_service is not None
    assert handler.open_service() is service


@pytest.mark.parametrize("mode", ["work", "discuss"])
def test_details_use_turn_mailbox_once(tmp_path, mode):
    from rcp.transport.workspace_mailbox import RunStageMailbox

    execution, _ = work_execution(tmp_path, mode=mode)
    details = tmp_path / "details.md"
    details.write_text("Background for this decision")
    mailbox = RunStageMailbox.for_stage(local_stage=tmp_path, remote_stage=None)
    handler = (
        discuss_command_handler(execution, mailbox=mailbox)
        if mode == "discuss"
        else work_command_handler(execution, None, mailbox=mailbox)
    )
    request = ask_request(arguments={"question": "Which?", "details_file": "details.md"})
    first = handler(request, identity())
    assert first.status == "ok", first.message
    details.unlink()
    polled = handler(request, identity())
    assert polled.status == "ok", polled.message
    assert polled.result["question_id"] == first.result["question_id"]
    question_id = first.result["question_id"]
    assert isinstance(question_id, str)
    question = execution.store.get_question(question_id)
    assert question is not None and question.details == "Background for this decision"
