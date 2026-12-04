from __future__ import annotations

import gzip
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import rcp.storage.base as storage_base_module
from rcp.rcp_home import rcp_temp_dir
from rcp.storage import AgentTaskRecord, AppStore, Artifact, ArtifactVersionConflict
from tests.helpers import wait_until
from tests.legacy_artifacts import insert_legacy_view


@pytest.fixture
def store(tmp_path):
    return AppStore(tmp_path / "rcp.sqlite3")


def _publish(store, operation_id, *, base=None, data=None):
    return store.publish_artifact_version(
        "one",
        base_version=base or store.artifact("one").current_version,
        operation_id=operation_id,
        data=data or operation_id.encode(),
    )


def _edit(store, *, status="queued", base=None, kind="artifact_edit", artifact_id="one"):
    """A chat comment is a plain turn's context; only an origin edit has its binding."""
    return store.create_agent_task(
        AgentTaskRecord(
            operation_id="edit",
            project_id="project",
            kind=kind,
            status=status,
            request={
                "artifact_edit": {
                    "artifact_id": artifact_id,
                    "base_version": base,
                    "operation_id": "edit",
                }
            }
            if kind == "artifact_edit"
            else {"artifact_context": {"artifact_id": artifact_id, "base_version": base}},
            created_at=store.now(),
            updated_at=store.now(),
            status_message="",
        )
    )


def _artifact(store: AppStore) -> Artifact:
    return store.create_artifact(
        Artifact(
            artifact_id="one",
            project_id="project",
            supplier="turn",
            supplier_id="turn",
            source_name="page.html",
            media_type="text/html",
            created_at=store.now(),
            expires_at=store.now(),
        ),
        data=b"original",
    )


def test_versions_compare_and_set_retry_retention_and_keep(store, tmp_path, monkeypatch):
    import rcp.storage.artifacts as module

    monkeypatch.setattr(module, "ARTIFACT_RECENT_VERSIONS", 2)
    monkeypatch.setattr(module, "ARTIFACT_MAX_VERSION_BYTES", 30)
    original = _artifact(store)
    base = original.current_version
    orphan = tmp_path / "artifacts" / "one" / ("f" * 64)
    orphan.write_bytes(b"uncommitted version")
    for index in range(4):
        version = _publish(
            store, "original" if index == 0 else str(index), base=base, data=str(index).encode()
        )
        base = version.version_id
    assert len(store.artifact_versions("one")) == 3
    assert store.read_artifact_bytes("one", original.current_version) == b"original"
    assert _publish(store, "3", base="stale") == version
    with pytest.raises(ArtifactVersionConflict):
        _publish(store, "stale", base=original.current_version, data=b"lost")
    with pytest.raises(ValueError):
        _publish(store, "huge", data=b"x" * 30)
    assert store.keep_artifact("one").expires_at is None
    assert store.artifact("one").kept_at
    assert {p.name for p in (tmp_path / "artifacts" / "one").iterdir()} == {
        v.file_id for v in store.artifact_versions("one")
    }


def test_capture_allows_reads_and_creation_but_holds_pruned_files(store, tmp_path, monkeypatch):
    """Another store for the same directory must share the capture guard."""
    import rcp.storage.artifacts as module

    monkeypatch.setattr(module, "ARTIFACT_RECENT_VERSIONS", 1)
    artifact = _artifact(store)
    captured_version = _publish(store, "first", base=artifact.current_version)
    original_snapshot = store.save_artifact_live_snapshot(
        "one", artifact.current_version, b"original data"
    )
    captured_snapshot = store.save_artifact_live_snapshot(
        "one", captured_version.version_id, b"first data"
    )
    captured_path = store.artifact_file_path(captured_version)
    snapshot_path = store.artifact_file_path(captured_snapshot)
    writer = AppStore(store.path)
    with ThreadPoolExecutor(max_workers=3) as pool:
        with store.artifact_capture():
            database_snapshot = tmp_path / "snapshot.sqlite3"
            store.online_snapshot(database_snapshot)
            snapshot = AppStore.open_read_only_snapshot(database_snapshot)
            inventory = snapshot.artifact_inventory()
            publish = pool.submit(_publish, writer, "second")
            wait_until(
                lambda: writer.artifact("one").current_version != captured_version.version_id,
                detail="publishing must advance metadata during capture",
            )
            read = pool.submit(writer.read_artifact_bytes, "one")
            create = pool.submit(
                writer.create_artifact,
                artifact.model_copy(update={"artifact_id": "two"}),
                data=b"new artifact",
            )
            assert read.result(timeout=5) == b"second"
            assert create.result(timeout=5).artifact_id == "two"
            assert not publish.done()
            assert captured_path.read_bytes() == b"first"
            assert snapshot_path.read_bytes() == b"first data"
            assert {item.file_id for item in inventory} == {
                artifact.current_version,
                captured_version.file_id,
                original_snapshot.file_id,
                captured_snapshot.file_id,
            }
            for item in inventory:
                assert len(store.artifact_file_path(item).read_bytes()) == item.size_bytes
        publish.result(timeout=5)
    assert not captured_path.exists()
    assert not snapshot_path.exists()
    assert store.artifact_file_path(original_snapshot).read_bytes() == b"original data"
    assert {p.name for p in captured_path.parent.iterdir()} == {
        v.file_id for v in store.artifact_inventory() if v.artifact_id == "one"
    }
    assert writer.read_artifact_bytes("two") == b"new artifact"


def test_migration_check_uses_throwaway_files_and_relocation(tmp_path, monkeypatch):
    """A legacy view keeps all its bytes in SQLite, and an agent may be granted system temp, so the
    rehearsal inspects neither the stage nor system temp.
    """
    fixture = (
        Path(__file__).parent
        / "fixtures/server_upgrade/pre-artifacts-v15-ff090e1/data/rcp.sqlite3.gz"
    )
    path = tmp_path / "rcp.sqlite3"
    path.write_bytes(gzip.decompress(fixture.read_bytes()))
    with sqlite3.connect(path) as connection:
        insert_legacy_view(connection)
    connection.close()
    before = path.read_bytes()
    rehearsed: list[Path] = []
    migrate_artifacts = storage_base_module.migrate_artifacts

    def recording_migrate_artifacts(connection, file_root):
        migrate_artifacts(connection, file_root)
        if not rehearsed:
            assert (file_root / "artifacts").is_dir()
        rehearsed.append(file_root)

    monkeypatch.setattr(storage_base_module, "migrate_artifacts", recording_migrate_artifacts)
    system_temp = tmp_path / "system-temp"
    system_temp.touch()
    monkeypatch.setattr(tempfile, "tempdir", str(system_temp))
    AppStore.open_read_only_snapshot(path).check_storage_schema_migrations()
    assert path.read_bytes() == before
    assert not (tmp_path / "artifacts").exists()
    assert [root.parent for root in rehearsed] == [rcp_temp_dir()]
    assert not rehearsed[0].exists()
    store = AppStore(path)
    assert store.read_artifact_bytes("a" * 24) == b"page"
    with store.connection() as connection:
        assert "html" not in {
            row[1] for row in connection.execute("PRAGMA table_info(episode_reports)")
        }
    relocated = tmp_path / "relocated"
    relocated.mkdir()
    store.close()
    path.rename(relocated / path.name)
    (tmp_path / "artifacts").rename(relocated / "artifacts")
    assert AppStore(relocated / path.name).read_artifact_bytes("a" * 24) == b"page"


def test_expiry_preserves_kept_artifact_and_clears_inventory(store, tmp_path):
    _artifact(store)
    assert store.expire_artifacts() == 1
    assert store.artifact("one") is None
    assert store.artifact_inventory() == []
    assert not (tmp_path / "artifacts" / "one").exists()
    _artifact(store)
    store.keep_artifact("one")
    assert store.expire_artifacts() == 0
    assert store.read_artifact_bytes("one") == b"original"


@pytest.mark.parametrize(
    "field,value",
    [
        ("supplier", "other"),
        ("media_type", "invalid"),
        ("expires_at", "invalid"),
        ("kept_at", "2000-01-01T00:00:00"),
    ],
)
def test_artifact_rejects_invalid_imported_metadata(store, tmp_path, field, value):
    fields = _artifact(store).model_dump()
    with pytest.raises(ValueError):
        Artifact.model_validate({**fields, field: value})


def test_undo_keeps_original_and_new_edit_has_no_redo_ancestry(store, tmp_path):
    original = _artifact(store)
    first = _publish(store, "first", base=original.current_version)
    _publish(store, "second", base=first.version_id)
    assert store.undo_artifact("one").current_version == first.version_id
    third = _publish(store, "third", base=first.version_id)
    assert store.read_artifact_bytes("one") == b"third"
    assert store.undo_artifact("one").current_version == first.version_id
    assert store.undo_artifact("one").current_version == original.current_version
    with pytest.raises(ArtifactVersionConflict):
        store.undo_artifact("one")
    assert store.read_artifact_bytes("one") == b"original"
    assert third.version_id in {v.version_id for v in store.artifact_versions("one")}


@pytest.mark.parametrize("status", ["queued", "running", "pausing", "paused", "interrupted"])
def test_admitted_edit_base_survives_pruning_while_the_edit_is_active(
    store, tmp_path, monkeypatch, status
):
    import rcp.storage.artifacts as module

    monkeypatch.setattr(module, "ARTIFACT_RECENT_VERSIONS", 1)
    original = _artifact(store)
    base = _publish(store, "base", base=original.current_version)
    _edit(store, status=status, base=base.version_id, kind="project_chat")
    store.undo_artifact("one")
    next_version = _publish(store, "next", base=original.current_version)
    assert store.read_artifact_bytes("one", base.version_id) == b"base"
    assert store.undo_artifact("one").current_version == original.current_version
    with store.connection() as connection:
        connection.execute("UPDATE graph_runs SET status = 'succeeded' WHERE operation_id = 'edit'")
    last = _publish(store, "last", base=original.current_version)
    assert {v.version_id for v in store.artifact_versions("one")} == {
        original.current_version,
        last.version_id,
    }
    assert next_version.ancestors == [original.current_version]


def test_live_snapshot_metadata_integrity_and_relocation(store, tmp_path):
    from rcp.live_artifacts import ResolvedLiveVersion
    from rcp.storage.artifact_models import ArtifactVersion

    artifact = _artifact(store)
    version_id = artifact.current_version
    live = ResolvedLiveVersion(invalid_reason="Invalid declaration")
    store.set_artifact_version_live("one", version_id, live)
    assert store.artifact_versions("one")[0].live == live
    assert store.read_artifact_live_snapshot("one", version_id) is None
    data = b'{"final":true,"needs":[]}'
    entry = store.save_artifact_live_snapshot("one", version_id, data)
    assert store.save_artifact_live_snapshot("one", version_id, data) == entry
    assert store.read_artifact_live_snapshot("one", version_id) == data
    with pytest.raises(ArtifactVersionConflict):
        store.save_artifact_live_snapshot("one", version_id, b"different")
    version = store.artifact_versions("one")[0]
    with pytest.raises(ValueError):
        ArtifactVersion.model_validate(
            {
                **version.model_dump(),
                "live_snapshot": {**entry.model_dump(), "artifact_id": "other"},
            }
        )
    relocated = tmp_path / "relocated"
    relocated.mkdir()
    store.close()
    store.path.rename(relocated / "rcp.sqlite3")
    (tmp_path / "artifacts").rename(relocated / "artifacts")
    store = AppStore(relocated / "rcp.sqlite3")
    assert store.read_artifact_live_snapshot("one", version_id) == data
    store.artifact_file_path(entry).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        store.read_artifact_live_snapshot("one", version_id)


def test_live_policy_migration_covers_report_creation_before_lifecycle_commit(store, tmp_path):
    ordinary = _artifact(store)
    report = store.create_artifact(
        ordinary.model_copy(update={"artifact_id": "unbound-report", "supplier": "episode_ending"}),
        data=b"report captured before lifecycle commit",
    )
    assert "live_data_allowed" not in report.model_dump()
    with store.connection() as connection:
        connection.execute("DROP INDEX graph_runs_artifact_edit_episode")
        connection.execute("DELETE FROM storage_schema_migrations WHERE migration_version = 32")
    reopened = AppStore(store.path)
    assert reopened.artifact(report.artifact_id).live_data_allowed is False
    assert reopened.artifact(ordinary.artifact_id).live_data_allowed is True


@pytest.mark.parametrize("status", ["failed", "succeeded"])
def test_inactive_edits_do_not_pin_base(store, monkeypatch, status):
    import rcp.storage.artifacts as module

    monkeypatch.setattr(module, "ARTIFACT_MAX_VERSION_BYTES", 16)
    artifact = _artifact(store)
    base = _publish(store, "base", base=artifact.current_version)
    _edit(store, status=status, base=base.version_id)
    _publish(store, "next", base=base.version_id, data=b"next-one")
    assert base.version_id not in {v.version_id for v in store.artifact_versions("one")}


def test_expiry_rechecks_edit_admitted_before_artifact_lock(store, tmp_path, monkeypatch):
    from contextlib import contextmanager

    _artifact(store)
    lock = store.artifact_lock

    @contextmanager
    def admit_then_lock(artifact_id):
        _edit(store, artifact_id=artifact_id)
        with lock(artifact_id):
            yield

    monkeypatch.setattr(store, "artifact_lock", admit_then_lock)
    assert store.expire_artifacts(protected_artifact_ids=frozenset()) == 0
    assert store.read_artifact_bytes("one") == b"original"


def test_artifact_write_syncs_parent_after_atomic_replace(store, tmp_path, monkeypatch):
    import rcp.storage.artifacts as module

    synced = []
    monkeypatch.setattr(module, "fsync_directory", lambda path: synced.append(list(path.iterdir())))
    artifact = _artifact(store)
    assert synced == [[tmp_path / "artifacts" / "one" / artifact.current_version]]


def test_orphan_report_migration_refuses_without_dropping_html(tmp_path):
    from rcp.storage.artifacts import migrate_artifacts

    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE episodes (episode_id TEXT, project_id TEXT)")
    connection.execute("CREATE TABLE episode_reports (episode_id TEXT, html TEXT)")
    connection.execute("INSERT INTO episode_reports VALUES ('missing', '<p>retained</p>')")
    with pytest.raises(ValueError):
        migrate_artifacts(connection, tmp_path)
    assert connection.execute("SELECT html FROM episode_reports").fetchone()[0] == "<p>retained</p>"


def test_a_retried_interrupted_edit_releases_its_base(store, monkeypatch):
    """Its retry edits the current version, so the interrupted attempt pins nothing."""
    import rcp.storage.artifacts as module

    monkeypatch.setattr(module, "ARTIFACT_MAX_VERSION_BYTES", 16)
    artifact = _artifact(store)
    base = _publish(store, "base", base=artifact.current_version)
    _edit(store, status="interrupted", base=base.version_id)
    retry = store.agent_task("edit").model_copy(
        update={"operation_id": "retry", "status": "succeeded", "parent_operation_id": "edit"}
    )
    store.create_agent_task(retry)
    _publish(store, "next", base=base.version_id, data=b"next-one")
    assert base.version_id not in {v.version_id for v in store.artifact_versions("one")}


def test_a_title_edit_renames_in_place_until_a_human_names_it(store):
    _artifact(store)
    _publish(store, "same-title", data=b"<p>no title</p>")
    assert store.artifact("one").display_title is None
    _publish(store, "titled", data=b"<title>Steering fits</title><p>v</p>")
    _publish(store, "body", data=b"<title>Steering fits</title><p>v2</p>")
    assert store.artifact("one").display_title == "Steering fits"
    store.rename_artifact("one", "Mine")
    _publish(store, "retitled", data=b"<title>Other</title>")
    renamed = store.artifact("one")
    assert (renamed.display_title, renamed.source_name) == ("Mine", "page.html")
    store.rename_artifact("one", None)
    assert store.artifact("one").display_title is None
    _publish(store, "after-clear", data=b"<title>Agent again</title>")
    assert store.artifact("one").display_title == "Agent again"
    assert [artifact.artifact_id for artifact in store.artifacts("project")] == ["one"]
