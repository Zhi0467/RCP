from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from rcp.agents import AgentLauncher
from rcp.agents.write_scope import ProjectWriteScope
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.providers import ProviderTurnRequest
from rcp.providers.codex.app_server import CodexAppServerRuntime


def _fake_app_server(
    tmp_path: Path,
    *,
    request_approval: bool = False,
    sandbox: str = "dangerFullAccess",
) -> tuple[Path, Path]:
    executable = tmp_path / "fake-codex"
    capture = tmp_path / "app-server-capture.json"
    executable.write_text(
        f"""#!{sys.executable}
import json
import sys
from pathlib import Path

capture = Path({str(capture)!r})
seen = []

def send(value):
    print(json.dumps(value, separators=(\",\", \":\")), flush=True)

for line in sys.stdin:
    message = json.loads(line)
    seen.append(message)
    method = message.get(\"method\")
    request_id = message.get(\"id\")
    if method == \"initialize\":
        send({{"jsonrpc": \"2.0\", "id": request_id, "result": {{"userAgent": \"fake\"}}}})
    elif method == \"config/read\":
        send({{
            "jsonrpc": \"2.0\",
            "id": request_id,
            "result": {{
                "config": {{
                    "apps": {{"calendar": {{"enabled": True}}}},
                    "mcp_servers": {{"github": {{"enabled": True}}}},
                    "plugins": {{"example": {{"enabled": True}}}},
                    "hooks": {{"Stop": [{{"command": \"ambient\"}}]}},
                }}
            }},
        }})
    elif method in {{\"thread/start\", \"thread/resume\"}}:
        thread_id = message[\"params\"].get(\"threadId\", \"app-thread-1\")
        result = {{
            "thread": {{"id": thread_id}},
            "approvalPolicy": \"never\",
            "sandbox": {{"type": {sandbox!r}}},
        }}
        send({{"jsonrpc": \"2.0\", "id": request_id, "result": result}})
    elif method == \"turn/start\":
        send({{
            "jsonrpc": \"2.0\",
            "id": request_id,
            "result": {{"turn": {{"id": \"turn-1\", "status": \"inProgress\"}}}},
        }})
        if {request_approval!r}:
            send({{
                "jsonrpc": \"2.0\",
                "id": 99,
                "method": \"item/commandExecution/requestApproval\",
                "params": {{"threadId": \"app-thread-1\", "turnId": \"turn-1\"}},
            }})
        else:
            send({{
                "jsonrpc": \"2.0\",
                "method": \"item/completed\",
                "params": {{
                    "threadId": \"app-thread-1\",
                    "turnId": \"turn-1\",
                    "item": {{"type": \"agentMessage\", "text": \"APP_SERVER_OK\"}},
                }},
            }})
            send({{
                "jsonrpc": \"2.0\",
                "method": \"thread/tokenUsage/updated\",
                "params": {{
                    "threadId": \"app-thread-1\",
                    "turnId": \"turn-1\",
                    "tokenUsage": {{
                        "total": {{"inputTokens": 7, "outputTokens": 3, "totalTokens": 10}},
                        "last": {{"inputTokens": 2, "outputTokens": 1, "totalTokens": 3}}
                    }},
                }},
            }})
            send({{
                "jsonrpc": \"2.0\",
                "method": \"turn/completed\",
                "params": {{
                    "threadId": \"app-thread-1\",
                    "turn": {{"id": \"turn-1\", "status": \"completed\"}},
                }},
            }})

capture.write_text(json.dumps({{"argv": sys.argv, "messages": seen}}), encoding=\"utf-8\")
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return executable, capture


def _ready(executable: Path):
    return type(
        "Readiness",
        (),
        {
            "installed": True,
            "authenticated": True,
            "path_state": "resolved",
            "binary_path": str(executable),
            "version": "0.149.0",
        },
    )()


def _fake_fallback_codex(tmp_path: Path, *, fail_after_prompt: bool) -> tuple[Path, Path]:
    executable = tmp_path / "fallback-codex"
    attempts = tmp_path / "runtime-attempts.txt"
    executable.write_text(
        f"""#!{sys.executable}
import json
import sys
from pathlib import Path

attempts = Path({str(attempts)!r})
runtime = "app-server" if len(sys.argv) > 1 and sys.argv[1] == "app-server" else "exec"
with attempts.open("a", encoding="utf-8") as stream:
    stream.write(runtime + "\\n")

def send(value):
    print(json.dumps(value, separators=(",", ":")), flush=True)

if runtime == "exec":
    sys.stdin.read()
    thread_id = sys.argv[-2] if "resume" in sys.argv else "exec-thread"
    send({{"type": "thread.started", "thread_id": thread_id}})
    send({{"type": "item.completed", "item": {{"type": "agent_message", "text": "EXEC_OK"}}}})
    send({{"type": "turn.completed", "usage": {{"input_tokens": 1, "output_tokens": 1}}}})
    raise SystemExit(0)

if not {fail_after_prompt!r}:
    raise SystemExit(12)

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        send({{"jsonrpc": "2.0", "id": request_id, "result": {{}}}})
    elif method == "config/read":
        send({{"jsonrpc": "2.0", "id": request_id, "result": {{"config": {{}}}}}})
    elif method == "thread/start":
        send({{
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {{
                "thread": {{"id": "app-thread"}},
                "approvalPolicy": "never",
                "sandbox": {{"type": "dangerFullAccess"}},
            }},
        }})
    elif method == "turn/start":
        raise SystemExit(13)
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return executable, attempts


@pytest.mark.asyncio
async def test_app_server_runtime_normalizes_one_fresh_local_turn(tmp_path: Path) -> None:
    executable, capture = _fake_app_server(tmp_path)
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)

    events = [
        event
        async for event in launcher.stream(
            "codex",
            "Reply exactly APP_SERVER_OK",
            cwd=tmp_path,
            write_dirs=[tmp_path / "changes"],
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            runtime_id="codex.app-server-stdio.v1",
        )
    ]

    assert [event.session_id for event in events if event.event == "session"] == ["app-thread-1"]
    assert [event.text for event in events if event.event == "answer"] == ["APP_SERVER_OK"]
    usage = next(event.usage for event in events if event.usage is not None)
    assert usage.provider_profile == "codex.app-server.turn.v2"
    assert usage.processed_input_tokens == 7
    assert events[-1].event == "done", [(event.event, event.text) for event in events]
    transcript = json.loads(capture.read_text(encoding="utf-8"))
    assert transcript["argv"][1:3] == ["app-server", "--stdio"]
    assert all("jsonrpc" not in item for item in transcript["messages"])
    thread_start = next(
        item for item in transcript["messages"] if item.get("method") == "thread/start"
    )
    assert thread_start["params"]["config"]["mcp_servers"]["github"] == {"enabled": False}
    assert thread_start["params"]["config"]["hooks"]["Stop"] == []
    assert thread_start["params"]["config"]["project_doc_max_bytes"] == 0


def _work_scope(stage: Path) -> ProjectWriteScope:
    return ProjectWriteScope.create(
        project_id="project-1",
        machine_id=BACKEND_MACHINE_ID,
        capability="work_auto",
        stage_root=str(stage),
        workspace_root=str(stage),
        repositories=[],
        protected_write_paths=[],
    )


@pytest.mark.asyncio
async def test_app_server_work_turn_runs_unsandboxed(tmp_path: Path) -> None:
    executable, capture = _fake_app_server(tmp_path)
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)
    stage = tmp_path / "stage"
    stage.mkdir()

    events = [
        event
        async for event in launcher.stream(
            "codex",
            "Reply exactly APP_SERVER_OK",
            cwd=stage,
            write_dirs=[],
            write_scope=_work_scope(stage),
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="work_auto",
            runtime_id="codex.app-server-stdio.v1",
        )
    ]

    assert [event.text for event in events if event.event == "answer"] == ["APP_SERVER_OK"]
    assert events[-1].event == "done", [(event.event, event.text) for event in events]
    transcript = json.loads(capture.read_text(encoding="utf-8"))
    assert 'sandbox_mode="danger-full-access"' in transcript["argv"]
    assert not any(item.startswith("permissions=") for item in transcript["argv"])
    thread_start = next(
        item for item in transcript["messages"] if item.get("method") == "thread/start"
    )
    assert thread_start["params"]["sandbox"] == "danger-full-access"
    assert "permissions" not in thread_start["params"]
    turn_start = next(item for item in transcript["messages"] if item.get("method") == "turn/start")
    assert turn_start["params"]["sandboxPolicy"] == {"type": "dangerFullAccess"}


@pytest.mark.asyncio
async def test_app_server_work_turn_stops_when_codex_keeps_its_sandbox(
    tmp_path: Path,
) -> None:
    """A sandboxed shell fails every command, so the prompt must not reach it."""

    executable, capture = _fake_app_server(tmp_path, sandbox="workspaceWrite")
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)
    stage = tmp_path / "stage"
    stage.mkdir()

    events = [
        event
        async for event in launcher.stream(
            "codex",
            "Reply exactly APP_SERVER_OK",
            cwd=stage,
            write_dirs=[],
            write_scope=_work_scope(stage),
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="work_auto",
            runtime_id="codex.app-server-stdio.v1",
        )
    ]

    assert all(event.event != "answer" for event in events)
    fallbacks = [json.loads(event.text) for event in events if event.event == "runtime_fallback"]
    assert [item["runtime_id"] for item in fallbacks] == ["codex.app-server-stdio.v1"]
    transcript = json.loads(capture.read_text(encoding="utf-8"))
    assert all(item.get("method") != "turn/start" for item in transcript["messages"])


def test_app_server_read_only_capability_rejects_a_project_write_scope(tmp_path: Path) -> None:
    """A read-only turn carrying write authority is a contradiction, not a narrowing."""

    stage = tmp_path / "stage"
    stage.mkdir()

    with pytest.raises(ValueError, match="cannot carry a project write scope"):
        CodexAppServerRuntime().turn(
            ProviderTurnRequest(
                prompt="Read only",
                binary="codex",
                cwd=stage,
                model=None,
                reasoning=None,
                session_id=None,
                read_dirs=[],
                write_dirs=[Path("/stage/changes")],
                write_scope=_work_scope(stage),
                capability="discuss",
                provider_version="0.149.0",
            )
        )


@pytest.mark.asyncio
async def test_app_server_runtime_fails_loudly_on_interactive_request(tmp_path: Path) -> None:
    executable, _capture = _fake_app_server(tmp_path, request_approval=True)
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)

    events = [
        event
        async for event in launcher.stream(
            "codex",
            "Do not ask for approval",
            cwd=tmp_path,
            write_dirs=[tmp_path / "changes"],
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            runtime_id="codex.app-server-stdio.v1",
        )
    ]

    errors = [event.text for event in events if event.event == "error"]
    assert errors == [
        "Codex app-server requested interactive input "
        "(item/commandExecution/requestApproval); RCP stopped the unattended turn."
    ]
    assert all(event.event != "done" for event in events)


@pytest.mark.asyncio
async def test_app_server_runtime_uses_the_existing_ssh_wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable, _capture = _fake_app_server(tmp_path)
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)
    remote_commands: list[tuple[str, str]] = []

    def local_ssh(host: str, command: str, **_kwargs: object) -> list[str]:
        """macOS has no `setsid`, so only that Linux process-group wrapper is removed while the
        exact remote command is kept for assertions.
        """
        remote_commands.append((host, command))
        return ["bash", "-c", command.replace("setsid --wait sh -c", "sh -c")]

    monkeypatch.setattr("rcp.agents.launcher.ssh_arguments", local_ssh)
    pid_file = tmp_path / "agent.pid"
    events = [
        event
        async for event in launcher.stream(
            "codex",
            "Reply exactly APP_SERVER_OK",
            cwd=tmp_path,
            machine_id=BACKEND_MACHINE_ID,
            host="research-host",
            remote_pid_file=str(pid_file),
            write_dirs=[tmp_path / "changes"],
            capability="discuss",
            runtime_id="codex.app-server-stdio.v1",
        )
    ]

    assert events[-1].event == "done", [(event.event, event.text) for event in events]
    assert remote_commands and remote_commands[0][0] == "research-host"
    wrapped = remote_commands[0][1]
    assert "app-server --stdio" in wrapped
    assert f"cd {tmp_path}" in wrapped
    assert str(pid_file) in wrapped
    assert pid_file.read_text(encoding="utf-8").strip().isdigit()


@pytest.mark.asyncio
async def test_app_server_falls_back_to_exec_only_before_prompt_delivery(
    tmp_path: Path,
) -> None:
    executable, attempts = _fake_fallback_codex(tmp_path, fail_after_prompt=False)
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)

    events = [
        event
        async for event in launcher.stream(
            "codex",
            "Reply exactly EXEC_OK",
            cwd=tmp_path,
            session_id="existing-app-thread",
            write_dirs=[tmp_path / "changes"],
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            runtime_id="app-server",
        )
    ]

    assert [event.text for event in events if event.event == "runtime"] == ["codex.exec-json.v1"]
    assert [event.text for event in events if event.event == "answer"] == ["EXEC_OK"]
    assert [event.session_id for event in events if event.event == "session"] == [
        "existing-app-thread"
    ]
    assert all(event.event != "error" for event in events)
    assert attempts.read_text(encoding="utf-8").splitlines() == ["app-server", "exec"]


@pytest.mark.asyncio
async def test_app_server_does_not_fallback_after_prompt_delivery(tmp_path: Path) -> None:
    executable, attempts = _fake_fallback_codex(tmp_path, fail_after_prompt=True)
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)

    events = [
        event
        async for event in launcher.stream(
            "codex",
            "This prompt must not be duplicated",
            cwd=tmp_path,
            write_dirs=[tmp_path / "changes"],
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            runtime_id="app-server",
        )
    ]

    assert [event.text for event in events if event.event == "runtime"] == [
        "codex.app-server-stdio.v1"
    ]
    assert any(event.event == "error" for event in events)
    assert attempts.read_text(encoding="utf-8").splitlines() == ["app-server"]


def _accounting_turn(tmp_path: Path, *, resumed: bool):
    turn = CodexAppServerRuntime().turn(
        ProviderTurnRequest(
            prompt="Count the whole turn",
            binary="codex",
            cwd=tmp_path,
            model=None,
            reasoning=None,
            session_id="accounting-thread" if resumed else None,
            read_dirs=[],
            write_dirs=[Path("/stage/changes")],
            write_scope=None,
            capability="discuss",
            provider_version="0.153.4",
        )
    )
    for message in (
        {"id": 1, "result": {}},
        {"id": 2, "result": {"config": {}}},
        {
            "id": 3,
            "result": {
                "thread": {"id": "accounting-thread"},
                "approvalPolicy": "never",
                "sandbox": {"type": "dangerFullAccess"},
            },
        },
    ):
        turn.receive_line(json.dumps(message))
    return turn


def test_app_server_resume_never_asks_for_past_turns(tmp_path: Path) -> None:
    """A resume reply that carries past turns grows with the session; RCP reads none of it."""

    turn = CodexAppServerRuntime().turn(
        ProviderTurnRequest(
            prompt="Continue",
            binary="codex",
            cwd=tmp_path,
            model=None,
            reasoning=None,
            session_id="long-thread",
            read_dirs=[],
            write_dirs=[Path("/stage/changes")],
            write_scope=None,
            capability="discuss",
            provider_version="0.153.4",
        )
    )
    turn.receive_line(json.dumps({"id": 1, "result": {}}))
    step = turn.receive_line(json.dumps({"id": 2, "result": {"config": {}}}))

    (request,) = [json.loads(item) for item in step.outgoing]
    assert request["method"] == "thread/resume"
    assert request["params"]["threadId"] == "long-thread"
    assert request["params"]["excludeTurns"] is True


def test_app_server_leaves_an_unset_model_to_codex_config(tmp_path: Path) -> None:
    """Codex app-server refuses an empty model name; null takes its configured default."""

    turn = CodexAppServerRuntime().turn(
        ProviderTurnRequest(
            prompt="Start",
            binary="codex",
            cwd=tmp_path,
            model="",
            reasoning=None,
            session_id=None,
            read_dirs=[],
            write_dirs=[Path("/stage/changes")],
            write_scope=None,
            capability="discuss",
            provider_version="0.153.4",
        )
    )
    turn.receive_line(json.dumps({"id": 1, "result": {}}))
    step = turn.receive_line(json.dumps({"id": 2, "result": {"config": {}}}))
    (thread,) = [json.loads(item) for item in step.outgoing]
    assert thread["params"]["model"] is None
    step = turn.receive_line(
        json.dumps(
            {
                "id": 3,
                "result": {
                    "thread": {"id": "new-thread"},
                    "approvalPolicy": "never",
                    "sandbox": {"type": "dangerFullAccess"},
                },
            }
        )
    )
    (start,) = [json.loads(item) for item in step.outgoing]
    assert start["method"] == "turn/start"
    assert start["params"]["model"] is None


def _usage_notification(total, *, thread_id="accounting-thread", turn_id="active-turn"):
    return json.dumps(
        {
            "method": "thread/tokenUsage/updated",
            "params": {
                "threadId": thread_id,
                "turnId": turn_id,
                "tokenUsage": {
                    "total": total,
                    "last": {"inputTokens": 200, "outputTokens": 20},
                },
            },
        }
    )


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("status", ["completed", "failed", "interrupted"])
def test_app_server_counts_complete_turn_once(tmp_path: Path, resumed: bool, status: str):
    """Neither unrelated usage nor an incomplete payload can overwrite the total."""
    turn = _accounting_turn(tmp_path, resumed=resumed)
    increment = {
        "inputTokens": 300,
        "outputTokens": 30,
        "cachedInputTokens": 200,
        "cacheWriteInputTokens": 10,
        "reasoningOutputTokens": 5,
        "totalTokens": 330,
    }
    baseline = {key: value * 2 for key, value in increment.items()} if resumed else {}
    if resumed:
        turn.receive_line(_usage_notification(baseline, turn_id="previous-turn"))
    turn.receive_line(_usage_notification(increment, thread_id="unrelated-thread"))
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    events = []
    for snapshot in (
        {key: baseline.get(key, 0) + value // 3 for key, value in increment.items()},
        {key: baseline.get(key, 0) + value for key, value in increment.items()},
        {key: baseline.get(key, 0) + value for key, value in increment.items()},
    ):
        events.extend(turn.receive_line(_usage_notification(snapshot)).events)
    for notification in (
        _usage_notification(increment, thread_id="unrelated-thread"),
        _usage_notification(increment, turn_id="previous-turn"),
        _usage_notification(None),
    ):
        events.extend(turn.receive_line(notification).events)
    ending = turn.receive_line(
        json.dumps(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "accounting-thread",
                    "turn": {"id": "active-turn", "status": status},
                },
            }
        )
    )
    events.extend(ending.events)
    assert ending.complete
    usages = [event.usage for event in events if event.usage is not None]
    assert len(usages) == 1
    usage = usages[0]
    assert usage.provider_profile == "codex.app-server.turn.v2"
    assert usage.processed_input_tokens == 300
    assert usage.generated_tokens == 30
    assert usage.cached_input_tokens == 200
    assert usage.cache_write_input_tokens == 10
    assert usage.reasoning_output_tokens == 5
    assert usage.reported_input_tokens == baseline.get("inputTokens", 0) + 300
    assert usage.provider_fields["baseline"] == baseline
    assert usage.dedupe_key == "active-turn"


def test_app_server_resume_failure_does_not_bill_previous_turn(tmp_path: Path):
    turn = _accounting_turn(tmp_path, resumed=True)
    turn.receive_line(_usage_notification({"inputTokens": 600}, turn_id="previous-turn"))
    result = turn.receive_line(json.dumps({"id": 4, "error": {"message": "start failed"}}))
    assert result.complete
    assert all(event.usage is None for event in result.events)


def test_a_resume_without_a_usage_snapshot_bills_only_the_new_turn(tmp_path: Path):
    turn = _accounting_turn(tmp_path, resumed=True)
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    calls = [{"inputTokens": 200, "outputTokens": 20}, {"inputTokens": 100, "outputTokens": 10}]
    total = {"inputTokens": 600, "outputTokens": 60}
    for call in calls:
        total = {key: total[key] + call[key] for key in total}
        turn.receive_line(
            json.dumps(
                {
                    "method": "thread/tokenUsage/updated",
                    "params": {
                        "threadId": "accounting-thread",
                        "turnId": "active-turn",
                        "tokenUsage": {"total": total, "last": call},
                    },
                }
            )
        )
    ending = turn.receive_line(
        json.dumps(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "accounting-thread",
                    "turn": {"id": "active-turn", "status": "completed"},
                },
            }
        )
    )
    (usage,) = [event.usage for event in ending.events if event.usage is not None]
    assert (usage.processed_input_tokens, usage.generated_tokens) == (300, 30)


def test_native_subagent_events_cannot_answer_or_finish_parent(tmp_path: Path):
    turn = _accounting_turn(tmp_path, resumed=False)
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    turn.receive_line(_usage_notification({"inputTokens": 300, "outputTokens": 30}))
    for method, extra in (
        ("item/completed", {"item": {"type": "agentMessage", "text": "CHILD_ANSWER"}}),
        ("error", {"willRetry": False, "error": {"message": "child failed"}}),
        ("turn/completed", {"turn": {"id": "child-turn", "status": "completed"}}),
        ("thread/tokenUsage/updated", {"tokenUsage": {"total": {"inputTokens": 900}}}),
    ):
        step = turn.receive_line(
            json.dumps(
                {
                    "method": method,
                    "params": {"threadId": "child-thread", "turnId": "child-turn", **extra},
                }
            )
        )
        assert not step.complete
        assert not step.events
    step = turn.receive_line(
        json.dumps(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "accounting-thread",
                    "turn": {"id": "active-turn", "status": "completed"},
                },
            }
        )
    )
    assert step.complete
    assert step.events[0].usage.processed_input_tokens == 300


def test_app_server_reports_live_status_for_display(tmp_path: Path):
    """Codex 0.162 reports its own spawns this way (probed 2026-10-16), and compaction was seen live
    reporting an update with no model call.
    """
    from rcp.providers.live_status import fold_agent_status

    turn = _accounting_turn(tmp_path, resumed=False)
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    root = {"threadId": "accounting-thread", "turnId": "active-turn"}
    usage = {"total": {"inputTokens": 900}, "last": {"inputTokens": 400}}
    spawn = {
        "type": "collabAgentToolCall",
        "id": "call-1",
        "tool": "spawnAgent",
        "senderThreadId": "accounting-thread",
        "receiverThreadIds": ["child-thread"],
        "model": "gpt-5.5-mini",
        "prompt": "Reply with PONG\nand nothing else",
        "agentsStates": {"child-thread": {"status": "pendingInit"}},
        "status": "completed",
    }
    activity = {
        "type": "subAgentActivity",
        "id": "call-2",
        "kind": "started",
        "agentThreadId": "pong-thread",
        "agentPath": "/root/pong",
        "model": "gpt-6.1-sol",
    }
    status = None
    for method, extra in (
        ("thread/tokenUsage/updated", {"tokenUsage": {**usage, "modelContextWindow": 258400}}),
        ("item/started", {"item": {"type": "contextCompaction", "id": "c1"}}),
        ("thread/tokenUsage/updated", {"tokenUsage": {**usage, "last": {"inputTokens": 0}}}),
        ("item/completed", {"item": {"type": "contextCompaction", "id": "c1"}}),
        ("thread/compacted", {}),
        ("item/completed", {"item": spawn}),
        ("item/completed", {"item": activity}),
        ("item/completed", {"item": {**activity, "kind": "completed", "model": None}}),
    ):
        step = turn.receive_line(json.dumps({"method": method, "params": {**root, **extra}}))
        assert not step.complete
        for event in step.events:
            assert event.usage is None and event.status is not None
            status = fold_agent_status(status, event.status)
        if method == "item/started":
            assert status is not None and status.compacting
    assert status is not None
    assert (status.context_tokens, status.context_window) == (400, 258400)
    assert [(c.trigger, c.before_tokens) for c in status.compactions] == [("auto", 400)]
    assert [(a.id, a.kind, a.label, a.state) for a in status.subagents] == [
        ("child-thread", "gpt-5.5-mini", "Reply with PONG", "running"),
        ("pong-thread", "gpt-6.1-sol", "pong", "completed"),
    ]


def _completed_turn() -> str:
    return json.dumps(
        {
            "method": "turn/completed",
            "params": {
                "threadId": "accounting-thread",
                "turn": {"id": "active-turn", "status": "completed"},
            },
        }
    )


def _root_item(method: str, item: dict) -> str:
    params = {"threadId": "accounting-thread", "turnId": "active-turn", "item": item}
    return json.dumps({"method": method, "params": params})


def _said(step) -> list[tuple[str, str, str | None]]:
    return [
        (event.event, event.text, event.status.message if event.status else None)
        for event in step.events
        if event.event != "raw" or event.status is not None
    ]


def test_app_server_commentary_is_an_in_between_message_and_never_the_answer(tmp_path: Path):
    """Codex 0.167.0 tags agentMessage items with `phase` (probed 2026-11-18)."""

    turn = _accounting_turn(tmp_path, resumed=False)
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    commentary = {"type": "agentMessage", "id": "m1", "text": "Checking.", "phase": "commentary"}
    assert _said(turn.receive_line(_root_item("item/completed", commentary))) == []
    released = turn.receive_line(_root_item("item/started", {"type": "commandExecution"}))
    assert _said(released) == [("raw", "", "Checking.")]
    final = {"type": "agentMessage", "id": "m2", "text": "Because X.", "phase": "final_answer"}
    assert _said(turn.receive_line(_root_item("item/completed", final))) == [
        ("answer", "Because X.", None)
    ]
    assert _said(turn.receive_line(_completed_turn())) == []


@pytest.mark.parametrize("phase", [None, "partial_answer"])
def test_app_server_message_without_commentary_phase_stays_the_answer(tmp_path: Path, phase):
    turn = _accounting_turn(tmp_path, resumed=False)
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    item = {"type": "agentMessage", "id": "m1", "text": "Because X.", "phase": phase}
    assert _said(turn.receive_line(_root_item("item/completed", item))) == [
        ("answer", "Because X.", None)
    ]


def test_app_server_commentary_only_turn_answers_with_its_last_commentary(tmp_path: Path):
    turn = _accounting_turn(tmp_path, resumed=False)
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    commentary = {"type": "agentMessage", "id": "m1", "text": "All done.", "phase": "commentary"}
    turn.receive_line(_root_item("item/completed", commentary))
    ending = turn.receive_line(_completed_turn())
    assert ending.complete
    assert _said(ending) == [("answer", "All done.", None)]


def test_interactive_request_retains_observed_usage(tmp_path: Path):
    turn = _accounting_turn(tmp_path, resumed=False)
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    turn.receive_line(_usage_notification({"inputTokens": 300, "outputTokens": 30}))
    step = turn.receive_line(
        json.dumps(
            {
                "id": 99,
                "method": "item/tool/requestUserInput",
                "params": {"threadId": "accounting-thread", "turnId": "active-turn"},
            }
        )
    )
    assert step.complete
    assert step.events[0].event == "error"
    assert step.events[0].usage.processed_input_tokens == 300
    assert json.loads(step.outgoing[0])["error"]["code"] == -32601


def test_native_agents_enabled_without_ambient_role_files(tmp_path: Path):
    from rcp.providers.codex.app_server import _containment_config

    turn = _accounting_turn(tmp_path, resumed=False)
    assert "multi_agent" not in turn.command
    assert _containment_config(
        {
            "agents": {
                "enabled": False,
                "custom": {
                    "config_file": "/ambient/role.toml",
                    "description": "Ambient instructions",
                },
            }
        }
    )["agents"] == {
        "enabled": True,
        "custom": {"config_file": None, "description": ""},
    }


@pytest.mark.parametrize(
    "method", ["item/tool/requestUserInput", "item/commandExecution/requestApproval"]
)
def test_child_interactive_request_is_rejected_without_stopping_parent(tmp_path: Path, method: str):
    turn = _accounting_turn(tmp_path, resumed=False)
    turn.receive_line(json.dumps({"id": 4, "result": {"turn": {"id": "active-turn"}}}))
    turn.receive_line(_usage_notification({"inputTokens": 300, "outputTokens": 30}))
    step = turn.receive_line(
        json.dumps(
            {
                "id": 99,
                "method": method,
                "params": {"threadId": "child-thread", "turnId": "child-turn"},
            }
        )
    )
    assert not step.complete
    assert not step.events
    assert json.loads(step.outgoing[0])["error"]["code"] == -32601
    assert turn.steering_state().can_steer
    ending = turn.receive_line(
        json.dumps(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "accounting-thread",
                    "turn": {"id": "active-turn", "status": "completed"},
                },
            }
        )
    )
    assert ending.complete
    assert ending.events[0].usage.processed_input_tokens == 300


def _stalling_codex(tmp_path: Path, stall: str) -> tuple[Path, Path]:
    """An app-server whose next protocol line never arrives in a readable form."""

    executable = tmp_path / "stalling-codex"
    attempts = tmp_path / "runtime-attempts.txt"
    executable.write_text(
        f"""#!{sys.executable}
import json
import sys
from pathlib import Path

stall = {stall!r}
runtime = "app-server" if len(sys.argv) > 1 and sys.argv[1] == "app-server" else "exec"
with Path({str(attempts)!r}).open("a", encoding="utf-8") as stream:
    stream.write(runtime + "\\n")

def send(value):
    print(json.dumps(value, separators=(",", ":")), flush=True)

if runtime == "exec":
    sys.stdin.read()
    send({{"type": "thread.started", "thread_id": "exec-thread"}})
    send({{"type": "item.completed", "item": {{"type": "agent_message", "text": "EXEC_OK"}}}})
    send({{"type": "turn.completed", "usage": {{"input_tokens": 1, "output_tokens": 1}}}})
    raise SystemExit(0)

# Every branch then waits on stdin, the way a live app-server does.
for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        if stall == "silent setup":
            continue
        result = {{"pad": "x" * 100000}} if stall == "oversized setup" else {{}}
        send({{"id": request_id, "result": result}})
    elif method == "config/read":
        send({{"id": request_id, "result": {{"config": {{}}}}}})
    elif method == "thread/start":
        send({{
            "id": request_id,
            "result": {{
                "thread": {{"id": "app-thread"}},
                "approvalPolicy": "never",
                "sandbox": {{"type": "dangerFullAccess"}},
            }},
        }})
    elif method == "turn/start":
        send({{"id": request_id, "result": {{"turn": {{"id": "turn-1"}}}}}})
        send({{
            "method": "turn/completed",
            "params": {{
                "threadId": "app-thread",
                "turn": {{"id": "turn-1", "status": "completed"}},
                "pad": "x" * 100000,
            }},
        }})
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return executable, attempts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stall", "runtimes"),
    [
        ("oversized setup", ["app-server", "exec"]),
        ("silent setup", ["app-server", "exec"]),
        ("oversized end", ["app-server"]),
    ],
)
async def test_an_unreadable_protocol_line_ends_the_pass_instead_of_waiting(
    tmp_path: Path, monkeypatch, stall: str, runtimes: list[str]
) -> None:
    """A setup reply or turn end RCP never reads must fail the pass, not hold it open."""

    import asyncio

    monkeypatch.setattr(AgentLauncher, "_MAX_EVENT_BYTES", 50000)
    if stall == "silent setup":
        monkeypatch.setattr("rcp.agents.launcher.PROVIDER_SETUP_TIMEOUT_SECONDS", 1.0)
    executable, attempts = _stalling_codex(tmp_path, stall)
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)

    async def collect():
        return [
            event
            async for event in launcher.stream(
                "codex",
                "Reply exactly EXEC_OK",
                cwd=tmp_path,
                write_dirs=[tmp_path / "changes"],
                machine_id=BACKEND_MACHINE_ID,
                host="",
                capability="discuss",
                runtime_id="app-server",
            )
        ]

    events = await asyncio.wait_for(collect(), timeout=30)

    assert attempts.read_text(encoding="utf-8").splitlines() == runtimes
    if runtimes == ["app-server"]:
        assert any(event.event == "error" for event in events)
        assert all(event.event != "done" for event in events)
    else:
        assert [event.text for event in events if event.event == "answer"] == ["EXEC_OK"]


def test_skill_probe_disables_the_same_features_as_a_launch(tmp_path: Path):
    from rcp.providers.codex.profile import CodexProfile

    def disabled(command: list[str]) -> list[str]:
        return [command[i + 1] for i, part in enumerate(command) if part == "--disable"]

    launch = _accounting_turn(tmp_path, resumed=False).command
    probe = CodexProfile().skill_probe("codex").command
    exec_launch = CodexProfile().command(
        "",
        binary="codex",
        cwd=tmp_path,
        model=None,
        reasoning=None,
        session_id=None,
        read_dirs=[],
        write_dirs=[],
        write_scope=None,
        capability="discuss",
        provider_version=None,
    )
    assert {"plugins", "memories"} <= set(disabled(launch))
    assert disabled(probe) == disabled(exec_launch)
    assert disabled(launch) == disabled(probe)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runtime_id", "attempted"), [("app-server", ["app-server"]), ("exec", [])]
)
async def test_compact_first_never_falls_back_to_an_uncompacted_runtime(
    tmp_path: Path, runtime_id: str, attempted: list[str]
) -> None:
    executable, attempts = _fake_fallback_codex(tmp_path, fail_after_prompt=False)
    launcher = AgentLauncher()
    launcher.readiness = lambda login, binary=None: _ready(executable)

    events = [
        event
        async for event in launcher.stream(
            "codex",
            "This prompt must not run without its compaction",
            cwd=tmp_path,
            session_id="existing-app-thread",
            write_dirs=[tmp_path / "changes"],
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            runtime_id=runtime_id,
            compact_first=True,
        )
    ]

    assert all(event.event != "answer" for event in events)
    assert any(event.event == "error" for event in events)
    if not attempted:
        (error,) = [event for event in events if event.event == "error"]
        assert error.text.startswith("Compaction failed:")
    assert (attempts.read_text(encoding="utf-8").splitlines() if attempts.exists() else []) == (
        attempted
    )
