"""Human mail an Experiment agent receives, as its chat's strip and transcript show it."""

from __future__ import annotations

import uuid

import pytest

from rcp.background import AgentProcessControl, AgentTaskExecution
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.chat import _append_chat_exchange
from rcp.runs.experiment_loop import experiment_accepts_mail, experiment_mail_wait
from rcp.runs.operational_context import stage_episode_mail_pointer
from rcp.service import RunRequest
from rcp.storage import AppStore, AutoResearchMessageRecord, EpisodeRecord
from rcp.storage.models import ExperimentLoopRuntime
from tests.helpers import create_named_app, signed_in_client, wait_for_task
from tests.test_chat_question_followup import _answered
from tests.test_episode_continuation import _session_resuming_stream
from tests.test_experiment_episode_storage import _identity, _task
from tests.test_experiment_stop import _Loop

CHAT = "7d1e5a3c-2b4f-4c6d-8e9a-0f1b2c3d4e5f"


def _chat_version(store: AppStore, chat_id: str) -> int:
    with store.connection() as connection:
        row = connection.execute(
            "SELECT generation FROM resource_versions WHERE resource='chat' AND entity=?",
            (chat_id,),
        ).fetchone()
    return int(row[0]) if row is not None else 0


def _send(store: AppStore, episode_id: str, message_id: str | None = None) -> str:
    message_id = message_id or str(uuid.uuid4())
    store.record_episode_message(
        AutoResearchMessageRecord(
            message_id=message_id,
            episode_id=episode_id,
            sender_role="human",
            authorized_by=_identity(store),
            recipient_kind="episode",
            body=f"Mail {message_id}",
            created_at=store.now(),
        )
    )
    return message_id


def test_a_chat_reads_human_mail_across_its_chain_and_its_watermark_moves(tmp_path):
    store = AppStore(tmp_path / "store.sqlite3")
    _answered(store)

    def episode(episode_id, continues=None, node="node-1"):
        now = store.now()
        return store.create_episode(
            EpisodeRecord(
                episode_id=episode_id,
                project_id="project",
                mode="experiment_loop",
                control_node_id=node,
                status="queued",
                invocation_ceiling=2,
                authorized_by=_identity(store),
                created_at=now,
                updated_at=now,
                continues_episode_id=continues,
                continuation_request_id="more" if continues else None,
            )
        )

    episode("first")
    episode("other", node="node-2")
    with store.connection() as connection:
        connection.execute("UPDATE episodes SET agent_id='chat-a' WHERE episode_id='first'")
        connection.execute("UPDATE episodes SET agent_id='chat-b' WHERE episode_id='other'")
    _send(store, "first", "early")
    _send(store, "first", "question:q1")
    _send(store, "first", "agent")
    _send(store, "other", "elsewhere")
    with store.connection() as connection:
        connection.execute(
            "UPDATE auto_research_messages SET sender_role='worker',authorized_space_id=NULL,"
            "authorized_user_id=NULL,authorized_display_name=NULL WHERE message_id='agent'"
        )
    store.end_episode_without_report("first", ending="exhausted")
    episode("second", continues="first")
    before = _chat_version(store, "chat-a")
    _send(store, "second", "late")
    inserted = _chat_version(store, "chat-a")
    with store.connection() as connection:
        connection.execute(
            "UPDATE auto_research_messages SET authorized_space_id=NULL,authorized_user_id=NULL,"
            "authorized_display_name=NULL WHERE message_id='late'"
        )
    claimed_before = _chat_version(store, "chat-a")
    store.claim_episode_mail("episode", "second", ["invocation"])

    assert before < inserted < claimed_before < _chat_version(store, "chat-a")
    assert store.agent_mail("project", "chat-a", delivered=False) == []
    mail = store.agent_mail("project", "chat-a", delivered=True)
    assert [(item.message_id, item.sender_name, item.delivery_operation_id) for item in mail] == [
        ("early", _identity(store).display_name, "invocation"),
        ("late", "Member", "invocation"),
    ]
    newest = store.chat_newest_experiment_episode("project", "chat-a")
    assert newest is not None and newest.episode_id == "second"


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        ({}, True),
        ({"task_active": True}, True),
        ({"paused": True}, False),
        ({"invocations_used": 2}, False),
        ({"episode_exited": True}, False),
        ({"stop_requested": True}, False),
        ({"invocation_ceiling": None}, False),
    ],
)
def test_experiment_accepts_mail_until_it_cannot_run(update, expected):
    runtime = ExperimentLoopRuntime(invocations_used=1, invocation_ceiling=2).model_copy(
        update=update
    )
    assert experiment_accepts_mail(runtime) is expected


def _experiment_app(manifest, tmp_path, *, ceiling: int):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    episode_id = str(uuid.uuid4())
    task = _task(store, "loop-root", episode_id, ceiling=ceiling)
    task = task.model_copy(
        update={"project_id": project_id, "request": {**task.request, "chat_id": CHAT}}
    )
    root = store.create_experiment_episode_with_invocation(task)
    stage = tmp_path / "stage"
    stage.mkdir()
    store.commit_experiment_episode_turn(
        episode_id=episode_id,
        project_id=project_id,
        control_node_id="exp-one",
        provider="codex",
        machine_id=BACKEND_MACHINE_ID,
        native_session_id="native-session",
        stage_machine_id=BACKEND_MACHINE_ID,
        stage_root=str(stage),
        chat_id=CHAT,
        operation_id=root.operation_id,
        invocation=1,
        graph_result="no graph change",
        watcher_ids=[],
        context_baseline={},
    )
    return app, store, episode_id, root


def _queue(client) -> list[dict[str, object]]:
    return client.get(f"/api/agent-threads/{CHAT}/queue").json()["items"]


def _member_threads_version(store: AppStore, user_id: str) -> int:
    with store.connection() as connection:
        row = connection.execute(
            "SELECT generation FROM resource_versions WHERE resource='agent_threads' AND entity=?",
            (f"member:{user_id}",),
        ).fetchone()
    return int(row[0]) if row is not None else 0


def test_waiting_mail_shows_in_the_queue_with_the_members_action(manifest, tmp_path):
    app, store, episode_id, root = _experiment_app(manifest, tmp_path, ceiling=2)
    client = signed_in_client(app)
    owner = _identity(store).user_id
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO agent_threads(thread_id,user_id,kind,project_id,created_at) "
            "VALUES(?,?,'project',?,?)",
            (CHAT, owner, app.state.default_project_id, store.now()),
        )
    before = _member_threads_version(store, owner)
    message_id = _send(store, episode_id)
    assert _member_threads_version(store, owner) > before

    [item] = _queue(client)
    assert item == {
        "kind": "mail",
        "message_id": message_id,
        "sender_name": _identity(store).display_name,
        "message": f"Mail {message_id}",
        "created_at": store.auto_research_message(message_id).created_at,
        "refusal_reason": None,
    }
    store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET invocations_used=2 WHERE episode_id=?", (episode_id,)
        )
    assert [item["refusal_reason"] for item in _queue(client)] == ["add_turns_to_deliver"]
    store.claim_episode_mail("episode", episode_id, [root.operation_id])
    assert _queue(client) == []


def test_mail_to_an_experiment_paused_for_its_human_reaches_its_resumed_turn(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app, invocation_ceiling=3)
    loop.start_episode()
    stage = tmp_path / "loop-stage"
    loop.bind_session(stage, native_session_id="native-session-abc")
    loop.settle_exhausted_ending(ending="human_pause")
    tasks = app.state.background_tasks
    store = tasks.store
    resumed_stream = _session_resuming_stream(
        kind="node_chat", session_id="native-session-abc", stage_root=str(stage), seen=[]
    )
    staged: list[str] = []

    def staging_stream(project_id, task_kind, request, execution):
        staged.append(stage_episode_mail_pointer(execution, stage, None))
        return resumed_stream(project_id, task_kind, request, execution)

    tasks.stream = staging_stream
    episodes = f"/api/projects/{loop.project_id}/episodes/{loop.episode_id}"

    sent = loop.client.post(f"{episodes}/messages", json={"body": "Use the new loader."})
    assert sent.status_code == 201, sent.text
    paused = store.episode(loop.episode_id)
    assert paused is not None and experiment_mail_wait(store, paused) == "after_resume"
    resumed = loop.client.post(
        f"{episodes}/continue", json={"invocation_ceiling": 2, "request_id": str(uuid.uuid4())}
    )
    assert resumed.status_code == 202, resumed.text
    root = wait_for_task(store, resumed.json()["root_operation_id"], expect="succeeded")

    mail = store.auto_research_message(sent.json()["message_id"])
    assert mail is not None and mail.delivery_operation_id == root.operation_id


def test_delivered_mail_precedes_the_claiming_turns_reply(manifest, tmp_path):
    app, store, episode_id, root = _experiment_app(manifest, tmp_path, ceiling=2)
    client = signed_in_client(app)
    message_id = _send(store, episode_id)
    store.claim_episode_mail("episode", episode_id, [root.operation_id])
    request = RunRequest.model_validate(root.request)
    execution = AgentTaskExecution(root.operation_id, store, AgentProcessControl())
    _append_chat_exchange(app.state.service, request, "done", None, None, execution=execution)
    with store.connection() as connection:
        connection.execute(
            "UPDATE auto_research_messages SET delivered_at='2999-01-01T00:00:00+00:00' "
            "WHERE message_id=?",
            (message_id,),
        )

    project_id = app.state.default_project_id
    messages = client.get(f"/api/projects/{project_id}/chats/{CHAT}").json()["messages"]
    mail = next(message for message in messages if message.get("source") == "mail")
    assert (mail["message_id"], mail["role"], mail["sender_name"], mail["operation_id"]) == (
        message_id,
        "user",
        _identity(store).display_name,
        None,
    )
    assert messages.index(mail) < next(
        index for index, message in enumerate(messages) if message["role"] == "assistant"
    )


def test_send_now_wakes_the_idle_runner_for_its_waiting_mail(manifest, tmp_path, monkeypatch):
    from tests.helpers import fake_launch_admitted

    app, store, episode_id, root = _experiment_app(manifest, tmp_path, ceiling=3)
    client = signed_in_client(app)
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO agent_threads(thread_id,user_id,kind,project_id,created_at) "
            "VALUES(?,?,'project',?,?)",
            (CHAT, _identity(store).user_id, app.state.default_project_id, store.now()),
        )
    tasks = app.state.background_tasks
    monkeypatch.setattr(tasks, "admit_provider_task", lambda *_args, **_kwargs: None)
    launches: list[str] = []
    fake_launch_admitted(monkeypatch, tasks, launches.append)
    _send(store, episode_id)
    store.complete_agent_task(root.operation_id, applied_revision=None, result={})

    sent = client.post(f"/api/agent-threads/{CHAT}/mail/send", json={})

    assert sent.status_code == 200, sent.text
    assert sent.json() == {"read_at": "now"}
    assert len(launches) == 1


def test_a_refused_send_now_says_why(manifest, tmp_path, monkeypatch):
    import rcp.api.agent_threads as agent_threads

    app, store, episode_id, root = _experiment_app(manifest, tmp_path, ceiling=3)
    client = signed_in_client(app, raise_server_exceptions=False)
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO agent_threads(thread_id,user_id,kind,project_id,created_at) "
            "VALUES(?,?,'project',?,?)",
            (CHAT, _identity(store).user_id, app.state.default_project_id, store.now()),
        )

    def refuse(*_args, **_kwargs):
        raise ValueError("the wake was refused")

    monkeypatch.setattr(agent_threads, "wake_experiment_for_mail", refuse)

    sent = client.post(f"/api/agent-threads/{CHAT}/mail/send", json={})

    assert sent.status_code == 409
    assert sent.json()["detail"] == "the wake was refused"
