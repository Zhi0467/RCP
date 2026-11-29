from __future__ import annotations

from pathlib import Path

from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.storage import AgentTaskRecord, AppStore
from rcp.storage.models import WatcherCheckRecord, WatcherRecord
from tests.helpers import signed_in_client

from .helpers import create_named_app
from .test_branch_chats import _app_branch


def _turn(store: AppStore, project_id: str, operation_id: str, **request: object) -> None:
    now = store.now()
    with store.connection() as connection:
        store._insert_agent_task(
            connection,
            AgentTaskRecord(
                operation_id=operation_id,
                project_id=project_id,
                kind="node_chat",
                status="succeeded",
                request=request,
                created_at=now,
                updated_at=now,
                status_message="Done",
            ),
            continuation_cause="fresh",
        )


def _external(store: AppStore, project_id: str, watcher_id: str, origin: str, *checks: str):
    now = store.now()
    return store.arm_watcher(
        WatcherRecord(
            watcher_id=watcher_id,
            agent_id="chat",
            project_id=project_id,
            purpose="Training job",
            origin_turn_id=origin,
            created_at=now,
            checks=[
                WatcherCheckRecord(
                    check_id=check_id,
                    watcher_id=watcher_id,
                    machine_id=BACKEND_MACHINE_ID,
                    definition="external",
                    check_command="true",
                    log_path=f"/tmp/{check_id}.log",
                    cwd="/tmp",
                    created_at=now,
                )
                for check_id in checks or (watcher_id,)
            ],
        )
    )


def test_project_watchers_lists_one_object_per_check(manifest, tmp_path: Path) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    store = app.state.background_tasks.store
    _turn(store, project_id, "origin", node_id="exp-one", chat_id="chat")
    _external(store, project_id, "single", "origin")
    _external(store, project_id, "group", "origin", "first", "second")
    store.cancel_watchers(["group"], by="rcp", reason="Episode stopped.")
    client = signed_in_client(app)

    listed = client.get(f"/api/projects/{project_id}/watchers")
    assert listed.status_code == 200, listed.text
    rows = {row["watcher_id"]: row for row in listed.json()}
    assert set(rows) == {"single", "first", "second"}
    single = rows["single"]
    assert (single["status"], single["chat_id"], single["node_id"]) == ("active", "chat", "exp-one")
    assert single["wakes_chat"] is True and single["group_id"] is None
    assert single["continuation"]["patch_kind"] == "work"
    assert "condition" not in single
    stopped = rows["first"]
    assert (stopped["status"], stopped["stopped_by"], stopped["stop_reason"]) == (
        "stopped",
        "loop",
        "Episode stopped.",
    )
    assert (stopped["group_id"], stopped["group_label"]) == ("group", "Training job")
    assert stopped["wakes_chat"] is False and stopped["notified"] is True


def test_branch_watcher_listing_scopes_to_the_arming_turn_target_unless_all(manifest, tmp_path):
    app, _main, episode, root = _app_branch(manifest, tmp_path)
    store = app.state.catalog.store
    _turn(store, episode.project_id, "main-origin")
    _external(store, episode.project_id, "main-observer", "main-origin")
    _external(store, episode.project_id, "branch-observer", root.operation_id)
    client = signed_in_client(app)
    url = f"/api/projects/{episode.project_id}/watchers"
    params = {"branch_id": episode.graph_target.branch_id}

    listing = client.get(url, params={**params, "all_targets": "true"})
    assert listing.status_code == 200, listing.text
    assert {row["watcher_id"] for row in listing.json()} == {"main-observer", "branch-observer"}
    scoped = client.get(url, params=params)
    assert scoped.status_code == 200, scoped.text
    assert [row["watcher_id"] for row in scoped.json()] == ["branch-observer"]


def test_only_an_open_work_watcher_of_a_chat_turn_wakes_the_chat(manifest, tmp_path) -> None:
    from rcp.api.watchers import watcher_check_views

    app, _, episode, loop_turn = _app_branch(manifest, tmp_path, owner_mode="experiment_loop")
    project_id = episode.project_id
    store = app.state.background_tasks.store
    _turn(store, project_id, "work-turn")
    work = _external(store, project_id, "work", "work-turn")
    loop = _external(store, project_id, "loop", loop_turn.operation_id)

    def wakes(watcher: WatcherRecord) -> bool:
        (view,) = watcher_check_views(store, [watcher])
        return bool(view["wakes_chat"])

    assert wakes(work)
    assert not wakes(loop)
    assert not wakes(work.model_copy(update={"delivery_closed_at": store.now()}))
    assert not wakes(work.model_copy(update={"cancelled_at": store.now(), "cancelled_by": "human"}))


def test_a_member_cancels_the_job_and_that_ends_its_watcher(manifest, tmp_path) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    store = app.state.background_tasks.store
    _turn(store, project_id, "origin", chat_id="chat")
    marker = tmp_path / "cancelled"
    now = store.now()
    store.arm_watcher(
        WatcherRecord(
            watcher_id="job",
            agent_id="chat",
            project_id=project_id,
            purpose="Training job",
            origin_turn_id="origin",
            created_at=now,
            checks=[
                WatcherCheckRecord(
                    check_id="job",
                    watcher_id="job",
                    machine_id=BACKEND_MACHINE_ID,
                    definition="external",
                    check_command="false",
                    log_path=str(tmp_path / "job.log"),
                    cwd=str(tmp_path),
                    cancel_command=f"touch {marker}",
                    created_at=now,
                )
            ],
        )
    )
    client = signed_in_client(app)
    (row,) = client.get(f"/api/projects/{project_id}/watchers").json()
    assert row["can_cancel"] is True

    response = client.post(f"/api/projects/{project_id}/watchers/job/cancel", json={})

    assert response.status_code == 200, response.text
    assert marker.exists()
    watcher = store.watcher("job")
    assert watcher.state == "cancelled" and watcher.cancelled_by == "human"
    assert response.json()["can_cancel"] is False
    again = client.post(f"/api/projects/{project_id}/watchers/job/cancel", json={})
    assert again.status_code == 409


def test_stop_watching_releases_a_live_observer_only_after_its_experiment_ended(
    manifest, tmp_path, monkeypatch
) -> None:
    from types import SimpleNamespace

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    store = app.state.background_tasks.store
    _turn(store, project_id, "origin", chat_id="run-chat")
    run_turn = store.agent_task("origin").model_copy(
        update={
            "request": {
                "chat_id": "run-chat",
                "patch_kind": "experiment_loop",
                "control_episode_id": "episode",
            }
        }
    )
    monkeypatch.setattr(store, "agent_task", lambda _operation_id: run_turn)
    monkeypatch.setattr(store, "agent_tasks_by_ids", lambda ids: {i: run_turn for i in ids})
    _external(store, project_id, "observer", "origin")
    endings: dict[str, str | None] = {"episode": None}
    monkeypatch.setattr(
        store, "episode", lambda episode_id: SimpleNamespace(ending=endings.get(episode_id))
    )
    client = signed_in_client(app)
    (running,) = client.get(f"/api/projects/{project_id}/watchers").json()
    assert running["can_stop_watching"] is False
    stop = f"/api/projects/{project_id}/watchers/observer/stop"
    assert client.post(stop, json={}).status_code == 409

    endings["episode"] = "exhausted"
    (ended,) = client.get(f"/api/projects/{project_id}/watchers").json()
    assert ended["can_stop_watching"] is True
    response = client.post(stop, json={})

    assert response.status_code == 200, response.text
    watcher = store.watcher("observer")
    assert watcher.state == "cancelled" and watcher.cancelled_by == "human"


def test_a_member_sees_and_cancels_a_space_agents_job_by_agent_route(manifest, tmp_path) -> None:
    from tests.helpers import authorized_human

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    actor = authorized_human(store)
    space = next(
        item
        for item in store.ensure_agent_threads(actor.user_id, [], default_names=("Pip",))
        if item.kind == "space"
    )
    _turn(store, store.space_id, "space-origin", chat_id=space.thread_id)
    marker = tmp_path / "cancelled"
    now = store.now()
    store.arm_watcher(
        WatcherRecord(
            watcher_id="space-job",
            agent_id=space.thread_id,
            project_id=store.space_id,
            purpose="Training job",
            origin_turn_id="space-origin",
            created_at=now,
            checks=[
                WatcherCheckRecord(
                    check_id="space-job",
                    watcher_id="space-job",
                    machine_id=BACKEND_MACHINE_ID,
                    definition="external",
                    check_command="false",
                    log_path=str(tmp_path / "job.log"),
                    cwd=str(tmp_path),
                    cancel_command=f"touch {marker}",
                    created_at=now,
                )
            ],
        )
    )
    project_id = app.state.default_project_id
    _turn(store, project_id, "project-origin", chat_id="chat")
    _external(store, project_id, "project-job", "project-origin")
    client = signed_in_client(app)
    base = f"/api/agent-threads/{space.thread_id}/watchers"

    rows = client.get(base)
    assert rows.status_code == 200, rows.text
    assert [(row["watcher_id"], row["can_cancel"]) for row in rows.json()] == [("space-job", True)]
    foreign = client.post(f"{base}/project-job/cancel", json={})
    assert foreign.status_code == 404

    response = client.post(f"{base}/space-job/cancel", json={})

    assert response.status_code == 200, response.text
    assert marker.exists()
    watcher = store.watcher("space-job")
    assert watcher is not None
    assert watcher.state == "cancelled" and watcher.cancelled_by == "human"


def test_a_watcher_that_woke_its_agent_reads_finished_with_its_last_error(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    store = app.state.background_tasks.store
    _turn(store, project_id, "origin", node_id="exp-one", chat_id="chat")
    _external(store, project_id, "job", "origin")
    store.record_watcher_check(
        "job", status="degraded", exit_code=2, error="check exited with status 2"
    )
    client = signed_in_client(app)

    def rows() -> dict[str, dict]:
        listed = client.get(f"/api/projects/{project_id}/watchers").json()
        return {row["watcher_id"]: row for row in listed}

    assert rows()["job"]["status"] == "degraded"

    with store.connection() as connection:
        connection.execute("UPDATE watchers SET wake_turn_id = 'wake' WHERE watcher_id = 'job'")

    woken = rows()["job"]
    assert woken["status"] == "completed"
    assert "status 2" in str(woken)
