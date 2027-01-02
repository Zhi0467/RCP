from __future__ import annotations

import json
from pathlib import Path

import pytest

from rcp.providers import ProviderTurnRequest, profile_for


def request(tmp_path: Path, **kwargs) -> ProviderTurnRequest:
    return ProviderTurnRequest(
        prompt="continue",
        binary="provider",
        cwd=tmp_path,
        model=None,
        reasoning=None,
        session_id=None,
        read_dirs=[],
        write_dirs=[],
        write_scope=None,
        capability="discuss",
        provider_version=None,
        **kwargs,
    )


def test_claude_cut_ignores_subagents():
    profile = profile_for("claude")
    for parent, expected in [(None, "assistant-cut"), ("tool", None)]:
        event = profile.decode_event(
            {"type": "assistant", "uuid": "assistant-cut", "parent_tool_use_id": parent}, ""
        )
        assert event.cut_point == expected


def test_claude_fork_cut_argument(tmp_path):
    profile = profile_for("claude")
    turn = profile.runtime(profile.legacy_runtime_id).turn(
        request(tmp_path, fork_session_id="source", fork_cut_point="cut")
    )
    assert turn.command[turn.command.index("--resume-session-at") + 1] == "cut"
    assert "--fork-session" in turn.command


def test_codex_fork_cut_request(tmp_path):
    profile = profile_for("codex")
    turn = profile.runtime("codex.app-server-stdio.v1").turn(
        request(tmp_path, fork_session_id="source", fork_cut_point="cut")
    )
    turn.receive_line(json.dumps({"id": 1, "result": {}}))
    step = turn.receive_line(json.dumps({"id": 2, "result": {"config": {}}}))
    assert json.loads(step.outgoing[0])["params"]["lastTurnId"] == "cut"


def test_codex_exec_refuses_cut(tmp_path):
    profile = profile_for("codex")
    with pytest.raises(ValueError, match="cut"):
        profile.runtime(profile.legacy_runtime_id).turn(
            request(tmp_path, fork_session_id="source", fork_cut_point="cut")
        )


def test_claude_fork_drops_partial_line(tmp_path, monkeypatch):
    import uuid

    from rcp.providers.claude.remote import ClaudeSessionFormat, claude_project_directory

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    source_cwd, cwd = tmp_path / "source", tmp_path / "child"
    session_id = str(uuid.uuid4())
    source = tmp_path / "projects" / claude_project_directory(source_cwd) / f"{session_id}.jsonl"
    source.parent.mkdir(parents=True)
    complete = json.dumps({"sessionId": session_id, "uuid": "cut"}) + "\n"
    source.write_text(complete + '{"partial":')
    ClaudeSessionFormat().prepare_session_fork(
        source_session_id=session_id, source_cwd=source_cwd, cwd=cwd, cut="cut"
    )
    target = tmp_path / "projects" / claude_project_directory(cwd) / source.name
    assert target.read_text() == complete


def test_codex_completion_emits_turn_cut(tmp_path):
    profile = profile_for("codex")
    turn = profile.runtime("codex.app-server-stdio.v1").turn(request(tmp_path))
    for response in [
        {"id": 1, "result": {}},
        {"id": 2, "result": {"config": {}}},
        {
            "id": 3,
            "result": {
                "thread": {"id": "session"},
                "approvalPolicy": "never",
                "sandbox": {"type": "dangerFullAccess"},
            },
        },
        {"id": 4, "result": {"turn": {"id": "cut", "status": "inProgress"}}},
    ]:
        turn.receive_line(json.dumps(response))
    step = turn.receive_line(
        json.dumps(
            {
                "method": "turn/completed",
                "params": {"threadId": "session", "turn": {"id": "cut", "status": "completed"}},
            }
        )
    )
    assert step.complete
    assert [event.cut_point for event in step.events] == ["cut"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shutdown", [False, True])
async def test_launcher_stop_during_fork_preparation_never_delivers_prompt(
    tmp_path, monkeypatch, shutdown
):
    import asyncio
    import threading
    from types import SimpleNamespace

    from rcp.agents import AgentLauncher, AgentProcessControl
    from rcp.background import BackgroundAgentTasks
    from rcp.machine_cards import BACKEND_MACHINE_ID
    from tests.helpers import async_wait_until
    from tests.lifecycles.agent_task import admitted_launch_task, done_stream, seeded_store

    target = tmp_path / "target"
    target.mkdir()
    prompt_marker = tmp_path / "prompt-delivered"
    executable = tmp_path / "fake-claude"
    executable.write_text(f"#!/bin/sh\ncat > {prompt_marker}\n")
    executable.chmod(0o700)
    preparing = threading.Event()
    release = threading.Event()

    def prepare(*_args, **_kwargs):
        preparing.set()
        assert release.wait(30)

    monkeypatch.setattr(type(profile_for("claude").session_format), "prepare_session_fork", prepare)
    launcher = AgentLauncher()
    monkeypatch.setattr(
        launcher,
        "readiness",
        lambda *_args, **_kwargs: SimpleNamespace(
            installed=True, authenticated=True, binary_path=str(executable), version="2.1.332"
        ),
    )
    control = AgentProcessControl()
    events = []

    async def run():
        async for event in launcher.stream(
            "claude",
            "This prompt must not be delivered",
            cwd=target,
            fork_session_id="source-session",
            fork_cut_point="cut",
            fork_source_cwd=str(tmp_path),
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            control=control,
        ):
            events.append(event)

    task = asyncio.create_task(run())
    try:
        await async_wait_until(lambda: preparing.is_set() or task.done(), timeout=30)
        if task.done():
            await task
        assert preparing.is_set(), [(event.event, event.text) for event in events]
        if shutdown:
            store = seeded_store(tmp_path / "shutdown")
            record = admitted_launch_task(store, operation_id="fork-preparation")
            store.mark_agent_task_running(record.operation_id)
            engine = BackgroundAgentTasks(store, done_stream)
            engine._controls[record.operation_id] = control
            await asyncio.to_thread(engine.shutdown)
        else:
            control.request_pause()
        release.set()
        await asyncio.wait_for(task, 10)
        assert events[-1].event == "paused"

        assert not prompt_marker.exists()
        assert not any(event.event in {"runtime", "session", "answer"} for event in events)
    finally:
        release.set()
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
