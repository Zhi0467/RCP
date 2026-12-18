from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from rcp.agents.provider_environment import ProviderCredentialStore
from rcp.providers.agy.auth import AgyAuthentication
from rcp.providers.agy.remote import agy_run


class Executed(Exception):
    pass


@pytest.fixture
def execution(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(workspace)
    captured = {}

    def capture(binary, argv, environment):
        captured.update(
            binary=binary, argv=list(argv), environment=dict(environment), cwd=Path.cwd()
        )
        raise Executed

    monkeypatch.setattr(os, "execvpe", capture)
    return home, workspace, captured


def arguments(*private: str):
    policy = {"permissions": {"allow": ["read_file(*)"], "ask": [], "deny": []}}
    return [
        "/fake/agy",
        "--rcp-agy-tools",
        '["view_file"]',
        *private,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--agent",
        "rcp-preliminary",
        "--settings",
        json.dumps(policy),
    ]


def test_wrapper_execs_exact_binary_and_keeps_shims_stable(execution):
    home, workspace, captured = execution
    with pytest.raises(Executed):
        agy_run(["--", *arguments()])
    assert captured["binary"] == "/fake/agy"
    assert captured["argv"][0] == "/fake/agy"
    assert "--rcp-agy-tools" not in captured["argv"]
    directory = home / ".rcp" / "agy-browser-shims"
    assert directory.stat().st_mode & 0o777 == 0o700
    mtimes = {}
    for name in ("open", "xdg-open", "sensible-browser"):
        path = directory / name
        assert path.read_bytes() == b"#!/bin/sh\nexit 1\n"
        assert path.stat().st_mode & 0o777 == 0o700
        mtimes[name] = path.stat().st_mtime_ns
    assert captured["environment"]["BROWSER"] == str(directory / "open")
    assert captured["environment"]["PATH"].split(os.pathsep)[0] == str(directory)
    with pytest.raises(Executed):
        agy_run(["--", *arguments()])
    assert {name: (directory / name).stat().st_mtime_ns for name in mtimes} == mtimes
    argv = captured["argv"]
    agent = workspace / ".agents" / "agents" / (argv[argv.index("--agent") + 1] + ".md")
    assert agent.is_file()


def test_wrapper_denies_local_and_remote_provider_homes_without_hidden_scope(execution, tmp_path):
    home, _, captured = execution
    data = tmp_path / "data"
    with pytest.raises(Executed):
        agy_run(["--data-dir", str(data), "--", *arguments()])
    argv = captured["argv"]
    policy = json.loads(argv[argv.index("--settings") + 1])
    assert {
        f"read_file({data}/provider-homes)",
        f"read_file({home}/.rcp/provider-homes)",
        f"write_file({home}/.rcp/agy-browser-shims)",
    } <= set(policy["permissions"]["deny"])


def test_probe_uses_separate_workspace_and_strips_private_option(execution):
    _, workspace, captured = execution
    with pytest.raises(Executed):
        agy_run(["--", *arguments("--rcp-agy-probe")])
    assert captured["cwd"] != workspace
    assert "--rcp-agy-probe" not in captured["argv"]
    assert not (workspace / ".agents").exists()


@pytest.mark.parametrize("frozen", [False, True])
def test_local_wrapper_uses_rcp_runtime_and_optional_data_dir(tmp_path, monkeypatch, frozen):
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    authentication = AgyAuthentication()
    expected = [sys.executable, *([] if frozen else ["-m", "rcp"]), "_agy-run"]
    assert list(authentication.unmanaged_environment("").command_prefix) == [*expected, "--"]
    credentials = ProviderCredentialStore.for_data_dir(tmp_path / "data")
    assert list(
        authentication.process_environment(credentials, "backend", "", host="").command_prefix
    ) == [*expected, "--data-dir", str(tmp_path / "data"), "--"]
    remote = list(
        authentication.process_environment(credentials, "remote", "", host="example").command_prefix
    )
    assert remote[:2] == ["python3", "-c"]
    assert remote[-2:] == ["--agy-run", "--"]
    assert str(tmp_path) not in remote


def test_hidden_cli_dispatches_wrapper(monkeypatch):
    from rcp import __main__
    from rcp.providers.agy import remote

    captured = []
    monkeypatch.setattr(sys, "argv", ["rcp", "_agy-run", "--", "/fake/agy", "--version"])
    monkeypatch.setattr(remote, "agy_run", lambda arguments: captured.extend(arguments))
    __main__.main()
    assert captured == ["--", "/fake/agy", "--version"]


def test_local_wrapper_preserves_provider_pid(tmp_path):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    fake = tmp_path / "fake-provider"
    fake.write_text(
        '#!/usr/bin/env python3\nimport json,os\nprint(json.dumps({"pid": os.getpid(), "browser": os.environ["BROWSER"]}))\n'
    )
    fake.chmod(0o700)
    prefix = AgyAuthentication().unmanaged_environment("").command_prefix
    with subprocess.Popen(
        [*prefix, str(fake), "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "HOME": str(home)},
    ) as process:
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, stderr
        value = json.loads(stdout)
        assert value["pid"] == process.pid
        assert value["browser"] == str(home / ".rcp" / "agy-browser-shims" / "open")


def test_wrapper_honours_private_options_only_beside_the_executable():
    from rcp.providers.agy.remote import _agy_arguments

    command, tools, probe, _, _, _ = _agy_arguments(
        ["--", "agy", "--rcp-agy-tools", "[]", "--add-dir", "--rcp-agy-probe"]
    )
    assert command == ["agy", "--add-dir", "--rcp-agy-probe"]
    assert tools == () and not probe
    with pytest.raises(ValueError):
        _agy_arguments(["--", "agy", "--settings", "{}", "--settings", "{}"])


def _fake_acp(tmp_path: Path, answer: str) -> tuple[Path, Path]:
    log = tmp_path / "acp.log"
    binary = tmp_path / "agy"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "assert sys.argv[1:] == ['acp']\n"
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        f"    open({str(log)!r}, 'a').write(line)\n"
        "    if request['method'] == 'initialize':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'method': 'session/update', 'params': {}}))\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': {}}), flush=True)\n"
        "    else:\n"
        f"        print(json.dumps({{'jsonrpc': '2.0', 'id': request['id'], **{answer}}}), flush=True)\n"
    )
    binary.chmod(0o755)
    return binary, log


def _fork_requests(log: Path) -> list[dict]:
    lines = log.read_text().splitlines() if log.exists() else []
    return [
        request["params"]
        for request in map(json.loads, lines)
        if request["method"] == "session/fork"
    ]


def test_wrapper_forks_at_the_cut_once_and_resumes_the_child(execution, tmp_path):
    _, workspace, captured = execution
    binary, log = _fake_acp(tmp_path, "{'result': {'sessionId': 'child-1'}}")
    command = [str(binary), "--rcp-agy-fork", "source-1", "--rcp-agy-fork-cut", "step-3", "--x"]

    for _ in range(2):
        with pytest.raises(Executed):
            agy_run(["--", *command])
        argv = captured["argv"]
        assert argv[argv.index("--conversation") + 1] == "child-1"
        assert not {"--rcp-agy-fork", "--rcp-agy-fork-cut", "source-1"} & set(argv)

    (fork,) = _fork_requests(log)
    assert fork["sessionId"] == "source-1"
    assert fork["cwd"] == str(workspace)
    assert fork["_meta"]["jetbrains"]["air"]["fork"]["messageId"] == "step-3"


def test_wrapper_refuses_to_start_when_antigravity_does_not_fork(execution, tmp_path):
    _, _, captured = execution
    binary, log = _fake_acp(tmp_path, "{'error': {'code': -32602, 'message': 'no step 99'}}")

    with pytest.raises(SystemExit) as stopped:
        agy_run(["--", str(binary), "--rcp-agy-fork", "source-1", "--x"])

    assert stopped.value.code != 0
    assert captured == {}
    (fork,) = _fork_requests(log)
    assert "_meta" not in fork
