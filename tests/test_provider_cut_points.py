from __future__ import annotations

import json
import subprocess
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


def test_opencode_captures_only_its_own_session_part(tmp_path):
    profile = profile_for("opencode")
    turn = profile.runtime(profile.legacy_runtime_id).turn(request(tmp_path))

    def cut(session: str, message: str) -> str | None:
        part = {"text": "answer", "messageID": message}
        line = json.dumps({"type": "text", "sessionID": session, "part": part})
        return turn.receive_line(line).events[-1].cut_point

    assert cut("own", "cut") == "cut"
    assert cut("subagent", "child-cut") is None


@pytest.mark.parametrize("prepared", ["child", "", None])
def test_opencode_cut_runs_the_prepared_session_or_fails(tmp_path, prepared):
    from rcp.providers.opencode.remote import EXIT_MARKER, FORK_SESSION_MARKER

    profile = profile_for("opencode")
    turn = profile.runtime(profile.legacy_runtime_id).turn(
        request(tmp_path, fork_session_id="source", fork_cut_point="cut")
    )
    assert "--fork" not in turn.command
    binary = tmp_path / "opencode"
    binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > argv\n')
    binary.chmod(0o755)
    if prepared is not None:
        (tmp_path / FORK_SESSION_MARKER).write_text(prepared)
    command = [*turn.command[:3], str(binary), *turn.command[4:]]

    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)

    exit_line = json.loads(result.stdout.splitlines()[-1])
    assert exit_line["type"] == EXIT_MARKER
    if prepared:
        argv = (tmp_path / "argv").read_text().splitlines()
        assert argv[argv.index("--session") + 1] == "child"
        assert exit_line["code"] == result.returncode == 0
    else:
        assert not (tmp_path / "argv").exists()
        assert exit_line["code"] == result.returncode != 0


def test_opencode_hook_translates_successor(tmp_path, monkeypatch):
    from rcp.providers.opencode.remote import OpenCodeSessionFormat

    calls = []

    class Server:
        def __init__(self, **kwargs):
            assert kwargs["binary"] == "/outside/bin/opencode"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def request(self, method, path, body=None):
            calls.append((method, path, body))
            if path.endswith("/message"):
                return [{"info": {"id": "first"}}, {"info": {"id": "second"}}]
            return {"id": "child"}

    monkeypatch.setattr("rcp.providers.opencode.remote._OpenCodeForkServer", Server)
    format = OpenCodeSessionFormat()
    for _ in range(2):
        format.prepare_session_fork(
            source_session_id="source",
            source_cwd=tmp_path,
            cwd=tmp_path,
            cut="first",
            binary="/outside/bin/opencode",
        )
    assert calls == [
        ("GET", "/session/source/message", None),
        ("POST", "/session/source/fork", {"messageID": "second"}),
    ]
    assert (tmp_path / ".rcp-fork-session").read_text() == "child"


@pytest.mark.parametrize("append_twice", [False, True])
def test_opencode_hook_retries_appended_tail(tmp_path, monkeypatch, append_twice):
    from rcp.providers.opencode.remote import OpenCodeSessionFormat

    calls = []

    class Server:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def request(self, method, path, body=None):
            calls.append((method, path, body))
            if path == "/session/source/message":
                count = sum(item[1] == path for item in calls)
                ids = ["cut"] if count == 1 or append_twice else ["cut", "next"]
                return [{"info": {"id": item}} for item in ids]
            if path.endswith("/fork"):
                return {"id": "child"}
            if path.endswith("/message"):
                return [{}, {}]
            return True

    monkeypatch.setattr("rcp.providers.opencode.remote._OpenCodeForkServer", Server)

    def prepare():
        OpenCodeSessionFormat().prepare_session_fork(
            source_session_id="source",
            source_cwd=tmp_path,
            cwd=tmp_path,
            cut="cut",
            binary="binary",
        )

    if append_twice:
        with pytest.raises(ValueError, match="prefix"):
            prepare()
        assert not (tmp_path / ".rcp-fork-session").exists()
    else:
        prepare()
        assert calls[-1] == ("POST", "/session/source/fork", {"messageID": "next"})
    assert ("DELETE", "/session/child", None) in calls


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


def test_opencode_hook_uses_resolved_binary_and_environment(tmp_path):
    import os
    import sys

    from rcp.providers.opencode.remote import OpenCodeSessionFormat

    binary = tmp_path / "outside-path-opencode"
    binary.write_text(f"""#!{sys.executable}
import json, os
from http.server import BaseHTTPRequestHandler, HTTPServer
assert os.environ["FORK_TEST"] == "present"
assert os.environ["OPENCODE_SERVER_PASSWORD"]
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        assert self.headers["Authorization"].startswith("Basic ")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps([{{"info": {{"id": "cut"}}}}]).encode())
    def do_POST(self):
        assert json.loads(self.rfile.read(int(self.headers["Content-Length"]))) == {{}}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{{"id":"child"}}')
server = HTTPServer(("127.0.0.1", 0), Handler)
print(f"opencode server listening on http://127.0.0.1:{{server.server_port}}", flush=True)
server.serve_forever()
""")
    binary.chmod(0o700)
    OpenCodeSessionFormat().prepare_session_fork(
        source_session_id="source",
        source_cwd=tmp_path,
        cwd=tmp_path,
        cut="cut",
        binary=str(binary),
        environment={**os.environ, "FORK_TEST": "present"},
    )
    assert (tmp_path / ".rcp-fork-session").read_text() == "child"


def test_opencode_hook_timeout_stops_server(tmp_path, monkeypatch):
    import os
    import sys

    from rcp.providers.opencode.remote import OpenCodeSessionFormat

    binary = tmp_path / "silent-opencode"
    pid = tmp_path / "pid"
    binary.write_text(f"""#!{sys.executable}
import os, time
from pathlib import Path
Path({str(pid)!r}).write_text(str(os.getpid()))
time.sleep(30)
""")
    binary.chmod(0o700)
    monkeypatch.setattr("rcp.providers.opencode.remote.OPENCODE_SESSION_FORK_TIMEOUT_SECONDS", 0.5)
    with pytest.raises(TimeoutError):
        OpenCodeSessionFormat().prepare_session_fork(
            source_session_id="source",
            source_cwd=tmp_path,
            cwd=tmp_path,
            cut="cut",
            binary=str(binary),
        )
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("frozen", [False, True])
async def test_opencode_preparation_uses_private_entrypoint(tmp_path, monkeypatch, frozen):
    import sys

    from rcp.agents.launcher import _prepare_opencode_fork

    seen = []

    class Process:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def create(*command, **kwargs):
        seen.append((command, kwargs))
        return Process()

    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr("rcp.agents.launcher.asyncio.create_subprocess_exec", create)
    await _prepare_opencode_fork(
        source_session_id="source",
        source_cwd=str(tmp_path),
        cwd=tmp_path,
        cut="cut",
        binary="/outside/opencode",
        environment={"TOKEN": "test"},
        control=None,
    )
    command, kwargs = seen[0]
    assert command[:2] == (
        (sys.executable, "_opencode-session-fork") if frozen else (sys.executable, "-m")
    )
    assert kwargs["start_new_session"] is True
    assert kwargs["env"] == {"TOKEN": "test"}


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_opencode_preparation_stop_owns_server_group(tmp_path, monkeypatch, cancel):
    import asyncio
    import os
    import sys

    from rcp.agents import AgentProcessControl
    from rcp.agents.launcher import _prepare_opencode_fork
    from tests.helpers import wait_until

    binary = tmp_path / "waiting-opencode"
    pid = tmp_path / "pid"
    binary.write_text(f"""#!{sys.executable}
import os, time
from pathlib import Path
Path({str(pid)!r}).write_text(str(os.getpid()))
time.sleep(30)
""")
    binary.chmod(0o700)
    monkeypatch.setattr("rcp.agents.launcher.PROVIDER_CREDENTIAL_STARTUP_MIN_HOLD_SECONDS", 0)
    control = AgentProcessControl()
    task = asyncio.create_task(
        _prepare_opencode_fork(
            source_session_id="source",
            source_cwd=str(tmp_path),
            cwd=tmp_path,
            cut="cut",
            binary=str(binary),
            environment=dict(os.environ),
            control=control,
        )
    )
    await asyncio.to_thread(
        wait_until, lambda: (pid.exists() and pid.read_text()) or task.done(), timeout=30
    )
    if task.done():
        await task
    assert pid.read_text()
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        control.request_pause()
        await asyncio.wait_for(task, 10)

    def exited():
        try:
            os.kill(int(pid.read_text()), 0)
        except ProcessLookupError:
            return True
        return False

    await asyncio.to_thread(wait_until, exited)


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
    import os
    import sys
    from types import SimpleNamespace

    from rcp.agents import AgentLauncher, AgentProcessControl
    from rcp.background import BackgroundAgentTasks
    from rcp.machine_cards import BACKEND_MACHINE_ID
    from tests.helpers import async_wait_until
    from tests.lifecycles.agent_task import admitted_launch_task, done_stream, seeded_store

    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    server_pid = tmp_path / "server-pid"
    prompt_marker = tmp_path / "prompt-delivered"
    executable = tmp_path / "fake-opencode"
    executable.write_text(f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
if sys.argv[1] == "serve":
    written = Path({str(server_pid) + ".tmp"!r})
    written.write_text(str(os.getpid()))
    written.rename({str(server_pid)!r})
    time.sleep(60)
else:
    Path({str(prompt_marker)!r}).write_text(sys.stdin.read())
""")
    executable.chmod(0o700)
    launcher = AgentLauncher()
    monkeypatch.setattr(
        launcher,
        "readiness",
        lambda *_args, **_kwargs: SimpleNamespace(
            installed=True, authenticated=True, binary_path=str(executable), version="1.18.30"
        ),
    )
    control = AgentProcessControl()
    events = []

    async def run():
        async for event in launcher.stream(
            "opencode",
            "This prompt must not be delivered",
            cwd=target,
            fork_session_id="source-session",
            fork_cut_point="cut",
            fork_source_cwd=str(source),
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            control=control,
        ):
            events.append(event)

    task = asyncio.create_task(run())
    try:
        await async_wait_until(lambda: server_pid.exists() or task.done(), timeout=30)
        if task.done():
            await task
        assert server_pid.exists(), [(event.event, event.text) for event in events]
        if shutdown:
            store = seeded_store(tmp_path / "shutdown")
            record = admitted_launch_task(store, operation_id="fork-preparation")
            store.mark_agent_task_running(record.operation_id)
            engine = BackgroundAgentTasks(store, done_stream)
            engine._controls[record.operation_id] = control
            await asyncio.to_thread(engine.shutdown)
        else:
            control.request_pause()
        await asyncio.wait_for(task, 10)
        assert events[-1].event == "paused"

        def server_exited():
            try:
                os.kill(int(server_pid.read_text()), 0)
            except ProcessLookupError:
                return True
            return False

        await async_wait_until(server_exited)
        assert not prompt_marker.exists()
        assert not any(event.event in {"runtime", "session", "answer"} for event in events)
    finally:
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
