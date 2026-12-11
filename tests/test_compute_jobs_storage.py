from __future__ import annotations

from pathlib import Path

import pytest

from rcp.compute_jobs.models import ComputeBackendProbe, ComputeJobRecord
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.server_ops.application_validation import (
    CandidateRehearsalRefused,
    _rebind_local_stage_paths,
    _validate_path_column_inventory,
    _validate_rebound_paths,
)
from rcp.storage import AppStore

from .helpers import traced_connection
from .storage_helpers import downgrade_artifacts, downgrade_resource_watermarks


def job_record(job_id: str = "job-1", **updates) -> ComputeJobRecord:
    return ComputeJobRecord.model_validate(
        {
            "job_id": job_id,
            "project_id": "project",
            "origin_operation_id": "operation",
            "machine_id": BACKEND_MACHINE_ID,
            "backend_id": "systemd_user",
            "backend_handle": f"rcp-job-{job_id}",
            "job_root": f"/jobs/{job_id}",
            "cwd": "/project",
            "argv": ["sh", "-c", "echo 'a b'"],
            "log_path": f"/jobs/{job_id}/log",
            "exit_path": f"/jobs/{job_id}/exit",
            "created_at": "2026-09-06T00:00:00Z",
            **updates,
        }
    )


def test_unchanged_compute_job_refresh_takes_no_write_lock(tmp_path, monkeypatch) -> None:
    store = AppStore(tmp_path / "app.sqlite")
    store.create_compute_job(job_record())
    started = store.record_compute_job_refresh("job-1", status="running", started_at=store.now())
    statements: list[str] = []
    monkeypatch.setattr(store, "connection", traced_connection(store.connection, statements.append))
    assert store.record_compute_job_refresh("job-1", status="running") == started
    assert "BEGIN IMMEDIATE" not in statements
    store.record_compute_job_refresh("job-1", status="lost", ended_at=store.now())
    assert "BEGIN IMMEDIATE" in statements
    assert store.compute_job("job-1").status == "lost"


def test_compute_job_storage_roundtrip_listing_and_terminal_guard(tmp_path, monkeypatch) -> None:
    store = AppStore(tmp_path / "app.sqlite")
    first = job_record()
    second = job_record("job-2", created_at="2026-09-06T00:00:01Z")
    assert store.create_compute_job(first) == first
    store.create_compute_job(second)
    store.create_compute_job(job_record("other", project_id="other"))
    assert store.compute_job(first.job_id) == first
    assert store.compute_job("missing") is None
    assert [record.job_id for record in store.compute_jobs("project")] == ["job-2", "job-1"]
    monkeypatch.setattr("rcp.storage.compute_jobs.COMPUTE_JOBS_PER_PROJECT_LIST_LIMIT", 1)
    assert len(store.compute_jobs("project")) == 1
    exited = store.record_compute_job_refresh(
        "job-1", status="exited", exit_status=3, started_at=store.now(), ended_at=store.now()
    )
    assert exited.exit_status == 3
    assert exited.started_at is not None
    assert {record.job_id for record in store.running_compute_jobs()} == {"job-2", "other"}
    assert store.record_compute_job_refresh("job-1", status="running") == exited
    with pytest.raises(KeyError):
        store.record_compute_job_refresh("missing", status="lost")


def test_compute_jobs_migration_upgrades_version_eight_without_changing_records(tmp_path) -> None:
    path = tmp_path / "app.sqlite"
    previous = AppStore(path)
    identity = previous.space_id
    with previous.connection() as connection:
        downgrade_resource_watermarks(connection)
        connection.execute("DROP TABLE compute_jobs")
        downgrade_artifacts(connection)
        connection.execute("DELETE FROM storage_schema_migrations WHERE migration_version >= 9")
    upgraded = AppStore(path)
    assert upgraded.space_id == identity
    assert upgraded.storage_schema_ledger_head() == upgraded.storage_schema_registry_head()
    assert upgraded.running_compute_jobs() == []
    upgraded.create_compute_job(job_record())
    reopened = AppStore(path)
    assert reopened.compute_job("job-1") == job_record()
    with reopened.connection() as connection:
        indexes = {row[1] for row in connection.execute("PRAGMA index_list(compute_jobs)")}
    assert {"compute_jobs_status", "compute_jobs_project", "compute_jobs_origin"} <= indexes


def test_restore_rebinds_all_local_job_paths_and_preserves_remote_paths(tmp_path) -> None:
    store = AppStore(tmp_path / "app.sqlite")
    local = job_record()
    remote = job_record("remote", machine_id="worker")
    store.create_compute_job(local)
    store.create_compute_job(remote)
    absent = tmp_path / "absent"
    with store.connection() as connection:
        _validate_path_column_inventory(connection)
        with pytest.raises(CandidateRehearsalRefused):
            _validate_rebound_paths(connection, root=tmp_path, projects=[])
        _rebind_local_stage_paths(connection, absent)
        _validate_rebound_paths(connection, root=tmp_path, projects=[])
    rebound = store.compute_job(local.job_id)
    for field in ("job_root", "cwd", "log_path", "exit_path"):
        path = Path(getattr(rebound, field))
        assert path.is_relative_to(absent)
        assert not path.exists()
    assert store.compute_job(remote.job_id) == remote


def test_restore_rejects_unrelated_table_using_job_paths(tmp_path) -> None:
    store = AppStore(tmp_path / "app.sqlite")
    with store.connection() as connection:
        connection.execute("CREATE TABLE unexpected (exit_path TEXT)")
        with pytest.raises(CandidateRehearsalRefused):
            _validate_path_column_inventory(connection)


def test_compute_job_label_migration_preserves_existing_rows(tmp_path) -> None:
    path = tmp_path / "app.sqlite"
    store = AppStore(path)
    store.create_compute_job(job_record())
    with store.connection() as connection:
        downgrade_resource_watermarks(connection)
        connection.execute("ALTER TABLE compute_jobs DROP COLUMN label")
        connection.execute("DELETE FROM storage_schema_migrations WHERE migration_version = 12")
    upgraded = AppStore(path)
    assert upgraded.compute_job("job-1") == job_record(label=None)
    labelled = job_record("labelled", label="Training run")
    upgraded.create_compute_job(labelled)
    assert AppStore(path).compute_job("labelled") == labelled


@pytest.mark.parametrize(
    ("backend_id", "route", "other_route"),
    [
        ("slurm", "scheduler", "helper"),
        ("systemd_user", "helper", "scheduler"),
        ("launchd", "helper", "scheduler"),
    ],
)
def test_probe_route_migration_retains_backend_readiness(tmp_path, backend_id, route, other_route):
    path = tmp_path / "app.sqlite"
    previous = AppStore(path)
    probe = ComputeBackendProbe(
        machine_id="local",
        backend_id=backend_id,
        state="ready",
        ready=True,
        diagnostic="Ready",
        containment="cooperative",
        status_label="Ready",
        status_tone="ready",
    )
    with previous.connection() as connection:
        downgrade_resource_watermarks(connection)
        connection.execute("DROP TABLE compute_backend_probes")
        connection.execute(
            "CREATE TABLE compute_backend_probes ("
            "project_id TEXT NOT NULL, execution_machine TEXT NOT NULL, "
            "probe_json TEXT NOT NULL, probed_at TEXT NOT NULL, "
            "PRIMARY KEY (project_id, execution_machine))"
        )
        connection.execute(
            "INSERT INTO compute_backend_probes VALUES (?, ?, ?, ?)",
            ("project", "local", probe.model_dump_json(), previous.now()),
        )
        connection.execute("DELETE FROM storage_schema_migrations WHERE migration_version = 24")
        AppStore._migrate_compute_probe_routes(connection)
        assert [
            tuple(row)
            for row in connection.execute(
                "SELECT route, probe_json FROM compute_backend_probes "
                "WHERE project_id = ? AND execution_machine = ?",
                ("project", "local"),
            ).fetchall()
        ] == [(route, probe.model_dump_json())]
    upgraded = AppStore(path)
    assert upgraded.compute_backend_probe("project", "local", route) is None
    upgraded.record_compute_backend_probe("project", probe, route)
    assert upgraded.compute_backend_probe("project", "local", route) == probe
    assert upgraded.compute_backend_probe("project", "local", other_route) is None
    failed = probe.model_copy(
        update={
            "backend_id": "slurm" if other_route == "scheduler" else "systemd_user",
            "ready": False,
            "state": "failed",
        }
    )
    upgraded.record_compute_backend_probe("project", failed, other_route)
    reopened = AppStore(path)
    assert reopened.compute_backend_probe("project", "local", route) == probe
    assert reopened.compute_backend_probe("project", "local", other_route) == failed
    reopened.delete_compute_backend_probe("project", "local", route=other_route)
    assert reopened.compute_backend_probe("project", "local", route) == probe
    assert reopened.compute_backend_probe("project", "local", other_route) is None
    reopened.record_compute_backend_probe("project", failed, other_route)
    reopened.delete_compute_backend_probe("project", "local")
    assert reopened.compute_backend_probe("project", "local", route) is None
    assert reopened.compute_backend_probe("project", "local", other_route) is None
