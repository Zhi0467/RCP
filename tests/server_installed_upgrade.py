"""Actual installed update on a pristine runner or an owned disposable QEMU guest.

No production opt-in or test hook ships in RCP. The runner must be empty; this
program never removes an existing installation and never listens on port 8421.
"""

from __future__ import annotations

import argparse
import hashlib
import http.cookies
import inspect
import json
import os
import pwd
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import time
import urllib.request
import uuid
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.supervisor_reboot_guest import (  # noqa: E402
    initialize_team,
    run,
    service,
    wait_for,
    write_json,
)

ROOT = Path("/opt/rcp-installed-upgrade")
DATA = Path("/home/rcp/rcp-server/data")
PROJECTS = Path("/home/rcp/rcp-server/projects")
SUPERVISOR = Path("/etc/rcp/supervisor/current")
SELECTED = Path("/etc/rcp/supervisor/selected.json")
OPERATIONS = Path("/etc/rcp/supervisor/operations")
PORT = 18421
SCRIPT = ROOT / "tests/server_installed_upgrade.py"


def require_guest(token: str) -> None:
    marker = Path("/etc/rcp-supervisor-qualification")
    info = marker.lstat()
    if (
        not token
        or info.st_uid != 0
        or not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
        or marker.read_text() != token
        or "QEMU" not in Path("/sys/class/dmi/id/sys_vendor").read_text()
    ):
        raise RuntimeError("Private update requires the exact owned QEMU guest token.")


def preflight(*, guest_token: str | None = None, prepared: bool = False) -> None:
    if guest_token is not None:
        require_guest(guest_token)
    if (
        sys.platform != "linux"
        or os.geteuid() != 0
        or (
            guest_token is None
            and (
                os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RCP_RUN_INSTALLED_UPGRADE") != "1"
            )
        )
        or not Path("/run/systemd/system").is_dir()
    ):
        raise RuntimeError("Requires explicit opt-in on a disposable GitHub Ubuntu systemd runner.")
    if prepared:
        if guest_token is None:
            raise RuntimeError("Only an owned guest can resume a prepared installation.")
        state = ROOT / "state/prepared.json"
        info = state.lstat()
        if info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise RuntimeError("Prepared guest identity must remain root-owned and private.")
        if json.loads(state.read_text())["guest_token"] != guest_token:
            raise RuntimeError("Prepared installation belongs to another guest.")
        return
    for path in (
        ROOT,
        Path("/etc/rcp"),
        Path("/home/rcp"),
        Path("/usr/local/bin/rcp"),
        Path("/usr/local/bin/rcp-supervisor"),
        Path("/etc/systemd/system/rcp.service"),
    ):
        if os.path.lexists(path):
            raise RuntimeError(f"Refusing an existing installation: {path}")
    try:
        pwd.getpwnam("rcp")
    except KeyError:
        pass
    else:
        raise RuntimeError("Refusing an existing service account.")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", PORT))
    run(["systemctl", "show", "--property=Version", "--value"])


def health() -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=5) as response:
        return json.load(response)


def wait_health() -> dict:
    def healthy():
        result = health()
        return result if result.get("status") == "ok" else None

    return wait_for(healthy, "Installed service did not become healthy.")


def request(
    path: str,
    *,
    body: dict | bytes | None = None,
    method: str = "GET",
    cookie: str = "",
    content_type: str = "application/json",
):
    """The server's diagnostic is kept because the bare status hides why a route
    refused.
    """
    protocol = str(health()["team_shell_protocol"]["maximum"])
    query = urllib.request.Request(
        f"http://127.0.0.1:{PORT}{path}",
        method=method,
        data=body
        if isinstance(body, bytes)
        else None
        if body is None
        else json.dumps(body).encode(),
        headers={
            "Content-Type": content_type,
            "Cookie": cookie,
            "RCP-Team-Shell-Protocol": protocol,
        },
    )
    try:
        return urllib.request.urlopen(query, timeout=30)
    except urllib.error.HTTPError as exc:
        raise AssertionError(f"{method} {path} -> {exc.code}: {exc.read()[:2000]!r}") from exc


def session(fixture: dict) -> str:
    with request(
        "/api/team/session/exchange", body={"token": fixture["token"]}, method="POST"
    ) as response:
        cookies = http.cookies.SimpleCookie()
        cookies.load(response.headers["Set-Cookie"])
        assert json.load(response)["user"]["user_id"] == fixture["member_id"]
    (cookie,) = cookies.values()
    return f"{cookie.key}={cookie.value}"


def assert_serves(fixture: dict, version: str) -> None:
    running = wait_health()
    assert running["space_id"] == fixture["space_id"]
    assert running["version"] == version
    selected = json.loads(SELECTED.read_text())
    assert selected["version_string"] == version
    assert running["running_commit"] == selected["commit"]
    assert os.readlink("/etc/rcp/current") == selected["release_directory"]
    with closing(sqlite3.connect(f"file:{DATA / 'rcp.sqlite3'}?mode=ro", uri=True)) as database:
        assert database.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        columns = {row[1] for row in database.execute("PRAGMA table_info(provider_login_states)")}
        backend = "machine_id='backend'" if "machine_id" in columns else "host=''"
        assert database.execute(
            f"SELECT state FROM provider_login_states WHERE provider='codex' AND {backend}"
        ).fetchone() == ("signed_in",)
    assert (DATA / "providers/claude/qualification/setup-token").read_text() == "synthetic-login\n"
    assert json.loads((DATA / "jobs/completed/receipt.json").read_text()) == {"status": "completed"}
    assert json.loads((Path(fixture["research"]) / "cursors.json").read_text()) == {}
    empty_patches = Path(fixture["empty_patches"])
    assert empty_patches.is_dir() and not list(empty_patches.iterdir())
    cookie = session(fixture)
    if fixture["paper"]["writer"] == "legacy":
        with closing(sqlite3.connect(f"file:{DATA / 'rcp.sqlite3'}?mode=ro", uri=True)) as database:
            live = database.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_files'"
            ).fetchone()
        if live is None:
            from tests.server_upgrade_paper import CANONICAL, DRAFT

            with request(f"/api/projects/{fixture['project_id']}/paper", cookie=cookie) as response:
                paper = json.load(response)
            assert paper["content"] == DRAFT and paper["incoming_content"] == CANONICAL
            assert paper["sync_state"] == "behind"
    with request(f"/api/projects/{fixture['project_id']}", cookie=cookie) as response:
        graph = json.load(response)["graph"]
    assert graph["nodes"]["hyp/recovery-keeps-history"]["statement"]
    with request("/api/team/space", cookie=cookie) as response:
        assert json.load(response)["space_name"] == "Installed update retained HTTP work"
    pid = int(run(["systemctl", "show", "rcp.service", "--property=MainPID", "--value"]).stdout)
    assert pid > 0 and Path(f"/proc/{pid}").stat().st_uid == pwd.getpwnam("rcp").pw_uid
    assert canonical_patches(fixture) == fixture["canonical_patches"]


def canonical_patches(fixture: dict) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (Path(fixture["research"]) / "patches").iterdir()
    }


def install_hook() -> None:
    (site,) = (SUPERVISOR / "lib").glob("python*/site-packages")
    shutil.copyfile(ROOT / "tests/server_installed_upgrade_hook.py", site / "sitecustomize.py")
    (site / "sitecustomize.py").chmod(0o644)


def select(
    bundle: Path, *, observe: bool = False, fail: bool = False, reject_project: str | None = None
) -> dict:
    write_json(
        ROOT / "selection.json",
        {
            "bundle": str(bundle),
            "observe": observe,
            "fail": fail,
            "reject_project": reject_project,
        },
    )
    return json.loads(bundle.with_name(bundle.name + ".receipt.json").read_text())


def bundle_identity(bundle: Path) -> dict:
    from zipfile import ZipFile

    provenance = json.loads(bundle.with_name(bundle.name + ".receipt.json").read_text())
    with ZipFile(next(bundle.glob("rcp-*.whl"))) as archive:
        metadata = next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        version = next(
            line.removeprefix("Version: ")
            for line in archive.read(metadata).decode().splitlines()
            if line.startswith("Version: ")
        )
    (site,) = (SUPERVISOR / "lib").glob("python*/site-packages")
    sys.path.insert(0, str(site))
    from rcp_supervisor.releases import verify_release

    verified = verify_release(bundle)
    assert verified.manifest_sha256 == provenance["manifest_sha256"]
    assert re.fullmatch(r"[0-9a-f]{40}", provenance["full_commit"])
    assert provenance["full_commit"].startswith(verified.commit)
    return {
        "manifest_sha256": verified.manifest_sha256,
        "commit": provenance["full_commit"],
        "version": version,
        "supervisor_version": verified.supervisor_version,
    }


def selected_supervisor_version() -> str:
    return run(
        [
            str(SUPERVISOR / "bin/python"),
            "-I",
            "-c",
            "import rcp_supervisor; print(rcp_supervisor.__version__)",
        ]
    ).stdout.strip()


def completed_report(
    base: Path,
    candidate: Path,
    input_sha256: str,
    procedure: str,
    *,
    input_kind: str = "synthetic-fixture",
) -> dict:
    assert re.fullmatch(r"[0-9a-f]{64}", input_sha256)
    assert procedure in {"graceful", "stopped-source"}
    source, target = bundle_identity(base), bundle_identity(candidate)
    supervisor = selected_supervisor_version()
    assert supervisor == target["supervisor_version"]
    selected = json.loads(SELECTED.read_text())
    assert selected["manifest_sha256"] == target["manifest_sha256"]
    records = [json.loads(path.read_text()) for path in OPERATIONS.glob("*.json")]
    committed = [
        record
        for record in records
        if record["phase"] == "committed"
        and record["previous"]["manifest_sha256"] == source["manifest_sha256"]
        and record["target"]["manifest_sha256"] == target["manifest_sha256"]
    ]
    assert committed, "No committed journal binds the verified source and candidate."
    rollback = json.loads((ROOT / "rollback-exact.json").read_text())
    assert any(
        record["operation_id"] == rollback["operation_id"]
        and record["phase"] == "rolled_back"
        and record["previous"]["manifest_sha256"] == source["manifest_sha256"]
        and record["target"]["manifest_sha256"] == target["manifest_sha256"]
        for record in records
    )
    running = wait_health()
    assert running["running_commit"] == target["commit"]
    assert running["version"] == target["version"]
    return {
        "version": 1,
        "journey": "installed-update",
        "status": "passed",
        "source": {key: value for key, value in source.items() if key != "supervisor_version"},
        "candidate": target,
        "input_sha256": input_sha256,
        "input_kind": input_kind,
        "procedure": procedure,
        "supervisor_version": supervisor,
        "journal": {
            "phase": committed[-1]["phase"],
            "previous_manifest_sha256": committed[-1]["previous"]["manifest_sha256"],
            "target_manifest_sha256": committed[-1]["target"]["manifest_sha256"],
        },
        "serving": {
            "status": running["status"],
            "commit": running["running_commit"],
            "version": running["version"],
        },
        "rollback_exact": True,
        "retry_committed": True,
        "rollback_details": rollback,
    }


def retained_rows(path: Path, *, insert: bool = False) -> dict:
    tables = json.loads(path.read_text())["tables"]
    assert set(tables) == {"project_transfer_requests", "project_transfer_uploads"}
    mode = "rw" if insert else "ro"
    with (
        closing(
            sqlite3.connect(f"{(DATA / 'rcp.sqlite3').as_uri()}?mode={mode}", uri=True)
        ) as database,
        database,
    ):
        database.row_factory = sqlite3.Row
        for table, rows in tables.items():
            for row in rows:
                if insert:
                    columns = ", ".join(row)
                    placeholders = ", ".join("?" for _ in row)
                    database.execute(
                        f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
                        tuple(row.values()),
                    )
                actual = database.execute(
                    f"SELECT {', '.join(row)} FROM {table} WHERE request_id = ?",
                    (row["request_id"],),
                ).fetchone()
                assert actual is not None and dict(actual) == row
    return tables


def fault_sentinel() -> None:
    path = DATA / "installed-upgrade-fault-sentinel"
    with path.open("x") as stream:
        stream.write("original fixture sentinel\n")
    owner = DATA.stat()
    os.chown(path, owner.st_uid, owner.st_gid)
    path.chmod(0o600)


def remove_fault_sentinel() -> None:
    path = DATA / "installed-upgrade-fault-sentinel"
    assert path.read_text() == "original fixture sentinel\n"
    path.unlink()


def retained_transfer_state(previous: dict | None = None) -> dict:
    result = {}
    with closing(sqlite3.connect(f"file:{DATA / 'rcp.sqlite3'}?mode=ro", uri=True)) as database:
        for table in ("project_transfer_requests", "project_transfer_uploads"):
            columns = (
                previous[table]["columns"]
                if previous is not None
                else [row[1] for row in database.execute(f"PRAGMA table_info({table})")]
            )
            rows = database.execute(
                f"SELECT {', '.join(columns)} FROM {table} ORDER BY request_id"
            ).fetchall()
            result[table] = {"columns": columns, "rows": rows}
    return result


def assert_identity(expected: dict, selected: dict) -> None:
    running = wait_health()
    assert running["space_id"] == expected["space_id"]
    assert running["running_commit"] == selected["commit"]
    assert running["version"] == selected["version_string"]
    current = json.loads(SELECTED.read_text())
    assert current == selected
    assert os.readlink("/etc/rcp/current") == selected["release_directory"]
    with closing(sqlite3.connect(f"file:{DATA / 'rcp.sqlite3'}?mode=ro", uri=True)) as database:
        assert database.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        if "project_ids" in expected:
            assert {row[0] for row in database.execute("SELECT project_id FROM projects")} == set(
                expected["project_ids"]
            )
    for name, digest in expected.get("canonical_files", {}).items():
        assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == digest


def historical_maintenance_failure(base: Path, candidate: Path, expected: dict) -> dict:
    selected = json.loads(SELECTED.read_text())
    assert selected["manifest_sha256"] == bundle_identity(base)["manifest_sha256"]
    target = select(candidate)
    retained = retained_transfer_state()
    assert selected_supervisor_version() == bundle_identity(candidate)["supervisor_version"]
    confirmation = f"{target['tag']}:{target['manifest_sha256']}"
    before = set(OPERATIONS.glob("*.json"))
    failed = operator("update", "--confirm-target", confirmation, expected=1)
    added = set(OPERATIONS.glob("*.json")) - before
    assert len(added) == 1
    aborted = json.loads(added.pop().read_text())
    assert aborted["phase"] == "aborted"
    assert aborted["previous"] == selected
    diagnostics = run(["journalctl", "-u", "rcp.service", "--no-pager", "-o", "cat"]).stdout
    diagnostics += failed.stdout + failed.stderr
    diagnostics += "\n".join(
        path.read_text() for path in Path("/etc/rcp/supervisor/logs").glob("*.log")
    )
    assert "Traceback (most recent call last)" in diagnostics
    assert "This transfer began before RCP was updated. Restart the transfer." in diagnostics
    assert_identity(expected, selected)
    assert retained_transfer_state(retained) == retained
    return {"ordinary_attempt": {"phase": aborted["phase"], "historical_format_refused": True}}


def update_journey(
    base: Path,
    candidate: Path,
    expected: dict,
    procedure: str,
    *,
    rows: Path | None = None,
) -> dict:
    selected = json.loads(SELECTED.read_text())
    assert selected["manifest_sha256"] == bundle_identity(base)["manifest_sha256"]
    target = select(candidate)
    retained = retained_transfer_state()
    assert selected_supervisor_version() == bundle_identity(candidate)["supervisor_version"]
    confirmation = f"{target['tag']}:{target['manifest_sha256']}"
    arguments = ("--stopped-source",) if procedure == "stopped-source" else ()
    if arguments:
        run(["systemctl", "stop", "rcp.service"])
    fault_sentinel()
    select(candidate, observe=True, fail=True)
    failed = operator("update", *arguments, "--confirm-target", confirmation, expected=1)
    assert "installed-upgrade intentional candidate failure" in failed.stdout
    exact = json.loads((ROOT / "rollback-exact.json").read_text())
    journal = json.loads((OPERATIONS / f"{exact['operation_id']}.json").read_text())
    assert journal["phase"] == "rolled_back"
    assert exact["roots"] >= 1
    assert_identity(expected, selected)
    assert retained_transfer_state(retained) == retained
    remove_fault_sentinel()
    if rows is not None:
        retained_rows(rows)
    if arguments:
        run(["systemctl", "stop", "rcp.service"])
    select(candidate, observe=True)
    operator("update", *arguments, "--confirm-target", confirmation)
    current = json.loads(SELECTED.read_text())
    assert_identity(expected, current)
    assert retained_transfer_state(retained) == retained
    if rows is not None:
        retained_rows(rows)
    return {"retained_rows_unchanged": True}


def prepare_guest(base: Path, candidate: Path, token: str, uid: int, gid: int) -> None:
    preflight(guest_token=token)
    if uid <= 0 or gid <= 0:
        raise RuntimeError("Private state requires a non-root service identity.")
    os.umask(0o022)
    prepare_toolchain()
    run(["groupadd", "--gid", str(gid), "rcp"])
    run(
        [
            "useradd",
            "--uid",
            str(uid),
            "--gid",
            str(gid),
            "--create-home",
            "--home-dir",
            "/home/rcp",
            "--shell",
            "/bin/bash",
            "--password",
            "*NP*",
            "rcp",
        ]
    )
    install_source(base, candidate, guest_token=token)
    base, candidate = ROOT / "bundles/base", ROOT / "bundles/target"
    select(candidate)
    run(
        [
            str(SUPERVISOR / "bin/python"),
            "-I",
            str(SCRIPT),
            "prepare-candidate",
            "--guest-token",
            token,
        ],
        timeout=1200,
    )
    run(["systemctl", "stop", "rcp.service"])
    write_json(
        ROOT / "state/prepared.json",
        {
            "guest_token": token,
            "source_manifest_sha256": bundle_identity(base)["manifest_sha256"],
            "candidate_manifest_sha256": bundle_identity(candidate)["manifest_sha256"],
        },
    )


def private_drive(
    base: Path, candidate: Path, output: Path, manifest: Path, token: str, procedure: str
) -> None:
    preflight(guest_token=token, prepared=True)
    (site,) = (SUPERVISOR / "lib").glob("python*/site-packages")
    sys.path.insert(0, str(site))
    from rcp_supervisor.checkpoint import SnapshotRoot, create_checkpoint, restore_checkpoint

    from tests.server_update_rehearsal import tree_digest, validate_private_state

    prepare_toolchain()
    prepared = json.loads((ROOT / "state/prepared.json").read_text())
    source, target = bundle_identity(base), bundle_identity(candidate)
    assert source["manifest_sha256"] == prepared["source_manifest_sha256"]
    assert target["manifest_sha256"] == prepared["candidate_manifest_sha256"]
    state = validate_private_state(manifest, source["manifest_sha256"])
    roots = [state["data"], *state["local_roots"]]
    assert Path(state["data"]["destination"]) == DATA
    run(["systemctl", "stop", "rcp.service"])
    assert service_pid() == 0
    for item in roots:
        destination = Path(item["destination"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            destination.mkdir(mode=0o700)
            owner = Path(item["snapshot"]).stat()
            os.chown(destination, owner.st_uid, owner.st_gid)
    checkpoint = create_checkpoint(
        ROOT / "private-import",
        tuple(SnapshotRoot(Path(item["destination"]), Path(item["snapshot"])) for item in roots),
        boundary_sha256=state["input_sha256"],
    )
    restore_checkpoint(checkpoint)
    assert DATA.stat().st_uid == pwd.getpwnam("rcp").pw_uid
    for item in roots:
        assert tree_digest(Path(item["destination"])) == item["tree_sha256"]
    run(["systemctl", "start", "rcp.service"])
    selected = json.loads(SELECTED.read_text())
    assert_identity(state["expected"], selected)
    select(ROOT / "bundles/target")
    operator("supervisor", "update")
    install_hook()
    assert selected_supervisor_version() == target["supervisor_version"]
    diagnostics = update_journey(
        ROOT / "bundles/base", ROOT / "bundles/target", state["expected"], procedure
    )
    write_json(
        output / "result.json",
        {
            **completed_report(
                base,
                candidate,
                state["input_sha256"],
                procedure,
                input_kind="captured-private-state",
            ),
            **diagnostics,
        },
    )


def operator(*arguments: str, expected: int = 0) -> subprocess.CompletedProcess:
    """Only event envelopes are persisted, never bootstrap codes, cookies or fixture
    tokens.
    """
    result = subprocess.run(
        ["/usr/local/bin/rcp", "server", *arguments, "--machine-readable"],
        text=True,
        capture_output=True,
        timeout=1200,
    )
    log = ROOT / "operator-events.jsonl"
    with log.open("a") as stream:
        stream.write(result.stdout)
    assert result.returncode == expected, result.stdout + result.stderr
    return result


def step_fields(result: subprocess.CompletedProcess) -> list[dict]:
    return json.loads(result.stdout.splitlines()[-1])["step"]["fields"]


def service_pid() -> int:
    return int(run(["systemctl", "show", "rcp.service", "--property=MainPID", "--value"]).stdout)


def candidate_rehearses() -> bool:
    """This interpreter runs the candidate wheel; ask it as the supervisor would."""
    capability = json.loads(
        run([sys.executable, "-I", "-m", "rcp.server_ops.deployment", "capabilities"]).stdout
    )
    return "update-rehearsal" in capability["commands"]


def dry_run() -> dict:
    """The unconfirmed update rehearses on a copy and changes nothing it serves from."""
    roots = (
        Path("/home/rcp/rcp-server/update-checkpoints"),
        Path("/home/rcp/rcp-server/releases"),
    )
    before = {
        "pid": service_pid(),
        "selected": SELECTED.read_bytes(),
        "current": os.readlink("/etc/rcp/current"),
        "entries": {str(root): sorted(path.name for path in root.iterdir()) for root in roots},
    }
    fields = step_fields(operator("update", expected=3))
    after = {
        "pid": service_pid(),
        "selected": SELECTED.read_bytes(),
        "current": os.readlink("/etc/rcp/current"),
        "entries": {str(root): sorted(path.name for path in root.iterdir()) for root in roots},
    }
    assert after == before, (before, after)
    wait_health()
    verdict = next(field["value"] for field in fields if field["name"] == "update_rehearsal")
    assert verdict == "ready", fields
    warnings = [field["value"] for field in fields if field["name"] == "update_warning"]
    assert warnings == [], fields
    return {"verdict": verdict, "warnings": warnings, "service_unchanged": True}


def _backend_stage() -> dict[str, str]:
    """The running release's spelling of a stage on the backend: by host before 0.4.41."""
    from rcp.storage import AgentTaskRecord

    if "stage_machine_id" in AgentTaskRecord.model_fields:
        return {"stage_machine_id": "backend"}
    return {"stage_host": ""}


def seed_question_followup(data_dir: Path, fixture: dict) -> dict:
    """Admit an answered question's follow-up through the store's own path.

    Releases before 0.4.28 compared turn scopes and take the scope argument. The task is
    settled so no service launch or maintenance drain depends on a provider.
    """
    from rcp.storage import AgentTaskRecord, AppStore

    if not hasattr(AppStore, "admit_chat_question_followup"):
        return {"followup": "unsupported"}
    from rcp.agents.write_scope import ProjectWriteScope
    from rcp.core.models import AuthorizedHuman
    from rcp.service import RunRequest, resolve_dispatch_authority
    from rcp.storage.question_models import QuestionOrigin

    store = AppStore(data_dir / "rcp.sqlite3")
    member = store.space_user(fixture["member_id"])
    assert member is not None
    actor = AuthorizedHuman(
        space_id=store.space_id, user_id=member.user_id, display_name=member.display_name
    )
    operation_id = str(uuid.uuid4())
    run_request = RunRequest(
        provider="codex",
        run_on="server",
        chat_scope="project",
        chat_id=str(uuid.uuid4()),
        message="Which comparison?",
        mode="work",
        run_truth_scope=[],
    )
    stage = str(data_dir / "run-stage" / operation_id)
    on_backend = (
        {"machine_id": "backend"}
        if "machine_id" in inspect.signature(ProjectWriteScope.create).parameters
        else {"execution_machine": "server", "execution_host": ""}
    )
    scope = ProjectWriteScope.create(
        project_id=fixture["project_id"],
        **on_backend,
        capability="work_auto",
        stage_root=stage,
        workspace_root=str(Path(stage) / "workspace"),
        repositories=[],
        protected_write_paths=[str(data_dir)],
    )
    task = store.create_agent_task(
        AgentTaskRecord(
            operation_id=operation_id,
            project_id=fixture["project_id"],
            kind="project_chat",
            status="queued",
            request=run_request.model_dump(mode="json"),
            created_at=store.now(),
            updated_at=store.now(),
            status_message="Queued",
            authorized_by=actor,
            dispatch_authority=resolve_dispatch_authority("project_chat", run_request),
        )
    )
    store.mark_agent_task_running(operation_id)
    store.checkpoint_agent_task(
        operation_id, native_session_id="upgrade-session", stage_root=stage, **_backend_stage()
    )
    old_binding = (
        "continuation_binding" in inspect.signature(store.bind_agent_task_write_scope).parameters
    )
    store.bind_agent_task_write_scope(
        operation_id,
        project_id=task.project_id,
        **_backend_stage(),
        stage_root=stage,
        fingerprint=scope.fingerprint,
        **({"continuation_binding": False} if old_binding else {}),
    )
    store.complete_agent_task(operation_id, applied_revision=None, result={})
    question = store.create_or_get_question(
        origin=QuestionOrigin(
            owner_kind="chat",
            project_id=task.project_id,
            owner_id=run_request.chat_id,
            operation_id=operation_id,
            provider="codex",
            native_session_id="upgrade-session",
            stage_root=stage,
            **_backend_stage(),
            capability="work_auto",
            write_scope_fingerprint=scope.fingerprint,
            graph_target=task.graph_target,
        ),
        key="comparison",
        question="Which comparison?",
    )
    store.answer_question(question.question_id, answer="Compare both.", resolved_by=actor)
    followup = store.admit_chat_question_followup(question.question_id)
    assert followup is not None
    store.complete_agent_task(followup.operation_id, applied_revision=None, result={})
    close = getattr(store, "close", None)
    if close is not None:
        close()
    return {"followup": "seeded", "operation_id": followup.operation_id}


def assert_followup(fixture: dict, followup: dict) -> None:
    if followup["followup"] == "unsupported":
        return
    path = f"/api/projects/{fixture['project_id']}/tasks/{followup['operation_id']}"
    with request(path, cookie=session(fixture)) as response:
        task = json.load(response)
    assert task["operation_id"] == followup["operation_id"], task
    assert task["status"] == "succeeded", task
    followup["served_after_update"] = True


def check_upgraded_state(fixture: dict, current: dict) -> dict:
    """The candidate's first reads and launches of what the previous release left.

    Space-wide reads come first, before any project opens. Then, with the service
    stopped, every queued turn meets launch validation and the schedule runs once.
    """
    from tests.server_upgrade_state import assert_space_reads

    seeded = fixture["upgrade_state"]
    assert_space_reads(request, fixture, seeded, session(fixture))
    candidate_python = str(Path(current["release_directory"]) / ".venv/bin/python")
    run(["systemctl", "stop", "rcp.service"])
    service([candidate_python, "-I", str(SCRIPT), "check-launches"])
    run(["systemctl", "start", "rcp.service"])
    wait_health()
    launches = json.loads((ROOT / "state/launches.json").read_text())
    queued = json.loads((ROOT / "state/consolidation.json").read_text())["queued_operation_id"]
    if queued is not None:
        assert queued in launches["consolidation_queued"], launches
    if seeded["branch_id"] is not None:
        assert launches["admitted"], launches
    return launches


def assert_quiet_service(since: float, phase: str, output: Path) -> None:
    """Fail on an application ERROR or traceback the service journal holds for one phase.

    The service logs `LEVEL logger: message` to stderr, and uvicorn logs
    `ERROR:` lines. The phase's lines stay in the evidence either way.
    """
    lines = run(
        ["journalctl", "-u", "rcp.service", "--no-pager", "-o", "cat", f"--since=@{int(since)}"]
    ).stdout.splitlines()
    (output / f"service-{phase}.log").write_text("\n".join(lines) + "\n")
    unexpected = [
        line
        for line in lines
        if line.startswith(("ERROR", "CRITICAL")) or line.startswith("Traceback (most recent")
    ]
    assert not unexpected, (phase, unexpected[:20])


def backup() -> None:
    result = service(["/usr/local/bin/rcp", "server", "backup", "run", "--machine-readable"])
    fields = {
        field["name"]: field["value"]
        for line in result.stdout.splitlines()
        for field in json.loads(line).get("step", {}).get("fields", [])
    }
    assert fields["backup_status"] == "protected", (fields, result.stderr[-4000:])
    assert fields["uncaptured_projects"] == 0, fields


def seed_turn_artifact(data_dir: Path, fixture: dict, label: str) -> dict:
    """Mirror this interpreter's chat completion; HTTP Keep owns the kept shape.

    v0.4.5-v0.4.8 load from the task's recorded stage layout, then Keep copies the bytes
    and records kept_filename.
    """
    from rcp.artifacts import descriptor_for
    from rcp.core.models import AuthorizedHuman
    from rcp.storage import AgentTaskRecord, AppStore

    store = AppStore(data_dir / "rcp.sqlite3")
    operation_id, chat_id = str(uuid.uuid4()), str(uuid.uuid4())
    name = f"{label}-turn.svg"
    content = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="40">'
        f'<text x="5" y="25">{label} kept turn</text></svg>'
    ).encode()
    descriptor = descriptor_for(
        operation_id, name, media_type="image/svg+xml", size_bytes=len(content)
    )
    now = store.now()
    stage = data_dir / "run-stage" / operation_id
    stage.mkdir(parents=True, mode=0o700)
    member = store.space_user(fixture["member_id"])
    assert member is not None
    task = AgentTaskRecord(
        operation_id=operation_id,
        project_id=fixture["project_id"],
        kind="project_chat",
        status="running",
        request={
            "mode": "discuss",
            "chat_scope": "project",
            "chat_id": chat_id,
            "message": "Produce a turn artifact.",
        },
        created_at=now,
        updated_at=now,
        status_message="Producing upgrade fixture artifact",
        authorized_by=AuthorizedHuman(
            space_id=store.space_id, user_id=member.user_id, display_name=member.display_name
        ),
        **_backend_stage(),
        stage_root=str(stage),
    )
    store.create_agent_task(task)
    store.record_agent_task_receipt(
        operation_id,
        "operation_created",
        {"kind": task.kind, "attempt": task.attempt, "has_parent": False, "resumed": False},
    )
    if hasattr(store, "create_artifact"):
        from rcp.limits import RUN_STAGE_RETENTION_DAYS
        from rcp.storage import Artifact

        storage = "artifact_store"
        store.create_artifact(
            Artifact(
                artifact_id=descriptor.artifact_id,
                project_id=task.project_id,
                supplier="turn",
                supplier_id=operation_id,
                source_name=name,
                media_type=descriptor.media_type,
                created_at=now,
                expires_at=(
                    datetime.fromisoformat(now) + timedelta(days=RUN_STAGE_RETENTION_DAYS)
                ).isoformat(),
                origin_operation_id=operation_id,
                chat_id=chat_id,
            ),
            data=content,
        )
    else:
        from rcp.runs.chat import _local_chat_artifact_directory

        storage = "stage_file"
        directory = _local_chat_artifact_directory(store, task, operation_id)
        directory.mkdir(parents=True, mode=0o700)
        (directory / name).write_bytes(content)
    store.complete_agent_task(
        operation_id,
        applied_revision=None,
        result={"artifacts": [descriptor.model_dump(mode="json")]},
    )
    pending_fork = None
    if label == "base":
        from tests.server_upgrade_state import seed_pending_chat_fork

        pending_fork = seed_pending_chat_fork(store, task.project_id, chat_id, operation_id)
    close = getattr(store, "close", None)
    if close is not None:
        close()
    return {
        "kept_artifact": "seeded",
        "pending_fork": pending_fork,
        "storage": storage,
        "operation_id": operation_id,
        "artifact_id": descriptor.artifact_id,
        "sha256": hashlib.sha256(content).hexdigest(),
    }


def seed_followup() -> None:
    fixture = json.loads((ROOT / "state/fixture.json").read_text())
    write_json(ROOT / "state/question-followup.json", seed_question_followup(DATA, fixture))


def seed_artifact(label: str) -> None:
    fixture = json.loads((ROOT / "state/fixture.json").read_text())
    artifact = seed_turn_artifact(DATA, fixture, label)
    write_json(ROOT / f"state/{label}-artifact.json", artifact)


def keep_artifact(fixture: dict, artifact: dict) -> None:
    path = (
        f"/api/projects/{fixture['project_id']}/tasks/{artifact['operation_id']}"
        f"/artifacts/{artifact['artifact_id']}/keep"
    )
    with request(path, method="POST", cookie=session(fixture)) as response:
        assert response.status == 200
        kept = json.load(response)
    assert kept["kept_at"], kept
    if artifact["storage"] == "artifact_store":
        assert kept.get("kept_filename") is None, kept
    else:
        assert kept["kept_filename"], kept
    artifact.update(kept_artifact="kept", kept_at=kept["kept_at"])
    print(json.dumps(artifact), flush=True)


def assert_kept_artifact(fixture: dict, artifact: dict) -> None:
    base = f"/api/projects/{fixture['project_id']}"
    cookie = session(fixture)
    with request(f"{base}/artifacts", cookie=cookie) as response:
        entries = json.load(response)
    (entry,) = [item for item in entries if item["artifact_id"] == artifact["artifact_id"]]
    assert entry["available"], entry
    with request(f"{base}/tasks/{artifact['operation_id']}", cookie=cookie) as response:
        (descriptor,) = json.load(response)["result"]["artifacts"]
    assert descriptor["kept_at"] == artifact["kept_at"], descriptor
    with request(
        f"{base}/tasks/{artifact['operation_id']}/artifacts/{artifact['artifact_id']}/content",
        cookie=cookie,
    ) as response:
        assert hashlib.sha256(response.read()).hexdigest() == artifact["sha256"]
    if artifact.get("pending_fork"):
        with request(f"{base}/chats/{artifact['pending_fork']}", cookie=cookie) as response:
            fork = json.load(response)
        assert fork["origin"]["source_operation_id"] == artifact["operation_id"], fork
        assert fork["messages"] == [], fork
    artifact.update(listed_as_kept=True, content_verified=True)


def seed() -> None:
    """Runs with the old release's interpreter as its actual service account.

    The cross-root hardlink stays within an excluded canonical file, so the backup stays
    complete. Releases before 0.4.36 name a login by provider and host, not by key;
    since 0.4.36 a member defaults to their own login.
    """
    from rcp.storage import AppStore
    from tests.server_upgrade_scratch import build_scratch_wheel, populate_agent_scratch
    from tests.supervisor_reboot_data import prepare_data

    token = json.loads((ROOT / "state/enrolled.json").read_text())["token"]
    fixture = prepare_data(DATA, PROJECTS, member_token=token, empty_branch=True)
    (ROOT / "state/enrolled.json").unlink()
    wheel = build_scratch_wheel(ROOT / "state")
    populate_agent_scratch(DATA, Path(fixture["research"]), wheel)
    os.replace(
        Path(fixture["research"]) / "scratch-package-link",
        Path(fixture["research"]) / ".agent-run.lock",
    )
    for relative, content in {
        "providers/claude/qualification/setup-token": "synthetic-login\n",
        "jobs/completed/receipt.json": '{"status":"completed"}',
        "terminals/qualification/session.log": "retained terminal\n",
    }.items():
        path = DATA / relative
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(content)
        path.chmod(0o600)
    (Path(fixture["research"]) / "cursors.json").write_text("{}")
    empty_patches = Path(fixture["empty_patches"])
    assert empty_patches.is_dir() and not list(empty_patches.iterdir())
    store = AppStore(DATA / "rcp.sqlite3")
    if "key" in inspect.signature(store.mark_provider_login_verified).parameters:
        from rcp.storage.models import MACHINE_LOGIN_ID

        try:
            from rcp.machine_cards import BACKEND_MACHINE_ID as machine
            from rcp.machine_cards import LoginKey
        except ImportError:
            from rcp.storage.models import LoginKey

            machine = ""
        codex, claude = (
            (LoginKey(provider, machine, MACHINE_LOGIN_ID),) for provider in ("codex", "claude")
        )
    else:
        machine = ""
        codex, claude = ("codex", ""), ("claude", "")
    store.mark_provider_login_verified(
        *codex, member_id=fixture["member_id"], detail="Synthetic offline login fixture"
    )
    if hasattr(store, "set_provider_login_setting"):
        store.set_provider_login_setting(fixture["member_id"], "codex", machine, "shared")
    store.mark_provider_login_signed_out(
        *claude,
        member_id=fixture["member_id"],
        source="sign_out",
        detail="A replacement login is awaiting verification.",
    )
    for name in ("facts", "paper"):
        (Path(fixture["research"]) / name).mkdir(exist_ok=True, mode=0o700)
    from tests.server_upgrade_paper import seed_legacy_paper

    fixture["paper"] = seed_legacy_paper(DATA, fixture)
    from tests.server_upgrade_codex import seed_codex_home

    fixture["codex_home"] = seed_codex_home(DATA, fixture["member_id"])
    write_json(ROOT / "state/fixture.json", fixture)


def setup() -> None:
    """Runs under the historical wheel, not the checkout's RCP. The historical installer
    must supply both entry points; they are never replaced with test launchers.
    """
    from tests import supervisor_reboot_guest as guest

    guest.ROOT = ROOT
    guest.STATE = ROOT / "state"
    guest.setup()
    from rcp.server_ops.install import _wrapper_text
    from rcp.server_ops.layout import DEFAULT_SERVER_LAYOUT

    assert Path("/usr/local/bin/rcp").read_text() == _wrapper_text(DEFAULT_SERVER_LAYOUT)
    assert Path("/usr/local/bin/rcp-supervisor").read_text() == (
        '#!/bin/sh\nset -eu\numask 077\nexec /etc/rcp/supervisor/current/bin/rcp-supervisor "$@"\n'
    )
    dropin = Path("/etc/systemd/system/rcp.service.d")
    dropin.mkdir()
    (dropin / "installed-upgrade.conf").write_text(
        "[Service]\nExecStart=\n"
        f"ExecStart=/usr/local/bin/rcp serve --host 127.0.0.1 --port {PORT} --web-assets prebuilt\n"
    )
    run(["systemctl", "daemon-reload"])


def prepare_toolchain() -> None:
    """CI installs the documented pinned uv rather than trusting setup-uv's runner-owned
    binary.
    """
    uv = Path("/usr/local/bin/uv").resolve(strict=True)
    for path in (uv, *uv.parents):
        info = path.stat()
        kind = stat.S_ISREG if path == uv else stat.S_ISDIR
        if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError("Install the documented root-owned uv before the journey.")
    for name in tuple(os.environ):
        if name.startswith(("UV_", "PYTHON", "PIP_")) or name in {"VIRTUAL_ENV", "CONDA_PREFIX"}:
            del os.environ[name]
    os.environ["PATH"] = "/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def install_source(
    base: Path, candidate: Path, *, guest_token: str | None = None
) -> tuple[dict, str]:
    ROOT.mkdir(mode=0o755)
    (ROOT / "tests").mkdir(mode=0o755)
    workspace = Path(__file__).resolve().parents[1]
    for name in (
        "__init__.py",
        "helpers.py",
        "server_installed_upgrade.py",
        "server_installed_upgrade_hook.py",
        "server_update_rehearsal.py",
        "server_upgrade_paper.py",
        "server_upgrade_codex.py",
        "server_upgrade_state.py",
        "server_upgrade_scratch.py",
        "supervisor_reboot_guest.py",
        "supervisor_reboot_data.py",
        "supervisor_reboot_vm.py",
    ):
        shutil.copyfile(workspace / "tests" / name, ROOT / "tests" / name)
    (ROOT / "bundles").mkdir(mode=0o755)
    for name, source in (("base", base), ("target", candidate)):
        shutil.copytree(source, ROOT / "bundles" / name)
        shutil.copyfile(
            source.with_name(source.name + ".receipt.json"),
            ROOT / "bundles" / f"{name}.receipt.json",
        )
    base, candidate = ROOT / "bundles/base", ROOT / "bundles/target"
    python = ROOT / "bootstrap/bin/python"
    run(["uv", "venv", "--managed-python", "--python", "3.12", str(python.parent.parent)])
    run(
        [
            "uv",
            "pip",
            "sync",
            "--python",
            str(python),
            "--require-hashes",
            "--only-binary",
            ":all:",
            str(base / "requirements.lock.txt"),
        ],
        timeout=600,
    )
    run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            "--no-deps",
            *map(str, base.glob("*.whl")),
        ]
    )
    helper = [str(python), "-I", str(SCRIPT), "setup"]
    if guest_token is not None:
        helper.extend(["--guest-token", guest_token])
    run(helper, timeout=1200)
    select(base)
    install_hook()
    first = operator("install", "--team-name", "Installed upgrade", expected=3)
    events = [json.loads(line) for line in first.stdout.splitlines()]
    (action,) = events[-1]["step"]["actions"]
    code = initialize_team(action)
    operator("install", "--team-name", "Installed upgrade")
    wait_health()
    selected = json.loads(SELECTED.read_text())
    return selected, code


def drive(
    base: Path, candidate: Path, output: Path, tag: str, *, production_corpus: str | None = None
) -> None:
    """Root-owned fixture paths need service-account traversal. v0.4.19 read its project
    list only at startup, so the base release is restarted after seeding. The new
    supervisor is installed independently, not patched in its wheel. The final backup
    check runs after cleanup checks, because the restart's startup guard keeps its
    own logs.
    """
    preflight()
    os.umask(0o022)
    prepare_toolchain()
    selected, code = install_source(base, candidate)
    base, candidate = ROOT / "bundles/base", ROOT / "bundles/target"
    with request(
        "/api/team/enroll", body={"code": code, "display_name": "Upgrade researcher"}, method="POST"
    ) as response:
        token = json.load(response)["token"]
    write_json(ROOT / "state/enrolled.json", {"token": token}, service_owned=True)
    selected = json.loads(SELECTED.read_text())
    old_python = str(Path(selected["release_directory"]) / ".venv/bin/python")
    service([old_python, "-I", str(SCRIPT), "seed"])
    run(["systemctl", "restart", "rcp.service"])
    wait_health()
    fixture = json.loads((ROOT / "state/fixture.json").read_text())
    cookie = session(fixture)
    with request(
        "/api/team/space",
        method="PATCH",
        body={"name": "Installed update retained HTTP work"},
        cookie=cookie,
    ) as response:
        assert response.status == 200
    assert_serves(fixture, selected["version_string"])
    if fixture["paper"]["writer"] == "tree":
        from tests.server_upgrade_paper import seed_tree_paper

        fixture["paper"] = seed_tree_paper(request, fixture, cookie)
        write_json(ROOT / "state/fixture.json", fixture, service_owned=True)
    from tests.server_upgrade_state import seed_edited_branch, seed_space_state

    fixture["upgrade_state"] = seed_space_state(request, fixture, cookie)
    fixture["canonical_patches"] = canonical_patches(fixture)
    write_json(ROOT / "state/fixture.json", fixture, service_owned=True)
    destination = Path("/var/backups/rcp-installed-upgrade")
    destination.mkdir(mode=0o700)
    account = pwd.getpwnam("rcp")
    os.chown(destination, account.pw_uid, account.pw_gid)
    operator(
        "backup",
        "configure",
        "--destination",
        str(destination),
        "--schedule",
        "02:00",
        "--retention",
        "2",
        "--confirm",
    )
    backup()
    service(
        [
            old_python,
            "-I",
            "-c",
            (
                "import os, pathlib, py_compile, sysconfig; os.umask(0o002); "
                "stdlib = pathlib.Path(sysconfig.get_path('stdlib')); "
                "cache = stdlib / '__pycache__'; cache.mkdir(exist_ok=True); "
                "py_compile.compile(str(stdlib / '_pydecimal.py'), cfile=str(cache / 'upgrade-dirty.pyc'), doraise=True); "
                "cache.chmod(0o775); (cache / 'upgrade-dirty.pyc').chmod(0o664)"
            ),
        ]
    )
    target = select(candidate)
    if production_corpus is not None:
        assert tag == "v0.4.40", "The retained corpus qualifies the genuine v0.4.40 source."
        rows = (
            Path(__file__).parent
            / "fixtures/production_upgrade_state"
            / production_corpus
            / "rows.json"
        )
        run(["systemctl", "stop", "rcp.service"])
        retained_rows(rows, insert=True)
        run(["systemctl", "start", "rcp.service"])
        assert_serves(fixture, selected["version_string"])
    operator("supervisor", "update")
    install_hook()
    assert selected_supervisor_version() == bundle_identity(candidate)["supervisor_version"]
    assert_serves(fixture, selected["version_string"])
    if production_corpus is not None:
        historical = historical_maintenance_failure(base, candidate, fixture)
        retained_rows(rows)
        diagnostics = update_journey(base, candidate, fixture, "stopped-source", rows=rows)
        write_json(
            output / "result.json",
            {
                **completed_report(
                    base, candidate, hashlib.sha256(rows.read_bytes()).hexdigest(), "stopped-source"
                ),
                **diagnostics,
                **historical,
                "corpus": production_corpus,
                "scaffolding": "synthetic installed application state",
            },
        )
        return
    confirmation = f"{target['tag']}:{target['manifest_sha256']}"
    fault_sentinel()
    select(candidate, observe=True, fail=True)
    failed = operator("update", "--confirm-target", confirmation, expected=1)
    assert "installed-upgrade intentional candidate failure" in failed.stdout, (
        failed.stdout[-4000:] + failed.stderr[-4000:]
    )
    exact = json.loads((ROOT / "rollback-exact.json").read_text())
    journal = json.loads((OPERATIONS / f"{exact['operation_id']}.json").read_text())
    assert journal["phase"] == "rolled_back"
    assert exact["roots"] >= 2
    assert_serves(fixture, selected["version_string"])
    remove_fault_sentinel()
    service([old_python, "-I", str(SCRIPT), "scratch-check"])
    backup()
    service([old_python, "-I", str(SCRIPT), "seed-base-artifact"])
    base_artifact = json.loads((ROOT / "state/base-artifact.json").read_text())
    keep_artifact(fixture, base_artifact)
    run(["systemctl", "stop", "rcp.service"])
    service([old_python, "-I", str(SCRIPT), "seed-question-followup"])
    service([old_python, "-I", str(SCRIPT), "admit-consolidation"])
    run(["systemctl", "start", "rcp.service"])
    wait_health()
    fixture["upgrade_state"]["branch_id"] = seed_edited_branch(request, fixture, session(fixture))
    if tag == "v0.4.36" and fixture["upgrade_state"]["branch_id"] is not None:
        run(["systemctl", "stop", "rcp.service"])
        service(
            [
                old_python,
                "-I",
                str(SCRIPT),
                "seed-shared-workspace",
                fixture["upgrade_state"]["branch_id"],
            ]
        )
        run(["systemctl", "start", "rcp.service"])
        wait_health()
    followup = json.loads((ROOT / "state/question-followup.json").read_text())
    rehearses = candidate_rehearses()
    select(candidate)
    rehearsal = dry_run() if rehearses else {"verdict": "not advertised"}
    rejected = fixture["project_id"] if rehearses else None
    select(candidate, observe=True, reject_project=rejected)
    committed = operator("update", "--confirm-target", confirmation)
    candidate_serving = time.time()
    update_warnings = [
        field["value"] for field in step_fields(committed) if field["name"] == "update_warning"
    ]
    if rejected is not None:
        assert any(rejected in line for line in update_warnings), update_warnings
    current = json.loads(SELECTED.read_text())
    (site,) = (Path(current["release_directory"]) / ".venv/lib").glob("python*/site-packages")
    for path in site.glob("rcp_installed_upgrade_inject.*"):
        path.unlink()
    maintenance_receipt = ROOT / "maintenance-capture.json"
    base_kept_project_uncaptured = "unknown"
    if maintenance_receipt.is_file():
        base_kept_project_uncaptured = next(
            (
                project["status"] == "uncaptured"
                for project in json.loads(maintenance_receipt.read_text())["projects"]
                if project["project_id"] == fixture["project_id"]
            ),
            "unknown",
        )
    records = [json.loads(path.read_text()) for path in OPERATIONS.glob("*.json")]
    assert any(
        record["phase"] == "committed"
        and record["target"]["manifest_sha256"] == target["manifest_sha256"]
        for record in records
    )
    leftovers = [
        *Path("/home/rcp/rcp-server/update-checkpoints").iterdir(),
        *(path for path in Path("/home/rcp").rglob(".rcp-checkpoint-*")),
    ]
    assert leftovers == [], leftovers
    assert not list((DATA / "run-stage").glob("backup-*"))
    assert not list(Path("/etc/rcp/supervisor/logs").glob("*.log"))
    launches = check_upgraded_state(fixture, current)
    from zipfile import ZipFile

    (wheel,) = candidate.glob("rcp-*.whl")
    with ZipFile(wheel) as archive:
        version = next(
            line.removeprefix("Version: ")
            for line in archive.read(
                next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
            )
            .decode()
            .splitlines()
            if line.startswith("Version: ")
        )
    assert_serves(fixture, version)
    assert_kept_artifact(fixture, base_artifact)
    assert_followup(fixture, followup)
    from tests.server_upgrade_paper import (
        assert_current_paper,
        assert_tree_paper,
        seed_current_paper,
    )

    if fixture["paper"]["writer"] == "tree":
        assert_tree_paper(request, fixture, session(fixture))

    current_paper = seed_current_paper(request, fixture, session(fixture))
    run(["systemctl", "restart", "rcp.service"])
    wait_health()
    assert_current_paper(request, fixture, session(fixture), current_paper)
    backup()
    candidate_python = str(Path(current["release_directory"]) / ".venv/bin/python")
    service([candidate_python, "-I", str(SCRIPT), "codex-home-upgrade"])
    service([old_python, "-I", str(SCRIPT), "codex-home-rollback"])
    service([candidate_python, "-I", str(SCRIPT), "seed-candidate-artifact"])
    candidate_artifact = json.loads((ROOT / "state/candidate-artifact.json").read_text())
    keep_artifact(fixture, candidate_artifact)
    assert_kept_artifact(fixture, candidate_artifact)
    service(
        [
            candidate_python,
            "-I",
            str(SCRIPT),
            "scratch-check",
        ]
    )
    for _ in range(3):
        backup()
    assert_quiet_service(candidate_serving, "candidate-serving", output)
    archives = list(destination.glob("*.tar.age"))
    receipts = list(destination.glob("*.tar.age.receipt.json"))
    assert len(archives) == 2, archives
    assert len(receipts) == 2, receipts
    assert not list((DATA / "run-stage").glob("backup-*"))
    assert not list(destination.glob("*.partial"))
    write_json(
        output / "result.json",
        {
            **completed_report(
                base,
                candidate,
                hashlib.sha256((ROOT / "state/fixture.json").read_bytes()).hexdigest(),
                "graceful",
            ),
            "release": tag,
            "candidate_version": version,
            "backup_after_rollback": "protected",
            "kept_artifacts": {"base": base_artifact, "candidate": candidate_artifact},
            "base_maintenance_kept_project_uncaptured": base_kept_project_uncaptured,
            "backup_after_candidate_keep": "protected",
            "question_followup": followup,
            "upgrade_state": {**fixture["upgrade_state"], "launches": launches},
            "paper": {"baseline": fixture["paper"], "current": current_paper},
            "dry_run": rehearsal,
            "injected_backup_rejection": {
                "project_id": rejected,
                "update_warnings": update_warnings,
                "committed": True,
                "project_served_after_update": rejected is not None,
            },
            "codex_home": "upgrade and old-wheel lookup passed"
            if fixture["codex_home"] is not None
            else "base release predates added logins",
            "port": PORT,
        },
    )


def main() -> None:
    """Isolated installed interpreters need only the test helpers, never src/rcp. A
    refusal must never reach cleanup of a pre-existing installation, and uploaded
    artifacts exclude tokens and raw fixture files.
    """
    if len(sys.argv) >= 2 and sys.argv[1] in {
        "setup",
        "prepare-candidate",
        "seed",
        "scratch-check",
        "seed-base-artifact",
        "seed-candidate-artifact",
        "seed-question-followup",
        "admit-consolidation",
        "seed-shared-workspace",
        "check-launches",
        "codex-home-upgrade",
        "codex-home-rollback",
    }:
        guest_token = (
            sys.argv[3] if sys.argv[2:3] == ["--guest-token"] and len(sys.argv) == 4 else None
        )
        if guest_token is not None:
            require_guest(guest_token)
        if (
            sys.platform != "linux"
            or (
                guest_token is None
                and (
                    os.environ.get("GITHUB_ACTIONS") != "true"
                    or os.environ.get("RCP_RUN_INSTALLED_UPGRADE") != "1"
                )
            )
            or ROOT.stat().st_uid != 0
        ):
            raise RuntimeError("Installed helper requires the disposable runner fixture.")
        if sys.argv[1] == "setup":
            setup()
        elif sys.argv[1] == "prepare-candidate":
            from rcp_supervisor.driver import followed_release, prepare_release
            from rcp_supervisor.runtime import SystemRuntime

            runtime = SystemRuntime()
            prepare_release(runtime, followed_release(runtime))
        elif sys.argv[1] == "seed":
            seed()
        elif sys.argv[1] in {"codex-home-upgrade", "codex-home-rollback"}:
            from tests.server_upgrade_codex import check_codex_home

            fixture = json.loads((ROOT / "state/fixture.json").read_text())
            check_codex_home(
                DATA, fixture["codex_home"], migrated=sys.argv[1] == "codex-home-upgrade"
            )
        elif sys.argv[1] == "seed-question-followup":
            seed_followup()
        elif sys.argv[1] == "admit-consolidation":
            from tests.server_upgrade_state import admit_due_consolidation

            fixture = json.loads((ROOT / "state/fixture.json").read_text())
            queued = admit_due_consolidation(DATA) if fixture["upgrade_state"]["schedule"] else None
            write_json(ROOT / "state/consolidation.json", {"queued_operation_id": queued})
        elif sys.argv[1] == "seed-shared-workspace":
            from tests.server_upgrade_state import seed_shared_consolidation_workspace

            fixture = json.loads((ROOT / "state/fixture.json").read_text())
            seed_shared_consolidation_workspace(DATA, fixture["project_id"], sys.argv[2])
        elif sys.argv[1] == "check-launches":
            from tests.server_upgrade_state import check_queued_launches

            write_json(ROOT / "state/launches.json", check_queued_launches(DATA))
        elif sys.argv[1] in {"seed-base-artifact", "seed-candidate-artifact"}:
            seed_artifact(sys.argv[1].removeprefix("seed-").removesuffix("-artifact"))
        else:
            from tests.server_upgrade_scratch import assert_scratch_usable

            assert_scratch_usable(DATA / "run-stage/real-tools")
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "candidate", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--production-corpus", choices=("terminal-transfer",))
    profile.add_argument("--private-state", type=Path)
    profile.add_argument("--prepare-guest", action="store_true")
    parser.add_argument("--guest-token")
    parser.add_argument("--service-uid", type=int)
    parser.add_argument("--service-gid", type=int)
    parser.add_argument("--procedure", choices=("graceful", "stopped-source"), default="graceful")
    arguments = parser.parse_args()
    if (
        arguments.private_state is not None or arguments.prepare_guest
    ) and not arguments.guest_token:
        parser.error("Private rehearsal requires the owned guest token.")
    if arguments.prepare_guest and (arguments.service_uid is None or arguments.service_gid is None):
        parser.error("Guest preparation requires the captured service uid and gid.")
    if arguments.guest_token and arguments.private_state is None and not arguments.prepare_guest:
        parser.error(
            "Guest tokens are accepted only for explicit private preparation or rehearsal."
        )
    preflight(guest_token=arguments.guest_token, prepared=arguments.private_state is not None)
    private = arguments.private_state is not None or arguments.prepare_guest
    arguments.output.mkdir(mode=0o700 if private else 0o755, parents=True, exist_ok=True)
    if private and arguments.output.stat().st_mode & 0o077:
        raise RuntimeError("Private rehearsal output must be accessible only to its owner.")
    try:
        if arguments.prepare_guest:
            prepare_guest(
                arguments.base,
                arguments.candidate,
                arguments.guest_token,
                arguments.service_uid,
                arguments.service_gid,
            )
        elif arguments.private_state is not None:
            private_drive(
                arguments.base,
                arguments.candidate,
                arguments.output,
                arguments.private_state,
                arguments.guest_token,
                arguments.procedure,
            )
        else:
            drive(
                arguments.base,
                arguments.candidate,
                arguments.output,
                arguments.tag,
                production_corpus=arguments.production_corpus,
            )
    finally:
        if ROOT.exists():
            logs = run(["journalctl", "-u", "rcp.service", "--no-pager"])
            (arguments.output / "systemd.log").write_text(logs.stdout)
            if (ROOT / "operator-events.jsonl").exists():
                shutil.copyfile(
                    ROOT / "operator-events.jsonl", arguments.output / "operator-events.jsonl"
                )
            if (ROOT / "permission-state.jsonl").exists():
                shutil.copyfile(
                    ROOT / "permission-state.jsonl", arguments.output / "permission-state.jsonl"
                )
            if Path("/etc/systemd/system/rcp.service").exists():
                run(["systemctl", "stop", "rcp.service"])


if __name__ == "__main__":
    main()
