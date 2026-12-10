from __future__ import annotations

import json
import sqlite3
from collections import Counter

import pytest
from pydantic import ValidationError

from rcp.storage import AppStore
from rcp.watcher_folder import WatcherFile, reconcile_watcher_files, watcher_files
from rcp.watchers import WatcherBinding, WatcherCheckResult
from tests.test_watchers import _chat_turn


def _file(purpose, *commands):
    return json.dumps(
        {
            "purpose": purpose,
            "checks": [
                {"check_command": command, "log_path": "/tmp/job.log", "cwd": "/tmp"}
                for command in commands
            ],
        }
    )


def _named(store, name):
    (watcher,) = [item for item in store.agent_watchers("chat") if item.name == name]
    return watcher


def test_folder_changes_commit_together_and_keep_observation_history(tmp_path):
    store = AppStore(tmp_path / "state.db")
    _chat_turn(store, "turn")
    run = WatcherBinding(
        project_id="project", agent_id="chat", origin_turn_id="turn", machine_id="backend"
    )
    calls = []

    def observe(spec, host, timeout):
        calls.append(spec.check_command)
        return WatcherCheckResult(state="active", checked_at=store.now())

    before = watcher_files(store, run)
    assert before == {}
    initial = {
        "training.json": _file("First jobs", "job 1", "job 2"),
        "scratch.json": _file("Scratch job", "job 3"),
    }
    reconcile_watcher_files(store, run, before, initial, check_runner=observe)
    staged = watcher_files(store, run)
    assert set(staged) == set(initial)
    first = _named(store, "training")
    first_ids = [check.check_id for check in first.live_checks]
    _chat_turn(store, "second-turn")
    run = run.model_copy(update={"origin_turn_id": "second-turn"})
    edited = {"training.json": _file("Remaining jobs", "job 2", "job 4")}
    changed = reconcile_watcher_files(store, run, staged, edited, check_runner=observe)
    assert [(item.watcher_id, item.name, item.purpose) for item in changed] == [
        (first.watcher_id, "training", "Remaining jobs")
    ]
    assert reconcile_watcher_files(store, run, staged, edited, check_runner=observe) == changed
    record = _named(store, "training")
    assert record.purpose == "Remaining jobs"
    assert record.origin_turn_id == "turn"
    checks = {check.check_command: check for check in record.checks}
    assert checks["job 1"].removed_at
    assert checks["job 2"].check_id in first_ids
    assert checks["job 4"].removed_at is None
    assert Counter(calls) == Counter(["job 1", "job 2", "job 3", "job 4"])
    assert _named(store, "scratch").cancelled_by == "agent"


def test_stale_folder_edit_applies_no_other_change(tmp_path):
    store = AppStore(tmp_path / "state.db")
    _chat_turn(store, "turn")
    run = WatcherBinding(
        project_id="project", agent_id="chat", origin_turn_id="turn", machine_id="backend"
    )

    def observe(spec, host, timeout):
        return WatcherCheckResult(state="active", checked_at=store.now())

    initial = {"old.json": _file("One", "job 1")}
    reconcile_watcher_files(store, run, {}, initial, check_runner=observe)
    before = watcher_files(store, run)
    store.cancel_watchers([_named(store, "old").watcher_id], by="rcp", reason="Episode stopped.")
    with pytest.raises(ValueError, match="live"):
        reconcile_watcher_files(
            store,
            run.model_copy(update={"origin_turn_id": "turn2"}),
            before,
            {"new.json": _file("New", "job 3"), "old.json": _file("Retitled", "job 1")},
            check_runner=observe,
        )
    assert [item.name for item in store.agent_watchers("chat")] == ["old"]


def test_a_new_file_may_reuse_the_name_of_a_watcher_that_ended(tmp_path):
    store = AppStore(tmp_path / "state.db")
    _chat_turn(store, "turn")
    run = WatcherBinding(
        project_id="project", agent_id="chat", origin_turn_id="turn", machine_id="backend"
    )

    def observe(spec, host, timeout):
        return WatcherCheckResult(state="active", checked_at=store.now())

    (ended,) = reconcile_watcher_files(
        store, run, {}, {"gen.json": _file("Old", "job 1")}, check_runner=observe
    )
    store.cancel_watchers([ended.watcher_id], by="rcp", reason="Episode stopped.")
    _chat_turn(store, "turn2")
    run = run.model_copy(update={"origin_turn_id": "turn2"})
    staged = watcher_files(store, run)
    assert staged == {}
    files = {"gen.json": _file("New", "job 2")}
    (added,) = reconcile_watcher_files(store, run, staged, files, check_runner=observe)
    assert reconcile_watcher_files(store, run, staged, files, check_runner=observe) == [added]
    assert added.watcher_id != ended.watcher_id
    assert added.name == "gen"
    assert [check.check_command for check in added.live_checks] == ["job 2"]
    _chat_turn(store, "turn3")
    assert set(watcher_files(store, run.model_copy(update={"origin_turn_id": "turn3"}))) == {
        "gen.json"
    }


def test_existing_watchers_keep_their_ids_as_names_after_the_upgrade(tmp_path):
    path = tmp_path / "state.db"
    store = AppStore(path)
    _chat_turn(store, "turn")
    run = WatcherBinding(
        project_id="project", agent_id="chat", origin_turn_id="turn", machine_id="backend"
    )

    def observe(spec, host, timeout):
        return WatcherCheckResult(state="active", checked_at=store.now())

    files = {"a.json": _file("A", "job 1"), "b.json": _file("B", "job 2")}
    armed = reconcile_watcher_files(store, run, {}, files, check_runner=observe)
    connection = sqlite3.connect(path)
    with connection:
        for column in ("name", "expected_hours", "check_in_at_json", "checked_in_through"):
            connection.execute(f"ALTER TABLE watchers DROP COLUMN {column}")
        connection.execute(
            "DELETE FROM storage_schema_migrations WHERE migration_version IN (108, 112)"
        )
    connection.close()

    upgraded = AppStore(path)
    assert sorted(
        (item.watcher_id, item.name) for item in upgraded.agent_watchers("chat")
    ) == sorted((item.watcher_id, item.watcher_id) for item in armed)
    staged = watcher_files(upgraded, run)
    assert set(staged) == {f"{item.watcher_id}.json" for item in armed}
    (first,) = [item for item in armed if item.purpose == "A"]
    edited = {**staged, f"{first.watcher_id}.json": _file("Renamed", "job 1")}
    (kept,) = reconcile_watcher_files(upgraded, run, staged, edited, check_runner=observe)
    assert (kept.watcher_id, kept.purpose) == (first.watcher_id, "Renamed")


@pytest.mark.parametrize("remote_host", [False, True], ids=["local", "shipped-python"])
def test_staging_and_readback_replace_stale_files_and_never_follow_links(
    tmp_path, remote_host, monkeypatch
):
    import subprocess
    from pathlib import PurePosixPath

    from rcp.transport.run_stage import RemoteRunStage
    from rcp.watcher_folder import read_watcher_folder, stage_watcher_folder

    store = AppStore(tmp_path / "state.db")
    _chat_turn(store, "turn")
    owner = WatcherBinding(
        project_id="project", agent_id="chat", origin_turn_id="turn", machine_id="backend"
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    remote = None
    if remote_host:
        remote = RemoteRunStage("test")
        remote.root = PurePosixPath(tmp_path)
        monkeypatch.setattr(
            remote,
            "_ssh_bytes",
            lambda argv, *, input_data=None: subprocess.run(
                argv, input=input_data, capture_output=True, check=False
            ),
        )
    outside = tmp_path / "outside"
    outside.mkdir()
    retained = outside / "protected.json"
    retained.write_text("outside")
    (workspace / "watchers").symlink_to(outside, target_is_directory=True)
    assert stage_watcher_folder(store, owner, workspace, remote) == {}
    assert retained.read_text() == "outside"
    folder = workspace / "watchers"
    assert not folder.is_symlink()
    (folder / "one.json").write_text("{}")
    assert read_watcher_folder(workspace, remote) == {"one.json": "{}"}
    (folder / "linked.json").symlink_to(retained)
    with pytest.raises(ValueError, match="nonregular|symlink"):
        read_watcher_folder(workspace, remote)
    stage_watcher_folder(store, owner, workspace, remote, attempt=1)
    assert read_watcher_folder(workspace, remote) == {}
    assert retained.read_text() == "outside"


def test_check_in_schedule_is_validated_staged_back_and_edited_in_place(tmp_path):
    check = {"check_command": "job", "log_path": "/tmp/job.log", "cwd": "/tmp"}
    for schedule in (
        {"check_in_at": [10]},
        {"expected_hours": 10, "check_in_at": [10, 20, 30, 40, 50, 60]},
        {"expected_hours": 10, "check_in_at": [20, 10]},
        {"expected_hours": 10, "check_in_at": [0]},
        {"expected_hours": 10, "check_in_at": [100]},
        {"expected_hours": 0},
    ):
        with pytest.raises(ValidationError):
            WatcherFile.model_validate({"purpose": "Train", "checks": [check], **schedule})
    store = AppStore(tmp_path / "state.db")
    _chat_turn(store, "turn")
    run = WatcherBinding(
        project_id="project", agent_id="chat", origin_turn_id="turn", machine_id="backend"
    )

    def observe(spec, host, timeout):
        return WatcherCheckResult(state="active", checked_at=store.now())

    planned = {"purpose": "Train", "checks": [check], "expected_hours": 100, "check_in_at": [10]}
    (armed,) = reconcile_watcher_files(
        store, run, {}, {"train.json": json.dumps(planned)}, check_runner=observe
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE watchers SET checked_in_through = 10 WHERE watcher_id = ?",
            (armed.watcher_id,),
        )
    staged = watcher_files(store, run)
    assert json.loads(staged["train.json"])["check_in_at"] == [10]
    replanned = {**planned, "expected_hours": 50, "check_in_at": [10, 40]}
    (edited,) = reconcile_watcher_files(
        store, run, staged, {"train.json": json.dumps(replanned)}, check_runner=observe
    )
    assert edited.watcher_id == armed.watcher_id
    assert (edited.expected_hours, edited.check_in_at, edited.checked_in_through) == (
        50,
        [10, 40],
        10,
    )
