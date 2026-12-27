from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from rcp.agents import AgentEvent, AgentProcessControl, ProviderReadiness
from rcp.limits import SENT_MESSAGE_OPENING_SECONDS
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.providers import ProviderSteeringState, ProviderSteerReceipt
from rcp.runs.chat import _append_chat_exchange
from rcp.runs.steering import chat_steering_state, chat_steering_visible
from rcp.service import (
    canonical_chat_backup_sources,
    iter_canonical_chat_backup_prefix,
    iter_canonical_chat_transfer,
)
from tests.helpers import resource_watermark_tokens, signed_in_client

from .helpers import (
    TASK_SETTLE_TIMEOUT,
    create_named_app,
    discuss_turn,
    store_test_claude_token,
    wait_until,
)


@pytest.fixture
def running_chat(manifest, tmp_path, monkeypatch, request):
    yield from _running_turn(
        manifest, tmp_path, monkeypatch, getattr(request, "param", "codex"), "project_chat"
    )


def _running_turn(manifest, tmp_path, monkeypatch, provider, kind):
    runtime = "claude.stream-json.v1" if provider == "claude" else "codex.app-server-stdio.v1"
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store_test_claude_token(app.state.background_tasks.store)
    client = signed_in_client(app)
    background = app.state.background_tasks
    project_id = app.state.default_project_id
    done = threading.Event()
    ready = threading.Event()
    receipts: list[tuple[str, str, str]] = []
    pending: Future[ProviderSteerReceipt] | None = None

    def steering_state(_self):
        return ProviderSteeringState(True, None, "owned-turn")

    def steer(_self, expected_turn_id, message_id, text):
        receipts.append((expected_turn_id, message_id, text))
        if pending is not None:
            return pending
        future = Future()
        future.set_result(ProviderSteerReceipt("delivered"))
        return future

    monkeypatch.setattr(AgentProcessControl, "steering_state", steering_state)
    monkeypatch.setattr(AgentProcessControl, "steer", steer)

    async def stream(_project_id, _kind, request, execution):
        yield f"data: {AgentEvent(event='runtime', text=runtime).model_dump_json()}\n\n"
        ready.set()
        assert await asyncio.to_thread(done.wait, TASK_SETTLE_TIMEOUT)
        if kind == "project_chat":
            _append_chat_exchange(
                app.state.service, request, "Finished.", None, None, execution=execution
            )
        yield f"data: {AgentEvent(event='answer', text='Finished.').model_dump_json()}\n\n"
        yield f"data: {AgentEvent(event='done').model_dump_json()}\n\n"

    background.stream = stream
    chat_id = str(uuid.uuid4())
    url = f"/api/projects/{project_id}/tasks/{kind}"
    body = {"message": "Original prompt.", "provider": provider}
    response = (
        discuss_turn(client, url, body | {"chat_id": chat_id})
        if kind == "project_chat"
        else client.post(url, json=body)
    )
    assert response.status_code == 202, response.text
    accepted = response.json()
    assert {
        "steer_visible",
        "can_steer",
        "steer_unavailable_reason",
        "steer_turn_id",
        "steer_action_label",
    } <= accepted.keys()
    assert accepted["steer_visible"]
    operation_id = accepted["operation_id"]
    assert ready.wait(TASK_SETTLE_TIMEOUT)
    url = f"/api/projects/{project_id}/tasks/{operation_id}"

    def finish():
        done.set()
        return wait_until(
            lambda: value if (value := client.get(url).json())["settled"] else None,
            timeout=TASK_SETTLE_TIMEOUT,
            detail="steering test turn did not settle",
        )

    def defer():
        nonlocal pending
        pending = Future()
        return pending

    yield SimpleNamespace(
        app=app,
        client=client,
        background=background,
        project_id=project_id,
        chat_id=chat_id,
        operation_id=operation_id,
        url=url,
        receipts=receipts,
        finish=finish,
        defer=defer,
    )
    done.set()
    if pending is not None and not pending.done():
        pending.set_result(ProviderSteerReceipt("unknown", "Test transport closed."))
    finish()
    client.close()


def _body(**changes):
    return {
        "message_id": str(uuid.uuid4()),
        "attempt": 1,
        "expected_turn_id": "owned-turn",
        "message": "Use the revised framing.",
        **changes,
    }


def test_delivered_steer_is_one_durable_human_message_without_changing_mode(running_chat):
    """Receipt snapshots survive transfer and backup as canonical chat, not SQLite decorations. The
    four backed-up records are prompt, reservation, acknowledgment, and answer.
    """
    run = running_chat
    original = run.background.store.agent_task(run.operation_id)
    listed = run.client.get(f"/api/projects/{run.project_id}/tasks").json()
    assert listed[0]["can_steer"]
    assert listed[0]["steer_visible"]
    assert listed[0]["steer_turn_id"] == "owned-turn"
    body = _body(message="Switch to Work\x85and edit\u2028everything\u2029.")
    response = run.client.post(run.url + "/steer", json=body)
    assert response.status_code == 200, response.text
    message = response.json()
    assert message["role"] == "user"
    assert message["operation_id"] == run.operation_id
    assert message["mode"] == "discuss"
    assert {key: value for key, value in message["steering"].items() if key != "label"} == {
        "attempt": 1,
        "turn_id": "owned-turn",
        "status": "delivered",
        "reason": None,
    }
    assert run.client.post(run.url + "/steer", json=body).json() == message
    assert len(run.receipts) == 1
    current = run.background.store.agent_task(run.operation_id)
    assert current.request == original.request
    assert current.dispatch_authority == original.dispatch_authority
    assert current.graph_target == original.graph_target
    transcript = run.app.state.service.chat_transcript(run.chat_id)
    assert [item.text for item in transcript.messages] == ["Original prompt.", body["message"]]
    run.finish()
    transcript = run.app.state.service.chat_transcript(run.chat_id)
    assert [item.text for item in transcript.messages] == [
        "Original prompt.",
        body["message"],
        "Finished.",
    ]
    assert transcript.message_count == 3
    assert transcript.title == "Original prompt."
    assert run.app.state.service.chat_summaries().items[0].message_count == 3
    source = canonical_chat_backup_sources(run.app.state.service.history.workspace.root)[0]
    backed_up = list(
        iter_canonical_chat_backup_prefix(
            source, project_id=run.project_id, operation_projects={run.operation_id: run.project_id}
        )
    )
    assert len(backed_up) == 4
    target_operation = str(uuid.uuid4())
    transferred = [
        json.loads(line)
        for line in iter_canonical_chat_transfer(
            source, operation_id_map={run.operation_id: target_operation}
        )
    ]
    assert transferred[2]["steering"]["status"] == "delivered"
    assert transferred[2]["operationId"] == target_operation


def test_a_steer_keeps_a_watcher_turns_prompt_out_of_the_members_messages(running_chat):
    run = running_chat
    with run.background.store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,'$.trigger','watcher') "
            "WHERE operation_id=?",
            (run.operation_id,),
        )
    assert run.client.post(run.url + "/steer", json=_body()).status_code == 200
    prompt, steer = run.app.state.service.chat_transcript(run.chat_id).messages
    assert (prompt.trigger, steer.trigger) == ("watcher", "human")


def test_steer_reaches_another_members_page_while_the_turn_runs(running_chat):
    """The queued record and the final receipt each move the task list's revision, and the summary
    moves too.
    """
    run = running_chat
    inventory = f"/api/projects/{run.project_id}/chats?inventory=true"

    def chat_version():
        summary = next(
            item
            for item in run.client.get(inventory).json()["items"]
            if item["chat_id"] == run.chat_id
        )
        return summary["updated_at"], summary["message_count"]

    keys = ({"name": "chats"}, {"name": "chat", "entity": run.chat_id})
    tokens_before = resource_watermark_tokens(run.client, run.project_id, *keys)
    before = chat_version()
    assert run.client.get(f"/api/projects/{run.project_id}/tasks").json()[0]["steer_revision"] == 0
    assert run.client.post(run.url + "/steer", json=_body()).status_code == 200
    assert run.client.get(f"/api/projects/{run.project_id}/tasks").json()[0]["steer_revision"] == 2
    assert chat_version() != before
    tokens_after = resource_watermark_tokens(run.client, run.project_id, *keys)
    assert all(a != b for a, b in zip(tokens_before, tokens_after, strict=True))


@pytest.mark.parametrize(
    "changes",
    [{"attempt": 2}, {"expected_turn_id": "other-turn"}],
)
def test_a_steer_naming_a_stale_attempt_or_turn_reaches_the_running_turn_once(
    running_chat, changes
):
    run = running_chat
    body = _body(**changes)
    response = run.client.post(run.url + "/steer", json=body)
    assert response.status_code == 200
    assert response.json()["steering"]["status"] == "queued"
    turn_id = response.json()["queued_turn"]["turn_id"]
    wait_until(
        lambda: run.receipts,
        timeout=TASK_SETTLE_TIMEOUT,
        detail="the message did not reach the running turn",
    )
    assert run.receipts == [("owned-turn", turn_id, body["message"])]
    assert run.background.store.waiting_sent_messages(run.chat_id) == []


def test_a_steer_after_the_turn_ends_becomes_the_next_turn(running_chat):
    run = running_chat
    store = run.background.store
    run.finish()
    body = _body()
    response = run.client.post(run.url + "/steer", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["steering"]["status"] == "queued"
    assert run.receipts == []
    assert response.json()["queued"]
    queued_turn = response.json()["queued_turn"]
    shown = run.app.state.service.chat_transcript(run.chat_id).messages
    assert body["message_id"] not in {message.message_id for message in shown}
    retried = run.client.post(run.url + "/steer", json=body)
    assert retried.status_code == 200, retried.text
    assert retried.json()["steering"]["status"] == "queued"
    next_turn = wait_until(
        lambda: next(
            (
                task
                for task in store.agent_tasks(run.project_id)
                if task.operation_id != run.operation_id
            ),
            None,
        ),
        timeout=TASK_SETTLE_TIMEOUT,
        detail="the steer did not start the next turn",
    )
    assert next_turn.request["message"] == body["message"]
    assert next_turn.operation_id == queued_turn["turn_id"]
    assert store.agent_thread_queue_item(queued_turn["queue_id"]).operation_id == (
        next_turn.operation_id
    )
    assert len(store.agent_tasks(run.project_id)) == 2


OPENING = ProviderSteeringState(False, "Waiting for the provider.")
OPEN = ProviderSteeringState(True, turn_id="owned-turn")
OVER = ProviderSteeringState(False, "The turn is over.", ended=True)


@pytest.fixture
def phases(running_chat, monkeypatch):
    """The running turn's phase, set by the test, with every later turn held open."""
    run = running_chat
    run.phase = OPEN
    release = threading.Event()
    monkeypatch.setattr(AgentProcessControl, "steering_state", lambda _control: run.phase)

    async def stream(_project_id, _kind, request, execution):
        yield (
            f"data: {AgentEvent(event='runtime', text='codex.app-server-stdio.v1').model_dump_json()}"
            "\n\n"
        )
        assert await asyncio.to_thread(release.wait, TASK_SETTLE_TIMEOUT)
        yield f"data: {AgentEvent(event='answer', text='Finished.').model_dump_json()}\n\n"
        yield f"data: {AgentEvent(event='done').model_dump_json()}\n\n"

    run.background.stream = stream

    def hand(message, **fields):
        response = run.client.post(
            f"/api/agent-threads/{run.chat_id}/queue",
            json={"message": message, **fields},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert response.status_code == 202, response.text
        return response.json()

    def later_turns():
        return [
            task
            for task in run.background.store.agent_tasks(run.project_id)
            if task.operation_id != run.operation_id
        ]

    def next_turn():
        return wait_until(
            lambda: next((task for task in later_turns() if task.status == "running"), None),
            timeout=TASK_SETTLE_TIMEOUT,
            detail="no waiting message started the next turn",
        )

    def steered(count):
        return wait_until(
            lambda: [text for *_, text in run.receipts] if len(run.receipts) >= count else None,
            timeout=TASK_SETTLE_TIMEOUT,
            detail=f"{count} messages were not steered",
        )

    def waits():
        items = run.client.get(f"/api/agent-threads/{run.chat_id}/queue").json()["items"]
        return [(item["message"], item["sent"], item["waits_for"]) for item in items]

    run.hand, run.later_turns, run.next_turn = hand, later_turns, next_turn
    run.steered, run.waits = steered, waits
    yield run
    release.set()
    wait_until(
        lambda: all(task.status not in {"queued", "running"} for task in later_turns()),
        timeout=TASK_SETTLE_TIMEOUT,
        detail="a later turn did not settle",
    )


def test_messages_sent_while_a_turn_opens_join_it_in_order(phases):
    run = phases
    run.phase = OPENING
    first = run.hand("so know it", sent=True)
    run.hand("go and know it", sent=True)
    assert run.waits() == [("so know it", True, None), ("go and know it", True, None)]
    run.phase = OPEN
    assert run.steered(2) == ["so know it", "go and know it"]
    shown = wait_until(
        lambda: (
            [
                message
                for message in run.app.state.service.chat_transcript(run.chat_id).messages
                if message.steering is not None and message.steering.status == "delivered"
            ][1:]
            and run.app.state.service.chat_transcript(run.chat_id).messages
        ),
        timeout=TASK_SETTLE_TIMEOUT,
    )
    assert [message.text for message in shown if message.steering] == [
        "so know it",
        "go and know it",
    ]
    assert first["turn_id"] in {message.message_id for message in shown}
    assert run.waits() == []
    assert run.later_turns() == []


def test_a_steer_never_passes_a_message_that_still_waits(phases):
    run = phases
    run.phase = OPENING
    run.hand("so know it", sent=True)
    run.phase = OPEN
    late = run.client.post(run.url + "/steer", json=_body(message="go and know it"))
    assert late.status_code == 200, late.text
    assert run.steered(2) == ["so know it", "go and know it"]
    assert run.later_turns() == []


def test_messages_sent_as_a_turn_wraps_up_start_the_next_turn_and_join_it(phases):
    run = phases
    run.phase = OVER
    for text in ("??", "so know it", "go and know it"):
        run.hand(text, sent=True)
    assert run.receipts == []
    run.phase = OPENING
    run.finish()
    started = run.next_turn()
    assert started.request["message"] == "??"
    run.phase = OPEN
    assert run.steered(2) == ["so know it", "go and know it"]
    assert [task.operation_id for task in run.later_turns()] == [started.operation_id]


def test_only_the_queue_button_waits_out_a_turn_that_takes_messages(phases):
    run = phases
    run.hand("after this")
    run.hand("now", sent=True)
    assert run.steered(1) == ["now"]
    assert run.waits() == [("after this", False, None)]


def test_a_message_a_steer_cannot_carry_holds_the_later_ones_back(phases):
    run = phases
    run.hand("use the skill", sent=True, invoked_provider_skill_names=["plot"])
    late = run.client.post(run.url + "/steer", json=_body(message="then plot it"))
    assert late.json()["steering"]["status"] == "queued"
    assert run.waits() == [
        ("use the skill", True, "skills"),
        ("then plot it", True, "earlier"),
    ]
    assert run.receipts == []
    assert run.client.delete(
        f"/api/agent-threads/{run.chat_id}/queue/"
        f"{run.client.get(f'/api/agent-threads/{run.chat_id}/queue').json()['items'][0]['queue_id']}"
    ).is_success
    run.hand("and save it", sent=True)
    assert run.steered(2) == ["then plot it", "and save it"]


def test_a_message_the_turn_refuses_keeps_its_place_and_is_delivered_once(phases, monkeypatch):
    run = phases
    deliver = AgentProcessControl.steer
    refusals = []

    def refuse_first(control, turn_id, message_id, text):
        if refusals:
            return deliver(control, turn_id, message_id, text)
        refusals.append(text)
        future = Future()
        future.set_result(ProviderSteerReceipt("refused", "Not now."))
        return future

    monkeypatch.setattr(AgentProcessControl, "steer", refuse_first)
    run.hand("so know it", sent=True)
    run.hand("go and know it", sent=True)
    assert run.steered(2) == ["so know it", "go and know it"]
    assert refusals == ["so know it"]
    shown = run.app.state.service.chat_transcript(run.chat_id).messages
    assert [message.text for message in shown if message.steering] == [
        "so know it",
        "go and know it",
    ]


@pytest.fixture
def first_unanswered(phases, monkeypatch):
    """Every message's write is recorded; the first is not answered until the test does."""
    run = phases
    accept = AgentProcessControl.steer
    run.written, run.first = [], Future()

    def steer(control, turn_id, message_id, text):
        run.written.append(text)
        if len(run.written) == 1:
            return run.first
        return accept(control, turn_id, message_id, text)

    monkeypatch.setattr(AgentProcessControl, "steer", steer)

    def first_written():
        wait_until(lambda: run.written, timeout=TASK_SETTLE_TIMEOUT, detail="nothing was written")

    def answer(status):
        run.first.set_result(ProviderSteerReceipt(status, "Test answer."))

    def later_passes():
        """Two delivery passes, each past the one that may already be armed."""
        for _ in range(2):
            run.app.state.reconcile_thread_handoffs()
            time.sleep(SENT_MESSAGE_OPENING_SECONDS)

    run.first_written, run.answer, run.later_passes = first_written, answer, later_passes
    yield run
    if not run.first.done():
        answer("unknown")


def test_a_later_message_waits_for_the_outcome_of_the_one_before(first_unanswered):
    run = first_unanswered
    run.hand("so know it", sent=True)
    run.first_written()
    run.hand("go and know it", sent=True)
    late = run.client.post(run.url + "/steer", json=_body(message="and this"))
    assert late.json()["steering"]["status"] == "queued"
    run.later_passes()
    assert run.written == ["so know it"]
    run.answer("refused")
    assert run.steered(3) == ["so know it", "go and know it", "and this"]
    assert run.later_turns() == []


def test_a_refused_direct_steer_goes_back_before_those_sent_after_it(first_unanswered):
    run = first_unanswered
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(run.client.post, run.url + "/steer", json=_body(message="so know it"))
        run.first_written()
        run.hand("go and know it", sent=True)
        run.later_passes()
        assert run.written == ["so know it"]
        run.answer("refused")
        assert first.result(TASK_SETTLE_TIMEOUT).json()["steering"]["status"] == "queued"
    assert run.steered(2) == ["so know it", "go and know it"]


def test_a_message_refused_after_its_turn_ended_starts_the_next_one_first(first_unanswered):
    run = first_unanswered
    run.hand("so know it", sent=True)
    run.first_written()
    run.hand("go and know it", sent=True)
    run.finish()
    run.later_passes()
    assert run.later_turns() == []
    run.answer("refused")
    assert run.next_turn().request["message"] == "so know it"
    assert run.steered(1) == ["go and know it"]


@pytest.mark.parametrize("answer", ["unknown", "delivered"])
@pytest.mark.parametrize("sent", [True, False])
def test_the_rest_go_on_once_a_dead_turn_answers_and_it_is_not_sent_again(
    first_unanswered, answer, sent
):
    run = first_unanswered
    run.hand("so know it", sent=True)
    run.first_written()
    run.hand("go and know it", sent=sent)
    run.finish()
    run.later_passes()
    run.answer(answer)
    assert run.next_turn().request["message"] == "go and know it"
    run.later_passes()
    assert run.written == ["so know it"]
    assert len(run.later_turns()) == 1
    assert run.waits() == []


def test_a_message_the_agent_never_answers_does_not_hold_the_rest(first_unanswered, monkeypatch):
    run = first_unanswered
    monkeypatch.setattr("rcp.runs.steering.PROVIDER_STEER_ACK_TIMEOUT_SECONDS", 0.05)
    run.hand("so know it", sent=True)
    run.hand("go and know it", sent=True)
    assert run.steered(1) == ["go and know it"]
    run.later_passes()
    assert run.written == ["so know it", "go and know it"]
    assert run.waits() == []


def test_message_uuid_reuse_with_changed_payload_is_rejected(running_chat):
    run = running_chat
    body = _body()
    assert run.client.post(run.url + "/steer", json=body).status_code == 200
    for changes in (
        {"message": "A different message"},
        {"attempt": 2},
        {"expected_turn_id": "different"},
    ):
        response = run.client.post(run.url + "/steer", json={**body, **changes})
        assert response.status_code == 409
        assert "already used" in response.json()["detail"]
    assert len(run.receipts) == 1


def test_unknown_reservation_survives_restart_and_overlapping_retry_without_resend(
    running_chat, monkeypatch
):
    """A fresh process has no controls and can only read the reservation; neither retry nor recovery
    treats it as a queued provider instruction.
    """
    run = running_chat
    pending = run.defer()
    body = _body()
    response = []
    thread = threading.Thread(
        target=lambda: response.append(run.client.post(run.url + "/steer", json=body))
    )
    thread.start()
    try:
        wait_until(lambda: run.receipts, timeout=TASK_SETTLE_TIMEOUT, detail="steer not dispatched")
        duplicate = run.client.post(run.url + "/steer", json=body)
        assert duplicate.status_code == 200
        assert duplicate.json()["steering"]["status"] == "unknown"
        from rcp.background import BackgroundAgentTasks
        from rcp.runs.steering import begin_chat_steer, chat_delivery, finish_chat_steer

        restarted = BackgroundAgentTasks(run.background.store, run.background.stream)
        record = run.background.store.agent_task(run.operation_id)
        assert not chat_steering_state(restarted, record).can_steer
        with chat_delivery(run.chat_id) as place:
            delivery = begin_chat_steer(
                run.app.state.service,
                restarted,
                record,
                place,
                message_id=body["message_id"],
                attempt=1,
                expected_turn_id="owned-turn",
                text=body["message"],
            )
        stored = finish_chat_steer(run.app.state.service, restarted, record, delivery)
        assert stored.steering.status == "unknown"
        assert len(run.receipts) == 1
        pending.set_result(ProviderSteerReceipt("unknown", "Connection lost."))
    finally:
        if not pending.done():
            pending.set_result(ProviderSteerReceipt("unknown", "Test cleanup."))
        thread.join(TASK_SETTLE_TIMEOUT)
    assert not thread.is_alive()
    assert response[0].json()["steering"]["reason"] == "Connection lost."
    assert run.client.post(run.url + "/steer", json=body).json()["steering"]["status"] == "unknown"
    assert len(run.receipts) == 1


def test_unacknowledged_steer_times_out_without_resending_or_stopping_turn(
    running_chat, monkeypatch
):
    run = running_chat
    pending = run.defer()
    monkeypatch.setattr("rcp.runs.steering.PROVIDER_STEER_ACK_TIMEOUT_SECONDS", 0.05)
    body = _body()
    response = run.client.post(run.url + "/steer", json=body)
    assert response.status_code == 200
    assert response.json()["steering"]["status"] == "unknown"
    assert "timed out" in response.json()["steering"]["reason"]
    assert pending.cancelled()
    assert not run.client.get(run.url).json()["settled"]
    duplicate = run.client.post(run.url + "/steer", json=body)
    assert duplicate.json() == response.json()
    assert len(run.receipts) == 1
    run.finish()
    assert run.client.post(run.url + "/steer", json=body).json() == response.json()


def test_runtime_and_human_conversation_boundaries_come_from_backend(running_chat, monkeypatch):
    run = running_chat
    record = run.background.store.agent_task(run.operation_id)
    exec_record = record.model_copy(
        update={"runtime_id": "codex.exec-json.v1", "runtime_label": "Codex exec"}
    )
    assert chat_steering_visible(run.background.store, exec_record)
    assert not chat_steering_state(run.background, exec_record).can_steer
    assert "exec" in chat_steering_state(run.background, exec_record).reason
    for changes in (
        {"episode_id": "episode"},
        {"request": {**record.request, "trigger": "watcher"}},
    ):
        assert chat_steering_visible(run.background.store, record.model_copy(update=changes))
    for changes in (
        {"request": {**record.request, "trigger": "orchestrator"}},
        {"kind": "seed"},
    ):
        unavailable = record.model_copy(update=changes)
        assert not chat_steering_visible(run.background.store, unavailable)
        assert not chat_steering_state(run.background, unavailable).can_steer
    monkeypatch.setattr(
        run.background.store, "auto_research_child_work_for_operation", lambda _operation: object()
    )
    response = run.client.post(run.url + "/steer", json=_body())
    assert response.status_code == 409
    assert run.receipts == []


@pytest.mark.parametrize(
    "changes",
    [
        {"message": " "},
        {"message_id": "not-uuid"},
        {"attempt": 0},
        {"mode": "work"},
        {"graph_target": {"kind": "main"}},
    ],
)
def test_steering_request_cannot_smuggle_authority_or_invalid_input(running_chat, changes):
    run = running_chat
    response = run.client.post(run.url + "/steer", json=_body(**changes))
    assert response.status_code == 422
    assert run.receipts == []


def test_steer_requires_named_human_identity_before_any_delivery(manifest, tmp_path):
    from rcp.api.app import create_app

    app = create_app(str(manifest.path), data_dir=tmp_path / "unnamed-data")
    with signed_in_client(app) as client:
        response = client.post(
            f"/api/projects/{app.state.default_project_id}/tasks/{uuid.uuid4()}/steer",
            json=_body(),
        )
    assert response.status_code == 428
    assert response.json()["detail"]["code"] == "identity_name_required"


def test_steer_hides_non_member_project_before_any_delivery(running_chat):
    """Only this fixture's membership is restored, so its ordinary teardown can read the task."""
    run = running_chat
    with run.background.store.connection() as connection:
        connection.execute("DELETE FROM project_members WHERE project_id = ?", (run.project_id,))
    try:
        response = run.client.post(run.url + "/steer", json=_body())
        assert response.status_code == 404
        assert run.receipts == []
    finally:
        with run.background.store.connection() as connection:
            connection.execute(
                "INSERT INTO project_members (project_id, user_id, seated_at) VALUES (?, ?, ?)",
                (
                    run.project_id,
                    run.background.store.local_owner.user_id,
                    run.background.store.now(),
                ),
            )


def test_receipt_snapshot_cannot_rewrite_the_human_message(running_chat):
    run = running_chat
    assert run.client.post(run.url + "/steer", json=_body()).status_code == 200
    run.finish()
    source = canonical_chat_backup_sources(run.app.state.service.history.workspace.root)[0]
    raw = [json.loads(line) for line in source.path.read_text().splitlines()]
    raw[2]["text"] = "Changed message in acknowledgment"
    source.path.write_text("".join(json.dumps(item) + "\n" for item in raw))
    assert run.app.state.service.chat_transcript(run.chat_id) is None


def test_receipt_persistence_failure_keeps_unknown_and_never_resends(running_chat, monkeypatch):
    from rcp.runs import steering

    run = running_chat
    original_append = steering._append_chat_records

    def fail_acknowledgment(service, path, records, **kwargs):
        if any(item.get("steering", {}).get("status") == "delivered" for item in records):
            raise OSError("Receipt storage unavailable.")
        return original_append(service, path, records, **kwargs)

    monkeypatch.setattr(steering, "_append_chat_records", fail_acknowledgment)
    body = _body()
    response = run.client.post(run.url + "/steer", json=body)
    assert response.status_code == 503
    assert response.json()["detail"] == "Receipt storage unavailable."
    assert len(run.receipts) == 1
    assert run.client.post(run.url + "/steer", json=body).json()["steering"]["status"] == "unknown"
    assert len(run.receipts) == 1
    run.finish()
    transcript = run.app.state.service.chat_transcript(run.chat_id)
    assert [item.text for item in transcript.messages] == [
        "Original prompt.",
        body["message"],
        "Finished.",
    ]


def test_unknown_persisted_provider_disables_steering_without_hiding_task(running_chat):
    run = running_chat
    original = run.background.store.agent_task(run.operation_id)
    unavailable_request = {**original.request, "provider": "retired-provider"}
    with run.background.store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json = ? WHERE operation_id = ?",
            (json.dumps(unavailable_request), run.operation_id),
        )
    try:
        detail = run.client.get(run.url)
        listing = run.client.get(f"/api/projects/{run.project_id}/tasks")
        assert detail.status_code == listing.status_code == 200
        for task in (detail.json(), listing.json()[0]):
            assert task["steer_visible"]
            assert not task["can_steer"]
            assert task["steer_turn_id"] is None
            assert "runtime is unavailable" in task["steer_unavailable_reason"]
    finally:
        with run.background.store.connection() as connection:
            connection.execute(
                "UPDATE graph_runs SET request_json = ? WHERE operation_id = ?",
                (json.dumps(original.request), run.operation_id),
            )


@pytest.mark.parametrize("running_chat", ["claude"], indirect=True)
def test_claude_receipt_is_durably_queued_with_captured_capability(running_chat):
    """Delivery is certain; placement is the provider's and is not promised."""
    run = running_chat
    original = run.background.store.agent_task(run.operation_id)
    body = _body(message="Switch to Work\x85and edit\u2028everything\u2029.")
    response = run.client.post(run.url + "/steer", json=body)
    assert response.status_code == 200, response.text
    message = response.json()
    assert message["mode"] == "discuss"
    assert message["steering"]["status"] == "delivered"
    current = run.background.store.agent_task(run.operation_id)
    assert current.request == original.request
    assert current.dispatch_authority == original.dispatch_authority
    assert current.graph_target == original.graph_target
    run.finish()
    transcript = run.app.state.service.chat_transcript(run.chat_id)
    queued = next(item for item in transcript.messages if item.message_id == body["message_id"])
    assert queued.steering.model_dump() == message["steering"]
    assert run.client.post(run.url + "/steer", json=body).json() == message
    assert len(run.receipts) == 1


@pytest.mark.parametrize("provider_fails", [False, True])
def test_claude_real_launcher_preserves_joined_chat_answer_and_provider_failure(
    manifest, tmp_path, monkeypatch, provider_fails
):
    binary = tmp_path / "claude-fixture"
    capture = tmp_path / "provider-input.jsonl"
    reason = "sandbox required but unavailable: bubblewrap (bwrap) not installed"
    binary.write_text(
        f"""#!{sys.executable}
import json, sys, time
from pathlib import Path

def emit(value):
    print(json.dumps(value), flush=True)

def receive():
    line = sys.stdin.readline()
    with Path({str(capture)!r}).open('a') as file:
        file.write(line)
    return json.loads(line)

initial = receive()
if {provider_fails!r}:
    print({reason!r}, file=sys.stderr, flush=True)
    emit({{'type': 'result', 'subtype': 'error_during_execution', 'is_error': True,
          'result': None, 'error': None, 'message': None, 'num_turns': 0}})
else:
    emit({{'type': 'command_lifecycle', 'state': 'started', 'command_uuid': initial['uuid']}})
    emit({{'type': 'system', 'subtype': 'init', 'session_id': 'fixture-session'}})
    follow_up = receive()
    emit({{'type': 'command_lifecycle', 'state': 'queued', 'command_uuid': follow_up['uuid']}})
    for message, answer in ((initial, 'First answer.'), (follow_up, 'Follow-up answer.')):
        emit({{'type': 'result', 'result': answer, 'session_id': 'fixture-session',
              'user_message_uuids': [message['uuid']], 'uuid': message['uuid'],
              'usage': {{'input_tokens': 3, 'output_tokens': 2}}}})
        emit({{'type': 'command_lifecycle', 'state': 'completed', 'command_uuid': message['uuid']}})
        if message is initial:
            emit({{'type': 'command_lifecycle', 'state': 'started', 'command_uuid': follow_up['uuid']}})
            emit({{'type': 'system', 'subtype': 'init', 'session_id': 'fixture-session'}})
# The launcher must terminate at the last result, without waiting for stdin EOF.
time.sleep(120)
"""
    )
    binary.chmod(0o755)
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "integration-data")
    store_test_claude_token(app.state.background_tasks.store)
    monkeypatch.setattr(
        app.state.launcher,
        "readiness",
        lambda *args, **kwargs: ProviderReadiness(
            provider="claude",
            installed=True,
            authenticated=True,
            binary_path=str(binary),
            version="2.1.263",
        ),
    )
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    client = signed_in_client(app)
    try:
        accepted = discuss_turn(
            client,
            f"/api/projects/{project_id}/tasks/project_chat",
            {
                "chat_id": chat_id,
                "message": "Original prompt.",
                "provider": "claude",
            },
        )
        assert accepted.status_code == 202, accepted.text
        operation_id = accepted.json()["operation_id"]
        url = f"/api/projects/{project_id}/tasks/{operation_id}"
        if not provider_fails:
            live = wait_until(
                lambda: value if (value := client.get(url).json())["can_steer"] else None,
                timeout=TASK_SETTLE_TIMEOUT,
                detail="fixture Claude command did not become ready",
            )
            receipt = client.post(
                url + "/steer",
                json=_body(expected_turn_id=live["steer_turn_id"], message="Follow up, please."),
            )
            assert receipt.status_code == 200, receipt.text
            assert receipt.json()["steering"]["status"] == "delivered"
        settled = wait_until(
            lambda: value if (value := client.get(url).json())["finished"] else None,
            timeout=TASK_SETTLE_TIMEOUT,
            detail="fixture Claude task did not settle",
        )
        store = app.state.background_tasks.store
        assert len(store.agent_tasks(project_id)) == 1
        if provider_fails:
            assert reason in settled["error"]
            assert settled["status"] == "failed"
            assert store.agent_task(operation_id).stage_root is not None
        else:
            assert settled["error"] is None
            transcript = app.state.service.chat_transcript(chat_id)
            assert [(item.role, item.text) for item in transcript.messages] == [
                ("user", "Original prompt."),
                ("user", "Follow up, please."),
                ("assistant", "First answer.\n\nFollow-up answer."),
            ]
            answers = [item for item in transcript.messages if item.role == "assistant"]
            assert answers[0].operation_id == operation_id
            assert len(capture.read_text().splitlines()) == 2
    finally:
        client.close()


@pytest.mark.parametrize(
    "delivery", ["delivered", "refused", "unrecorded", "ask_waiting", "ask_returned"]
)
def test_an_answer_steers_the_running_turn_before_queueing_a_new_one(
    running_chat, monkeypatch, delivery
):
    """An unrecorded steer is never redelivered by a follow-up; its record is repaired onto the turn
    that received it, and the chat shows the answer once.
    """
    from rcp.runs import steering

    run = running_chat
    store = run.background.store
    question = store.create_or_get_question(
        origin=_earlier_turn_origin(run), key="route", question="Which route?"
    )
    if delivery == "refused":
        run.defer().set_result(ProviderSteerReceipt("refused", "Turn ended."))
    if delivery == "ask_waiting":
        store.question_activity.pending(question.question_id, "later-call")
    if delivery == "ask_returned":
        store.question_activity.returned(question.question_id)
    if delivery == "unrecorded":

        def fail(*_args, **_kwargs):
            raise OSError("transcript unavailable")

        monkeypatch.setattr(steering, "_record_steer", fail)

    response = run.client.post(
        f"/api/projects/{run.project_id}/questions/{question.question_id}/answer",
        json={"answer": "Use route A", "choices": []},
    )

    assert response.status_code == 200, response.text
    steered = [(turn, _steered_entry(text)["answer"]) for turn, _id, text in run.receipts]
    assert steered == ([] if delivery.startswith("ask_") else [("owned-turn", "Use route A")])
    monkeypatch.undo()
    run.finish()
    settled = wait_until(
        lambda: (
            (
                (current := store.get_question(question.question_id)).client_receipt_operation_id
                or current.followup_operation_id
            )
            and current
        ),
        timeout=TASK_SETTLE_TIMEOUT,
        detail="the answer was neither received nor given a follow-up",
    )
    answers = wait_until(
        lambda: [
            item
            for item in run.app.state.service.chat_transcript(run.chat_id).messages
            if item.text == "Use route A"
        ],
        timeout=TASK_SETTLE_TIMEOUT,
        detail="the answer never reached the transcript",
    )
    assert len(answers) == 1
    answer = answers[0]
    assert answer.question_id == question.question_id
    if delivery in {"delivered", "unrecorded"}:
        assert (settled.client_receipt_operation_id, settled.followup_operation_id) == (
            run.operation_id,
            None,
        )
        assert (answer.operation_id, answer.steering.status) == (run.operation_id, "delivered")
    else:
        assert settled.client_receipt_revision is None
        assert (answer.operation_id, answer.steering) == (settled.followup_operation_id, None)


def _earlier_turn_origin(run):
    """A settled earlier turn of the running chat, bound like it, that asked the questions."""
    from rcp.storage.question_models import QuestionOrigin

    store = run.background.store
    task = store.agent_task(run.operation_id)
    store.checkpoint_agent_task(
        run.operation_id,
        native_session_id="live-session",
        stage_machine_id=BACKEND_MACHINE_ID,
        stage_root=task.stage_root or "/stage",
    )
    task = store.agent_task(run.operation_id)
    with store.connection() as connection:
        row = dict(
            connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id = ?", (run.operation_id,)
            ).fetchone()
        )
        row.update(operation_id="earlier-turn", status="succeeded")
        connection.execute(
            f"INSERT INTO graph_runs ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
            tuple(row.values()),
        )
    return QuestionOrigin(
        owner_kind="chat",
        project_id=run.project_id,
        owner_id=run.chat_id,
        operation_id="earlier-turn",
        provider="codex",
        native_session_id="live-session",
        stage_root=task.stage_root,
        stage_machine_id=task.stage_machine_id,
        capability=task.dispatch_authority.task_contract,
        graph_target=task.graph_target,
    )


def _steered_entry(text):
    return json.loads(text.split("\n", 1)[1])


def test_quick_successive_starts_each_reach_the_running_turn_with_their_episode(running_chat):
    run = running_chat
    store = run.background.store
    origin = _earlier_turn_origin(run)
    cards = [
        store.create_or_get_question(
            origin=origin,
            key=f"plan-{index}",
            question="Start this plan?",
            choices=["Start", "Decline"],
            card={
                "action": {
                    "kind": "experiment_start",
                    "project_id": run.project_id,
                    "node_id": f"node-{index}",
                    "goal": f"Study {index}",
                    "invocation_ceiling": 1,
                },
                "pinned": {},
            },
        )
        for index in range(3)
    ]
    for index, card in enumerate(cards):
        assert store.claim_approval_card(card.question_id)
        store.settle_approval_card(
            card.question_id,
            {"outcome": "approved", "result": {"episode_id": f"episode-{index}"}},
        )
        run.app.state.reconcile_question_answers(run.project_id)

    started = {
        (entry["question_id"], entry["card"]["result"]["result"]["episode_id"])
        for entry in (_steered_entry(text) for _turn, _id, text in run.receipts)
    }
    assert started == {(card.question_id, f"episode-{i}") for i, card in enumerate(cards)}


def test_steer_saved_threads_and_replay(running_chat):
    run = running_chat
    store = run.background.store
    thread = store.create_comment_thread(
        run.project_id,
        target_kind="reply",
        target_id=run.operation_id,
        anchor={"kind": "whole"},
        drawn_version=None,
        text="Thread steer payload",
        user_id=store.local_owner.user_id,
    )
    body = _body(message="", comment_thread_ids=[thread["thread_id"]])
    response = run.client.post(run.url + "/steer", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["steering"]["status"] == "delivered"
    assert response.json()["sent_comments"]["quotes"][0]["comment"] == "Thread steer payload"
    assert "Thread steer payload" in run.receipts[0][2]
    assert (
        store.get_comment_thread(run.project_id, thread["thread_id"])["sent_operation_id"]
        == run.operation_id
    )
    assert run.client.post(run.url + "/steer", json=body).json() == response.json()
    assert len(run.receipts) == 1


def test_queued_steer_sends_its_threads_with_the_queued_turn(running_chat):
    run = running_chat
    store = run.background.store
    thread = store.create_comment_thread(
        run.project_id,
        target_kind="reply",
        target_id=run.operation_id,
        anchor={"kind": "whole"},
        drawn_version=None,
        text="Keep open",
        user_id=store.local_owner.user_id,
    )
    oversized = run.client.post(
        run.url + "/steer",
        json=_body(message="x" * 32000, comment_thread_ids=[thread["thread_id"]]),
    )
    assert oversized.status_code == 422, oversized.text
    response = run.client.post(
        run.url + "/steer",
        json=_body(expected_turn_id="stale-turn", comment_thread_ids=[thread["thread_id"]]),
    )
    assert response.status_code == 200, response.text
    assert response.json()["steering"]["status"] == "queued"
    assert store.get_comment_thread(run.project_id, thread["thread_id"])["sent_operation_id"]
