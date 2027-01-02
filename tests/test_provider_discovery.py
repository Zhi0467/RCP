from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from rcp.agents import AgentLauncher
from rcp.agents.provider_accounts import ProviderAccounts
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.providers import profile_for
from rcp.storage import AppStore
from rcp.storage.models import MACHINE_LOGIN_ID
from rcp.transport import provider_discovery
from rcp.transport.state import _remote_script

pytestmark = pytest.mark.real_provider_discovery


@pytest.fixture
def account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "execution account"
    home.mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    monkeypatch.setenv("HOME", str(tmp_path / "wrong-home"))
    monkeypatch.setattr(
        provider_discovery.pwd, "getpwuid", lambda _: SimpleNamespace(pw_dir=str(home))
    )
    monkeypatch.setattr(type(profile_for("claude")), "install_paths", (".native/bin/claude",))
    return home


def executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"#!{sys.executable}\nimport sys\nif sys.argv[1:] == ['--version']: print('1.18.33')\n"
    )
    path.chmod(0o755)
    return path


def discover() -> str | None:
    return provider_discovery.discover_provider("claude", profile_for("claude").install_paths)


def isolated_script(account: Path, source: str, *arguments: str) -> list[str]:
    """Run shipped discovery under a fake OS account, so no human home is searched."""
    prelude = (
        "import pwd, types; "
        f"pwd.getpwuid = lambda _: types.SimpleNamespace(pw_dir={str(account)!r}); "
        f"exec(compile({source!r}, '<remote>', 'exec'))"
    )
    return [sys.executable, "-c", prelude, *arguments]


@pytest.mark.parametrize("host", ["", "execution.example"])
def test_native_install_is_found_without_path_or_symlink(
    account: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """Only the SSH transport and OS account database are replaced, so no human account
    is touched.
    """
    binary = executable(account / ".native/bin/claude")
    if host:

        def probe(_host: str, command: list[str], **_kwargs):
            if command[:2] == ["python3", "-c"]:
                command = isolated_script(account, command[2], *command[3:])
            return subprocess.run(command, capture_output=True, text=True, check=False)

        monkeypatch.setattr(AgentLauncher, "_probe", staticmethod(probe))
    store = AppStore(tmp_path / "rcp.sqlite3")
    machine_id = (
        store.create_space_machine(name=host, host=host, os_account="").machine_id
        if host
        else BACKEND_MACHINE_ID
    )
    readiness = AgentLauncher(accounts=ProviderAccounts.for_store(store)).readiness(
        LoginKey("claude", machine_id, MACHINE_LOGIN_ID)
    )
    assert readiness.installed
    assert readiness.binary_path == str(binary)
    assert readiness.version == "1.18.33"


def test_discovery_precedence_and_stable_symlink(
    account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    native = executable(account / ".native/bin/claude")
    local = account / ".local/bin/claude"
    local.parent.mkdir(parents=True)
    local.symlink_to(native)
    assert discover() == str(local)
    path_binary = executable(account / "path-bin/claude")
    monkeypatch.setenv("PATH", str(path_binary.parent))
    assert discover() == str(path_binary)
    path_binary.unlink()
    assert discover() == str(local)
    local.unlink()
    assert discover() == str(native)


@pytest.mark.parametrize("kind", ["missing", "directory", "nonexecutable", "dangling"])
def test_invalid_native_install_is_not_discovered(account: Path, kind: str) -> None:
    candidate = account / ".native/bin/claude"
    candidate.parent.mkdir(parents=True)
    if kind == "directory":
        candidate.mkdir()
    elif kind == "nonexecutable":
        candidate.write_text("not executable")
        candidate.chmod(0o644)
    elif kind == "dangling":
        candidate.symlink_to(account / "missing")
    assert discover() is None


def test_invalid_configured_path_does_not_fall_back(account: Path) -> None:
    executable(account / ".native/bin/claude")
    configured = str(account / "missing-configured-claude")
    readiness = AgentLauncher().readiness(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), binary=configured
    )
    assert not readiness.installed
    assert readiness.binary_path == configured
    assert readiness.path_state == "missing"


def test_shipped_discovery_uses_path_in_a_real_subprocess(
    account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = executable(account / "path-bin/claude")
    monkeypatch.setenv("PATH", str(binary.parent))
    result = subprocess.run(
        isolated_script(account, _remote_script("provider_discovery.py"), "claude"),
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == str(binary)
