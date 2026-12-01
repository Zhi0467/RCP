from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import cast

import pytest

from rcp.agents import AgentEvent, AgentLauncher
from rcp.background import AgentTaskExecution
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.recorded_settlement import absorb_recorded_events
from rcp.runs.recorded_turn import RecordedVerdict
from rcp.runs.shared import _ProviderOutcome, _stream_agent_events
from rcp.service import RunRequest


@pytest.mark.asyncio
async def test_live_and_recorded_capture_last_cut_before_filtering(tmp_path):
    events = (
        AgentEvent(event="session", session_id="session"),
        AgentEvent(event="message", text="trace", cut_point="first"),
        AgentEvent(event="answer", text="answer", cut_point="last"),
        AgentEvent(event="done"),
    )

    async def stream(*args, **kwargs):
        for event in events:
            yield event

    live = _ProviderOutcome()
    frames = [
        frame
        async for frame in _stream_agent_events(
            cast(AgentLauncher, SimpleNamespace(stream=stream)),
            RunRequest(provider="claude", run_on=BACKEND_MACHINE_ID),
            "hello",
            workspace=tmp_path,
            session_id=None,
            read_dirs=[],
            write_dirs=[],
            write_scope=None,
            execution_host="",
            execution=None,
            remote_stage=None,
            capability="discuss",
            outcome=live,
            binary=None,
        )
    ]
    recorded = _ProviderOutcome()
    absorb_recorded_events(recorded, RecordedVerdict(complete=True, events=events))
    assert live.cut_point == recorded.cut_point == "last"
    assert live.answers == recorded.answers == ["answer"]
    assert not any('"event":"answer"' in frame for frame in frames)


@pytest.mark.parametrize("space", [False, True])
@pytest.mark.parametrize("carried", [False, True])
def test_fork_note_uses_pinned_turn_and_recorded_targets(space, carried):
    from rcp.core.transition_models import GraphTargetRef
    from rcp.runs.chat import conversation_fork_value
    from rcp.storage.chat_forks import ChatForkOrigin, ChatForkRecord

    source = SimpleNamespace(finished_at="2026-12-01T12:00:00Z")
    fork = ChatForkRecord(
        project_id="scope",
        chat_id="child",
        graph_target=GraphTargetRef(kind="branch", branch_id="branch"),
        kind="project_chat",
        node_id=None,
        created_at="2026-12-01T13:00:00Z",
        origin=ChatForkOrigin(
            source_chat_id="source",
            source_operation_id="pinned",
            source_graph_target=GraphTargetRef(),
            source_title="Original",
            provider="claude",
            model=None,
            reasoning=None,
            run_on=BACKEND_MACHINE_ID,
        ),
    )
    task = SimpleNamespace(
        project_id="scope",
        request={
            "chat_id": "child",
            "fork_source_operation_id": "admitted" if carried else "pinned",
        },
    )
    admitted = SimpleNamespace(finished_at="2026-12-01T12:30:00Z")
    store = SimpleNamespace(
        agent_task=lambda operation: {"pinned": source, "admitted": admitted}.get(operation, task),
        connection=nullcontext,
        _chat_fork_record=lambda connection, scope, chat: fork,
    )
    value = conversation_fork_value(
        cast(AgentTaskExecution, SimpleNamespace(store=store, operation_id="current")), space=space
    )
    assert value["source_title"] == "Original"
    assert value["cut_at"] == (admitted if carried else source).finished_at
    if space:
        assert "graph_target" not in value
        assert "source_graph_target" not in value
    else:
        assert value["graph_target"] == {"kind": "branch", "branch_id": "branch"}
        assert value["source_graph_target"] == {"kind": "main"}


@pytest.mark.asyncio
async def test_recorded_claude_cut_reaches_success_transaction(tmp_path):
    import json
    from dataclasses import replace
    from pathlib import Path

    import rcp.runs.tasks.discuss as discuss
    from rcp.background import AgentTaskOutcome, BackgroundAgentTasks

    from .test_api import ScriptedLauncher
    from .test_discuss_recorded_finalization import _discuss_app, _retained_context
    from .test_work_agent_io import _recorded_pass

    service, request, execution = _discuss_app(tmp_path)
    request = request.model_copy(update={"provider": "claude"})
    with execution.store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=? WHERE operation_id=?",
            (request.model_dump_json(), execution.operation_id),
        )
    execution.checkpoint_stage(BACKEND_MACHINE_ID, str(tmp_path / "stage"))
    assert execution.stage_root is not None
    Path(execution.stage_root, "workspace").mkdir(parents=True)
    discuss._record_discuss_finalization_context(_retained_context(service, request, execution))
    journal = replace(
        _recorded_pass("", "answer"),
        provider="claude",
        runtime_id="claude.stream-json.v1",
        events="\n".join(
            json.dumps(event)
            for event in (
                {"type": "system", "session_id": "recorded-child"},
                {"type": "assistant", "uuid": "first", "parent_tool_use_id": None},
                {"type": "assistant", "uuid": "last", "parent_tool_use_id": None},
                {"type": "result", "result": "answer", "is_error": False},
            )
        ),
    )
    frames = [
        frame
        async for frame in discuss.finalize_recorded_discuss_result(
            service,
            cast(AgentLauncher, ScriptedLauncher([{}])),
            request,
            tmp_path / "data",
            execution,
            journal,
        )
    ]
    assert any('"event":"done"' in frame for frame in frames)
    assert execution.native_cut_point == "last"
    store = execution.store
    task = store.agent_task(execution.operation_id)
    assert task is not None

    async def unused(*args):
        yield ""

    background = BackgroundAgentTasks(store, unused)
    background._complete_task_outcome(
        task, request, execution, AgentTaskOutcome(applied_revision=None, messages=[], artifacts=[])
    )
    completed = store.agent_task(execution.operation_id)
    assert completed is not None
    assert completed.native_cut_point == "last"


@pytest.mark.asyncio
async def test_correction_pass_replaces_the_execution_cut(tmp_path):
    from rcp.agents import AgentProcessControl

    from .test_remote_provider_receipts import _store
    from .test_remote_provider_stream_fence import _consume

    store = _store(tmp_path)
    execution = AgentTaskExecution("first", store, AgentProcessControl())

    class Launcher:
        cut = "initial"

        async def stream(self, *args, **kwargs):
            yield AgentEvent(event="raw", cut_point=self.cut)
            yield AgentEvent(event="done")

    launcher = Launcher()
    await _consume(store, launcher, tmp_path, execution=execution)
    assert execution.native_cut_point == "initial"
    launcher.cut = "correction"
    await _consume(store, launcher, tmp_path, execution=execution)
    assert execution.native_cut_point == "correction"
    task = store.agent_task("first")
    assert task is not None
    assert task.native_cut_point is None
