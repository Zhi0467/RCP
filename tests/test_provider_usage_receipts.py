from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from rcp.agents import AgentEvent, AgentProcessControl
from rcp.api.tasks import _agent_task_response
from rcp.background import AgentTaskExecution, BackgroundAgentTasks
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.providers import ProviderUsage
from rcp.providers.usage_limits import LimitWindow
from rcp.runs.shared import _sse as encode_sse
from rcp.service import RunRequest
from rcp.storage import AppStore
from tests.test_background import _store
from tests.test_storage import _task_record


@pytest.mark.parametrize("first_recorded", [False, True])
def test_background_usage_replay_keeps_one_receipt(tmp_path, first_recorded):
    store = _store(tmp_path)
    request = RunRequest(provider="codex", model="test-model")
    task = store.create_agent_task(
        _task_record(
            store.now(), operation_id="usage-task", request=request.model_dump(mode="json")
        )
    )
    usage = ProviderUsage(
        provider_profile="codex",
        provider_event_type="turn.completed",
        dedupe_key="turn",
        processed_input_tokens=12,
        generated_tokens=7,
    )

    async def stream(*_args):
        yield encode_sse(AgentEvent(event="raw", usage=usage))
        yield encode_sse(AgentEvent(event="done"))

    background = BackgroundAgentTasks(store, stream)
    execution = AgentTaskExecution(task.operation_id, store, AgentProcessControl())

    async def consume():
        for recorded in (first_recorded, True):
            await background._consume(
                task.project_id, task.kind, request, execution, recorded=recorded
            )

    asyncio.run(consume())
    records = store.agent_usage(task.project_id)
    receipts = [
        r for r in store.agent_task_receipts(task.operation_id) if r.category == "provider_usage"
    ]
    assert len(records) == len(receipts) == 1
    assert records[0].provider == "codex" and records[0].model == "test-model"
    assert records[0].processed_input_tokens == 12 and records[0].generated_tokens == 7
    assert receipts[0].payload["usage_id"] == records[0].usage_id
    assert receipts[0].payload["counted"] is True


def test_background_keeps_only_latest_rate_snapshot_in_memory(tmp_path):
    store = _store(tmp_path)
    request = RunRequest(provider="codex", model="test-model")
    task = store.create_agent_task(
        _task_record(
            store.now(), operation_id="limits-task", request=request.model_dump(mode="json")
        )
    )
    receipts_before = store.agent_task_receipts(task.operation_id)
    first: dict[str, object] = {"primary": {"usedPercent": 20}}
    last: dict[str, object] = {"primary": {"usedPercent": 100}}

    async def stream(*_args):
        yield encode_sse(AgentEvent(event="rate_limit", rate_limit=first))
        yield encode_sse(AgentEvent(event="rate_limit", rate_limit=last))
        yield encode_sse(AgentEvent(event="done"))

    background = BackgroundAgentTasks(store, stream)
    execution = AgentTaskExecution(task.operation_id, store, AgentProcessControl())
    asyncio.run(background._consume(task.project_id, task.kind, request, execution))
    assert execution.rate_limit == last
    assert store.agent_task_receipts(task.operation_id) == receipts_before


_LIMIT_FIXTURES = Path(__file__).parent / "fixtures" / "provider_usage_limits"


@pytest.mark.parametrize(
    ("provider", "snapshot_of", "used"),
    [
        ("codex", lambda value: value["notification"]["params"]["rateLimits"], [1.0]),
        ("claude", lambda value: value["rate_limit_info"], [0.23, 0.44]),
        ("agy", lambda value: value["command"]["data"], [0.457, 1.0, 0.017, 0.034]),
    ],
)
def test_rate_snapshot_becomes_the_sign_ins_limit_reading(tmp_path, provider, snapshot_of, used):
    store = _store(tmp_path)
    request = RunRequest(provider=provider, model="test-model")
    task = store.create_agent_task(
        _task_record(store.now(), operation_id="limits", request=request.model_dump(mode="json"))
    )
    login = LoginKey(provider, BACKEND_MACHINE_ID, "")
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET login_id=?, stage_machine_id=? WHERE operation_id=?",
            (login.login_id, login.machine_id, task.operation_id),
        )
    snapshot = snapshot_of(json.loads((_LIMIT_FIXTURES / f"{provider}.json").read_text()))

    async def stream(*_args):
        yield encode_sse(AgentEvent(event="rate_limit", rate_limit=snapshot))
        yield encode_sse(AgentEvent(event="done"))

    background = BackgroundAgentTasks(store, stream)
    execution = AgentTaskExecution(task.operation_id, store, AgentProcessControl(), login_key=login)
    asyncio.run(background._consume(task.project_id, task.kind, request, execution))

    record = store.agent_task(task.operation_id)
    assert record is not None
    limits = _agent_task_response(store, record, background)["provider_limits"]
    assert isinstance(limits, dict)
    assert [window["used"] for window in limits["windows"]] == pytest.approx(used, abs=0.001)
    assert all(window["label"] and window["resets_at"] for window in limits["windows"])
    assert store.provider_limit_reading(LoginKey(provider, BACKEND_MACHINE_ID, "other")) is None


def test_limit_reading_survives_a_store_reopen(tmp_path):
    store = _store(tmp_path)
    login = LoginKey("claude", BACKEND_MACHINE_ID, "")
    store.record_provider_limit_reading(login, [LimitWindow(label="5h", used=0.2)])
    store.record_provider_limit_reading(login, [LimitWindow(label="5h", used=0.4)])

    reopened = AppStore(store.path)
    reading = reopened.provider_limit_reading(login)
    assert reading is not None
    assert reading.windows == [LimitWindow(label="5h", used=0.4)]
    assert reopened.provider_limit_reading(login._replace(login_id="other")) is None
