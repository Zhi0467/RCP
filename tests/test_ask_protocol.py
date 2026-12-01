from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from rcp.agents.command_protocol import (
    AskArguments,
    AskCommandRequest,
    AskResult,
    command_requires_idempotency_key,
)
from rcp.limits import (
    ASK_ANSWER_MAX_LENGTH,
    ASK_CHOICE_MAX_COUNT,
    CHOICE_STORED_MAX_LENGTH,
    QUESTION_STORED_MAX_LENGTH,
)
from rcp.runs import patch_validator
from rcp.runs.tasks import auto_research_child_work
from rcp.runs.tasks.auto_research_stream import _ValidateOnlyAutoResearchCommandDispatcher

from .test_auto_research_commands import _dispatcher, _Effects, _setup_auto_research, _worker
from .test_compute_jobs_commands import commands  # noqa: F401


def ask_request(**updates):
    return AskCommandRequest.model_validate(
        {
            "mailbox_id": "a" * 32,
            "request_id": "b" * 32,
            "credential": "c" * 64,
            "verb": "ask",
            "idempotency_key": "choice",
            "arguments": {"question": "Which path?"},
            **updates,
        }
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {"question": "q" * (QUESTION_STORED_MAX_LENGTH + 1)},
        {"question": "q", "choices": [str(i) for i in range(ASK_CHOICE_MAX_COUNT + 1)]},
        {"question": "q", "choices": ["c" * (CHOICE_STORED_MAX_LENGTH + 1)]},
        {"question": "q", "multiple": True},
        {"question": " "},
        {"question": "q", "choices": [" "]},
        {"question": "q", "choices": ["a", "a"]},
    ],
)
def test_invalid_ask_arguments(arguments):
    with pytest.raises(ValidationError):
        AskArguments.model_validate(arguments)


def test_ask_accepts_caps_and_requires_a_key():
    arguments = AskArguments(
        question="q" * QUESTION_STORED_MAX_LENGTH,
        choices=[str(i).ljust(CHOICE_STORED_MAX_LENGTH, "x") for i in range(ASK_CHOICE_MAX_COUNT)],
        multiple=True,
    )
    assert ask_request(arguments=arguments).arguments == arguments
    assert command_requires_idempotency_key("ask")
    for key in (None, "", " "):
        with pytest.raises(ValidationError):
            ask_request(idempotency_key=key)
    value = ask_request().model_dump()
    del value["idempotency_key"]
    with pytest.raises(ValidationError):
        AskCommandRequest.model_validate(value)


def test_ask_result_requires_resolution_only_for_answered():
    assert AskResult(state="answered", question_id="q", answer="").choices == []
    assert (
        len(AskResult(state="answered", question_id="q", answer="a" * ASK_ANSWER_MAX_LENGTH).answer)
        == ASK_ANSWER_MAX_LENGTH
    )
    for value in (
        {"state": "answered"},
        {"state": "pending", "answer": "a"},
        {"state": "parked", "choices": ["a"]},
        {"state": "answered", "answer": "a" * (ASK_ANSWER_MAX_LENGTH + 1)},
    ):
        with pytest.raises(ValidationError):
            AskResult.model_validate({"question_id": "q", **value})


def test_work_and_experiment_compute_handler_refuses_ask(commands):  # noqa: F811
    assert commands.handler(ask_request(), commands.identity).status == "invalid"


@pytest.mark.parametrize("role", ["worker", "correction"])
def test_auto_research_workers_and_corrections_refuse_ask(tmp_path, role):
    store, episode, root = _setup_auto_research(tmp_path)
    effects = _Effects(store, episode, root)
    dispatcher = _dispatcher(store, effects.bundle())
    operation_id = root.operation_id
    if role == "worker":
        operation_id = _worker(store, episode, root, "worker").operation_id
    elif role == "correction":
        dispatcher = _ValidateOnlyAutoResearchCommandDispatcher(store, effects.bundle())
    assert dispatcher.dispatch(operation_id, ask_request()).status == "invalid"


@pytest.mark.asyncio
@pytest.mark.parametrize("child", [False, True])
async def test_validate_only_and_child_work_handlers_refuse_ask(monkeypatch, child):
    captured = []
    identity = SimpleNamespace(episode_id="episode", task_id="task")

    async def serve(**kwargs):
        captured.append(await kwargs["handler"](ask_request(), identity))

    module = auto_research_child_work if child else patch_validator
    monkeypatch.setattr(module, "serve_command_mailbox", serve)
    kwargs = dict(
        staged=SimpleNamespace(mailbox=SimpleNamespace(remote_stage=None), invocation_gate=None),
        execution=None,
        validate=lambda _: pytest.fail("ask must not validate a patch"),
        stop=asyncio.Event(),
        budget=patch_validator.PatchValidationBudget(),
    )
    if child:
        kwargs.update(
            execution=SimpleNamespace(operation_id="task"),
            route=SimpleNamespace(episode_id="episode"),
            compute_commands=SimpleNamespace(launch_available=True),
            allowed_verbs=frozenset({"validate", "message", "lesson", "launch"}),
        )
        await module._serve_auto_research_child_work_mailbox(**kwargs)
    else:
        await module.serve_patch_validation_mailbox(**kwargs)
    assert [response.status for response in captured] == ["invalid"]


@pytest.mark.asyncio
async def test_child_work_mailbox_enforces_its_launch_surface(monkeypatch):
    from .test_bulletin_commands import request as bulletin_request

    captured = []
    identity = SimpleNamespace(episode_id="episode", task_id="task", authority="broker")

    async def serve(**kwargs):
        captured.append(await kwargs["handler"](bulletin_request("read"), identity))

    monkeypatch.setattr(auto_research_child_work, "serve_command_mailbox", serve)
    await auto_research_child_work._serve_auto_research_child_work_mailbox(
        staged=SimpleNamespace(mailbox=SimpleNamespace(remote_stage=None), invocation_gate=None),
        execution=SimpleNamespace(operation_id="task"),
        route=SimpleNamespace(episode_id="episode"),
        validate=lambda _: pytest.fail("a Bulletin read must not validate a patch"),
        stop=asyncio.Event(),
        budget=patch_validator.PatchValidationBudget(),
        compute_commands=SimpleNamespace(launch_available=False),
        allowed_verbs=frozenset({"validate", "message", "lesson"}),
    )
    assert [response.status for response in captured] == ["invalid"]


def _readable_origin():
    from rcp.core.transition_models import GraphTargetRef
    from rcp.storage import QuestionOrigin

    return QuestionOrigin(
        owner_kind="chat",
        project_id="project",
        owner_id="chat",
        operation_id="turn",
        provider="codex",
        native_session_id="session",
        stage_root="/stage",
        capability="work",
        write_scope_fingerprint="scope",
        graph_target=GraphTargetRef(),
    )


def test_readable_question_creation_limits_keep_legacy_polls(tmp_path):
    from rcp.runs.questions import handle_ask
    from rcp.storage import AppStore

    store = AppStore(tmp_path / "questions.sqlite3")
    origin = _readable_origin()
    request = ask_request(arguments={"question": "q" * 301})
    refused = handle_ask(store, request, origin)
    assert refused.status == "invalid"
    assert refused.result == {"code": "ask_question_too_long", "length": 301, "limit": 300}
    store.create_or_get_question(origin=origin, key="choice", question="q" * 301)
    assert handle_ask(store, request, origin).status == "ok"


def test_details_file_is_read_only_on_creation(tmp_path):
    from rcp.runs.questions import handle_ask
    from rcp.storage import AppStore

    store = AppStore(tmp_path / "questions.sqlite3")
    from rcp.transport.workspace_mailbox import RunStageMailbox

    details = tmp_path / "details.md"
    details.write_text("Context")
    mailbox = RunStageMailbox.for_stage(local_stage=tmp_path, remote_stage=None)
    request = ask_request(arguments={"question": "Which?", "details_file": "details.md"})
    response = handle_ask(store, request, _readable_origin(), mailbox=mailbox)
    assert response.status == "ok"
    details.unlink()
    assert handle_ask(store, request, _readable_origin(), mailbox=mailbox).status == "ok"
    question_id = response.result["question_id"]
    assert isinstance(question_id, str)
    question = store.get_question(question_id)
    assert question is not None and question.details == "Context"


@pytest.mark.parametrize(
    "value,code", [(" ", "ask_details_blank"), ("x" * 16385, "ask_details_too_large")]
)
def test_details_refusals_and_unavailable_mailbox(tmp_path, value, code):
    from rcp.runs.questions import handle_ask
    from rcp.storage import AppStore
    from rcp.transport.workspace_mailbox import RunStageMailbox

    store = AppStore(tmp_path / "questions.sqlite3")
    (tmp_path / "details.md").write_text(value)
    request = ask_request(arguments={"question": "Which?", "details_file": "details.md"})
    origin = _readable_origin()
    assert handle_ask(store, request, origin).result["code"] == "ask_details_unavailable"
    mailbox = RunStageMailbox.for_stage(local_stage=tmp_path, remote_stage=None)
    assert handle_ask(store, request, origin, mailbox=mailbox).result["code"] == code
    assert store.list_questions() == []


def test_choice_readability_is_creation_only(tmp_path):
    from rcp.runs.questions import handle_ask
    from rcp.storage import AppStore

    store = AppStore(tmp_path / "questions.sqlite3")
    origin = _readable_origin()
    request = ask_request(arguments={"question": "Which?", "choices": ["A", "x" * 81]})
    assert handle_ask(store, request, origin).result == {
        "code": "ask_choice_too_long",
        "choice_index": 1,
        "length": 81,
        "limit": 80,
    }
    store.create_or_get_question(
        origin=origin, key="choice", question="Which?", choices=["A", "x" * 81]
    )
    assert handle_ask(store, request, origin).status == "ok"


def test_details_and_escalation_parser(tmp_path):
    from rcp.agents import staged_command_client as client
    from rcp.agents.command_protocol import EpisodeEscalateArguments

    (tmp_path / "details.md").write_text("Context")
    prefix = ["--timeout", "1", "--workspace", str(tmp_path), "--credential", "credential"]
    ask = client._parser().parse_args(
        prefix
        + [
            "ask",
            "--key",
            "k",
            "--question",
            "Which?",
            "--details-file",
            str(tmp_path / "details.md"),
        ]
    )
    assert (
        AskArguments.model_validate(client._request_arguments(ask, str(tmp_path))[2]).details_file
        == "details.md"
    )
    escalation = client._parser().parse_args(
        prefix
        + [
            "episode",
            "--key",
            "k",
            "--escalate",
            "q",
            "--question",
            "Choose?",
            "--details-file",
            str(tmp_path / "details.md"),
        ]
    )
    parsed = EpisodeEscalateArguments.model_validate(
        client._request_arguments(escalation, str(tmp_path))[2]
    )
    assert parsed.question_id == "q"
    assert parsed.question == "Choose?"
    assert parsed.details_file == "details.md"


def test_old_long_poll_survives_restart_and_answer_receipt(tmp_path):
    from rcp.runs.questions import (
        question_origin,
        record_work_question_receipts,
        work_command_handler,
    )
    from rcp.storage import AppStore

    from .test_work_questions import identity, work_execution

    execution, human = work_execution(tmp_path)
    handler = work_command_handler(execution, None)
    task = execution.store.agent_task(execution.operation_id)
    assert task is not None
    question = execution.store.create_or_get_question(
        origin=question_origin(handler.profile, task),
        key="choice",
        question="q" * 1500,
        choices=["c" * 600],
    )
    request = ask_request(arguments={"question": question.question, "choices": question.choices})
    execution.store = AppStore(execution.store.path)
    handler = work_command_handler(execution, None)
    assert handler(request, identity()).result["state"] == "pending"
    execution.store.answer_question(
        question.question_id, answer="Use this", choices=question.choices, resolved_by=human
    )
    offered = handler(request, identity())
    assert offered.status == "ok"
    assert offered.result["choices"] == question.choices
    acknowledged = request.model_copy(
        update={"request_id": "f" * 32, "receipt_token": offered.result["receipt_token"]}
    )
    assert handler(acknowledged, identity()).status == "ok"
    execution.store.complete_agent_task(execution.operation_id, applied_revision=None, result={})
    record_work_question_receipts(execution)
    restarted = AppStore(execution.store.path)
    stored = restarted.get_question(question.question_id)
    assert stored is not None and stored.client_receipt_revision == 1
    from rcp.runs.questions import handle_ask

    final = handle_ask(restarted, request, question.origin)
    assert final.status == "ok"
    assert final.result["state"] == "answered"
    assert final.result["choices"] == question.choices
