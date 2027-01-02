from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from rcp import provider_skills
from rcp.agents import ProviderReadiness
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.provider_skills import (
    ProviderSkillInventoryManager,
    ProviderSkillInventorySnapshot,
)
from rcp.providers import ProviderSkillProbe, profile_for
from rcp.storage import AppStore
from rcp.storage.models import MACHINE_LOGIN_ID
from tests.helpers import TASK_SETTLE_TIMEOUT, wait_until


def _ready(provider: str, binary: str, version: str = "provider 1.2.3") -> ProviderReadiness:
    return ProviderReadiness(
        provider=provider,
        installed=True,
        authenticated=True,
        version=version,
        binary_path=binary,
        path_state="resolved",
    )


def _claude_output(*names: str) -> str:
    return json.dumps(
        {
            "type": "system",
            "subtype": "init",
            "skills": list(names),
        }
    )


def test_success_replaces_inventory_and_failure_preserves_it(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = AppStore(tmp_path / "app.sqlite3")
    manager = ProviderSkillInventoryManager(store)
    outputs = [_claude_output("review", "plugin:triage")]

    def run(*_args, **_kwargs):
        return subprocess.CompletedProcess([], 0, outputs.pop(0), "")

    monkeypatch.setattr(provider_skills, "_run_process_group", run)
    manager.mark_refreshing("claude", BACKEND_MACHINE_ID, "/opt/claude")
    fresh = manager.refresh(
        "claude", BACKEND_MACHINE_ID, "/opt/claude", _ready("claude", "/opt/claude")
    )

    assert fresh.status == "fresh"
    assert [skill.name for skill in fresh.skills] == ["plugin:triage", "review"]
    assert fresh.command[0] == "/opt/claude"
    assert fresh.inventory_hash
    saved = fresh.model_copy(deep=True)

    def fail(*_args, **_kwargs):
        return subprocess.CompletedProcess([], 7, "", "probe unavailable")

    monkeypatch.setattr(provider_skills, "_run_process_group", fail)
    manager.mark_refreshing("claude", BACKEND_MACHINE_ID, "/opt/claude")
    stale = manager.refresh(
        "claude",
        BACKEND_MACHINE_ID,
        "/opt/claude",
        _ready("claude", "/opt/claude", version="provider 1.2.4"),
    )

    assert stale.status == "stale"
    assert stale.stale is True
    assert stale.diagnostic == "probe unavailable"
    assert stale.skills == saved.skills
    assert stale.provider_version == saved.provider_version
    assert stale.command == saved.command
    assert stale.inventory_hash == saved.inventory_hash
    references = manager.resolve(
        "claude", BACKEND_MACHINE_ID, "/opt/claude", ["review", "plugin:triage"]
    )
    assert [reference.name for reference in references] == ["review", "plugin:triage"]
    assert all(reference.stale for reference in references)


def test_same_executable_and_version_reuse_the_inventory_without_a_probe(
    tmp_path: Path, monkeypatch
) -> None:
    store = AppStore(tmp_path / "app.sqlite3")
    manager = ProviderSkillInventoryManager(store)
    monkeypatch.setattr(
        provider_skills,
        "_run_process_group",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0, _claude_output("review"), ""),
    )
    manager.mark_refreshing("claude", BACKEND_MACHINE_ID, "/opt/claude")
    first = manager.refresh(
        "claude", BACKEND_MACHINE_ID, "/opt/claude", _ready("claude", "/opt/claude")
    )
    assert [skill.name for skill in first.skills] == ["review"]

    def never(*_args, **_kwargs):
        raise AssertionError("the skill probe started the provider for an unchanged inventory")

    monkeypatch.setattr(provider_skills, "_run_process_group", never)
    again = ProviderSkillInventoryManager(store)
    again.mark_refreshing("claude", BACKEND_MACHINE_ID, "/opt/claude")
    reused = again.refresh(
        "claude",
        BACKEND_MACHINE_ID,
        "/opt/claude",
        _ready("claude", "/opt/claude"),
        reuse_cached=True,
    )
    assert reused.status == "fresh"
    assert reused.skills == first.skills
    assert reused.inventory_hash == first.inventory_hash
    monkeypatch.setattr(
        provider_skills,
        "_run_process_group",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0, _claude_output("new-skill"), ""),
    )
    refreshed = again.refresh(
        "claude", BACKEND_MACHINE_ID, "/opt/claude", _ready("claude", "/opt/claude")
    )
    assert [skill.name for skill in refreshed.skills] == ["new-skill"]
    assert refreshed.inventory_hash != first.inventory_hash


def test_first_failure_has_no_native_skills(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "app.sqlite3")
    gpu = store.create_space_machine(name="GPU", host="gpu.example", os_account="").machine_id
    manager = ProviderSkillInventoryManager(store)
    manager.mark_refreshing("codex", gpu, "/opt/codex")
    snapshot = manager.refresh(
        "codex",
        gpu,
        "/opt/codex",
        ProviderReadiness(
            provider="codex",
            installed=False,
            authenticated=False,
            path_state="unreachable",
            reason="gpu.example is unreachable",
        ),
    )

    assert snapshot.status == "unavailable"
    assert snapshot.skills == []
    assert snapshot.inventory_hash is None
    assert snapshot.diagnostic == "gpu.example is unreachable"


def test_concurrent_refreshes_share_owner_probe_and_readiness(
    tmp_path: Path,
    monkeypatch,
) -> None:
    manager = ProviderSkillInventoryManager(AppStore(tmp_path / "app.sqlite3"), timeout=1.0)
    manager.mark_refreshing("claude", BACKEND_MACHINE_ID, "/opt/claude")

    key = manager._key("claude", BACKEND_MACHINE_ID, "/opt/claude")
    with manager._lock:
        pending = manager._pending_refreshes[key]
        pending.deadline = 0.0

    follower_wait_started = threading.Event()
    original_wait = pending.event.wait

    def observed_wait(timeout: float | None = None) -> bool:
        follower_wait_started.set()
        return original_wait(timeout)

    monkeypatch.setattr(pending.event, "wait", observed_wait)

    first_probe_started = threading.Event()
    release_probe = threading.Event()
    probe_calls_lock = threading.Lock()
    probe_calls = 0

    def run_probe(
        _host: str,
        _probe: ProviderSkillProbe,
        *,
        provider: str = "",
    ) -> object:
        nonlocal probe_calls
        with probe_calls_lock:
            probe_calls += 1
        first_probe_started.set()
        if not release_probe.wait(timeout=TASK_SETTLE_TIMEOUT):
            raise AssertionError("test did not release the provider probe")
        return _claude_output("review")

    monkeypatch.setattr(manager, "_run_probe", run_probe)
    owner_results: list[ProviderSkillInventorySnapshot] = []
    follower_results: list[ProviderSkillInventorySnapshot] = []
    errors: list[Exception] = []

    def refresh_into(
        results: list[ProviderSkillInventorySnapshot],
        readiness: ProviderReadiness,
    ) -> None:
        try:
            results.append(manager.refresh("claude", BACKEND_MACHINE_ID, "/opt/claude", readiness))
        except Exception as exc:
            errors.append(exc)

    owner_thread = threading.Thread(
        target=refresh_into,
        args=(owner_results, _ready("claude", "/opt/claude")),
        daemon=True,
    )
    owner_thread.start()
    owner_started = first_probe_started.wait(timeout=TASK_SETTLE_TIMEOUT)
    if not owner_started:
        release_probe.set()
        owner_thread.join(timeout=TASK_SETTLE_TIMEOUT)
    assert owner_started

    with manager._lock:
        assert pending.owned is True
        assert pending.deadline > time.monotonic()

    follower_readiness = ProviderReadiness(
        provider="claude",
        installed=False,
        authenticated=False,
        path_state="missing",
        reason="the owner readiness must win",
    )
    follower_thread = threading.Thread(
        target=refresh_into,
        args=(follower_results, follower_readiness),
        daemon=True,
    )
    follower_thread.start()
    follower_waiting = follower_wait_started.wait(timeout=TASK_SETTLE_TIMEOUT)
    if not follower_waiting:
        release_probe.set()
        owner_thread.join(timeout=TASK_SETTLE_TIMEOUT)
        follower_thread.join(timeout=TASK_SETTLE_TIMEOUT)
    assert follower_waiting

    release_probe.set()
    owner_thread.join(timeout=TASK_SETTLE_TIMEOUT)
    follower_thread.join(timeout=TASK_SETTLE_TIMEOUT)

    assert not owner_thread.is_alive()
    assert not follower_thread.is_alive()
    assert errors == []
    assert probe_calls == 1
    assert len(owner_results) == 1
    assert len(follower_results) == 1
    assert owner_results[0] == follower_results[0]
    assert owner_results[0].status == "fresh"
    assert [skill.name for skill in owner_results[0].skills] == ["review"]


def test_concurrent_refresh_timeout_never_returns_refreshing(tmp_path: Path) -> None:
    manager = ProviderSkillInventoryManager(AppStore(tmp_path / "app.sqlite3"), timeout=0.0)
    manager.mark_refreshing("claude", BACKEND_MACHINE_ID, "/opt/claude")

    with manager._lock:
        pending = manager._pending_refreshes[
            manager._key("claude", BACKEND_MACHINE_ID, "/opt/claude")
        ]
        pending.owned = True
        pending.deadline = 0.0

    with pytest.raises(TimeoutError):
        manager.refresh(
            "claude", BACKEND_MACHINE_ID, "/opt/claude", _ready("claude", "/opt/claude")
        )

    assert manager.snapshot("claude", BACKEND_MACHINE_ID, "/opt/claude").status == "refreshing"


def test_codex_probe_waits_for_initialize_before_listing_skills(
    tmp_path: Path,
    monkeypatch,
) -> None:
    writes: list[dict[str, object]] = []

    class Stdin:
        def write(self, value: str) -> None:
            writes.append(json.loads(value))

        def flush(self) -> None:
            return None

        def close(self) -> None:
            return None

    class Process:
        stdin = Stdin()
        stdout = iter(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"userAgent": "codex"}}) + "\n",
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {
                            "data": [
                                {
                                    "skills": [
                                        {
                                            "name": "audit",
                                            "description": "Audit refresh_token_reused failures",
                                            "enabled": True,
                                            "scope": "user",
                                            "path": "/skills/audit/SKILL.md",
                                            "interface": {"displayName": "Graph audit"},
                                        }
                                    ]
                                }
                            ]
                        },
                    }
                )
                + "\n",
            ]
        )
        stderr = iter([])

        def poll(self):
            return None

        def terminate(self):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: Process())
    manager = ProviderSkillInventoryManager(AppStore(tmp_path / "app.sqlite3"))
    manager.mark_refreshing("codex", BACKEND_MACHINE_ID, "/opt/codex")
    snapshot = manager.refresh(
        "codex", BACKEND_MACHINE_ID, "/opt/codex", _ready("codex", "/opt/codex")
    )

    assert snapshot.status == "fresh"
    assert [skill.name for skill in snapshot.skills] == ["audit"]
    assert manager.store.provider_login_states() == []
    assert [(value.get("method"), value.get("id")) for value in writes] == [
        ("initialize", 1),
        ("initialized", None),
        ("skills/list", 2),
    ]
    assert writes[0]["params"] == {
        "clientInfo": {"name": "rcp", "version": "1"},
        "capabilities": {},
    }
    assert writes[-1]["params"] == {"cwds": ["/"], "forceReload": True}


def test_remote_probe_uses_existing_ssh_login_shell_path(
    tmp_path: Path,
    monkeypatch,
) -> None:
    captured: dict[str, object] = {}

    def run(arguments, **kwargs):
        captured["arguments"] = arguments
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(arguments, 0, _claude_output("research"), "")

    monkeypatch.setattr(provider_skills, "_run_process_group", run)
    store = AppStore(tmp_path / "app.sqlite3")
    gpu = store.create_space_machine(name="GPU", host="gpu.example", os_account="").machine_id
    manager = ProviderSkillInventoryManager(store)
    manager.mark_refreshing("claude", gpu, "/remote/claude")
    result = manager.refresh(
        "claude",
        gpu,
        "/remote/claude",
        _ready("claude", "/remote/claude"),
    )

    arguments = captured["arguments"]
    assert arguments[0] == "ssh"
    assert "gpu.example" in arguments
    assert "bash -lic" in arguments[-1]
    assert "/remote/claude" in arguments[-1]
    assert result.status == "fresh"


def test_refresh_command_is_owned_by_provider_profile() -> None:
    codex = profile_for("codex").skill_probe("/opt/codex")
    claude = profile_for("claude").skill_probe("/opt/claude")

    assert codex.command[:2] == ["/opt/codex", "app-server"]
    assert codex.protocol == "jsonrpc"
    assert [message["method"] for message in codex.messages] == [
        "initialize",
        "initialized",
        "skills/list",
    ]
    assert claude.command[0] == "/opt/claude"
    assert claude.protocol == "jsonl"
    assert "--no-session-persistence" in claude.command
    assert '{"disableAllHooks":true}' in claude.command
    work = profile_for("claude").work_like_probe_command("/opt/claude")
    assert (
        claude.command[claude.command.index("--setting-sources") + 1]
        == (work[work.index("--setting-sources") + 1])
    )


@pytest.mark.parametrize(
    "diagnostic,blocked",
    [
        ("refresh_token_reused", True),
        ("connection refused", False),
        ("unsupported configuration", False),
    ],
)
def test_skill_probe_auth_failure_is_durable(tmp_path, monkeypatch, diagnostic, blocked):
    store = AppStore(tmp_path / "app.sqlite3")
    manager = ProviderSkillInventoryManager(store)
    monkeypatch.setattr(
        profile_for("codex"),
        "skill_probe",
        lambda binary: ProviderSkillProbe(command=[binary, "skills"], protocol="jsonl"),
    )
    monkeypatch.setattr(
        provider_skills,
        "_run_process_group",
        lambda *_, **__: subprocess.CompletedProcess([], 1, "", diagnostic),
    )
    snapshot = manager.refresh(
        "codex", BACKEND_MACHINE_ID, "/test/claude", _ready("codex", "/test/claude")
    )
    assert snapshot.status == "unavailable"
    assert (
        store.provider_login_state(LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID)).state
        == "signed_out"
    ) is blocked


def test_third_provider_owns_skill_messages_over_shared_jsonrpc_transport(tmp_path, monkeypatch):
    import sys

    from rcp.providers import PROVIDERS, ProviderProfile, ProviderSkill

    class ThirdProvider(ProviderProfile):
        id = "test-provider"
        label = "Test Provider"
        runtime_choices = ()
        default_runtime = "test"

        def skill_probe(self, binary):
            program = (
                "import json, sys\n"
                "methods = []\n"
                "for line in sys.stdin:\n"
                "    message = json.loads(line)\n"
                "    methods.append(message['method'])\n"
                "    if 'id' in message:\n"
                "        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'], "
                "'result': {'name': 'third-skill', 'methods': methods}}), flush=True)\n"
            )
            return ProviderSkillProbe(
                command=[binary, "-u", "-c", program],
                protocol="jsonrpc",
                messages=(
                    {"jsonrpc": "2.0", "method": "hello", "params": {}},
                    {"jsonrpc": "2.0", "id": "catalog", "method": "inventory", "params": {}},
                ),
            )

        def parse_skills(self, payload):
            assert payload == {"name": "third-skill", "methods": ["hello", "inventory"]}
            return [ProviderSkill(name=payload["name"], label="Third skill", description="Fixture")]

    monkeypatch.setitem(PROVIDERS, ThirdProvider.id, ThirdProvider())
    manager = ProviderSkillInventoryManager(AppStore(tmp_path / "app.sqlite3"))
    snapshot = manager.refresh(
        ThirdProvider.id,
        BACKEND_MACHINE_ID,
        sys.executable,
        _ready(ThirdProvider.id, sys.executable),
    )
    assert snapshot.status == "fresh", snapshot.diagnostic
    assert [skill.name for skill in snapshot.skills] == ["third-skill"]


@pytest.mark.parametrize(
    "provider, success, error",
    [
        (
            "codex",
            {"jsonrpc": "2.0", "id": 1, "result": {"description": "refresh_token_reused"}},
            {"jsonrpc": "2.0", "id": 1, "error": {"message": "refresh_token_reused"}},
        ),
        (
            "claude",
            {"type": "system", "subtype": "init", "skills": ["RCP managed credential is missing"]},
            {"type": "result", "is_error": True, "result": "RCP managed credential is missing"},
        ),
    ],
)
def test_probe_evidence_distinguishes_success_data_from_error_envelopes(provider, success, error):
    profile = profile_for(provider)
    for returncode in (0, 1):
        evidence = profile.probe_failure_evidence(
            subprocess.CompletedProcess([], returncode, json.dumps(success), "")
        )
        assert not profile.credential_failure(evidence)
    evidence = profile.probe_failure_evidence(
        subprocess.CompletedProcess([], 0, json.dumps(error), "")
    )
    assert profile.credential_failure(evidence)


def test_claude_inventory_preserves_unicode_line_separators():
    payload = json.dumps(
        {
            "type": "system",
            "subtype": "init",
            "skills": ["review"],
            "cwd": "before\x85middle\u2028more\u2029after",
        },
        ensure_ascii=False,
    )
    skills = profile_for("claude").parse_skills(payload + "\r\n")
    assert [skill.name for skill in skills] == ["review"]


def test_one_shot_probe_keeps_output_a_provider_left_unflushed(tmp_path, monkeypatch):
    """Mimics a runtime that makes one non-blocking write then exit; a pipe keeps only
    its buffer's worth.
    """
    skills = [f"skill-{index}-{'x' * 2000}" for index in range(200)]
    payload = tmp_path / "skills.json"
    payload.write_text(json.dumps({"type": "system", "subtype": "init", "skills": skills}))
    script = tmp_path / "provider.py"
    script.write_text(
        "import fcntl, os, sys\n"
        "data = open(sys.argv[1], 'rb').read()\n"
        "fcntl.fcntl(1, fcntl.F_SETFL, fcntl.fcntl(1, fcntl.F_GETFL) | os.O_NONBLOCK)\n"
        "try:\n"
        "    os.write(1, data)\n"
        "except BlockingIOError:\n"
        "    pass\n"
        "os._exit(0)\n"
    )
    monkeypatch.setattr(
        profile_for("claude"),
        "skill_probe",
        lambda binary: ProviderSkillProbe(
            command=[sys.executable, str(script), str(payload)], protocol="jsonl"
        ),
    )
    manager = ProviderSkillInventoryManager(AppStore(tmp_path / "app.sqlite3"))
    snapshot = manager.refresh(
        "claude", BACKEND_MACHINE_ID, "/test/claude", _ready("claude", "/test/claude")
    )
    assert snapshot.status == "fresh", snapshot.diagnostic
    assert len(snapshot.skills) == len(skills)


def test_one_shot_probe_timeout_kills_the_provider_and_its_children(tmp_path, monkeypatch):
    report = tmp_path / "report.json"
    script = tmp_path / "provider.py"
    script.write_text(
        "import json, os, subprocess, sys, time\n"
        "child = subprocess.Popen(\n"
        "    [sys.executable, '-c', 'import time; time.sleep(600)'],\n"
        "    stdout=subprocess.DEVNULL,\n"
        "    stderr=subprocess.DEVNULL,\n"
        ")\n"
        "links = os.fstat(1).st_nlink\n"
        "open(sys.argv[1], 'w').write(json.dumps({'pid': child.pid, 'links': links}))\n"
        "time.sleep(30)\n"
    )
    monkeypatch.setattr(
        profile_for("claude"),
        "skill_probe",
        lambda binary: ProviderSkillProbe(
            command=[sys.executable, str(script), str(report)], protocol="jsonl"
        ),
    )
    manager = ProviderSkillInventoryManager(AppStore(tmp_path / "app.sqlite3"), timeout=0.1)

    snapshot = manager.refresh(
        "claude", BACKEND_MACHINE_ID, "/test/claude", _ready("claude", "/test/claude")
    )

    assert snapshot.status == "unavailable"
    reported = json.loads(report.read_text())
    assert reported["links"] == 0

    def grandchild_gone() -> bool:
        try:
            os.kill(reported["pid"], 0)
        except ProcessLookupError:
            return True
        return False

    wait_until(grandchild_gone, timeout=TASK_SETTLE_TIMEOUT)
