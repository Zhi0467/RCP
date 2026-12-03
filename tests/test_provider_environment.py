"""Every RCP-started Claude process runs on the stored setup token, and nothing else."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

import rcp
from rcp.agents import AgentLauncher
from rcp.agents.provider_accounts import ProviderAccounts
from rcp.agents.provider_environment import ProviderCredentialStore
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.provider_skills import ProviderSkillInventoryManager
from rcp.providers.claude.auth import ClaudeAuthentication
from rcp.storage import AppStore
from rcp.storage.models import MACHINE_LOGIN_ID

CLAUDE = ClaudeAuthentication()
CLAUDE_TOKEN_VARIABLE = CLAUDE.token_variable
CLAUDE_CONFLICTING_VARIABLES = CLAUDE.conflicting_variables
CLAUDE_EXPORTS = (
    "export CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1; export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1"
)

TOKEN = "sk-ant-oat01-test-token-value"


def _fake_claude(tmp_path: Path) -> Path:
    """A `claude` that records the environment of every start and answers each probe."""

    binary = tmp_path / "claude"
    log = tmp_path / "starts.jsonl"
    version_file = tmp_path / "version.txt"
    version_file.write_text("2.1.270 (Claude Code)\n")
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "watched = ['CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN']\n"
        "record = {'argv': args, 'env': {k: os.environ[k] for k in watched if k in os.environ}}\n"
        f"with pathlib.Path({str(log)!r}).open('a') as f: f.write(json.dumps(record) + '\\n')\n"
        "if args == ['--version']:\n"
        f"    print(pathlib.Path({str(version_file)!r}).read_text().strip())\n"
        "elif args == ['auth', 'status']:\n"
        "    print(json.dumps({'loggedIn': True}))\n"
        "elif args == ['--help']:\n"
        "    print('usage')\n"
        "elif '/context' in args:\n"
        "    print(json.dumps({'type': 'system', 'subtype': 'init', 'skills': ['review']}))\n"
        "elif 'Reply with OK only.' in args:\n"
        "    print('OK')\n"
        "elif '--no-session-persistence' in args:\n"
        "    assert sys.stdin.read() == ''\n"
        "else:\n"
        "    command = json.loads(sys.stdin.readline())\n"
        "    print(json.dumps({'type': 'result', 'result': 'Discuss works',"
        " 'user_message_uuids': [command['uuid']]}), flush=True)\n"
    )
    binary.chmod(0o755)
    return binary


def _starts(tmp_path: Path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "starts.jsonl").read_text().splitlines()]


def _assert_token_only(starts: list[dict]) -> None:
    assert starts, "the fake provider never started"
    for start in starts:
        assert start["env"].get(CLAUDE_TOKEN_VARIABLE) == TOKEN, start["argv"]
        for name in CLAUDE_CONFLICTING_VARIABLES:
            assert name not in start["env"], start["argv"]


@pytest.fixture
def credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProviderCredentialStore:
    for name in CLAUDE_CONFLICTING_VARIABLES:
        monkeypatch.setenv(name, "a-member-shell-value")
    store = ProviderCredentialStore(tmp_path / "providers")
    store.store_token(
        "claude",
        BACKEND_MACHINE_ID,
        TOKEN,
        member_id="member",
        now="2026-09-14T10:00:00+00:00",
        login_id=MACHINE_LOGIN_ID,
    )
    return store


def test_token_is_stored_privately_and_the_record_is_secret_free(
    credentials: ProviderCredentialStore,
) -> None:
    path = credentials.token_path("claude", BACKEND_MACHINE_ID, login_id=MACHINE_LOGIN_ID)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert credentials.token("claude", BACKEND_MACHINE_ID, login_id=MACHINE_LOGIN_ID) == TOKEN
    record = credentials.token_record("claude", BACKEND_MACHINE_ID, login_id=MACHINE_LOGIN_ID)
    assert record is not None and record.pasted_by == "member" and record.verified_at is None
    assert TOKEN not in (path.parent / "setup-token.json").read_text()
    with pytest.raises(ValueError):
        CLAUDE.validate_token("two words")
    with pytest.raises(ValueError):
        CLAUDE.validate_token("x" * 5000)


def test_local_environment_carries_the_token_and_drops_conflicting_variables(
    credentials: ProviderCredentialStore,
) -> None:
    environment = AgentLauncher(credentials=credentials).process_environment(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID)
    )
    assert environment.local_env is not None
    assert environment.local_env[CLAUDE_TOKEN_VARIABLE] == TOKEN
    assert environment.local_env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert environment.local_env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert not set(CLAUDE_CONFLICTING_VARIABLES) & set(environment.local_env)
    assert environment.remote_prefix is None
    assert (
        AgentLauncher(credentials=credentials)
        .process_environment(LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID))
        .local_env
        is None
    )

    credentials.delete_token("claude", BACKEND_MACHINE_ID, login_id=MACHINE_LOGIN_ID)
    without = (
        AgentLauncher(credentials=credentials)
        .process_environment(LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID))
        .local_env
    )
    assert without is not None
    assert CLAUDE_TOKEN_VARIABLE not in without
    assert not set(CLAUDE_CONFLICTING_VARIABLES) & set(without)


def test_local_environment_drops_a_hosting_claude_session(
    credentials: ProviderCredentialStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_SOCKET", "/tmp/host-session.sock")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")

    environment = AgentLauncher(credentials=credentials).process_environment(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID)
    )

    assert environment.local_env is not None
    assert "CLAUDE_CODE_MESSAGING_SOCKET" not in environment.local_env
    assert "CLAUDE_CODE_ENTRYPOINT" not in environment.local_env
    assert environment.local_env["CLAUDE_CODE_USE_BEDROCK"] == "1"


def _card_launcher(credentials: ProviderCredentialStore, host: str) -> tuple[AgentLauncher, str]:
    store = AppStore(credentials.root.parent / "rcp.sqlite3")
    machine_id = store.create_space_machine(name=host, host=host, os_account="").machine_id
    return AgentLauncher(accounts=ProviderAccounts(store, credentials)), machine_id


def test_remote_prefix_reads_the_account_file_and_never_carries_the_token(
    credentials: ProviderCredentialStore,
) -> None:
    launcher, machine_id = _card_launcher(credentials, "gpu.example")
    assert (
        launcher.process_environment(LoginKey("claude", machine_id, MACHINE_LOGIN_ID)).remote_prefix
        == CLAUDE_EXPORTS
    )
    credentials.store_token(
        "claude", machine_id, TOKEN, member_id="member", now="now", login_id=MACHINE_LOGIN_ID
    )
    prefix = launcher.process_environment(
        LoginKey("claude", machine_id, MACHINE_LOGIN_ID)
    ).remote_prefix
    assert prefix == CLAUDE.remote_token_prefix() + "; " + CLAUDE_EXPORTS
    assert TOKEN not in prefix
    assert "unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN" in prefix
    assert (
        'export CLAUDE_CODE_OAUTH_TOKEN="$(cat "$HOME"/.config/rcp/claude-setup-token)"' in prefix
    )
    placement = CLAUDE.remote_token_placement_command()
    assert placement.startswith("umask 077 && mkdir -p ")
    assert 'cat > "$HOME"/.config/rcp/claude-setup-token.tmp' in placement
    assert (
        'mv -f "$HOME"/.config/rcp/claude-setup-token.tmp "$HOME"/.config/rcp/claude-setup-token'
        in placement
    )
    assert TOKEN not in placement


@pytest.mark.asyncio
async def test_every_local_claude_start_receives_the_stored_token(
    tmp_path: Path, credentials: ProviderCredentialStore
) -> None:
    """The turn is the stream-json start that is neither the Work probe (`--no-session-
    persistence`) nor the skill probe.
    """
    binary = _fake_claude(tmp_path)
    store = AppStore(tmp_path / "app.sqlite3")
    launcher = AgentLauncher(credentials=credentials, readiness_snapshots=store)

    readiness = launcher.readiness(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), binary=str(binary)
    )
    assert readiness.authenticated and readiness.work_like_available

    skills = ProviderSkillInventoryManager(
        store,
        credential_gate=launcher.credential_gate,
        process_environment=launcher.process_environment,
    )
    skills.mark_refreshing("claude", BACKEND_MACHINE_ID, str(binary))
    inventory = skills.refresh("claude", BACKEND_MACHINE_ID, str(binary), readiness)
    assert [skill.name for skill in inventory.skills] == ["review"]

    events = [
        event
        async for event in launcher.stream(
            "claude",
            "Discuss",
            binary=str(binary),
            cwd=tmp_path,
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
        )
    ]
    assert [event.text for event in events if event.event == "answer"] == ["Discuss works"]

    starts = _starts(tmp_path)
    argvs = [start["argv"] for start in starts]
    assert ["--version"] in argvs and ["auth", "status"] in argvs
    assert any("/context" in argv for argv in argvs), "the skill probe never ran"
    assert any(
        "--input-format" in argv
        and "--no-session-persistence" not in argv
        and "/context" not in argv
        for argv in argvs
    ), "the turn never ran"
    _assert_token_only(starts)


def test_readiness_reuses_the_stored_answer_until_the_version_changes(
    tmp_path: Path, credentials: ProviderCredentialStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _fake_claude(tmp_path)
    store = AppStore(tmp_path / "app.sqlite3")
    first = AgentLauncher(credentials=credentials, readiness_snapshots=store).readiness(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), binary=str(binary)
    )
    probed = [start["argv"] for start in _starts(tmp_path)]
    assert ["auth", "status"] in probed
    (tmp_path / "starts.jsonl").unlink()

    fresh = AgentLauncher(credentials=credentials, readiness_snapshots=store)
    reused = fresh.readiness(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), binary=str(binary)
    )
    assert reused == first
    assert [start["argv"] for start in _starts(tmp_path)] == [["--version"]]
    (tmp_path / "starts.jsonl").unlink()

    fresh.readiness(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), binary=str(binary), refresh=True
    )
    assert ["auth", "status"] in [start["argv"] for start in _starts(tmp_path)]
    (tmp_path / "starts.jsonl").unlink()

    (tmp_path / "version.txt").write_text("2.1.271 (Claude Code)\n")
    upgraded = AgentLauncher(credentials=credentials, readiness_snapshots=store).readiness(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), binary=str(binary)
    )
    assert upgraded.version == "2.1.271 (Claude Code)"
    assert ["auth", "status"] in [start["argv"] for start in _starts(tmp_path)]
    snapshot = store.provider_readiness_snapshot(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), str(binary)
    )
    assert snapshot is not None and snapshot.version.startswith("2.1.271 (Claude Code)")
    assert TOKEN not in snapshot.readiness_json
    (tmp_path / "starts.jsonl").unlink()

    monkeypatch.setattr(rcp, "__version__", "99.0.0")
    AgentLauncher(credentials=credentials, readiness_snapshots=store).readiness(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), binary=str(binary)
    )
    assert ["auth", "status"] in [start["argv"] for start in _starts(tmp_path)]


@pytest.mark.asyncio
async def test_before_start_runs_once_under_the_credential_gate(
    tmp_path: Path, credentials: ProviderCredentialStore
) -> None:
    """The login generation a turn runs under is read while nothing can change it."""

    binary = _fake_claude(tmp_path)
    launcher = AgentLauncher(credentials=credentials)
    lock = launcher.credential_gate._lock_for(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID)
    )
    observed: list[bool] = []

    async def before_start() -> None:
        observed.append(not lock.acquire(False))

    events = [
        event
        async for event in launcher.stream(
            "claude",
            "Discuss",
            binary=str(binary),
            cwd=tmp_path,
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            before_start=before_start,
        )
    ]
    assert [event.text for event in events if event.event == "answer"] == ["Discuss works"]
    assert observed == [True], "before_start did not run exactly once inside the hold"


def test_account_paths_do_not_collide_and_deletion_is_isolated(tmp_path: Path) -> None:
    credentials = ProviderCredentialStore(tmp_path / "providers")
    machines = [BACKEND_MACHINE_ID, "local", "account-host", "account_host"]
    for index, machine_id in enumerate(machines):
        credentials.store_token(
            "claude",
            machine_id,
            f"token-{index}",
            member_id="member",
            now="now",
            login_id=MACHINE_LOGIN_ID,
        )
    assert len(
        {credentials.token_path("claude", m, login_id=MACHINE_LOGIN_ID) for m in machines}
    ) == len(machines)
    credentials.delete_token("claude", "account-host", login_id=MACHINE_LOGIN_ID)
    for index, machine_id in enumerate(machines):
        assert credentials.token("claude", machine_id, login_id=MACHINE_LOGIN_ID) == (
            None if machine_id == "account-host" else f"token-{index}"
        )
    for invalid in ("", "account/host", ".."):
        with pytest.raises(ValueError):
            credentials.token_path("claude", invalid, login_id=MACHINE_LOGIN_ID)


def test_remote_environment_refuses_missing_token_instead_of_inheriting_one(tmp_path: Path) -> None:
    import os
    import subprocess

    from rcp.providers import profile_for

    missing = tmp_path / "missing-token"
    prefix = CLAUDE.remote_token_prefix(str(missing))
    result = subprocess.run(
        ["sh", "-c", prefix + "; printf 'provider-started'"],
        env={**os.environ, CLAUDE_TOKEN_VARIABLE: "inherited-token"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0 and "provider-started" not in result.stdout
    assert profile_for("claude").credential_failure(result.stderr)
    assert "inherited-token" not in result.stderr


@pytest.mark.parametrize("remote", [False, True])
def test_member_git_default_reaches_launch_and_repository_config_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote: bool
) -> None:
    import os
    import shlex
    import shutil
    import subprocess

    from rcp.agents.provider_environment import ProviderProcessEnvironment
    from rcp.git_identity import GitIdentity

    monkeypatch.chdir(tmp_path)
    real_git = shutil.which("git")
    assert real_git is not None
    binary = tmp_path / "git"
    log = tmp_path / "git-environment"
    binary.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        f"if sys.argv[1:] != ['--version']: open({str(log)!r}, 'w').write("
        "os.environ['GIT_CONFIG_SYSTEM'])\n"
        f"os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])\n"
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    name = 'Member "quoted" \\ Name'
    environment = ProviderProcessEnvironment().with_git_identity(
        GitIdentity("member", name), data_dir=tmp_path / "data", remote=remote
    )
    query = "git config --get user.name"
    if remote:
        prefix = environment.remote_prefix
        assert prefix is not None
        result = subprocess.run(
            ["sh", "-c", prefix + "; " + query], capture_output=True, text=True, check=True
        )
    else:
        result = subprocess.run(
            shlex.split(query),
            env=environment.local_env,
            capture_output=True,
            text=True,
            check=True,
        )
    assert result.stdout.strip() == name
    identity_path = Path(log.read_text())
    repository = tmp_path / "repository"
    git_dir = repository / ".git"
    (git_dir / "objects").mkdir(parents=True)
    (git_dir / "refs").mkdir()
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n")
    (git_dir / "config").write_text('[user]\nname = "Repository owner"\n')
    result = subprocess.run(
        [real_git, "-C", str(repository), "config", "--get", "user.name"],
        env={**os.environ, "GIT_CONFIG_SYSTEM": str(identity_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "Repository owner"
    assert "member@members.rcp.invalid" in identity_path.read_text()
    binary.write_text("#!/bin/sh\nprintf 'git version 2.31.0\\n'\n")
    if remote:
        result = subprocess.run(
            ["sh", "-c", prefix + "; printf provider-started"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0 and "provider-started" not in result.stdout
        assert "Git 2.32 or newer" in result.stderr
    else:
        with pytest.raises(ValueError, match="Git 2.32 or newer"):
            ProviderProcessEnvironment().with_git_identity(
                GitIdentity("member", name), data_dir=tmp_path / "data"
            )
    from rcp.git_identity import write_git_identity

    with pytest.raises(ValueError, match="Git 2.32 or newer"):
        write_git_identity(tmp_path / "data", GitIdentity("member", name), git_path=str(tmp_path))

    with pytest.raises(ValueError, match="newlines"):
        write_git_identity(tmp_path / "data", GitIdentity("member", "bad\nname"))


def test_claude_without_managed_credentials_still_runs_foreground(tmp_path: Path) -> None:
    launcher = AgentLauncher()
    assert (
        launcher.process_environment(
            LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID)
        ).local_env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"]
        == "1"
    )
    store = AppStore(tmp_path / "rcp.sqlite3")
    remote = store.create_space_machine(name="remote", host="remote", os_account="").machine_id
    assert (
        AgentLauncher(accounts=ProviderAccounts.for_store(store))
        .process_environment(LoginKey("claude", remote, MACHINE_LOGIN_ID))
        .remote_prefix
        == CLAUDE_EXPORTS
    )


@pytest.mark.parametrize("host", ["", "remote-host"])
def test_added_claude_token_isolated_from_machine(
    credentials: ProviderCredentialStore, host: str
) -> None:
    from uuid import uuid4

    login_id = str(uuid4())
    machine_id = "remote-card" if host else BACKEND_MACHINE_ID
    CLAUDE.save_token(
        credentials,
        machine_id,
        login_id,
        "added-token",
        member_id="member",
        now="2026-09-14T10:00:00+00:00",
    )
    environment = CLAUDE.process_environment(credentials, machine_id, login_id, host=host)
    assert credentials.token("claude", machine_id, login_id) == "added-token"
    assert credentials.token("claude", BACKEND_MACHINE_ID, login_id=MACHINE_LOGIN_ID) == TOKEN
    if host:
        assert f"logins/{login_id}/claude-setup-token" in (environment.remote_prefix or "")
        assert "added-token" not in (environment.remote_prefix or "")
    else:
        assert environment.local_env is not None
        assert environment.local_env[CLAUDE_TOKEN_VARIABLE] == "added-token"


def _fake_agy(tmp_path: Path) -> Path:
    binary = tmp_path / "agy"
    log = tmp_path / "starts.jsonl"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, shutil, sys\n"
        "args = sys.argv[1:]\n"
        "names = ['open', 'xdg-open', 'sensible-browser']\n"
        "shims = {name: shutil.which(name) for name in names}\n"
        "shims['BROWSER'] = os.environ.get('BROWSER')\n"
        "record = {'argv': args, 'shims': shims, 'scripts': [pathlib.Path(p).read_text() if p else None for p in shims.values()]}\n"
        f"with pathlib.Path({str(log)!r}).open('a') as f: f.write(json.dumps(record) + '\\n')\n"
        "if args == ['--version']:\n"
        "    print('1.5.8')\n"
        "elif args == ['models']:\n"
        "    print('gemini-test\\tGemini test')\n"
        "elif '/skills' in args:\n"
        "    print(json.dumps({'command': {'data': {'skills': [{'name': 'review',"
        " 'description': '', 'path': '/work/review', 'model_invocable': True}]}}}))\n"
        "elif '/usage' in args:\n"
        "    print(json.dumps({'status': 'SUCCESS'}))\n"
        "else:\n"
        "    print(json.dumps({'event': 'init', 'conversation_id': 'fake-session'}), flush=True)\n"
        "    for line in sys.stdin:\n"
        "        assert json.loads(line)['event'] == 'user'\n"
        "        print(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS',"
        " 'response': 'Discuss works'}}), flush=True)\n"
    )
    binary.chmod(0o755)
    return binary


@pytest.mark.asyncio
async def test_every_local_agy_start_receives_browser_shims(tmp_path, monkeypatch):
    from rcp.providers import profile_for

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    binary = _fake_agy(tmp_path)
    store = AppStore(tmp_path / "app.sqlite3")
    launcher = AgentLauncher(readiness_snapshots=store)
    login = LoginKey("agy", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID)
    readiness = launcher.readiness(login, binary=str(binary))
    assert readiness.authenticated and readiness.work_like_available, readiness.reason
    skills = ProviderSkillInventoryManager(
        store,
        credential_gate=launcher.credential_gate,
        process_environment=launcher.process_environment,
    )
    skills.mark_refreshing("agy", BACKEND_MACHINE_ID, str(binary))
    inventory = skills.refresh("agy", BACKEND_MACHINE_ID, str(binary), readiness)
    assert [skill.name for skill in inventory.skills] == ["review"]
    profile = profile_for("agy")
    usage = launcher._probe(
        "",
        profile.login_probe_command(str(binary)),
        environment=launcher.process_environment(login),
    )
    assert profile.authentication.verification_succeeded(usage)
    events = [
        event
        async for event in launcher.stream(
            "agy",
            "Discuss",
            binary=str(binary),
            cwd=tmp_path,
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
        )
    ]
    assert [event.text for event in events if event.event == "answer"] == ["Discuss works"]
    starts = _starts(tmp_path)
    argvs = [start["argv"] for start in starts]
    assert ["--version"] in argvs and ["models"] in argvs
    assert any("/skills" in argv for argv in argvs)
    assert any("/usage" in argv for argv in argvs)
    assert sum("--input-format" in argv for argv in argvs) >= 2
    for start in starts:
        assert not any(argument.startswith("--rcp-agy-") for argument in start["argv"])
        paths = start["shims"]
        assert all(paths.values()), start["argv"]
        assert len({str(Path(path).parent) for path in paths.values()}) == 1
        assert all(script.strip() == "#!/bin/sh\nexit 1" for script in start["scripts"])


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", [False, True])
async def test_agy_wrapper_is_inside_broker_and_remote_supervisor(tmp_path, monkeypatch, remote):
    from rcp.agents import ProviderReadiness
    from rcp.agents.invocation_broker import ProviderInvocationGate
    from rcp.providers import profile_for

    class CapturedStart(Exception):
        pass

    monkeypatch.setenv("HOME", str(tmp_path))
    binary = str(tmp_path / "fake-agy")
    broker = str(tmp_path / "broker.py")
    supervisor = str(tmp_path / "supervisor.py")
    host = "fake-host" if remote else ""
    launcher = AgentLauncher()
    monkeypatch.setattr(launcher, "machine_host", lambda _: host)
    monkeypatch.setattr(
        launcher,
        "readiness",
        lambda *_args, **_kwargs: ProviderReadiness(
            provider="agy",
            installed=True,
            authenticated=True,
            version="1.5.8",
            binary_path=binary,
            path_state="resolved",
        ),
    )
    captured = []

    async def capture_local(*command, **_kwargs):
        captured.extend(command)
        raise CapturedStart

    def capture_remote(command, **_kwargs):
        captured.extend(command)
        raise CapturedStart

    monkeypatch.setattr("asyncio.create_subprocess_exec", capture_local)
    monkeypatch.setattr(launcher, "_remote_login_command", capture_remote)
    gate = ProviderInvocationGate(
        mailbox_id="test",
        broker_path=broker,
        socket_path=str(tmp_path / "broker.sock"),
        workspace=str(tmp_path),
        response_timeout_seconds=1,
        _token="test",
    )
    with pytest.raises(CapturedStart):
        async for _event in launcher.stream(
            "agy",
            "test",
            binary=binary,
            cwd=tmp_path,
            machine_id=BACKEND_MACHINE_ID,
            host=host,
            capability="discuss",
            invocation_gate=gate,
            supervise_remote=remote,
            supervisor_path=supervisor if remote else None,
            remote_pid_file=str(tmp_path / "provider.pid") if remote else None,
        ):
            pass
    prefix = list(profile_for("agy").authentication.unmanaged_environment(host).command_prefix)
    provider_index = captured.index(binary)
    assert captured[provider_index - len(prefix) : provider_index] == prefix
    assert captured.count(binary) == 1
    assert sum(argument in {"_agy-run", "--agy-run"} for argument in captured) == 1
    assert captured.index(broker) < provider_index - len(prefix)
    if remote:
        assert captured.index(supervisor) < captured.index(broker)


@pytest.mark.parametrize("remote", [False, True])
def test_agy_probe_commands_compose_one_process_wrapper(tmp_path, monkeypatch, remote):
    import subprocess

    from rcp.providers import profile_for

    profile = profile_for("agy")
    binary = str(tmp_path / "fake-agy")
    host = "fake-host" if remote else ""
    environment = profile.authentication.unmanaged_environment(host)
    captured = []

    def capture(command, **_kwargs):
        captured.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    def capture_remote(command, **_kwargs):
        captured.append(list(command))
        return "fake-remote-command"

    monkeypatch.setattr("subprocess.run", capture)
    monkeypatch.setattr(AgentLauncher, "_remote_login_command", staticmethod(capture_remote))
    commands = [
        [binary, "--version"],
        profile.auth_command(binary),
        profile.catalog_command(binary),
        profile.skill_probe(binary).command,
        profile.login_probe_command(binary),
        profile.work_like_probe_command(binary),
    ]
    for command in commands:
        captured.clear()
        AgentLauncher._probe(host, command, environment=environment)
        composed = captured[0]
        assert command[0] == binary
        assert composed == [*environment.command_prefix, *command]
        assert composed.count(binary) == 1
        assert sum(argument in {"_agy-run", "--agy-run"} for argument in composed) == 1


@pytest.mark.parametrize("remote", [False, True])
def test_agy_skill_inventory_composes_one_process_wrapper(tmp_path, monkeypatch, remote):
    import subprocess

    from rcp.providers import profile_for

    profile = profile_for("agy")
    host = "fake-host" if remote else ""
    binary = str(tmp_path / "fake-agy")
    store = AppStore(tmp_path / "skills.sqlite3")
    machine_id = (
        store.create_space_machine(name="fake", host=host, os_account="").machine_id
        if remote
        else BACKEND_MACHINE_ID
    )
    environment = profile.authentication.unmanaged_environment(host)
    inventory = ProviderSkillInventoryManager(store, process_environment=lambda _: environment)
    captured = []

    def capture_remote(command, **_kwargs):
        captured.append(list(command))
        return "fake-remote-command"

    def capture_group(command, **_kwargs):
        if not remote:
            captured.append(list(command))
        return subprocess.CompletedProcess(command, 0, "{}", "")

    monkeypatch.setattr(AgentLauncher, "_remote_login_command", staticmethod(capture_remote))
    monkeypatch.setattr("rcp.provider_skills._run_process_group", capture_group)
    inventory._run_probe(machine_id, profile.skill_probe(binary), provider="agy")
    (command,) = captured
    prefix = list(environment.command_prefix)
    provider_index = command.index(binary)
    assert command[provider_index - len(prefix) : provider_index] == prefix
    assert command.count(binary) == 1
    assert sum(argument in {"_agy-run", "--agy-run"} for argument in command) == 1
