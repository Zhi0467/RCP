from __future__ import annotations

import hashlib
import html
import json
import re
import uuid
from datetime import datetime, timedelta
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from rcp.artifacts import AgentArtifactDescriptor, classify_artifact_bytes, descriptor_for
from rcp.live_artifacts import ResolvedLiveVersion
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.storage import AgentTaskRecord, Artifact, AutoResearchChildExperimentRecord, EpisodeRecord
from rcp.storage.artifacts import ArtifactDeleted
from tests.helpers import signed_in_client

from .helpers import create_named_app
from .test_project_membership import _create_project, _team_app
from .test_saved_artifacts_api import _save_source_chat


@pytest.fixture
def viewer_app(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    return app, signed_in_client(app), app.state.background_tasks.store


def _task(store, project_id, *, request=None, **fields):
    task = AgentTaskRecord(
        operation_id=str(uuid.uuid4()),
        project_id=project_id,
        kind=fields.pop("kind", "project_chat"),
        status=fields.pop("status", "succeeded"),
        created_at=store.now(),
        updated_at=store.now(),
        status_message="Completed",
        request=request
        if request is not None
        else {
            "chat_scope": "project",
            "chat_id": str(uuid.uuid4()),
            "provider": "codex",
            "model": "",
            "reasoning": "medium",
            "run_on": BACKEND_MACHINE_ID,
        },
        **fields,
    )
    with store.connection() as connection:
        store._insert_agent_task(connection, task, continuation_cause="fresh")
    return task


def _episode(store, project_id, *, mode="experiment_loop", **fields):
    if mode == "experiment_loop":
        fields.setdefault("control_node_id", "experiment")
    episode = EpisodeRecord(
        episode_id=str(uuid.uuid4()),
        project_id=project_id,
        mode=mode,
        status="running",
        invocation_ceiling=5,
        created_at=store.now(),
        updated_at=store.now(),
        **fields,
    )
    with store.connection() as connection:
        store._insert_episode(connection, episode)
    return episode


def _artifact(store, task, *, name="result.md", data=b"Original", **fields):
    descriptor = descriptor_for(
        task.operation_id,
        name,
        media_type=classify_artifact_bytes(name, data),
        size_bytes=len(data),
    )
    return store.create_artifact(
        Artifact(
            artifact_id=descriptor.artifact_id,
            project_id=task.project_id,
            supplier=fields.pop("supplier", "turn"),
            supplier_id=task.operation_id,
            source_name=name,
            media_type=descriptor.media_type,
            origin_operation_id=task.operation_id,
            episode_id=task.episode_id,
            created_at=fields.pop("created_at", store.now()),
            **fields,
        ),
        data=data,
    )


def _state(client, artifact):
    response = client.get(
        f"/api/projects/{artifact.project_id}/artifacts/{artifact.artifact_id}/state"
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_state_version_undo_and_current_viewer(viewer_app):
    app, client, store = viewer_app
    task = _task(store, app.state.default_project_id)
    _save_source_chat(app, task)
    artifact = _artifact(store, task)
    original = _state(client, artifact)
    assert original["version_number"] == 1
    assert not original["can_undo"]
    assert not original["fresh_session_required"] and original["can_comment"]
    assert parse_qs(urlsplit(original["thread_href"][1:]).query) == {
        "view": ["chats"],
        "chat": [task.request["chat_id"]],
    }
    second = store.publish_artifact_version(
        artifact.artifact_id,
        base_version=artifact.current_version,
        operation_id="edit-1",
        data=b"Second",
    )
    state = _state(client, artifact)
    assert state["current_version"] == second.version_id
    assert state["version_number"] == 2 and state["can_undo"]
    viewer = client.get(state["viewer_url"])
    assert viewer.status_code == 200
    assert second.version_id in unquote(viewer.text)
    assert "frame-ancestors 'self'" in viewer.headers["content-security-policy"]
    assert [entry["version_id"] for entry in state["versions"]] == [
        artifact.current_version,
        second.version_id,
    ]
    older = client.get(state["viewer_url"], params={"version_id": artifact.current_version})
    assert older.status_code == 200
    assert artifact.current_version in unquote(older.text)
    assert second.version_id not in unquote(older.text)
    assert client.get(state["viewer_url"], params={"version_id": "missing"}).status_code == 404
    store.undo_artifact(artifact.artifact_id)
    reverted = _state(client, artifact)
    assert reverted["current_version"] == artifact.current_version
    assert reverted["version_number"] == 1 and not reverted["can_undo"]
    assert client.get(reverted["download_url"]).content == b"Original"


def test_rename_changes_only_the_display_name_everywhere(viewer_app):
    app, client, store = viewer_app
    project_id = app.state.default_project_id
    task = _task(store, project_id, status="running")
    artifact = _artifact(store, task, name="steering.html", data=b"<p>x</p>", kept_at=store.now())
    store.complete_agent_task(
        task.operation_id,
        applied_revision=None,
        result={
            "artifacts": [
                AgentArtifactDescriptor(
                    artifact_id=artifact.artifact_id,
                    name="steering.html",
                    media_type="text/html",
                    kept_at=artifact.kept_at,
                ).model_dump(mode="json")
            ]
        },
    )
    url = f"/api/projects/{project_id}/artifacts/{artifact.artifact_id}"

    def names():
        saved = client.get(f"/api/projects/{project_id}/artifacts").json()
        [entry] = [item for item in saved if item["artifact_id"] == artifact.artifact_id]
        detail = client.get(f"/api/projects/{project_id}/tasks/{task.operation_id}").json()
        [card] = detail["result"]["artifacts"]
        state = _state(client, artifact)
        assert (entry["download_name"], card["name"], state["download_name"]) == (
            "steering.html",
            "steering.html",
            "steering.html",
        )
        return entry["name"], card["display_name"], state["name"]

    assert names() == ("steering.html",) * 3
    response = client.patch(url, json={"display_title": "  Steering  fits "})
    assert response.status_code == 200, response.text
    assert names() == ("Steering fits",) * 3
    assert store.artifact(artifact.artifact_id).source_name == "steering.html"
    assert client.get(f"{url}/download").content == b"<p>x</p>"
    assert client.patch(url, json={"display_title": "x" * 241}).status_code == 422
    assert client.patch(url, json={"display_title": ""}).status_code == 200
    assert names() == ("steering.html",) * 3
    assert client.patch(f"{url}x", json={"display_title": "y"}).status_code == 404


@pytest.mark.parametrize(
    "live,finished,expected",
    [
        (None, False, None),
        (ResolvedLiveVersion(invalid_reason="Invalid declaration"), False, None),
        (ResolvedLiveVersion(), False, "live"),
        (ResolvedLiveVersion(), True, "finished"),
    ],
)
def test_state_live_classification(viewer_app, live, finished, expected):
    app, client, store = viewer_app
    artifact = _artifact(store, _task(store, app.state.default_project_id), name="live.html")
    if live is not None:
        store.set_artifact_version_live(artifact.artifact_id, artifact.current_version, live)
    if finished:
        store.save_artifact_live_snapshot(artifact.artifact_id, artifact.current_version, b"{}")
    assert _state(client, artifact)["live"] == expected


@pytest.mark.parametrize(
    "status,active",
    [
        ("queued", True),
        ("running", True),
        ("pausing", True),
        ("succeeded", False),
        ("failed", False),
        ("interrupted", False),
    ],
)
def test_state_edit_operation_tracks_task_lifecycle(viewer_app, status, active):
    """A failure that settles after the send succeeded still reaches the viewer."""
    app, client, store = viewer_app
    origin = _task(store, app.state.default_project_id)
    artifact = _artifact(store, origin)
    edit = _task(
        store,
        origin.project_id,
        kind="artifact_edit",
        status=status,
        request={"artifact_edit": {"artifact_id": artifact.artifact_id}},
    )
    state = _state(client, artifact)
    assert state["editing_operation_id"] == (edit.operation_id if active else None)
    assert (state["edit_failure"] is not None) == (status in {"failed", "interrupted"})


@pytest.mark.parametrize("name,data", [("data.bin", b"\x00\xff")])
def test_state_download_only_has_no_viewer_or_comment(viewer_app, name, data):
    app, client, store = viewer_app
    artifact = _artifact(store, _task(store, app.state.default_project_id), name=name, data=data)
    state = _state(client, artifact)
    assert state["viewer_url"] is None
    assert not state["can_comment"]
    assert client.get(state["download_url"]).content == data


def test_run_artifacts_includes_workers_child_experiments_and_retained_reports(viewer_app):
    app, client, store = viewer_app
    project_id = app.state.default_project_id
    episode = _episode(store, project_id, mode="auto_research")
    parent = _task(store, project_id, episode_id=episode.episode_id)
    worker = _task(store, project_id, episode_id=episode.episode_id)
    child = _episode(store, project_id)
    child_task = _task(store, project_id, episode_id=child.episode_id)
    now = datetime.fromisoformat(store.now())
    before = (now - timedelta(days=1)).isoformat()
    after = (now + timedelta(days=1)).isoformat()
    worker_id = str(uuid.uuid4())
    instruction = "# Summarize results\nDo the work."
    route = AutoResearchChildExperimentRecord(
        child_episode_id=child.episode_id,
        auto_research_episode_id=episode.episode_id,
        project_id=project_id,
        control_node_id="experiment",
        state="running",
        request={},
        parent_operation_id=parent.operation_id,
        created_at=store.now(),
        updated_at=store.now(),
    )
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO auto_research_child_work (worker_id, episode_id, project_id, control_node_id, root_operation_id, current_operation_id, admitted_by_operation_id, instruction, instruction_sha256, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                worker_id,
                episode.episode_id,
                project_id,
                "experiment",
                worker.operation_id,
                worker.operation_id,
                parent.operation_id,
                instruction,
                hashlib.sha256(instruction.encode()).hexdigest(),
                store.now(),
                store.now(),
            ),
        )
        connection.execute(
            "INSERT INTO auto_research_child_work_attempts (operation_id, worker_id, allocation_operation_id, created_at) VALUES (?, ?, ?, ?)",
            (worker.operation_id, worker_id, worker.operation_id, store.now()),
        )
        connection.execute(
            "INSERT INTO auto_research_child_experiments (child_episode_id, auto_research_episode_id, project_id, control_node_id, state, replaces_episode_id, request_json, goal_sha256, parent_operation_id, terminal_diagnostic, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            store._child_experiment_values(route),
        )
    report = _artifact(store, parent, name="report.md", supplier="episode_ending", created_at=after)
    work = _artifact(store, worker, name="work.md", created_at=before, expires_at=after)
    child_artifact = _artifact(store, child_task, name="child.md", created_at=store.now())
    child_report = _artifact(
        store,
        child_task,
        name="child-report.md",
        supplier="episode_ending",
        created_at=(now + timedelta(hours=1)).isoformat(),
    )
    kept = _artifact(
        store, parent, name="kept.md", created_at=after, expires_at=before, kept_at=before
    )
    _artifact(store, parent, name="expired.md", expires_at=before)
    _artifact(store, _task(store, project_id), name="unrelated.md")
    response = client.get(f"/api/projects/{project_id}/episodes/{episode.episode_id}/artifacts")
    assert response.status_code == 200, response.text
    entries = response.json()
    assert [entry["artifact_id"] for entry in entries] == [
        report.artifact_id,
        work.artifact_id,
        child_artifact.artifact_id,
        child_report.artifact_id,
        kept.artifact_id,
    ]
    assert _state(client, report)["can_keep"]
    assert entries[0]["can_keep"] and not entries[-1]["can_keep"]
    assert _state(client, child_artifact)["can_keep"]
    assert _state(client, child_report)["can_keep"]

    def saved():
        return {
            e["artifact_id"] for e in client.get(f"/api/projects/{project_id}/artifacts").json()
        }

    assert report.artifact_id not in saved()
    assert child_report.artifact_id not in saved()
    from rcp.storage.artifacts import migrate_saved_episode_reports

    with store.connection() as connection:
        migrate_saved_episode_reports(connection)
    assert report.artifact_id in saved()
    assert child_report.artifact_id not in saved()
    kept_url = f"/api/projects/{project_id}/artifacts/{child_report.artifact_id}/keep"
    assert client.post(kept_url, json={}).status_code == 200
    assert child_report.artifact_id in saved()
    assert entries[1]["worker_label"] == "Summarize results"
    assert entries[0]["worker_label"] == entries[4]["worker_label"] == "Orchestrator"
    assert entries[2]["worker_label"] is entries[3]["worker_label"] is None
    for actor_id, title in ((worker_id, "New worker"), (episode.episode_id, "New orchestrator")):
        store.set_chat_title(project_id, actor_id, "human", title)
    renamed = client.get(
        f"/api/projects/{project_id}/episodes/{episode.episode_id}/artifacts"
    ).json()
    assert renamed[0]["worker_label"] == "New orchestrator"
    assert renamed[1]["worker_label"] == "New worker"
    with store.connection() as connection:
        connection.execute("DELETE FROM chat_display WHERE chat_id=?", (worker_id,))
    fallback = client.get(
        f"/api/projects/{project_id}/episodes/{episode.episode_id}/artifacts"
    ).json()
    assert fallback[1]["worker_label"] == "Summarize results"
    child_response = client.get(f"/api/projects/{project_id}/episodes/{child.episode_id}/artifacts")
    assert [entry["artifact_id"] for entry in child_response.json()] == [
        child_report.artifact_id,
        child_artifact.artifact_id,
    ]


@pytest.mark.parametrize("route", ["artifacts/{id}/state", "episodes/{id}/artifacts"])
def test_viewer_endpoints_enforce_project_membership(tmp_path, route):
    _, client, store, people, acting = _team_app(tmp_path)
    project_id = _create_project(client, tmp_path / "repository")
    episode = _episode(store, project_id)
    task = _task(store, project_id, episode_id=episode.episode_id)
    artifact = _artifact(store, task)
    resource_id = artifact.artifact_id if route.startswith("artifacts/") else episode.episode_id
    url = f"/api/projects/{project_id}/" + route.format(id=resource_id)
    assert client.get(url).status_code == 200
    acting[0] = people[1].user_id
    response = client.get(url)
    assert response.status_code == 404


def test_delete_unbinds_keeps_and_pins_and_is_never_reimported(viewer_app):
    app, client, store = viewer_app
    project = app.state.default_project_id
    task = _task(store, project)
    html = b"<!doctype html><title>Board</title>"
    artifact = _artifact(store, task, name="board.html", data=html)
    descriptor = descriptor_for(task.operation_id, "board.html", media_type=artifact.media_type)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET result_json = ? WHERE operation_id = ?",
            (json.dumps({"artifacts": [descriptor.model_dump(mode="json")]}), task.operation_id),
        )
    store.keep_artifact(artifact.artifact_id)
    store.mark_agent_artifact_kept(task.operation_id, artifact.artifact_id, kept_at=store.now())
    owner = store.local_owner.user_id
    store.pin_research_view(project, owner, artifact.artifact_id, None)
    url = f"/api/projects/{project}/artifacts/{artifact.artifact_id}"
    assert _state(client, artifact)["can_delete"]

    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 204
    assert store.research_view_pins(project, owner) == []
    assert not AgentArtifactDescriptor.model_validate(
        store.agent_task(task.operation_id).result["artifacts"][0]
    ).is_kept()
    assert store.artifact_import_tasks(project, limit=10) == []
    with pytest.raises(ArtifactDeleted):
        _artifact(store, task, name="board.html", data=html)
    saved = client.get(f"/api/projects/{project}/artifacts").json()
    assert artifact.artifact_id not in {entry["artifact_id"] for entry in saved}


def test_a_delete_after_expiry_leaves_the_artifact_deleted(viewer_app):
    app, client, store = viewer_app
    project = app.state.default_project_id
    task = _task(store, project)
    artifact = _artifact(store, task, expires_at=store.now())
    assert store.expire_artifacts() == 1
    assert (
        client.delete(f"/api/projects/{project}/artifacts/{artifact.artifact_id}").status_code
        == 204
    )
    with pytest.raises(ArtifactDeleted):
        _artifact(store, task)


def test_delete_waits_only_while_an_edit_using_the_artifact_runs(viewer_app):
    """A stopped edit holds nothing, and a backup copying files refuses Delete instead of holding
    the project's writes.
    """
    app, client, store = viewer_app
    project = app.state.default_project_id
    artifact = _artifact(store, _task(store, project))
    edit = _task(
        store,
        project,
        status="running",
        request={"artifact_edit": {"artifact_id": artifact.artifact_id}},
    )
    url = f"/api/projects/{project}/artifacts/{artifact.artifact_id}"
    assert not _state(client, artifact)["can_delete"]
    assert client.delete(url).status_code == 409
    assert store.artifact(artifact.artifact_id) is not None
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status = 'interrupted' WHERE operation_id = ?",
            (edit.operation_id,),
        )
    assert _state(client, artifact)["can_delete"]
    with store.artifact_capture():
        assert client.delete(url).status_code == 409
    assert store.artifact(artifact.artifact_id) is not None
    assert client.delete(url).status_code == 204


def test_pdf_viewer_offers_shared_comments(viewer_app):
    app, client, store = viewer_app
    task = _task(store, app.state.default_project_id)
    _save_source_chat(app, task)
    artifact = _artifact(store, task, name="paper.pdf", data=b"%PDF-1.7\n")
    state = _state(client, artifact)
    response = client.get(
        f"/api/projects/{artifact.project_id}/artifacts/{artifact.artifact_id}/viewer"
    )
    assert response.status_code == 200
    assert 'id="previewPdf"' in response.text
    assert "RcpComments.mountViewer" in response.text
    content_url = html.unescape(re.search(r'data-content-url="([^"]+)"', response.text)[1])
    content = client.get(content_url)
    assert content.status_code == 200
    assert content.headers["content-type"] == "application/pdf"
    assert content.content == b"%PDF-1.7\n"
    assert client.get(state["download_url"]).content == b"%PDF-1.7\n"


def test_viewer_preserves_missing_bundle_error(viewer_app, monkeypatch, tmp_path):
    from rcp import artifact_comments

    app, client, store = viewer_app
    artifact = _artifact(store, _task(store, app.state.default_project_id))
    monkeypatch.setattr(artifact_comments, "web_dist_path", lambda: tmp_path / "missing")
    response = client.get(
        f"/api/projects/{artifact.project_id}/artifacts/{artifact.artifact_id}/viewer"
    )
    assert response.status_code == 503
