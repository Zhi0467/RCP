"""The captured journal is v0.4.35's nightly consolidation failure, oldest first; doctor
reads newest first, as `journalctl --reverse` prints.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from rcp import limits
from rcp.__main__ import build_parser
from rcp.core.models import DependencyStatus, MissingProgram
from rcp.machine_cards import LoginKey
from rcp.server_ops import backup as backup_owner
from rcp.server_ops import doctor as server_doctor
from rcp.server_ops.backup import BackupArchiveReceipt, BackupRunOutcome
from rcp.server_ops.cli import CallerIdentity, run_server_command
from rcp.server_ops.config import (
    ServerBackupConfig,
    ServerReleaseConfig,
    ServerSourceConfig,
    ServerTeamConfig,
)
from rcp.server_ops.control import SERVER_CONTROL_OPERATIONS, ServerControlMemberSnapshot
from rcp.server_ops.doctor import (
    LinuxServerDoctorMachine,
    ServerDoctorReport,
    _member_removal_problems,
    prepare_doctor_command,
    release_relationship,
)
from rcp.server_ops.layout import ServerLayout, server_service_unit_text
from rcp.server_ops.service_errors import ErrorSignature, group_errors, journal_entries
from rcp.server_runtime import (
    ServerMetadata,
    ServerMetadataError,
    capture_installed_release_identity,
    metadata_path,
    web_build_identity,
)
from rcp.storage.models import MACHINE_LOGIN_ID
from tests.helpers import signed_in_client

from .helpers import create_named_app

INSTALLATION_ID = "123e4567-e89b-42d3-a456-426614174000"
SPACE_ID = "123e4567-e89b-42d3-b456-426614174001"
COMMIT = "a" * 40
_DEPENDENCIES_READY = DependencyStatus(
    outcome="ready", platform="linux", checked_at="2026-10-05T00:00:00Z"
)
OTHER_COMMIT = "b" * 40
WEB_BUILD_ID = "sha256:" + ("c" * 64)
IDENTITY = CallerIdentity(uid=501, username="rcp", host="lab.example")


class FakeDoctorMachine:
    def __init__(self, report: ServerDoctorReport) -> None:
        self.report = report
        self.calls = 0

    def inspect(self) -> ServerDoctorReport:
        self.calls += 1
        return self.report


def _report(*, problems: tuple[str, ...] = ()) -> ServerDoctorReport:
    return ServerDoctorReport(
        overall_state="problems" if problems else "healthy",
        installation_id=INSTALLATION_ID,
        service_account="rcp",
        data_dir="/home/rcp/rcp-server/data",
        source_root="/home/rcp/rcp-server/source",
        releases_root="/home/rcp/rcp-server/releases",
        configured_origin="https://github.com/openai/rcp.git",
        configured_authentication="public",
        configured_branch="main",
        source_public_key_fingerprint=None,
        managed_main_head=COMMIT,
        upstream_head=COMMIT,
        candidate_commit=None,
        current_commit=COMMIT,
        running_commit=COMMIT,
        release_state="aligned",
        source_state="aligned",
        current_web_build_id=WEB_BUILD_ID,
        running_web_build_id=WEB_BUILD_ID,
        service_active_state="active",
        service_unit_file_state="enabled",
        service_main_pid=421,
        reload_mode="disabled",
        space_id=SPACE_ID,
        instance_id=INSTALLATION_ID,
        process_pid=421,
        data_dir_id="d" * 64,
        control_socket_status="healthy",
        provider_check_status="available",
        dependencies_ready=True,
        dependency_versions=(
            "git=2.43.0,node=24.1.0,npm=11.0.0,uv=0.8.0,age=1.2.1,ssh=OpenSSH_9.6p1,python=3.12.10"
        ),
        problems=problems,
    )


def _run_doctor(report: ServerDoctorReport, *, machine_readable: bool) -> tuple[int, str, int]:
    machine = FakeDoctorMachine(report)
    argv = ["server", "doctor"]
    if machine_readable:
        argv.append("--machine-readable")
    args = build_parser().parse_args(argv)

    def handler(request, identity):
        return prepare_doctor_command(request, identity, machine=machine)

    output = StringIO()
    exit_code = run_server_command(args, identity=IDENTITY, handler=handler, stream=output)
    return exit_code, output.getvalue(), machine.calls


def test_doctor_renders_one_complete_report_through_both_cli_modes() -> None:
    exit_code, machine_output, calls = _run_doctor(_report(), machine_readable=True)

    assert exit_code == 0
    assert calls == 1
    events = [json.loads(line) for line in machine_output.splitlines()]
    assert [event["event"] for event in events] == ["plan", "step", "step", "step", "step"]
    assert events[-1]["step"]["state"] == "succeeded"
    fields = {item["name"]: item["value"] for item in events[-1]["step"]["fields"]}
    assert len(fields) == len(_report().fields())
    assert fields["overall_state"] == "healthy"
    assert fields["configured_authentication"] == "public"
    assert fields["candidate_commit"] == "none"
    assert fields["running_commit"] == COMMIT
    assert fields["provider_check_status"] == "available"
    assert fields["update_operation_state"] == "none"
    assert fields["problems"] == "none"

    interactive_code, interactive, interactive_calls = _run_doctor(
        _report(), machine_readable=False
    )
    assert interactive_code == 0
    assert interactive_calls == 1
    for value in list(fields.values())[:8]:
        assert str(value) in interactive


def test_doctor_returns_a_complete_failed_report_for_owned_problems() -> None:
    report = _report(problems=("runtime directory has the wrong type, owner, group, or mode",))

    exit_code, output, calls = _run_doctor(report, machine_readable=True)

    assert exit_code == 1
    assert calls == 1
    final = json.loads(output.splitlines()[-1])["step"]
    assert final["state"] == "failed"
    fields = {item["name"]: item["value"] for item in final["fields"]}
    assert fields["overall_state"] == "problems"
    assert fields["problems"] == report.problems[0]


def test_doctor_reports_the_exact_last_protected_backup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    destination = tmp_path / "backups"
    backup = ServerBackupConfig(
        destination=str(destination),
        age_recipient="age1qypqxpq9qcrsszg2pvxq6rs0zqg3yyc5z5tpwxqergd3c8g7rusqmwn7f2",
    )
    capture_id = "9c59550a-9787-466a-9435-1e59f0a9803f"
    archive = BackupArchiveReceipt(
        installation_id=INSTALLATION_ID,
        space_id=SPACE_ID,
        capture_id=capture_id,
        destination=str(destination),
        archive_name=(f"rcp-team-backup-v1-20260829T120000000000Z-{capture_id}.tar.age"),
        captured_at=datetime(2026, 8, 29, 12, 0, tzinfo=UTC),
        protected_at=datetime(2026, 8, 29, 12, 1, tzinfo=UTC),
        capture_status="complete",
        age_version="1.2.1",
        age_recipient_fingerprint="a" * 64,
        archive_sha256="b" * 64,
        archive_size_bytes=4096,
        manifest_sha256="c" * 64,
        captured_bytes=2048,
        project_count=2,
        protected_project_count=2,
        uncaptured_project_count=0,
    )
    outcome = BackupRunOutcome(
        operation_id="cf4d29d0-a1bd-4d38-8620-242adf195bf6",
        installation_id=INSTALLATION_ID,
        destination=str(destination),
        started_at=datetime(2026, 8, 29, 12, 0, tzinfo=UTC),
        completed_at=datetime(2026, 8, 29, 12, 2, tzinfo=UTC),
        status="protected",
        archive=archive,
        archive_receipt_sha256="d" * 64,
    )
    receipt_calls: list[dict[str, object]] = []
    monkeypatch.setattr(backup_owner, "read_backup_outcome", lambda *_args, **_kwargs: outcome)

    def read_receipt(_path, **kwargs):
        receipt_calls.append(kwargs)
        return archive

    monkeypatch.setattr(backup_owner, "read_backup_archive_receipt", read_receipt)

    def runner(argv: tuple[str, ...], *, cwd: Path | None = None):
        del cwd
        value = "active" if "--property=ActiveState" in argv else "enabled"
        return subprocess.CompletedProcess(argv, 0, value + "\n", "")

    problems: list[str] = []
    summary = LinuxServerDoctorMachine(layout, runner=runner)._inspect_backup(
        SimpleNamespace(installation_id=INSTALLATION_ID, backup=backup),
        service_uid=os.geteuid(),
        add_problem=problems.append,
    )

    assert problems == []
    assert summary.status == "protected"
    assert summary.archive == str(destination / archive.archive_name)
    assert summary.captured_bytes == 2048
    assert summary.protected_projects == 2
    assert summary.uncaptured_projects == 0
    assert receipt_calls[0]["expected_receipt_sha256"] == "d" * 64


def test_doctor_update_inspection_does_not_load_the_rehearsal_test_client() -> None:
    result = subprocess.run(
        (
            sys.executable,
            "-W",
            "error",
            "-c",
            "import sys; import rcp.server_ops.doctor; "
            "assert 'rcp.server_ops.rehearsal' not in sys.modules; "
            "assert 'fastapi.testclient' not in sys.modules",
        ),
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr


def test_running_release_identity_and_health_are_exact(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    release = layout.release_dir(COMMIT)
    dist = release / "web" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<main>one</main>", encoding="utf-8")
    layout.current_release.parent.mkdir(parents=True)
    layout.current_release.symlink_to(release)

    identity = capture_installed_release_identity(layout, working_dir=release)
    metadata = ServerMetadata.create(
        layout.data_dir,
        host="127.0.0.1",
        port=8421,
        owner_kind="cli",
        running_commit=identity.commit,
        web_build_id=identity.web_build_id,
    )
    app = create_named_app(data_dir=layout.data_dir, instance_metadata=metadata)

    with signed_in_client(app, base_url="http://127.0.0.1:8421") as client:
        health = client.get("/api/health").json()

    assert identity.commit == COMMIT
    assert identity.web_build_id == web_build_identity(dist)
    assert health["running_commit"] == COMMIT
    assert health["web_build_id"] == identity.web_build_id
    restored = ServerMetadata.from_dict(metadata.as_dict())
    assert restored == metadata
    malformed = metadata.as_dict()
    malformed.pop("web_build_id")
    with pytest.raises(ServerMetadataError):
        ServerMetadata.from_dict(malformed)


def test_web_build_identity_covers_paths_and_bytes_and_rejects_symlinks(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("one", encoding="utf-8")
    script = assets / "app.js"
    script.write_text("one", encoding="utf-8")
    first = web_build_identity(dist)

    script.write_text("two", encoding="utf-8")
    assert web_build_identity(dist) != first

    script.unlink()
    script.symlink_to(dist / "index.html")
    with pytest.raises(ServerMetadataError):
        web_build_identity(dist)


def test_web_build_identity_wraps_traversal_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("ready", encoding="utf-8")

    def fail_traversal(_path: Path, _pattern: str):
        raise OSError("fixture traversal failure")

    monkeypatch.setattr(Path, "rglob", fail_traversal)

    with pytest.raises(ServerMetadataError):
        web_build_identity(dist)


def test_default_doctor_runner_disables_optional_git_writes(monkeypatch) -> None:
    observed = {}

    def run(argv, **kwargs):
        observed.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(server_doctor.subprocess, "run", run)

    server_doctor._run_read_only(("git", "status"))

    assert observed["env"]["GIT_OPTIONAL_LOCKS"] == "0"
    assert observed["check"] is False


@pytest.mark.parametrize(
    ("managed", "current", "running", "expected"),
    [
        (COMMIT, COMMIT, COMMIT, "aligned"),
        (OTHER_COMMIT, COMMIT, COMMIT, "candidate_pending"),
        (OTHER_COMMIT, OTHER_COMMIT, COMMIT, "restart_pending"),
        (COMMIT, OTHER_COMMIT, "c" * 40, "inconsistent"),
        (None, COMMIT, COMMIT, "unavailable"),
    ],
)
def test_release_relationship_distinguishes_update_from_corruption(
    managed: str | None,
    current: str | None,
    running: str | None,
    expected: str,
) -> None:
    assert release_relationship(managed, current, running) == expected


def test_doctor_does_not_traverse_an_unsafe_release_directory(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    layout.releases_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    layout.release_dir(COMMIT).symlink_to(outside)
    calls: list[tuple[str, ...]] = []
    problems: list[str] = []

    def runner(argv: tuple[str, ...], *, cwd: Path | None = None):
        del cwd
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, COMMIT + "\n", "")

    machine = LinuxServerDoctorMachine(layout, runner=runner)
    machine._selected = {"commit": COMMIT, "release_directory": str(layout.release_dir(COMMIT))}
    result = machine._inspect_release(
        COMMIT,
        label="current",
        service_uid=os.getuid(),
        service_gid=os.getgid(),
        add_problem=problems.append,
    )

    assert result is None
    assert calls == []
    assert problems == ["current release directory has the wrong type, owner, group, or mode"]


def test_doctor_does_not_probe_a_metadata_selected_control_socket(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    layout.data_dir.mkdir(parents=True)
    metadata = ServerMetadata.create(
        layout.data_dir,
        host="127.0.0.1",
        port=8421,
        owner_kind="cli",
        control_socket=tmp_path / "wrong.sock",
        running_commit=COMMIT,
        web_build_id=WEB_BUILD_ID,
    )
    probe_calls = 0
    problems: list[str] = []

    def probe(_metadata: ServerMetadata, _expected_uid: int):
        nonlocal probe_calls
        probe_calls += 1
        raise AssertionError("an untrusted socket must not be probed")

    observed, result, status = LinuxServerDoctorMachine(
        layout,
        metadata_reader=lambda _data_dir: metadata,
        control_probe=probe,
    )._inspect_process(
        service_uid=os.getuid(),
        main_pid=metadata.pid,
        add_problem=problems.append,
    )

    assert observed is metadata
    assert result is None
    assert status == "identity_mismatch"
    assert probe_calls == 0
    assert problems == ["running process metadata names a different control socket"]


def test_doctor_names_each_live_operation_during_member_removal() -> None:
    member_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    episode_id = str(uuid.uuid4())
    snapshot = ServerControlMemberSnapshot(
        member_id=member_id,
        member_display_name="Alice",
        removal_started_at=datetime.now(UTC).isoformat(),
        removed_at=None,
        last_authenticating_member=False,
        project_ids=(),
        orphaned_project_ids=(),
        orphaned_project_labels=(),
        active_task_ids=(task_id,),
        active_episode_ids=(episode_id,),
        active_token_ids=(),
        browser_session_count=0,
        space_invitation_ids=(),
        project_invitation_ids=(),
        boundary_sha256="a" * 64,
    )

    assert _member_removal_problems(snapshot) == (
        f"member removal remains in progress: {member_id}",
        f"member removal has a live task: {task_id}",
        f"member removal has a live episode: {episode_id}",
    )


def _inspect_with_drop_ins(tmp_path: Path, drop_ins: dict[str, str]) -> tuple[str, list[str]]:
    layout = _layout(tmp_path)
    _prepare_layout(layout, uid=os.getuid(), gid=os.getgid())
    directory = tmp_path / "rcp.service.d"
    directory.mkdir()
    paths = []
    for name, text in drop_ins.items():
        (directory / name).write_text(text, encoding="utf-8")
        paths.append(str(directory / name))
    problems: list[str] = []
    runner = _HealthyRunner(
        layout=layout,
        commit=COMMIT,
        pid=os.getpid(),
        systemd_overrides={"DropInPaths": " ".join(paths)},
    )
    _active, _enabled, _pid, reload_mode = LinuxServerDoctorMachine(
        layout,
        runner=runner,
    )._inspect_service(problems.append)
    return reload_mode, problems


@pytest.mark.parametrize(
    "drop_ins",
    [
        {"override.conf": "[Service]\nExecReload=/bin/kill -HUP $MAINPID\n"},
        {
            "10-need-data.conf": "[Unit]\nRequiresMountsFor=/data\n",
            "20-env.conf": "[Service]\nEnvironment=A=1\n",
        },
        {"10-unit.conf": "[Unit]\nDescription=other\n"},
    ],
)
def test_doctor_rejects_drop_ins_that_change_the_service(
    tmp_path: Path, drop_ins: dict[str, str]
) -> None:
    reload_mode, problems = _inspect_with_drop_ins(tmp_path, drop_ins)

    assert reload_mode == "unknown"
    assert "systemd has not loaded the exact unit without overrides" in problems


def test_doctor_accepts_a_drop_in_that_only_waits_for_mounts(tmp_path: Path) -> None:
    reload_mode, problems = _inspect_with_drop_ins(
        tmp_path,
        {"10-need-data.conf": "[Unit]\nRequiresMountsFor=/data\nAfter=network-online.target\n"},
    )

    assert reload_mode == "disabled"
    assert problems == []


def test_doctor_accepts_drop_ins_that_only_limit_device_access(tmp_path: Path) -> None:
    reload_mode, problems = _inspect_with_drop_ins(
        tmp_path,
        {
            "50-DevicePolicy.conf": "[Service]\nDevicePolicy=closed\n",
            "50-DeviceAllow.conf": "[Service]\nDeviceAllow=\nDeviceAllow=char-[!n]* rwm\n",
        },
    )

    assert reload_mode == "disabled"
    assert problems == []


@pytest.mark.parametrize("linger", ["no", None])
def test_doctor_reports_service_account_without_linger(tmp_path: Path, linger: str | None) -> None:
    layout = _layout(tmp_path)
    problems: list[str] = []
    healthy = _HealthyRunner(layout=layout, commit=COMMIT, pid=os.getpid())

    def runner(argv: tuple[str, ...], *, cwd: Path | None = None):
        """loginctl fails outright for an account that is neither logged in nor
        lingering.
        """
        if argv[0] == "loginctl" and linger is None:
            return subprocess.CompletedProcess(argv, 1, "", "Failed to get user: not logged in\n")
        if argv[0] == "loginctl":
            assert argv[2] == "rcp"
            return subprocess.CompletedProcess(argv, 0, linger + "\n", "")
        return healthy(argv, cwd=cwd)

    LinuxServerDoctorMachine(layout, runner=runner)._inspect_linger(problems.append)

    assert problems == ["service account linger is not enabled; rerun rcp server install"]


_JOURNAL_SAMPLE = "".join(
    reversed(
        (Path(__file__).parent / "fixtures/service_journal/consolidation_launch_failure.jsonl")
        .read_text(encoding="utf-8")
        .splitlines(keepends=True)
    )
)


def _journal_lines(*, records: int | None = None, errors: bool = True) -> str:
    """The sample cut after `records` error records, or with every error line dropped."""
    kept: list[str] = []
    seen = 0
    for line in _JOURNAL_SAMPLE.splitlines(keepends=True):
        message = json.loads(line)["MESSAGE"]
        seen += message.startswith("ERROR ")
        if records is not None and seen > records:
            break
        if errors or message.startswith("INFO:"):
            kept.append(line)
    return "".join(kept)


def _inspect_service_errors(
    tmp_path: Path, stdout: str, returncode: int = 0
) -> tuple[list[str], tuple[str, ...], list[tuple[str, ...]]]:
    calls: list[tuple[str, ...]] = []

    def runner(argv: tuple[str, ...], *, cwd: Path | None = None):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, returncode, stdout, "")

    problems: list[str] = []
    warnings = LinuxServerDoctorMachine(_layout(tmp_path), runner=runner)._inspect_service_errors(
        problems.append
    )
    return problems, warnings, calls


def test_doctor_groups_the_captured_journal_into_one_recurring_problem(tmp_path: Path) -> None:
    groups = group_errors(journal_entries(_JOURNAL_SAMPLE, max_chars=len(_JOURNAL_SAMPLE)))

    assert [group.signature for group in groups] == [
        ErrorSignature("rcp.consolidation", "ValueError", "launch_admitted")
    ]
    assert groups[0].count == 6 >= limits.SERVER_DOCTOR_RECURRING_ERROR_COUNT
    first_error = [
        entry
        for entry in map(json.loads, _JOURNAL_SAMPLE.splitlines())
        if entry["MESSAGE"].startswith("ERROR ")
    ][-1]
    assert groups[0].first_seen == datetime.fromtimestamp(
        int(first_error["__REALTIME_TIMESTAMP"]) / 1_000_000, UTC
    )

    problems, warnings, calls = _inspect_service_errors(tmp_path, _JOURNAL_SAMPLE)

    assert len(problems) == 1 and warnings == ()
    assert [argv[:2] for argv in calls] == [("journalctl", "--unit=rcp.service")]
    exit_code, output, _ = _run_doctor(_report(problems=tuple(problems)), machine_readable=True)
    final = json.loads(output.splitlines()[-1])["step"]
    fields = {item["name"]: item["value"] for item in final["fields"]}
    assert exit_code == 1
    assert final["state"] == "failed"
    assert fields["problems"] == problems[0]
    assert fields["service_log_warnings"] == "none"


@pytest.mark.parametrize(
    ("stdout", "returncode", "warning_count"),
    [
        pytest.param(_journal_lines(records=1), 0, 1, id="single-occurrence"),
        pytest.param(_journal_lines(errors=False), 0, 0, id="clean"),
        pytest.param("", 1, 1, id="unreadable"),
    ],
)
def test_doctor_reports_rare_or_unreadable_service_errors_as_warnings(
    tmp_path: Path, stdout: str, returncode: int, warning_count: int
) -> None:
    problems, warnings, _ = _inspect_service_errors(tmp_path, stdout, returncode)

    assert problems == []
    assert len(warnings) == warning_count


def test_doctor_reports_a_missing_required_program_from_the_registry(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    missing = DependencyStatus(
        outcome="missing",
        platform="linux",
        missing=(
            MissingProgram(name="rsync", purpose="Transfer.", required=True),
            MissingProgram(
                name="bwrap", purpose="Hide.", required=False, feature="f", fallback="b"
            ),
        ),
        checked_at="2026-10-05T00:00:00Z",
    )
    runner = _HealthyRunner(layout=layout, commit=COMMIT, pid=os.getpid())
    results = {}
    for name, status in (("ready", _DEPENDENCIES_READY), ("missing", missing)):
        machine = LinuxServerDoctorMachine(
            layout, runner=runner, dependency_check=lambda s=status: s
        )
        machine._selected = {"release_directory": str(tmp_path / "release")}
        problems: list[str] = []
        ready, _versions = machine._inspect_dependencies(COMMIT, problems.append)
        results[name] = (ready, problems)

    assert results["ready"] == (True, [])
    ready, problems = results["missing"]
    assert ready is False
    assert [problem for problem in problems if "rsync" in problem]
    assert not [problem for problem in problems if "bwrap" in problem]


@pytest.mark.parametrize("hidden_reason", [None, "wrapper_unavailable", "userns_blocked"])
def test_linux_doctor_reads_a_healthy_installed_layout_without_mutating_it(
    tmp_path: Path,
    hidden_reason,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Root ancestry is covered by projection-reader tests, so this uses a test-owned
    tree. A bad team address file is a configuration problem, never a report that
    fails to build.
    """
    monkeypatch.setattr(server_doctor, "sys", SimpleNamespace(platform="linux"))
    runtime_temp = tempfile.TemporaryDirectory(prefix="rcpd-", dir="/tmp")
    runtime_dir = Path(runtime_temp.name)
    layout = replace(
        _layout(tmp_path),
        runtime_dir=runtime_dir,
        control_socket=runtime_dir / "control.sock",
    )
    uid = os.getuid()
    gid = os.getgid()
    _prepare_layout(layout, uid=uid, gid=gid)
    release = _prepare_release(layout, COMMIT)
    web_identity = web_build_identity(release / ".venv/lib/python3.12/site-packages/rcp/web_dist")
    metadata = ServerMetadata.create(
        layout.data_dir,
        host="127.0.0.1",
        port=8421,
        owner_kind="cli",
        control_socket=layout.control_socket,
        running_commit=COMMIT,
        web_build_id=web_identity,
    )
    metadata_path(layout.data_dir).write_text("{}\n", encoding="utf-8")
    os.chmod(metadata_path(layout.data_dir), 0o600)
    for name in ("rcp.sqlite3", "rcp.lock"):
        path = layout.data_dir / name
        path.write_text("fixture\n", encoding="utf-8")
        os.chmod(path, 0o600)
    layout.current_release.symlink_to(release)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(layout.control_socket))
    os.chown(layout.runtime_dir, uid, gid)
    os.chown(layout.control_socket, uid, gid)
    os.chmod(layout.control_socket, 0o600)
    before = _tree_snapshot(tmp_path)

    config = SimpleNamespace(
        installation_id=INSTALLATION_ID,
        service_account="rcp",
        service_unit="rcp.service",
        source=ServerSourceConfig(
            origin="https://github.com/openai/rcp.git",
            authentication="public",
        ),
        paths=SimpleNamespace(model_dump=lambda: layout.recorded_paths()),
        backup=None,
        release=ServerReleaseConfig(),
    )

    def config_loader(_path: Path):
        return config

    def metadata_reader(_data_dir: Path) -> ServerMetadata:
        return metadata

    def control_probe(observed: ServerMetadata, expected_uid: int):
        assert observed is metadata
        assert expected_uid == uid
        return SimpleNamespace(
            instance_id=metadata.instance_id,
            pid=metadata.pid,
            data_dir_id=metadata.data_dir_id,
            space_id=SPACE_ID,
            operations=SERVER_CONTROL_OPERATIONS,
        )

    runner = _HealthyRunner(
        layout=layout, commit=COMMIT, pid=metadata.pid, journal=_journal_lines(records=1)
    )
    from rcp.core.models import HiddenReadStatus

    security = server_doctor.AgentSecurityReadiness(
        ssh_agent_status="running",
        hidden_read=HiddenReadStatus(
            status="unhidden" if hidden_reason else "enforced",
            reasons=(hidden_reason,) if hidden_reason else (),
        ),
    )
    try:
        report = LinuxServerDoctorMachine(
            layout,
            config_loader=config_loader,
            agent_security_probe=lambda: security,
            team_loader=lambda path: (
                ServerTeamConfig(access_url="https://lab-gpu-01.tail1234.ts.net")
                if path == layout.team_config_path
                else None
            ),
            metadata_reader=metadata_reader,
            control_probe=control_probe,
            runner=runner,
            service_identity=(uid, gid),
            root_identity=(uid, gid),
            dependency_check=lambda: _DEPENDENCIES_READY,
        )
        report._read_root_document = lambda path: json.loads(path.read_text())
        report = report.inspect()

        def _invalid_team(path: Path) -> ServerTeamConfig | None:
            raise ValueError("team.toml is not valid")

        broken = LinuxServerDoctorMachine(
            layout,
            config_loader=config_loader,
            team_loader=_invalid_team,
            metadata_reader=metadata_reader,
            control_probe=control_probe,
            runner=runner,
            service_identity=(uid, gid),
            root_identity=(uid, gid),
            dependency_check=lambda: _DEPENDENCIES_READY,
        )
        broken._read_root_document = lambda path: json.loads(path.read_text())
        broken_report = broken.inspect()
    finally:
        listener.close()

    assert broken_report.overall_state == "problems"
    assert broken_report.problems == ("team address file is unreadable or invalid",)
    assert broken_report.team_access_url is None
    assert report.team_access_url == "https://lab-gpu-01.tail1234.ts.net"
    assert report.ssh_agent_status == "running"
    assert report.hidden_read_status == security.hidden_read.status
    assert report.hidden_read_warnings == security.hidden_read.reasons
    code, output, _ = _run_doctor(report, machine_readable=True)
    assert code == 0
    security_fields = {
        item["name"]: item["value"] for item in json.loads(output.splitlines()[2])["step"]["fields"]
    }
    assert security_fields["ssh_agent_status"] == "running"
    assert security_fields["hidden_read_status"] == security.hidden_read.status
    assert security_fields["hidden_read_warnings"] == (hidden_reason or "none")
    final_fields = {
        item["name"]: item["value"]
        for item in json.loads(output.splitlines()[-1])["step"]["fields"]
    }
    assert len(report.service_log_warnings) == 1
    assert final_fields["service_log_warnings"] == report.service_log_warnings[0]
    assert report.overall_state == "healthy", report.problems
    assert report.problems == ()
    assert report.current_commit == report.running_commit == report.managed_main_head == COMMIT
    assert report.configured_authentication == "public"
    assert report.current_web_build_id == report.running_web_build_id == web_identity
    assert report.control_socket_status == "healthy"
    assert report.dependencies_ready is True
    assert _tree_snapshot(tmp_path) == before
    runtime_temp.cleanup()


class _HealthyRunner:
    def __init__(
        self,
        *,
        layout: ServerLayout,
        commit: str,
        pid: int,
        systemd_overrides: dict[str, str] | None = None,
        journal: str = "",
    ) -> None:
        self.layout = layout
        self.commit = commit
        self.pid = pid
        self.systemd_overrides = systemd_overrides or {}
        self.journal = journal

    def __call__(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        if argv[0] == "systemctl":
            property_name = next(
                value.split("=", 1)[1] for value in argv if value.startswith("--property=")
            )
            values = {
                "ActiveState": "active",
                "UnitFileState": "enabled",
                "MainPID": str(self.pid),
                "NeedDaemonReload": "no",
                "FragmentPath": str(self.layout.systemd_unit),
                "DropInPaths": "",
                **self.systemd_overrides,
            }
            return subprocess.CompletedProcess(argv, 0, values[property_name] + "\n", "")
        if argv[0] == "loginctl":
            linger = self.systemd_overrides.get("Linger", "yes")
            return subprocess.CompletedProcess(argv, 0, linger + "\n", "")
        if argv[0] == "journalctl":
            return subprocess.CompletedProcess(argv, 0, self.journal, "")
        if argv[0] == "git":
            if "remote" in argv:
                return subprocess.CompletedProcess(
                    argv, 0, "https://github.com/openai/rcp.git\n", ""
                )
            if "symbolic-ref" in argv:
                return subprocess.CompletedProcess(argv, 0, "main\n", "")
            if "status" in argv:
                return subprocess.CompletedProcess(argv, 0, "", "")
            if "rev-parse" in argv:
                return subprocess.CompletedProcess(argv, 0, self.commit + "\n", "")
            if "merge-base" in argv:
                return subprocess.CompletedProcess(argv, 0, "", "")
        versions = {
            ("git", "--version"): ("git version 2.43.0\n", ""),
            ("node", "--version"): ("v24.1.0\n", ""),
            ("npm", "--version"): ("11.0.0\n", ""),
            ("uv", "--version"): ("uv 0.8.0\n", ""),
            ("age", "--version"): ("1.2.1\n", ""),
            ("ssh", "-V"): ("", "OpenSSH_9.6p1\n"),
        }
        if argv in versions:
            stdout, stderr = versions[argv]
            return subprocess.CompletedProcess(argv, 0, stdout, stderr)
        if argv[-1:] == ("--version",) and Path(argv[0]).name == "python":
            return subprocess.CompletedProcess(argv, 0, "Python 3.12.10\n", "")
        return subprocess.CompletedProcess(argv, 1, "", "")


def _layout(root: Path) -> ServerLayout:
    home = root / "home" / "rcp"
    server = home / "rcp-server"
    return ServerLayout(
        service_account="rcp",
        service_home=home,
        server_root=server,
        source_checkout=server / "source",
        releases_root=server / "releases",
        data_dir=server / "data",
        projects_root=server / "projects",
        credentials_root=server / "credentials",
        update_checkpoints_root=server / "update-checkpoints",
        restore_operations_root=server / "restore-operations",
        codex_state_root=home / ".codex",
        claude_state_root=home / ".claude",
        ssh_state_root=home / ".ssh",
        config_path=root / "etc" / "rcp" / "server.toml",
        current_release=root / "etc" / "rcp" / "current",
        runtime_dir=root / "run" / "rcp",
        control_socket=root / "run" / "rcp" / "control.sock",
        cli_wrapper=root / "usr" / "local" / "bin" / "rcp",
        systemd_unit=root / "etc" / "systemd" / "system" / "rcp.service",
        service_unit_name="rcp.service",
    )


def _prepare_layout(layout: ServerLayout, *, uid: int, gid: int) -> None:
    del uid, gid
    for path in (
        layout.service_home,
        layout.server_root,
        layout.releases_root,
        layout.data_dir,
        layout.projects_root,
        layout.credentials_root,
        layout.update_checkpoints_root,
        layout.restore_operations_root,
        layout.codex_state_root,
        layout.claude_state_root,
        layout.ssh_state_root,
        layout.source_checkout,
        layout.runtime_dir,
    ):
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)
    layout.config_path.parent.mkdir(parents=True)
    os.chmod(layout.config_path.parent, 0o750)
    layout.config_path.write_text("fixture\n", encoding="utf-8")
    os.chmod(layout.config_path, 0o640)
    layout.cli_wrapper.parent.mkdir(parents=True)
    layout.cli_wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(layout.cli_wrapper, 0o755)
    layout.systemd_unit.parent.mkdir(parents=True)
    layout.systemd_unit.write_text(server_service_unit_text(), encoding="utf-8")
    os.chmod(layout.systemd_unit, 0o644)


def _prepare_release(layout: ServerLayout, commit: str) -> Path:
    release = layout.releases_root / "412"
    layout.supervisor_root.mkdir(mode=0o755)
    selected = {
        "version": 1,
        "release_tag": "v0.3.2",
        "version_string": "0.3.2+build.412.g" + commit[:7],
        "build": 412,
        "commit": commit,
        "manifest_sha256": "a" * 64,
        "release_directory": str(release),
        "supervisor_version": "0.1.1",
    }
    layout.selected_release_receipt.write_text(json.dumps(selected))
    status = {
        "version": 1,
        "operation_id": None,
        "kind": "install",
        "phase": "committed",
        "previous_build": None,
        "target_build": 412,
        "error": None,
        "active": False,
    }
    (layout.supervisor_root / "status.json").write_text(json.dumps(status))
    for path in (
        release / ".venv" / "bin",
        release / ".venv/lib/python3.12/site-packages/rcp/web_dist",
    ):
        path.mkdir(parents=True)
    for path, content in (
        (release / ".venv" / "bin" / "rcp", "#!/bin/sh\n"),
        (release / ".venv" / "bin" / "python", "python\n"),
        (
            release / ".venv/lib/python3.12/site-packages/rcp/web_dist" / "index.html",
            "<main>ready</main>\n",
        ),
    ):
        path.write_text(content, encoding="utf-8")
    return release


def _tree_snapshot(root: Path) -> tuple[tuple[str, int, int], ...]:
    entries = []
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        entries.append((str(path.relative_to(root)), stat.S_IFMT(info.st_mode), info.st_mtime_ns))
    return tuple(entries)


def test_provider_login_summary_reads_the_durable_state_read_only(tmp_path: Path) -> None:
    from rcp.server_ops.doctor import provider_login_summary
    from rcp.storage import AppStore

    assert provider_login_summary(tmp_path / "missing.sqlite3") == "unavailable"
    foreign = tmp_path / "foreign.sqlite3"
    foreign.write_text("fixture\n", encoding="utf-8")
    assert provider_login_summary(foreign) == "unavailable"
    assert not (tmp_path / "foreign.sqlite3-wal").exists()

    database = tmp_path / "rcp.sqlite3"
    store = AppStore(database)
    backend = store.backend_space_machine()
    gpu = store.create_space_machine(name="gpu", host="gpu.example", os_account="rcp")
    failed = store.mark_provider_login_failed(
        LoginKey("codex", backend.machine_id, MACHINE_LOGIN_ID),
        generation=0,
        detail="refresh_token_reused " + "x" * 400,
        source="turn",
    )
    verified = store.mark_provider_login_verified(
        LoginKey("claude", gpu.machine_id, MACHINE_LOGIN_ID),
        member_id="member",
        detail="Authenticated request succeeded.",
    )
    summary = provider_login_summary(database)
    assert summary == (
        f"claude@{gpu.name}=signed_in(verify,{verified.changed_at});"
        f"codex@{backend.name}=signed_out(turn,{failed.changed_at})"
    )
    assert "xxxx" not in summary


@pytest.mark.parametrize("pin", [None, "v0.3.2"])
@pytest.mark.parametrize("valid", [False, True])
def test_shared_selected_identity_uses_receipt_validation(tmp_path, monkeypatch, pin, valid):
    layout = _layout(tmp_path)
    _prepare_layout(layout, uid=os.getuid(), gid=os.getgid())
    _prepare_release(layout, COMMIT)
    document = json.loads(layout.selected_release_receipt.read_text())
    if not valid:
        document["version_string"] = "0.4.0"
    monkeypatch.setattr(server_doctor, "_read_root_document", lambda _path, **_kwargs: document)
    monkeypatch.setattr(
        server_doctor,
        "load_installed_server_config",
        lambda _path: SimpleNamespace(release=ServerReleaseConfig(pin=pin)),
    )
    assert server_doctor.read_installed_release_identity(layout) == (
        "0.3.2" if valid else None,
        pin is not None,
        document["supervisor_version"] if valid else None,
    )
    problems = []
    machine = LinuxServerDoctorMachine(layout)
    _, _, state = machine._inspect_source(
        None, service_uid=os.getuid(), service_gid=os.getgid(), add_problem=problems.append
    )
    assert state == ("aligned" if valid else "unavailable")


def test_cli_doctor_release_failure_is_separate_from_source_health(monkeypatch):
    from rcp.release_check import ReleaseCheck

    calls = []

    def failed_check(self, *, companion):
        calls.append(companion)

    monkeypatch.setattr(ReleaseCheck, "check", failed_check)
    monkeypatch.setattr(
        ReleaseCheck,
        "snapshot",
        lambda self: SimpleNamespace(status="failed", latest_version=None),
    )
    code, output, _ = _run_doctor(_report(), machine_readable=True)
    fields = {
        field["name"]: field["value"]
        for field in json.loads(output.splitlines()[-1])["step"]["fields"]
    }
    assert calls == [False]
    assert code == 0
    assert fields["source_state"] == "aligned"
    assert fields["release_check_status"] == "failed"


def _as_caller(monkeypatch, caller):
    """Make doctor's caller root or the service account; return the expected prefix."""
    account = server_doctor.DEFAULT_SERVER_LAYOUT.service_account
    monkeypatch.setattr(
        server_doctor, "_current_account", lambda: account if caller == "service" else "root"
    )
    return ("runuser", "--user", account, "--") if caller == "root" else ()


@pytest.mark.parametrize("caller", ["root", "service"])
def test_browser_doctor_uses_execution_account_and_shared_service(monkeypatch, tmp_path, caller):
    prefix = _as_caller(monkeypatch, caller)
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv, 0, '{"status":"ready","detail":null,"apt_command":null}', ""
        )

    machine = LinuxServerDoctorMachine(runner=runner)
    machine._selected = {"release_directory": str(tmp_path)}
    readiness = machine._inspect_browser()
    assert readiness.status == "ready"
    argv = calls.pop()
    assert argv[: len(prefix) + 2] == (*prefix, "env", "-i")
    assert f"HOME={machine.layout.service_home}" in argv
    import shlex

    invocation = shlex.split(argv[-1])
    assert invocation[:3] == [str(tmp_path / ".venv/bin/python"), "-I", "-c"]
    assert "from rcp.browser import readiness" in invocation[3]


@pytest.mark.parametrize("caller", ["root", "service"])
@pytest.mark.parametrize("outcome", ["ready", "failed", "invalid", "timeout"])
def test_agent_security_doctor_probes_service_account_and_warns_on_failure(
    monkeypatch, tmp_path, outcome, caller
):
    from rcp.core.models import HiddenReadStatus

    prefix = _as_caller(monkeypatch, caller)

    expected = server_doctor.AgentSecurityReadiness(
        ssh_agent_status="running",
        hidden_read=HiddenReadStatus(status="enforced"),
    )
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(
            argv,
            1 if outcome == "failed" else 0,
            "{}" if outcome == "invalid" else expected.model_dump_json(),
            "",
        )

    machine = LinuxServerDoctorMachine(runner=runner)
    machine._selected = {"release_directory": str(tmp_path)}
    result = machine._inspect_agent_security()
    argv = calls.pop()
    assert argv[: len(prefix) + 2] == (*prefix, "env", "-i")
    assert f"HOME={machine.layout.service_home}" in argv
    assert str(tmp_path / ".venv/bin/python") in argv
    if outcome == "ready":
        assert result == expected
    else:
        assert result.ssh_agent_status == "unavailable"
        assert result.hidden_read.status == "unhidden"
        assert result.hidden_read.reasons == ("wrapper_unavailable",)


@pytest.mark.parametrize("reason", [None, "wrapper_unavailable", "userns_blocked"])
def test_agent_security_readiness_uses_policy_hook(monkeypatch, reason):
    monkeypatch.setattr("rcp.server_ops.doctor.sys.platform", "linux")
    monkeypatch.setattr("rcp.ssh_agent.confirm_key_evidence", lambda **kwargs: ())
    monkeypatch.setattr("rcp.ssh_agent.running_agent_socket", lambda: None)
    from rcp import ssh_agent
    from rcp.core.models import HiddenReadStatus

    monkeypatch.setattr(ssh_agent, "agent_status", lambda: "running")
    expected = HiddenReadStatus(
        status="unhidden" if reason else "enforced", reasons=(reason,) if reason else ()
    )
    monkeypatch.setattr(
        "rcp.agents.hidden_read.probe_hidden_read_wrapper",
        lambda: {"ready": reason is None, "reason": reason},
    )
    observed = server_doctor.probe_agent_security()
    assert observed.ssh_agent_status == "running"
    assert observed.hidden_read == expected


@pytest.mark.parametrize("platform", ["linux", "darwin"])
@pytest.mark.parametrize("readable_kind", [None, "ssh_identity", "deploy_key"])
def test_machine_security_reports_account_key_and_browser_gaps(
    monkeypatch, tmp_path, platform, readable_kind
):
    from rcp.core.models import HiddenReadKeyEvidence, HiddenReadStatus

    home = tmp_path / "home"
    credentials = tmp_path / "credentials"
    private = credentials / "projects/project/repo/id_ed25519"
    private.parent.mkdir(parents=True)
    private.touch()
    user_key = home / ".ssh/id_ed25519"
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(server_doctor.sys, "platform", platform)
    monkeypatch.setenv("SSH_AUTH_SOCK", str(home / "user.sock"))
    monkeypatch.setattr(
        "rcp.agents.write_scope.installed_server_storage",
        lambda _: SimpleNamespace(credentials_root=credentials),
    )
    monkeypatch.setattr("rcp.ssh_agent.user_ssh_identity_candidates", lambda _: (str(user_key),))
    monkeypatch.setattr("rcp.ssh_agent.running_agent_socket", lambda: str(home / "rcp.sock"))
    monkeypatch.setattr("rcp.ssh_agent.agent_status", lambda: "running")
    calls = {}

    def confirm(*, private_key_paths, kind, agent_socket):
        calls[kind] = (private_key_paths, agent_socket)
        return tuple(
            HiddenReadKeyEvidence(
                path=path,
                kind=kind,
                public_key_fingerprint="SHA256:" + "A" * 43,
                agent_confirmed=kind != readable_kind,
                visibility="readable" if kind == readable_kind else "hidden",
            )
            for path in private_key_paths
        )

    monkeypatch.setattr("rcp.ssh_agent.confirm_key_evidence", confirm)
    result = server_doctor.probe_agent_security(
        app_data_dir=tmp_path / "data", hidden_read_probe=lambda: {"ready": True, "reason": None}
    )
    reasons = []
    if platform == "darwin":
        reasons.append("browser_unwrapped_macos")
    if readable_kind:
        reasons.append(
            "deploy_key_agent_unconfirmed"
            if readable_kind == "deploy_key"
            else "ssh_key_agent_unconfirmed"
        )
    assert result.hidden_read == HiddenReadStatus(
        status="unhidden" if reasons else "enforced", reasons=tuple(sorted(reasons))
    )
    assert calls == {
        "ssh_identity": ((str(user_key),), str(home / "user.sock")),
        "deploy_key": ((str(private),), str(home / "rcp.sock")),
    }


@pytest.mark.parametrize("caller", ["root", "service"])
def test_service_dependency_probe_switches_account_only_from_another_caller(monkeypatch, caller):
    layout = server_doctor.DEFAULT_SERVER_LAYOUT
    routes = []
    monkeypatch.setattr(
        server_doctor,
        "_current_account",
        lambda: layout.service_account if caller == "service" else "root",
    )
    monkeypatch.setattr(
        server_doctor, "script_check", lambda route, roles: routes.append(route(["sh"]))
    )
    server_doctor.service_account_dependencies(layout)
    (argv,) = routes
    assert (argv[0] == "runuser") == (caller == "root")
    assert argv[argv.index("env") :][-1] == "sh"
