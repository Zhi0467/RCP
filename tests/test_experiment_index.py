from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import traceback
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import rcp.api.app as api_app_module
import rcp.api.index as api_index_module
from rcp.agents import AgentEvent
from rcp.api.app import create_app as create_raw_app
from rcp.api.index import SpaceRunIndexEntryResponse, _space_run_is_visible
from rcp.core.authority import AgentDispatchAuthority, AgentDispatchScope
from rcp.core.models import GraphBranchMetadata, Patch
from rcp.core.transition_models import GraphHeadRef, GraphTargetRef
from rcp.limits import REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS
from rcp.loop_status import episode_loop_metadata, episode_loop_metadata_from_snapshot
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.service import RunRequest, resolve_dispatch_authority
from rcp.storage import (
    AgentTaskRecord,
    AutoResearchChildExperimentRecord,
    AutoResearchStateRecord,
    EpisodeNotRunning,
    EpisodeRecord,
    ProjectRecord,
    WatcherCheckRecord,
    WatcherRecord,
)
from rcp.transport.state import SSHStateWorkspace, StateWorkspace
from tests.helpers import signed_in_client

from .helpers import append_fixture_patch, authorized_human, seed_patch, wait_for_task, wait_until
from .helpers import create_named_app as create_app


def _experiment_patch() -> Patch:
    return Patch(
        kind="refresh",
        author="agent",
        summary="Added experiments for the landing-page index.",
        run_truth_scope=["repo-a"],
        repositories_read=["repo-a"],
        ops=[
            {
                "op": "create_nodes",
                "nodes": [
                    {
                        "id": "exp/launched",
                        "type": "experiment",
                        "title": "Launched loop",
                        "objective": "Exercise the cross-project loop index.",
                        "completion_criteria": ["The indexed loop reaches a conclusion."],
                        "invocation_ceiling": 3,
                    },
                    {
                        "id": "exp/never-run",
                        "type": "experiment",
                        "title": "Never-run experiment",
                        "objective": "Remain absent from the loop index.",
                        "invocation_ceiling": 2,
                    },
                ],
            }
        ],
    )


def _update_experiment_summary(summary: str) -> Patch:
    return Patch(
        kind="refresh",
        author="agent",
        summary="Updated the indexed experiment.",
        run_truth_scope=["repo-a"],
        repositories_read=["repo-a"],
        ops=[
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": "exp/launched",
                        "changes": {"current_summary": summary},
                    }
                ],
            }
        ],
    )


def _update_primary_question(question: str, *, base_updated_rev: int) -> Patch:
    return Patch(
        kind="approval",
        author="human",
        summary="Updated the primary question.",
        ops=[
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": "rq/learning-after-shift",
                        "base_updated_rev": base_updated_rev,
                        "changes": {"question": question},
                    }
                ],
            }
        ],
    )


def _record_loop(
    store,
    project_id: str,
    *,
    episode_id: str,
    operation_id: str,
    created_at: str,
    node_id: str = "exp/launched",
    graph_target: GraphTargetRef | None = None,
) -> None:
    request = RunRequest(
        provider="codex",
        model="gpt-5",
        reasoning="medium",
        run_on=BACKEND_MACHINE_ID,
        run_truth_scope=["repo-a"],
        chat_id=str(uuid.uuid4()),
        chat_scope="node",
        node_id=node_id,
        mode="work",
        trigger="experiment_run",
        patch_kind="experiment_loop",
        control_node_id=node_id,
        control_revision=2,
        control_episode_id=episode_id,
        control_invocation=1,
        control_invocation_ceiling=3,
        control_decision_bundle=[],
        control_completion_criteria=["The indexed loop reaches a conclusion."],
    )
    store.create_experiment_episode_with_invocation(
        AgentTaskRecord(
            operation_id=operation_id,
            project_id=project_id,
            episode_id=episode_id,
            graph_target=graph_target or GraphTargetRef(),
            kind="node_chat",
            status="queued",
            request=request.model_dump(mode="json"),
            created_at=created_at,
            updated_at=created_at,
            status_message="Waiting for the loop invocation.",
            phase="queued",
            last_activity_at=created_at,
            authorized_by=authorized_human(store),
        )
    )
    store.complete_agent_task(operation_id, applied_revision=None, result={})


def _record_branch_target_child_experiment(
    app,
    *,
    node_id: str = "exp/launched",
    branch_ops: list[dict[str, object]] | None = None,
    fork: bool = False,
) -> tuple[EpisodeRecord, EpisodeRecord]:
    """Persist one real Auto-research branch and an Experiment child that uses it."""

    service = app.state.service
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    assert project_id is not None
    authorizer = authorized_human(store)
    now = store.now()
    parent_id = str(uuid.uuid4())
    parent_target = GraphTargetRef(kind="branch", branch_id=parent_id)
    base_head = service.history.head_ref()
    service.history.create_branch(
        GraphBranchMetadata(
            branch_id=parent_id,
            episode_id=parent_id,
            project_id=project_id,
            base_head=base_head,
            head=GraphHeadRef(
                target=parent_target,
                revision=base_head.revision,
                transition_id=base_head.transition_id,
            ),
            authorized_by=authorizer,
        )
    )
    root_id = str(uuid.uuid4())
    parent, root = store.create_auto_research_episode_with_root_task(
        EpisodeRecord(
            episode_id=parent_id,
            project_id=project_id,
            mode="auto_research",
            graph_target=parent_target,
            graph_base_head=base_head,
            status="queued",
            invocation_ceiling=2,
            authorized_by=authorizer,
            created_at=now,
            updated_at=now,
        ),
        AutoResearchStateRecord(
            episode_id=parent_id,
            starting_instruction="Run the branch-scoped experiment.",
            created_at=now,
            updated_at=now,
        ),
        AgentTaskRecord(
            operation_id=root_id,
            project_id=project_id,
            episode_id=parent_id,
            graph_target=parent_target,
            kind="auto_research",
            status="queued",
            request={
                "episode_id": parent_id,
                "role": "orchestrator",
                "actor_operation_id": root_id,
                "run_truth_scope": ["repo-a"],
            },
            created_at=now,
            updated_at=now,
            status_message="Queued",
            authorized_by=authorizer,
            dispatch_authority=AgentDispatchAuthority(
                profile="orchestrator",
                task_contract="orchestrate",
                scope=AgentDispatchScope(
                    run_truth_scope=["repo-a"],
                    episode_id=parent_id,
                    patch_kind="work",
                ),
            ),
        ),
    )
    if fork:
        from rcp.runs.graph_forks import create_graph_fork

        parent_target = create_graph_fork(
            service.history,
            store,
            project_id=project_id,
            branch_id=str(uuid.uuid4()),
            parent_head=service.history.branch(parent_id).head_ref(),
            authorized_by=authorizer,
            created_by=root_id,
            owner_episode_id=parent_id,
        ).graph_target
    branch_service = service.for_graph_target(
        parent_target,
        expected_episode_id=parent_id,
    )
    if branch_ops:
        branch_service.history.append(
            Patch(
                kind="work",
                author="agent",
                summary="Prepared the branch-scoped Experiment index fixture.",
                source_operation_id=root.operation_id,
                run_truth_scope=["repo-a"],
                repositories_read=[],
                ops=branch_ops,
            )
        )
    branch_head = branch_service.history.head_ref()

    child_id = str(uuid.uuid4())
    child_operation_id = str(uuid.uuid4())
    goal = "Run the bounded branch experiment."
    child_request = RunRequest(
        provider="codex",
        model="gpt-5",
        reasoning="medium",
        run_on=BACKEND_MACHINE_ID,
        run_truth_scope=["repo-a"],
        chat_id=child_id,
        chat_scope="node",
        node_id=node_id,
        message=goal,
        mode="work",
        trigger="orchestrator",
        patch_kind="experiment_loop",
        control_node_id=node_id,
        control_revision=branch_head.revision,
        control_episode_id=child_id,
        control_invocation=1,
        control_invocation_ceiling=3,
        control_decision_bundle=[],
        control_completion_criteria=["The branch-indexed loop reaches a conclusion."],
    )
    child_authority = resolve_dispatch_authority("node_chat", child_request)
    assert child_authority is not None
    child_task = AgentTaskRecord(
        operation_id=child_operation_id,
        project_id=project_id,
        episode_id=child_id,
        graph_target=parent_target,
        kind="node_chat",
        status="queued",
        request=child_request.model_dump(mode="json"),
        created_at=now,
        updated_at=now,
        status_message="Queued",
        authorized_by=authorizer,
        dispatch_authority=child_authority,
    )
    store.create_experiment_episode_with_invocation(
        child_task,
        auto_research_route=AutoResearchChildExperimentRecord(
            child_episode_id=child_id,
            auto_research_episode_id=parent_id,
            project_id=project_id,
            control_node_id=node_id,
            state="running",
            request={"goal": goal},
            goal_sha256=hashlib.sha256(goal.encode()).hexdigest(),
            parent_operation_id=root.operation_id,
            created_at=now,
            updated_at=now,
        ),
    )
    child = store.episode(child_id)
    assert child is not None
    return parent, child


def _seed_indexed_project(app) -> tuple[str, str]:
    service = app.state.service
    append_fixture_patch(service, seed_patch())
    append_fixture_patch(service, _experiment_patch())
    project_id = app.state.default_project_id
    old_episode = str(uuid.uuid4())
    current_episode = str(uuid.uuid4())
    store = app.state.background_tasks.store
    _record_loop(
        store,
        project_id,
        episode_id=old_episode,
        operation_id="older-loop",
        created_at="2026-08-08T00:00:00+00:00",
    )
    store.request_episode_stop(old_episode)
    store.mark_episode_stop_skipped(old_episode)
    _record_loop(
        store,
        project_id,
        episode_id=current_episode,
        operation_id="current-loop",
        created_at="2026-08-09T00:00:00+00:00",
    )
    return project_id, current_episode


def _event_frame(event: AgentEvent) -> str:
    return f"data: {event.model_dump_json()}\n\n"


def test_experiment_index_uses_one_coherent_runtime_snapshot_per_project(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)

    cached = client.get(f"/api/projects/{project_id}")
    assert cached.status_code == 200
    append_fixture_patch(app.state.service, _update_experiment_summary("Current graph summary."))

    def refuse_current_state_read():
        raise AssertionError("landing polling must not read current project history")

    monkeypatch.setattr(app.state.service.history, "state", refuse_current_state_read)

    store = app.state.background_tasks.store
    original = store.project_experiment_control_projection_snapshots
    calls: list[tuple[str, GraphTargetRef | None]] = []

    def capture(requested_project_id, *args, **kwargs):
        calls.append((requested_project_id, kwargs.get("graph_target")))
        return original(requested_project_id, *args, **kwargs)

    monkeypatch.setattr(store, "project_experiment_control_projection_snapshots", capture)
    response = client.get("/api/episodes?mode=experiment_loop")

    assert response.status_code == 200
    assert calls == [(project_id, None)]
    assert len(response.json()["entries"]) == 1
    entry = response.json()["entries"][0]
    assert set(entry) == {
        "project_id",
        "project_name",
        "project_reachable",
        "graph_target",
        "graph_head",
        "parent_episode_id",
        "parent_watching",
        "node",
        "control",
        "episode",
    }
    assert entry["project_id"] == project_id
    assert entry["project_name"] == manifest.name
    assert entry["project_reachable"] is True
    assert entry["graph_target"] == {"kind": "main", "branch_id": None}
    assert entry["graph_head"] is None
    assert entry["parent_episode_id"] is None
    assert entry["parent_watching"] is False
    assert entry["node"]["id"] == "exp/launched"
    assert entry["node"]["current_summary"] == ""
    assert entry["control"]["episode_id"] == current_episode
    assert entry["control"]["invocations_used"] == 1
    assert entry["control"]["invocation_ceiling"] == 3
    assert entry["control"]["operational"]["current_operation_id"] == "current-loop"
    assert entry["control"]["operational"]["current_status"] == "succeeded"


def test_space_runs_aggregates_experiment_and_auto_research_parents(
    manifest, tmp_path: Path
) -> None:
    """The orchestrator's child is listed on the orchestrator's run, not alone."""
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    parent, child = _record_branch_target_child_experiment(app, node_id="exp/never-run")
    store = app.state.background_tasks.store
    assert parent.root_operation_id is not None
    store.record_agent_task_receipt(
        parent.root_operation_id,
        "agent_launch",
        {
            "machine_id": BACKEND_MACHINE_ID,
            "canonical_repository_roots": [manifest.repository_map["repo-a"].path],
        },
    )
    authorizer = authorized_human(store)
    store.rename_space_user(authorizer.user_id, "Changed display name")
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200

    response = client.get("/api/space/runs")

    assert response.status_code == 200, response.text
    entries = response.json()
    assert {(entry["mode"], entry["episode_id"]) for entry in entries} == {
        ("experiment_loop", current_episode),
        ("auto_research", parent.episode_id),
    }
    assert all(entry["project_id"] == project_id for entry in entries)
    assert all(entry["project_name"] == manifest.name for entry in entries)
    assert all(entry["authorized_by"] == authorizer.model_dump(mode="json") for entry in entries)
    experiment = next(entry for entry in entries if entry["episode_id"] == current_episode)
    assert experiment["started_by"]["kind"] == "human"
    assert experiment["started_by"]["human"] == authorizer.model_dump(mode="json")
    assert experiment["checkout"]["kind"] == "shared"
    assert experiment["experiment_id"] == "exp/launched"
    assert experiment["run_section"] == "actionable"
    auto_research = next(entry for entry in entries if entry["episode_id"] == parent.episode_id)
    assert auto_research["experiment_id"] is None
    assert auto_research["title"] == "Auto-research"
    assert auto_research["run_section"] == "running"
    branch_name = store.branch_names(project_id)[parent.episode_id]
    assert auto_research["graph_branch_name"] == branch_name
    assert experiment["graph_branch_name"] == "main"

    episodes = client.get(f"/api/projects/{project_id}/episodes")
    assert episodes.status_code == 200, episodes.text
    parent_row = next(row for row in episodes.json() if row["episode_id"] == parent.episode_id)
    assert auto_research["checkout"] == parent_row["checkout"]
    assert auto_research["checkout"]["available"] is True
    assert auto_research["checkout"]["repository_paths"] == [manifest.repository_map["repo-a"].path]


def test_space_runs_keeps_completed_parents_for_seven_days() -> None:
    as_of = datetime(2026, 9, 2, 12, tzinfo=UTC)

    def entry(last_activity_at: datetime, section: str) -> SpaceRunIndexEntryResponse:
        return SpaceRunIndexEntryResponse(
            episode_id=str(uuid.uuid4()),
            project_id=str(uuid.uuid4()),
            project_name="TTL project",
            project_reachable=True,
            mode="auto_research",
            title="Auto-research",
            graph_target=GraphTargetRef(kind="main"),
            parent_episode_id=None,
            experiment_id=None,
            started_at=last_activity_at.isoformat(),
            last_activity_at=last_activity_at.isoformat(),
            health_label="Completed",
            health_tone="completed",
            run_section=section,
        )

    cutoff = as_of - timedelta(days=7)
    assert _space_run_is_visible(entry(cutoff, "completed"), as_of=as_of) is True
    assert (
        _space_run_is_visible(entry(cutoff - timedelta(microseconds=1), "completed"), as_of=as_of)
        is False
    )
    assert (
        _space_run_is_visible(entry(cutoff - timedelta(days=30), "actionable"), as_of=as_of) is True
    )
    assert _space_run_is_visible(entry(cutoff - timedelta(days=30), "running"), as_of=as_of) is True
    archived = entry(cutoff - timedelta(days=30), "completed").model_copy(update={"archived": True})
    assert _space_run_is_visible(archived, as_of=as_of) is True


def test_experiment_indexes_overlay_shared_archive_state_without_mutating_cached_controls(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, episode_id = _seed_indexed_project(app)
    store = app.state.background_tasks.store
    store.request_episode_stop(episode_id)
    store.mark_episode_stop_skipped(episode_id)
    client = signed_in_client(app)
    response = client.get(f"/api/projects/{project_id}")
    assert response.status_code == 200, response.text
    cached = response.json()
    cached["experiment_control"]["exp/launched"]["episode"].update(
        {"archived": False, "can_archive": False}
    )
    before = json.dumps(cached, sort_keys=True)
    monkeypatch.setattr(
        app.state.services.project_display_cache,
        "complete_cached_transition_control",
        lambda *_args, **_kwargs: cached,
    )
    authorizer = authorized_human(store)
    for archived in (True, False):
        store.set_episode_archived(project_id, episode_id, authorizer.user_id, archived=archived)
        for path in (
            "/api/episodes?mode=experiment_loop",
            f"/api/projects/{project_id}/experiment-episodes?mode=experiment_loop",
        ):
            response = client.get(path)
            assert response.status_code == 200, response.text
            entry = response.json()["entries"][0]
            assert entry["episode"]["episode_id"] == episode_id
            assert entry["episode"]["archived"] is archived
            assert entry["episode"]["can_archive"] is True
            assert entry["control"]["episode"] == entry["episode"]
        response = client.get("/api/space/runs")
        assert response.status_code == 200, response.text
        entry = next(item for item in response.json() if item["episode_id"] == episode_id)
        assert entry["archived"] is archived
        assert entry["can_archive"] is True
    assert json.dumps(cached, sort_keys=True) == before


def test_space_runs_retains_exact_archived_history_beyond_current_indexes_and_ttl(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    """Archived history is kept even when older than both the clock and the seeded current run."""
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode_id = _seed_indexed_project(app)
    store = app.state.background_tasks.store
    authorizer = authorized_human(store)
    older_task = store.agent_task("older-loop")
    assert older_task is not None and older_task.episode_id is not None
    parent, child = _record_branch_target_child_experiment(app, node_id="exp/never-run")
    for episode in (child, parent):
        for task in store.episode_tasks(episode.episode_id):
            store.complete_agent_task(task.operation_id, applied_revision=None, result={})
        store.request_episode_stop(episode.episode_id)
        store.mark_episode_stop_skipped(episode.episode_id)
    replacement_id = str(uuid.uuid4())
    _record_loop(
        store,
        project_id,
        episode_id=replacement_id,
        operation_id="replacement-loop",
        created_at=store.now(),
        node_id="exp/never-run",
    )
    archived_ids = {older_task.episode_id, parent.episode_id, child.episode_id}
    history_before = min(
        datetime.fromisoformat(store.now()), datetime.fromisoformat(older_task.created_at)
    )
    old_timestamp = (history_before - timedelta(days=30)).isoformat()
    with store.connection() as connection:
        connection.executemany(
            """
            UPDATE episodes SET created_at = ?, updated_at = ?, ended_at = ?
            WHERE episode_id = ?
            """,
            [(old_timestamp, old_timestamp, old_timestamp, item) for item in archived_ids],
        )
    for episode_id in archived_ids:
        store.set_episode_archived(project_id, episode_id, authorizer.user_id, archived=True)

    hidden_project_id = str(uuid.uuid4())
    store.upsert_project(
        ProjectRecord(
            project_id=hidden_project_id,
            home_space_id=store.space_id,
            locator=str(tmp_path / "hidden" / "manifest.toml"),
            name="Hidden project",
            state_machine_id=BACKEND_MACHINE_ID,
            state_path=str(tmp_path / "hidden" / ".research"),
            added_at=store.now(),
        )
    )
    store.seat_project_member(hidden_project_id, authorizer.user_id)
    hidden_episode_id = str(uuid.uuid4())
    _record_loop(
        store,
        hidden_project_id,
        episode_id=hidden_episode_id,
        operation_id="hidden-loop",
        created_at=old_timestamp,
    )
    store.request_episode_stop(hidden_episode_id)
    store.mark_episode_stop_skipped(hidden_episode_id)
    store.set_episode_archived(
        hidden_project_id, hidden_episode_id, authorizer.user_id, archived=True
    )
    with store.connection() as connection:
        connection.execute("DELETE FROM project_members WHERE project_id = ?", (hidden_project_id,))

    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200

    def reject_old_branch_load(*_args, **_kwargs):
        raise AssertionError("archived history must not rehydrate old branch graphs")

    monkeypatch.setattr(app.state.service, "for_graph_target", reject_old_branch_load)
    metadata_batches = []
    original_metadata = store.episode_loop_metadata_snapshots

    def metadata_batch(episodes):
        metadata_batches.append({episode.episode_id for episode in episodes})
        snapshots = original_metadata(episodes)
        for episode in episodes:
            assert episode_loop_metadata_from_snapshot(
                episode, snapshots[episode.episode_id]
            ) == episode_loop_metadata(store, episode)
        return snapshots

    monkeypatch.setattr(store, "episode_loop_metadata_snapshots", metadata_batch)
    response = client.get("/api/space/runs")
    assert response.status_code == 200, response.text
    entries = {item["episode_id"]: item for item in response.json()}
    listed_ids = archived_ids - {child.episode_id}
    assert set(entries) == listed_ids | {current_episode_id, replacement_id}
    assert metadata_batches == [archived_ids]
    assert all(entries[item]["archived"] for item in listed_ids)
    assert all(entries[item]["can_archive"] for item in listed_ids)
    assert all(entries[item]["run_section"] == "completed" for item in listed_ids)
    assert all(
        entries[item]["authorized_by"] == authorizer.model_dump(mode="json") for item in listed_ids
    )
    assert entries[older_task.episode_id]["title"] == "Launched loop"
    assert entries[older_task.episode_id]["experiment_id"] == "exp/launched"
    assert entries[parent.episode_id]["title"] == "Auto-research"
    assert entries[parent.episode_id]["graph_target"] == parent.graph_target.model_dump(mode="json")


def test_space_runs_lists_only_the_newest_auto_research_chain_member(
    manifest, tmp_path: Path
) -> None:
    """The source ends before its continuation goes live, as in one chain, and an archived source
    stays folded into its chain.
    """
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    parent, _child = _record_branch_target_child_experiment(app, node_id="exp/never-run")
    store = app.state.background_tasks.store
    continuation_id = str(uuid.uuid4())
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET status = 'completed', ended_at = ? WHERE episode_id = ?",
            (store.now(), parent.episode_id),
        )
        columns = [row[1] for row in connection.execute("PRAGMA table_info(episodes)")]
        copied = ", ".join(
            "?" if column in {"episode_id", "continues_episode_id", "root_operation_id"} else column
            for column in columns
        )
        values = {
            "episode_id": continuation_id,
            "continues_episode_id": parent.episode_id,
            "root_operation_id": None,
        }
        connection.execute(
            f"INSERT INTO episodes ({', '.join(columns)}) SELECT {copied} FROM episodes "
            "WHERE episode_id = ?",
            (*(values[column] for column in columns if column in values), parent.episode_id),
        )
        connection.execute(
            "UPDATE episodes SET status = 'running', ended_at = NULL WHERE episode_id = ?",
            (continuation_id,),
        )

    snapshots = store.auto_research_space_run_projection_snapshots(
        {project_id}, completed_since="2000-01-01T00:00:00+00:00"
    )

    assert [snapshot.episode.episode_id for snapshot in snapshots] == [continuation_id]
    authorizer = authorized_human(store)
    store.set_episode_archived(project_id, parent.episode_id, authorizer.user_id, archived=True)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    response = client.get("/api/space/runs")
    assert response.status_code == 200, response.text
    listed = {entry["episode_id"] for entry in response.json() if entry["mode"] == "auto_research"}
    assert listed == {continuation_id}


def test_space_runs_filters_old_completed_auto_research_before_hydration(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    parent, _child = _record_branch_target_child_experiment(app, node_id="exp/never-run")
    store = app.state.background_tasks.store
    old_timestamp = "2026-08-01T00:00:00+00:00"
    with store.connection() as connection:
        connection.execute(
            """
            UPDATE episodes
            SET status = 'completed', updated_at = ?, ended_at = ?
            WHERE episode_id = ?
            """,
            (old_timestamp, old_timestamp, parent.episode_id),
        )

    hydrated_auto_research_ids: list[str] = []
    original_serialize_episode = api_index_module.serialize_episode

    def capture_hydration(store, requested_project_id, episode, **kwargs):
        if episode.mode == "auto_research":
            hydrated_auto_research_ids.append(episode.episode_id)
        return original_serialize_episode(store, requested_project_id, episode, **kwargs)

    monkeypatch.setattr(api_index_module, "serialize_episode", capture_hydration)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200

    response = client.get("/api/space/runs")

    assert response.status_code == 200, response.text
    assert parent.episode_id not in {entry["episode_id"] for entry in response.json()}
    assert hydrated_auto_research_ids == []


def test_space_runs_batches_recent_auto_research_without_full_parent_loads(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    store = app.state.background_tasks.store
    terminal_episode_id = str(uuid.uuid4())
    other_terminal_episode_id = str(uuid.uuid4())
    expired_terminal_episode_id = str(uuid.uuid4())
    active_episode_id = str(uuid.uuid4())
    active_operation_id = str(uuid.uuid4())
    now = store.now()
    expired_at = (datetime.fromisoformat(now) - timedelta(days=8)).isoformat()
    with store.connection() as connection:
        connection.executemany(
            """
            INSERT INTO episodes (
                episode_id, project_id, mode, root_operation_id, status, invocation_ceiling,
                created_at, updated_at, ended_at
            ) VALUES (?, ?, 'auto_research', ?, ?, 1, ?, ?, ?)
            """,
            [
                (terminal_episode_id, project_id, None, "completed", now, now, now),
                (other_terminal_episode_id, project_id, None, "completed", now, now, now),
                (
                    expired_terminal_episode_id,
                    project_id,
                    None,
                    "completed",
                    expired_at,
                    expired_at,
                    expired_at,
                ),
                (active_episode_id, project_id, active_operation_id, "running", now, now, None),
            ],
        )
        connection.executemany(
            """
            INSERT INTO graph_runs (
                operation_id, project_id, episode_id, kind, status, request_json,
                created_at, updated_at, status_message, native_session_id,
                last_activity_at
            ) VALUES (?, ?, ?, 'auto_research', ?, '{}', ?, ?, ?, ?, ?)
            """,
            [
                (
                    "terminal-task",
                    project_id,
                    terminal_episode_id,
                    "succeeded",
                    now,
                    now,
                    "Completed",
                    None,
                    now,
                ),
                (
                    active_operation_id,
                    project_id,
                    active_episode_id,
                    "running",
                    now,
                    now,
                    "Running",
                    "native-session",
                    now,
                ),
            ],
        )
        connection.execute(
            """
            INSERT INTO auto_research_invocations (
                episode_id, operation_id, allocation_operation_id, role,
                actor_operation_id, control_node_id, created_at
            ) VALUES (?, ?, ?, 'orchestrator', ?, NULL, ?)
            """,
            (
                active_episode_id,
                active_operation_id,
                active_operation_id,
                active_operation_id,
                now,
            ),
        )

    batch_calls = 0
    projection_selects: list[str] = []
    original_batch = store.auto_research_space_run_projection_snapshots
    original_connection = store.connection

    @contextmanager
    def traced_connection():
        with original_connection() as connection:
            connection.set_trace_callback(
                lambda statement: (
                    projection_selects.append(statement)
                    if statement.lstrip().upper().startswith("SELECT")
                    else None
                )
            )
            yield connection

    monkeypatch.setattr(store, "connection", traced_connection)
    snapshots = original_batch(
        {project_id},
        completed_since=(datetime.now(UTC) - timedelta(days=7)).isoformat(),
    )
    assert len(snapshots) == 3
    assert len(projection_selects) == 5
    snapshots_by_id = {snapshot.episode.episode_id: snapshot for snapshot in snapshots}
    assert expired_terminal_episode_id not in snapshots_by_id
    assert snapshots_by_id[terminal_episode_id].tasks == []
    assert [task.operation_id for task in snapshots_by_id[active_episode_id].tasks] == [
        active_operation_id
    ]

    with original_connection() as connection:
        plans = {
            "current": connection.execute(
                """
                EXPLAIN QUERY PLAN SELECT episode_id FROM episodes
                WHERE project_id = ? AND mode = 'auto_research'
                  AND status NOT IN ('completed', 'stopped')
                """,
                (project_id,),
            ).fetchall(),
            "wrapping": connection.execute(
                """
                EXPLAIN QUERY PLAN SELECT episode_id FROM episodes
                WHERE project_id = ? AND mode = 'auto_research'
                  AND status IN ('completed', 'stopped')
                  AND wrapup_state IN ('pending', 'running')
                """,
                (project_id,),
            ).fetchall(),
            "recent": connection.execute(
                """
                EXPLAIN QUERY PLAN SELECT episode_id FROM episodes
                WHERE project_id = ? AND mode = 'auto_research'
                  AND status IN ('completed', 'stopped')
                  AND wrapup_state NOT IN ('pending', 'running')
                  AND julianday(COALESCE(ended_at, updated_at)) >= julianday(?)
                """,
                (project_id, now),
            ).fetchall(),
            "tasks": connection.execute(
                "EXPLAIN QUERY PLAN SELECT operation_id FROM graph_runs WHERE episode_id = ?",
                (active_episode_id,),
            ).fetchall(),
            "recoveries": connection.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT operation_id FROM auto_research_recoveries
                WHERE episode_id = ? ORDER BY updated_at DESC, recovery_id DESC
                """,
                (active_episode_id,),
            ).fetchall(),
        }
    plan_details = {
        name: " ".join(str(row["detail"]) for row in rows) for name, rows in plans.items()
    }
    assert "episodes_space_runs_current" in plan_details["current"]
    assert "episodes_space_runs_wrapping" in plan_details["wrapping"]
    assert "episodes_space_runs_recent" in plan_details["recent"]
    assert "graph_runs_episode" in plan_details["tasks"]
    assert "auto_research_recoveries_episode" in plan_details["recoveries"]

    def capture_batch(project_ids, *, completed_since):
        nonlocal batch_calls
        batch_calls += 1
        return original_batch(project_ids, completed_since=completed_since)

    def reject_legacy_load(*_args, **_kwargs):
        raise AssertionError("space Runs must not hydrate full Auto-research parents")

    monkeypatch.setattr(store, "auto_research_space_run_projection_snapshots", capture_batch)
    monkeypatch.setattr(store, "episode_tasks", reject_legacy_load)
    monkeypatch.setattr(store, "auto_research_state", reject_legacy_load)
    monkeypatch.setattr(store, "episode_report", reject_legacy_load)
    monkeypatch.setattr(store, "episode_budget_meter", reject_legacy_load)

    response = signed_in_client(app).get("/api/space/runs")

    assert response.status_code == 200, response.text
    assert terminal_episode_id in {entry["episode_id"] for entry in response.json()}
    terminal = next(
        entry for entry in response.json() if entry["episode_id"] == terminal_episode_id
    )
    assert terminal["authorized_by"] is None
    assert batch_calls == 1


def test_space_run_projection_keeps_one_sqlite_snapshot_during_concurrent_lifecycle_change(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    store = app.state.background_tasks.store
    episode_id = str(uuid.uuid4())
    operation_id = str(uuid.uuid4())
    now = store.now()
    with store.connection() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute(
            """
            INSERT INTO episodes (
                episode_id, project_id, mode, root_operation_id, status,
                invocation_ceiling, created_at, updated_at
            ) VALUES (?, ?, 'auto_research', ?, 'running', 1, ?, ?)
            """,
            (episode_id, project_id, operation_id, now, now),
        )
        connection.execute(
            """
            INSERT INTO graph_runs (
                operation_id, project_id, episode_id, kind, status, request_json,
                created_at, updated_at, status_message, last_activity_at
            ) VALUES (?, ?, ?, 'auto_research', 'queued', '{}', ?, ?, 'Queued', ?)
            """,
            (operation_id, project_id, episode_id, now, now, now),
        )
        connection.execute(
            """
            INSERT INTO auto_research_invocations (
                episode_id, operation_id, allocation_operation_id, role,
                actor_operation_id, control_node_id, created_at
            ) VALUES (?, ?, ?, 'orchestrator', ?, NULL, ?)
            """,
            (episode_id, operation_id, operation_id, operation_id, now),
        )

    original_connection = store.connection
    lifecycle_advanced: list[bool] = []
    mutation_errors: list[Exception] = []

    @contextmanager
    def advancing_connection():
        with original_connection() as connection:

            def advance_before_task_read(statement: str) -> None:
                if lifecycle_advanced or "FROM graph_runs AS run" not in statement:
                    return
                try:
                    with sqlite3.connect(store.path, timeout=5) as writer:
                        writer.execute(
                            """
                            UPDATE episodes
                            SET status = 'stopping', stop_requested_at = ?, updated_at = ?
                            WHERE episode_id = ?
                            """,
                            (now, now, episode_id),
                        )
                        writer.execute(
                            """
                            UPDATE graph_runs
                            SET status = 'paused', native_session_id = 'native-session',
                                updated_at = ?, last_activity_at = ?
                            WHERE operation_id = ?
                            """,
                            (now, now, operation_id),
                        )
                    lifecycle_advanced.append(True)
                except Exception as exc:  # pragma: no cover - asserted below
                    mutation_errors.append(exc)

            connection.set_trace_callback(advance_before_task_read)
            yield connection

    monkeypatch.setattr(store, "connection", advancing_connection)
    snapshots = store.auto_research_space_run_projection_snapshots(
        {project_id},
        completed_since=(datetime.now(UTC) - timedelta(days=7)).isoformat(),
    )

    assert mutation_errors == []
    assert lifecycle_advanced == [True]
    snapshot = next(item for item in snapshots if item.episode.episode_id == episode_id)
    assert snapshot.episode.status == "running"
    assert [task.status for task in snapshot.tasks] == ["queued"]
    with original_connection() as connection:
        durable_episode = connection.execute(
            "SELECT status FROM episodes WHERE episode_id = ?", (episode_id,)
        ).fetchone()
        durable_task = connection.execute(
            "SELECT status FROM graph_runs WHERE operation_id = ?", (operation_id,)
        ).fetchone()
    assert durable_episode is not None and durable_episode["status"] == "stopping"
    assert durable_task is not None and durable_task["status"] == "paused"


def test_experiment_index_skips_an_orphan_main_runtime(manifest, tmp_path: Path) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    _record_loop(
        app.state.background_tasks.store,
        project_id,
        episode_id=str(uuid.uuid4()),
        operation_id="orphan-loop",
        created_at="2026-08-10T00:00:00+00:00",
        node_id="exp/removed",
    )

    response = client.get("/api/episodes?mode=experiment_loop")

    assert response.status_code == 200
    assert [entry["episode"]["episode_id"] for entry in response.json()["entries"]] == [
        current_episode
    ]


def test_human_branch_experiment_index_preserves_own_parentage(manifest, tmp_path) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    append_fixture_patch(app.state.service, seed_patch())
    append_fixture_patch(app.state.service, _experiment_patch())
    project_id = app.state.default_project_id
    assert project_id is not None
    owner, _ = _record_branch_target_child_experiment(app)
    store = app.state.background_tasks.store
    episode_id = str(uuid.uuid4())
    _record_loop(
        store,
        project_id,
        episode_id=episode_id,
        operation_id="human-branch-loop",
        created_at=store.now(),
        node_id="exp/never-run",
        graph_target=owner.graph_target,
    )
    assert store.auto_research_child_experiment(episode_id) is None
    client = signed_in_client(app)
    for path in (
        f"/api/projects/{project_id}/experiment-episodes?mode=experiment_loop",
        "/api/episodes?mode=experiment_loop",
    ):
        response = client.get(path)
        assert response.status_code == 200
        entry = next(
            item
            for item in response.json()["entries"]
            if item["episode"]["episode_id"] == episode_id
        )
        assert entry["parent_episode_id"] is None
        assert entry["parent_watching"] is False
        assert entry["graph_target"] == owner.graph_target.model_dump(mode="json")
        assert entry["episode"]["isolation_owner_episode_id"] == owner.episode_id


def test_owned_fork_experiment_runs_and_human_stop(manifest, tmp_path):
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    append_fixture_patch(app.state.service, seed_patch())
    append_fixture_patch(app.state.service, _experiment_patch())
    _, child = _record_branch_target_child_experiment(app, fork=True)
    with signed_in_client(app) as client:
        response = client.get("/api/episodes", params={"mode": "experiment_loop"})
        assert response.status_code == 200
        assert any(
            row["episode"]["episode_id"] == child.episode_id for row in response.json()["entries"]
        )
        response = client.post(
            f"/api/projects/{child.project_id}/episodes/{child.episode_id}/stop", json={}
        )
        assert response.status_code == 200
        assert app.state.background_tasks.store.episode(child.episode_id).stop_requested_at


def test_branch_modified_child_experiment_uses_exact_target_across_index_and_stop(
    manifest,
    tmp_path: Path,
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    append_fixture_patch(service, seed_patch())
    append_fixture_patch(service, _experiment_patch())
    project_id = app.state.default_project_id
    assert project_id is not None
    main_episode_id = str(uuid.uuid4())
    store = app.state.background_tasks.store
    _record_loop(
        store,
        project_id,
        episode_id=main_episode_id,
        operation_id="superseded-main-loop",
        created_at="2026-08-17T00:00:00+00:00",
    )
    store.request_episode_stop(main_episode_id)
    store.mark_episode_stop_skipped(main_episode_id)
    parent, child = _record_branch_target_child_experiment(
        app,
        branch_ops=[
            {
                "op": "update_nodes",
                "nodes": [
                    {
                        "id": "exp/launched",
                        "changes": {
                            "title": "Branch-only loop title",
                            "current_summary": "Visible only on the episode branch.",
                        },
                    }
                ],
            }
        ],
    )
    assert parent.graph_base_head is not None
    assert (
        store.experiment_loop_runtime(
            project_id, "exp/launched", graph_target=parent.graph_target
        ).episode_id
        == child.episode_id
    )
    assert (
        store.experiment_loop_runtime(
            project_id,
            "exp/launched",
            graph_target=GraphTargetRef(),
        ).episode_id
        == main_episode_id
    )
    assert (
        store.experiment_loop_runtime(
            project_id,
            "exp/launched",
            graph_target=parent.graph_target,
        ).episode_id
        == child.episode_id
    )
    assert (
        store.active_experiment_control_ids(
            project_id,
            graph_target=GraphTargetRef(),
        )
        == set()
    )
    assert store.active_experiment_control_ids(
        project_id,
        graph_target=parent.graph_target,
    ) == {"exp/launched"}

    client = signed_in_client(app)
    try:
        cached = client.get(f"/api/projects/{project_id}")
        assert cached.status_code == 200
        assert cached.json()["graph"]["nodes"]["exp/launched"]["current_summary"] == ""
        assert cached.json()["experiment_control"]["exp/launched"]["episode_id"] == main_episode_id
        assert (
            cached.json()["experiment_control"]["exp/launched"]["episode"]["episode_id"]
            == main_episode_id
        )

        main_state = service.history.state()
        main_node = main_state.nodes["exp/launched"]
        preview = client.post(
            f"/api/projects/{project_id}/sync/preview",
            json={
                "base_revision": main_state.revision,
                "nodes": [
                    {
                        "node_id": main_node.id,
                        "base_updated_rev": main_node.updated_rev,
                        "changes": {"current_summary": "Previewed on main only."},
                    }
                ],
            },
        )
        assert preview.status_code == 200, preview.text
        preview_control = preview.json()["projection"]["experiment_control"]["exp/launched"]
        assert preview_control["episode_id"] == main_episode_id
        assert preview_control["episode"]["episode_id"] == main_episode_id

        invalid_main_run = client.post(
            f"/api/projects/{project_id}/experiments/exp%2Flaunched/run",
            json={},
        )
        assert invalid_main_run.status_code == 422

        project_list = client.get(
            f"/api/projects/{project_id}/episodes",
            params={"mode": "experiment_loop"},
        )
        assert project_list.status_code == 200
        project_child = next(
            item for item in project_list.json() if item["episode_id"] == child.episode_id
        )
        assert project_child["episode_id"] == child.episode_id
        assert project_child["graph_target"] == parent.graph_target.model_dump(mode="json")
        assert project_child["graph_base_head"] == parent.graph_base_head.model_dump(mode="json")
        assert project_child["graph_branch"]["branch_id"] == parent.episode_id

        experiment_index = client.get("/api/episodes", params={"mode": "experiment_loop"})
        assert experiment_index.status_code == 200
        assert len(experiment_index.json()["entries"]) == 2
        entry = next(
            item
            for item in experiment_index.json()["entries"]
            if item["episode"]["episode_id"] == child.episode_id
        )
        indexed_child = entry["episode"]
        assert indexed_child["episode_id"] == child.episode_id
        assert indexed_child["graph_target"] == parent.graph_target.model_dump(mode="json")
        assert indexed_child["graph_base_head"] == parent.graph_base_head.model_dump(mode="json")
        assert indexed_child["graph_branch"]["branch_id"] == parent.episode_id
        assert entry["graph_target"] == parent.graph_target.model_dump(mode="json")
        assert entry["graph_head"]["target"] == parent.graph_target.model_dump(mode="json")
        assert entry["graph_head"]["revision"] > parent.graph_base_head.revision
        assert entry["parent_episode_id"] == parent.episode_id
        assert entry["parent_watching"] is False
        assert entry["node"]["title"] == "Branch-only loop title"
        assert entry["node"]["current_summary"] == "Visible only on the episode branch."
        assert entry["control"]["episode_id"] == child.episode_id

        main_stop = client.post(
            f"/api/projects/{project_id}/experiments/exp%2Flaunched/stop", json={}
        )
        assert main_stop.status_code == 200
        assert main_stop.json()["episode_id"] == main_episode_id
        assert store.episode(child.episode_id).stop_requested_at is None
        exact_stop = client.post(
            f"/api/projects/{project_id}/experiments/exp%2Flaunched/stop",
            params={"episode_id": child.episode_id},
            json={},
        )
        assert exact_stop.status_code == 200
        assert exact_stop.json()["episode_id"] == child.episode_id
        exact_episode_stop = client.post(
            f"/api/projects/{project_id}/episodes/{child.episode_id}/stop", json={}
        )
        assert exact_episode_stop.status_code == 200
        assert exact_episode_stop.json()["episode_id"] == child.episode_id
        assert exact_episode_stop.json()["graph_target"] == parent.graph_target.model_dump(
            mode="json"
        )
    finally:
        client.close()


@pytest.mark.parametrize(
    ("parent_condition", "expected_parent_watching"),
    [
        pytest.param(
            {"node_id": "exp/branch-created", "status_in": ["abandoned", "completed"]},
            True,
            id="terminal-node-status",
        ),
        pytest.param(
            {"node_id": "exp/branch-created", "proposal_resolved": True},
            False,
            id="proposal-resolution",
        ),
        pytest.param(
            {"node_id": "exp/branch-created", "status_in": ["running"]},
            False,
            id="nonterminal-node-status",
        ),
    ],
)
def test_branch_created_child_experiment_is_indexed_without_entering_main_cache(
    manifest,
    tmp_path: Path,
    parent_condition: dict[str, object],
    expected_parent_watching: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    append_fixture_patch(service, seed_patch())
    parent, child = _record_branch_target_child_experiment(
        app,
        node_id="exp/branch-created",
        branch_ops=[
            {
                "op": "create_nodes",
                "nodes": [
                    {
                        "id": "exp/branch-created",
                        "type": "experiment",
                        "title": "Created only on the episode branch",
                        "objective": "Prove the cross-project index follows branch truth.",
                        "completion_criteria": ["The branch-only node appears in Runs."],
                        "invocation_ceiling": 3,
                    }
                ],
            }
        ],
    )
    project_id = app.state.default_project_id
    assert project_id is not None
    assert parent.root_operation_id is not None
    branch_head = service.for_graph_target(
        parent.graph_target,
        expected_episode_id=parent.episode_id,
    ).history.head_ref()
    watcher_id = str(uuid.uuid4())
    now = app.state.background_tasks.store.now()
    app.state.background_tasks.store.arm_watcher(
        WatcherRecord(
            watcher_id=watcher_id,
            agent_id=parent.episode_id,
            project_id=project_id,
            purpose="Parent graph condition",
            origin_turn_id=parent.root_operation_id,
            created_at=now,
            checks=[
                WatcherCheckRecord(
                    check_id=watcher_id,
                    watcher_id=watcher_id,
                    definition="graph",
                    condition=parent_condition,
                    graph_target=parent.graph_target,
                    armed_head=branch_head.revision,
                    created_at=now,
                )
            ],
        )
    )

    with signed_in_client(app) as client:
        cached = client.get(f"/api/projects/{project_id}")
        assert cached.status_code == 200
        assert "exp/branch-created" not in cached.json()["graph"]["nodes"]

        workspace = service.history.workspace
        refresh_if_stale = workspace.refresh_if_stale
        refresh_bounds: list[float] = []

        def recorded_refresh(max_age_seconds: float) -> bool:
            """The seeded Experiment-loop task reads this workspace on the background worker too, so
            only the index route's reads count.
            """
            if any(frame.name == "experiment_episodes" for frame in traceback.extract_stack()):
                refresh_bounds.append(max_age_seconds)
            return refresh_if_stale(max_age_seconds)

        @contextmanager
        def forbidden_transaction():
            raise AssertionError("the Experiment index must open branches read-only")
            yield

        monkeypatch.setattr(workspace, "refresh_if_stale", recorded_refresh)
        monkeypatch.setattr(workspace, "transaction", forbidden_transaction)
        response = client.get("/api/episodes", params={"mode": "experiment_loop"})
        monkeypatch.undo()
        assert response.status_code == 200
        assert refresh_bounds
        assert set(refresh_bounds) == {REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS}
        assert len(response.json()["entries"]) == 1
        entry = response.json()["entries"][0]
        assert entry["node"]["id"] == "exp/branch-created"
        assert entry["node"]["title"] == "Created only on the episode branch"
        assert entry["control"]["episode_id"] == child.episode_id
        assert entry["episode"]["episode_id"] == child.episode_id
        assert entry["graph_target"] == parent.graph_target.model_dump(mode="json")
        assert entry["graph_head"]["target"] == parent.graph_target.model_dump(mode="json")
        assert entry["parent_episode_id"] == parent.episode_id
        assert entry["parent_watching"] is expected_parent_watching
        assert "exp/branch-created" not in service.history.state().nodes


def test_exact_experiment_stop_routes_share_the_named_human_gate(manifest, tmp_path: Path) -> None:
    app = create_raw_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    episode_id = str(uuid.uuid4())

    with signed_in_client(app) as client:
        responses = [
            client.post(
                f"/api/projects/{project_id}/experiments/exp%2Fbranch-created/stop",
                params={"episode_id": episode_id},
                json={},
            ),
            client.post(f"/api/projects/{project_id}/episodes/{episode_id}/stop", json={}),
        ]

    for response in responses:
        assert response.status_code == 428
        assert response.json()["detail"]["code"] == "identity_name_required"


def test_terminal_exact_experiment_stop_is_a_conflict_instead_of_a_server_error(
    manifest,
    tmp_path: Path,
    monkeypatch,
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    append_fixture_patch(app.state.service, seed_patch())
    _parent, child = _record_branch_target_child_experiment(
        app,
        node_id="exp/terminal-stop",
        branch_ops=[
            {
                "op": "create_nodes",
                "nodes": [
                    {
                        "id": "exp/terminal-stop",
                        "type": "experiment",
                        "title": "Terminal stop",
                        "objective": "Reject a stale Stop action without a 500.",
                        "invocation_ceiling": 2,
                    }
                ],
            }
        ],
    )

    def terminal_stop(*_args, **_kwargs):
        raise EpisodeNotRunning("the episode can no longer be stopped before wrap-up")

    monkeypatch.setattr(
        app.state.background_tasks.store,
        "request_experiment_loop_stop",
        terminal_stop,
    )
    with signed_in_client(app) as client:
        response = client.post(
            f"/api/projects/{child.project_id}/experiments/exp%2Fterminal-stop/stop",
            params={"episode_id": child.episode_id},
            json={},
        )

    assert response.status_code == 409
    assert "can no longer be stopped" in response.json()["detail"]


def test_experiment_index_keeps_cached_unavailable_project_without_opening_it(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    first_app = create_app(str(manifest.path), data_dir=data_dir)
    project_id, current_episode = _seed_indexed_project(first_app)
    first_client = signed_in_client(first_app)
    snapshot = first_client.get(f"/api/projects/{project_id}").json()
    snapshot["canonical_state"]["reachable"] = False
    snapshot["canonical_state"]["error"] = "Project host is unavailable."
    first_app.state.catalog.update_summary(project_id, snapshot)
    first_app.state.catalog.write_cached_snapshot(project_id, snapshot)

    record = first_app.state.catalog.store.project(project_id)
    assert record is not None
    first_app.state.catalog.store.upsert_project(
        ProjectRecord(
            project_id="unusable-project",
            locator=str(tmp_path / "missing" / "manifest.toml"),
            name="Unusable project",
            state_machine_id=BACKEND_MACHINE_ID,
            state_path=str(tmp_path / "missing" / ".research"),
            added_at=record.added_at,
        )
    )

    restarted = create_app(data_dir=data_dir)

    def refuse_open(_project_id):
        raise AssertionError("the experiment index must not open inactive projects")

    monkeypatch.setattr(restarted.state.catalog, "_open_service", refuse_open)
    response = signed_in_client(restarted).get("/api/episodes?mode=experiment_loop")

    assert response.status_code == 200
    assert len(response.json()["entries"]) == 1
    entry = response.json()["entries"][0]
    assert entry["project_id"] == project_id
    assert entry["project_reachable"] is False
    assert entry["control"]["episode_id"] == current_episode
    assert project_id not in restarted.state.catalog._services
    assert "unusable-project" not in restarted.state.catalog._services


def test_graph_capable_background_stream_refreshes_cached_experiment_semantics(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    release = threading.Event()
    operation: dict[str, str] = {}

    async def update_graph(service, _launcher, _request, _data_dir, *, execution):
        del execution
        await asyncio.to_thread(release.wait)
        append_fixture_patch(service, _update_experiment_summary("Refreshed after Work."))
        yield _event_frame(AgentEvent(event="answer", text="Updated the experiment."))
        yield _event_frame(AgentEvent(event="done"))

    monkeypatch.setattr(api_app_module, "stream_work_run", update_graph)
    store = app.state.background_tasks.store
    original_commit = app.state.catalog.commit_cached_snapshot
    stream_closed_statuses: list[str] = []
    stream_closed = threading.Event()

    def capture_commit(requested_project_id, snapshot, *, generation, patch_log_head=None):
        record = store.agent_task(operation["id"])
        assert record is not None
        stream_closed_statuses.append(record.status)
        committed = original_commit(
            requested_project_id,
            snapshot,
            generation=generation,
            patch_log_head=patch_log_head,
        )
        stream_closed.set()
        return committed

    monkeypatch.setattr(app.state.catalog, "commit_cached_snapshot", capture_commit)
    request = RunRequest(
        provider="codex",
        run_on=BACKEND_MACHINE_ID,
        run_truth_scope=["repo-a"],
        chat_scope="project",
        chat_id=str(uuid.uuid4()),
        message="Update the indexed experiment.",
        mode="work",
        patch_kind="work",
    )
    task = app.state.background_tasks.start(
        project_id,
        "project_chat",
        request,
        authorized_by=authorized_human(app),
    )
    operation["id"] = task.operation_id
    release.set()
    completed = wait_for_task(store, task.operation_id)

    assert completed.status == "succeeded"
    assert stream_closed.wait(timeout=2)
    assert stream_closed_statuses == ["running"]
    cached = client.get(f"/api/projects/{project_id}/cached").json()
    assert cached["graph"]["nodes"]["exp/launched"]["current_summary"] == ("Refreshed after Work.")
    assert (
        cached["experiment_control"]["exp/launched"]["operational"]["current_status"] == "succeeded"
    )
    response = client.get("/api/episodes?mode=experiment_loop")
    assert response.status_code == 200
    assert response.json()["entries"][0]["node"]["current_summary"] == "Refreshed after Work."
    assert response.json()["entries"][0]["control"]["episode_id"] == current_episode


def test_experiment_index_runtime_projection_failure_fails_the_request(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    assert signed_in_client(app).get(f"/api/projects/{project_id}").status_code == 200

    def fail_runtime_projection(_project_id, *_args, **_kwargs):
        raise RuntimeError("runtime projection broke")

    monkeypatch.setattr(
        app.state.background_tasks.store,
        "project_experiment_control_projection_snapshots",
        fail_runtime_projection,
    )
    response = signed_in_client(app, raise_server_exceptions=False).get(
        "/api/episodes?mode=experiment_loop"
    )

    assert response.status_code == 500


def test_inconsistent_experiment_runtime_is_degraded_without_hiding_healthy_sibling(
    manifest, tmp_path: Path
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    store = app.state.background_tasks.store
    _record_loop(
        store,
        project_id,
        episode_id=str(uuid.uuid4()),
        operation_id="healthy-sibling-loop",
        created_at="2026-08-10T00:00:00+00:00",
        node_id="exp/never-run",
    )
    with store.connection() as connection:
        row = connection.execute(
            "SELECT request_json FROM graph_runs WHERE operation_id = 'current-loop'"
        ).fetchone()
        assert row is not None
        request = json.loads(row["request_json"])
        request["control_episode_id"] = str(uuid.uuid4())
        connection.execute(
            "UPDATE graph_runs SET request_json = ? WHERE operation_id = 'current-loop'",
            (json.dumps(request, separators=(",", ":"), sort_keys=True),),
        )

    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    response = client.get("/api/episodes?mode=experiment_loop")

    assert response.status_code == 200, response.text
    entries = {item["node"]["id"]: item for item in response.json()["entries"]}
    assert set(entries) == {"exp/launched", "exp/never-run"}
    degraded = entries["exp/launched"]["control"]
    assert degraded["health"] == "degraded"
    assert "missing its paid root task" in degraded["operational"]["session"]["diagnostic"]
    assert entries["exp/never-run"]["control"]["episode_id"] is not None


def test_space_runs_poll_neither_settles_a_stop_nor_refreshes_state(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    store = app.state.background_tasks.store
    store.request_episode_stop(current_episode)
    before = store.episode(current_episode)

    def refuse(*_args, **_kwargs):
        raise AssertionError("a Runs poll must stay read-only")

    monkeypatch.setattr(store, "settle_experiment_loop_stop", refuse)
    monkeypatch.setattr(StateWorkspace, "refresh_if_stale", refuse)
    monkeypatch.setattr(SSHStateWorkspace, "refresh_if_stale", refuse)

    runs = client.get("/api/space/runs")
    index = client.get("/api/episodes?mode=experiment_loop")

    assert runs.status_code == 200, runs.text
    assert index.status_code == 200, index.text
    assert current_episode in {entry["episode_id"] for entry in runs.json()}
    assert store.episode(current_episode) == before


def test_display_cache_refresh_failure_is_diagnostic_not_task_failure(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    assert signed_in_client(app).get(f"/api/projects/{project_id}").status_code == 200

    async def finish_work(_service, _launcher, _request, _data_dir, *, execution):
        del execution
        yield _event_frame(AgentEvent(event="answer", text="Work completed."))
        yield _event_frame(AgentEvent(event="done"))

    def fail_cache_write(_project_id, _snapshot, *, generation, patch_log_head=None):
        del generation, patch_log_head
        raise OSError("display cache is unavailable")

    monkeypatch.setattr(api_app_module, "stream_work_run", finish_work)
    monkeypatch.setattr(app.state.catalog, "commit_cached_snapshot", fail_cache_write)
    store = app.state.background_tasks.store
    request = RunRequest(
        provider="codex",
        run_on=BACKEND_MACHINE_ID,
        run_truth_scope=["repo-a"],
        chat_scope="project",
        chat_id=str(uuid.uuid4()),
        message="Complete graph-capable work.",
        mode="work",
        patch_kind="work",
    )
    task = app.state.background_tasks.start(
        project_id,
        "project_chat",
        request,
        authorized_by=authorized_human(app),
    )
    completed = wait_for_task(store, task.operation_id)

    assert completed.status == "succeeded"

    def refresh_failure():
        return next(
            (
                item
                for item in store.agent_task_receipts(task.operation_id)
                if item.category == "display_cache_refresh_failed"
            ),
            None,
        )

    failure = wait_until(
        refresh_failure,
        timeout=2,
        detail="display cache refresh failure receipt was not recorded",
    )
    assert failure.payload["exception_type"] == "OSError"


@pytest.mark.parametrize("cache", ["missing", "invalid"])
def test_completed_graph_turn_rebuilds_an_unusable_display_cache(
    manifest, tmp_path: Path, monkeypatch, cache: str
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    cache_path = app.state.catalog._cached_snapshot_path(project_id)
    if cache == "missing":
        cache_path.unlink()
    else:
        cache_path.write_text("{", encoding="utf-8")

    async def finish_work(_service, _launcher, _request, _data_dir, *, execution):
        del execution
        yield _event_frame(AgentEvent(event="answer", text="Work completed."))
        yield _event_frame(AgentEvent(event="done"))

    monkeypatch.setattr(api_app_module, "stream_work_run", finish_work)
    request = RunRequest(
        provider="codex",
        run_on=BACKEND_MACHINE_ID,
        run_truth_scope=["repo-a"],
        chat_scope="project",
        chat_id=str(uuid.uuid4()),
        message="Complete graph-capable work.",
        mode="work",
        patch_kind="work",
    )
    task = app.state.background_tasks.start(
        project_id,
        "project_chat",
        request,
        authorized_by=authorized_human(app),
    )
    assert wait_for_task(app.state.background_tasks.store, task.operation_id).status == "succeeded"

    wait_until(
        lambda: app.state.catalog.cached_snapshot_status(project_id)[0] == "valid",
        timeout=2,
        detail="the completed turn did not rebuild the display cache",
    )
    index = client.get("/api/episodes?mode=experiment_loop").json()
    assert [row["episode"]["episode_id"] for row in index["entries"]] == [current_episode]
    assert index["unavailable"] == []


def test_versioned_cache_commit_cannot_regress_graph_or_project_summary(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    older = client.get(f"/api/projects/{project_id}").json()
    question = app.state.service.history.state().nodes["rq/learning-after-shift"]
    append_fixture_patch(
        app.state.service,
        _update_primary_question(
            "What is the newest question?", base_updated_rev=question.updated_rev
        ),
    )
    materialization = app.state.service.history.materialize(write_outputs=False)
    newer = app.state.service.project_snapshot(materialization=materialization)
    newer["id"] = project_id

    catalog = app.state.catalog
    newer_generation = catalog.reserve_cached_snapshot_generation(project_id)
    older_generation = catalog.reserve_cached_snapshot_generation(project_id)
    entered = threading.Event()
    release = threading.Event()
    original_write = catalog._write_cached_snapshot_locked

    def block_older_write(requested_project_id, snapshot):
        if snapshot["revision"] == older["revision"]:
            entered.set()
            assert release.wait(timeout=2)
        original_write(requested_project_id, snapshot)

    monkeypatch.setattr(catalog, "_write_cached_snapshot_locked", block_older_write)
    results: dict[str, bool] = {}
    newer_thread = threading.Thread(
        target=lambda: results.setdefault(
            "newer",
            catalog.commit_cached_snapshot(
                project_id,
                newer,
                generation=newer_generation,
            ),
        )
    )
    older_thread = threading.Thread(
        target=lambda: results.setdefault(
            "older",
            catalog.commit_cached_snapshot(
                project_id,
                older,
                generation=older_generation,
            ),
        )
    )

    older_thread.start()
    assert entered.wait(timeout=1)
    newer_thread.start()
    release.set()
    newer_thread.join(timeout=2)
    older_thread.join(timeout=2)

    assert not newer_thread.is_alive()
    assert not older_thread.is_alive()
    assert results == {"older": True, "newer": True}
    cached = catalog.cached_snapshot(project_id)
    assert cached is not None
    assert cached["revision"] == newer["revision"]
    assert cached["primary_question"]["question"] == "What is the newest question?"
    record = catalog.store.project(project_id)
    assert record is not None
    assert record.revision == newer["revision"]
    assert record.primary_question == "What is the newest question?"

    regressive_generation = catalog.reserve_cached_snapshot_generation(project_id)
    assert not catalog.commit_cached_snapshot(
        project_id,
        older,
        generation=regressive_generation,
    )


def test_cache_generation_rejects_out_of_order_same_revision_reachability(
    manifest, tmp_path: Path
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    catalog = app.state.catalog
    first_read = threading.Event()
    release_first = threading.Event()
    results: dict[str, bool] = {}

    def first_writer() -> None:
        generation = catalog.reserve_cached_snapshot_generation(project_id)
        snapshot = catalog.cached_snapshot(project_id)
        assert snapshot is not None
        first_read.set()
        assert release_first.wait(timeout=2)
        results["first"] = catalog.commit_cached_snapshot(
            project_id,
            snapshot,
            generation=generation,
        )

    thread = threading.Thread(target=first_writer)
    thread.start()
    assert first_read.wait(timeout=1)
    newer_generation = catalog.reserve_cached_snapshot_generation(project_id)
    newer = catalog.cached_snapshot(project_id)
    assert newer is not None
    newer = {**newer, "canonical_state": {**newer["canonical_state"], "reachable": False}}
    assert catalog.commit_cached_snapshot(
        project_id,
        newer,
        generation=newer_generation,
    )
    release_first.set()
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert results == {"first": False}
    cached = catalog.cached_snapshot(project_id)
    assert cached is not None
    assert cached["canonical_state"]["reachable"] is False
    record = app.state.catalog.store.project(project_id)
    assert record is not None
    assert record.reachable is False


def test_experiment_loop_cache_blocks_terminal_runtime_until_graph_is_visible(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    app.state.background_tasks.store.request_episode_stop(current_episode)
    app.state.background_tasks.store.mark_episode_stop_skipped(current_episode)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    entered_cache = threading.Event()
    release_cache = threading.Event()

    async def update_graph(service, _launcher, _request, _data_dir, *, execution):
        del execution
        append_fixture_patch(
            service, _update_experiment_summary("Graph visible with terminal task.")
        )
        yield _event_frame(AgentEvent(event="answer", text="Updated the experiment."))
        yield _event_frame(AgentEvent(event="done"))

    monkeypatch.setattr(api_app_module, "stream_experiment_loop_task", update_graph)
    catalog = app.state.catalog
    original_commit = catalog.commit_cached_snapshot

    def block_cache(requested_project_id, snapshot, *, generation, patch_log_head=None):
        if snapshot["graph"]["nodes"]["exp/launched"]["current_summary"]:
            entered_cache.set()
            assert release_cache.wait(timeout=2)
        return original_commit(
            requested_project_id,
            snapshot,
            generation=generation,
            patch_log_head=patch_log_head,
        )

    monkeypatch.setattr(catalog, "commit_cached_snapshot", block_cache)
    episode_id = str(uuid.uuid4())
    request = RunRequest(
        provider="codex",
        model="gpt-5",
        reasoning="medium",
        run_on=BACKEND_MACHINE_ID,
        run_truth_scope=["repo-a"],
        chat_id=str(uuid.uuid4()),
        chat_scope="node",
        node_id="exp/launched",
        message="Continue the experiment loop.",
        mode="work",
        trigger="experiment_run",
        patch_kind="experiment_loop",
        control_node_id="exp/launched",
        control_revision=2,
        control_episode_id=episode_id,
        control_invocation=1,
        control_invocation_ceiling=3,
        control_decision_bundle=[],
        control_completion_criteria=["The indexed loop reaches a conclusion."],
    )
    task = app.state.background_tasks.start(
        project_id,
        "node_chat",
        request,
        authorized_by=authorized_human(app),
    )
    assert entered_cache.wait(timeout=1)

    running = app.state.background_tasks.store.agent_task(task.operation_id)
    assert running is not None
    assert running.status == "running"
    before_release = client.get("/api/episodes?mode=experiment_loop").json()["entries"][0]
    assert before_release["node"]["current_summary"] == ""
    assert before_release["control"]["episode_id"] == episode_id
    assert before_release["control"]["operational"]["current_status"] == "running"

    release_cache.set()
    completed = wait_for_task(app.state.background_tasks.store, task.operation_id)
    assert completed.status == "succeeded"
    after_release = client.get("/api/episodes?mode=experiment_loop").json()["entries"][0]
    assert after_release["node"]["current_summary"] == ("Graph visible with terminal task.")
    assert after_release["control"]["episode_id"] == episode_id
    assert after_release["control"]["operational"]["current_status"] == "succeeded"


def test_persisted_experiment_request_selects_owner_without_work_fallback(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    store = app.state.background_tasks.store
    store.request_episode_stop(current_episode)
    store.mark_episode_stop_skipped(current_episode)
    selected: list[str] = []

    async def selected_owner(_service, _launcher, _request, _data_dir, *, execution):
        selected.append(execution.operation_id)
        raise RuntimeError("specialized Experiment owner failed")
        yield  # pragma: no cover - keeps this an async generator

    async def unexpected_work_fallback(*_args, **_kwargs):
        raise AssertionError("Experiment dispatch fell back to ordinary Work")
        yield  # pragma: no cover - keeps this an async generator

    monkeypatch.setattr(api_app_module, "stream_experiment_loop_task", selected_owner)
    monkeypatch.setattr(api_app_module, "stream_work_run", unexpected_work_fallback)
    episode_id = str(uuid.uuid4())
    request = RunRequest(
        provider="codex",
        model="gpt-5",
        reasoning="medium",
        run_on=BACKEND_MACHINE_ID,
        run_truth_scope=["repo-a"],
        chat_id=str(uuid.uuid4()),
        chat_scope="node",
        node_id="exp/launched",
        message="Continue the persisted Experiment loop.",
        mode="work",
        trigger="experiment_run",
        patch_kind="experiment_loop",
        control_node_id="exp/launched",
        control_revision=2,
        control_episode_id=episode_id,
        control_invocation=1,
        control_invocation_ceiling=3,
        control_decision_bundle=[],
        control_completion_criteria=["The indexed loop reaches a conclusion."],
    )

    task = app.state.background_tasks.start(
        project_id,
        "node_chat",
        request,
        authorized_by=authorized_human(store),
    )
    completed = wait_for_task(store, task.operation_id, expect="failed")

    assert selected == [task.operation_id]
    assert completed.error == "specialized Experiment owner failed"


@pytest.mark.parametrize(
    ("terminal_event", "expected_status"),
    [("error", "failed"), ("paused", "paused")],
)
def test_stream_closed_cache_hook_runs_before_error_and_pause_verdicts(
    manifest, tmp_path: Path, monkeypatch, terminal_event: str, expected_status: str
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, _current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200

    async def update_then_stop(service, _launcher, _request, _data_dir, *, execution):
        del execution
        append_fixture_patch(service, _update_experiment_summary(f"Graph before {terminal_event}."))
        yield _event_frame(AgentEvent(event=terminal_event, text=f"Task {terminal_event}."))

    monkeypatch.setattr(api_app_module, "stream_work_run", update_then_stop)
    request = RunRequest(
        provider="codex",
        run_on=BACKEND_MACHINE_ID,
        run_truth_scope=["repo-a"],
        chat_scope="project",
        chat_id=str(uuid.uuid4()),
        message="Update before stopping.",
        mode="work",
        patch_kind="work",
    )
    task = app.state.background_tasks.start(
        project_id,
        "project_chat",
        request,
        authorized_by=authorized_human(app),
    )
    completed = wait_for_task(app.state.background_tasks.store, task.operation_id)

    assert completed.status == expected_status
    indexed = client.get("/api/episodes?mode=experiment_loop").json()["entries"][0]
    assert indexed["node"]["current_summary"] == f"Graph before {terminal_event}."


def test_experiment_indexes_list_healthy_projects_beside_another_projects_missing_cache(
    manifest, tmp_path: Path
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    healthy_project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{healthy_project_id}").status_code == 200

    store = app.state.background_tasks.store
    unavailable_project_id = str(uuid.uuid4())
    store.upsert_project(
        ProjectRecord(
            project_id=unavailable_project_id,
            home_space_id=store.space_id,
            locator=str(tmp_path / "unavailable" / "manifest.toml"),
            name="Unavailable project",
            state_machine_id=BACKEND_MACHINE_ID,
            state_path=str(tmp_path / "unavailable" / ".research"),
            added_at=store.now(),
            revision=1,
        )
    )
    owner = store.local_owner
    assert owner is not None
    store.seat_project_member(unavailable_project_id, owner.user_id)
    unavailable_episode = str(uuid.uuid4())
    _record_loop(
        store,
        unavailable_project_id,
        episode_id=unavailable_episode,
        operation_id="unavailable-project-loop",
        created_at="2026-08-10T00:00:00+00:00",
    )

    unscoped = client.get("/api/episodes?mode=experiment_loop")
    runs = client.get("/api/space/runs")
    scoped = client.get(
        f"/api/projects/{healthy_project_id}/experiment-episodes",
        params={"mode": "experiment_loop"},
    )
    unknown = client.get(
        f"/api/projects/{uuid.uuid4()}/experiment-episodes",
        params={"mode": "experiment_loop"},
    )

    assert unscoped.status_code == 200
    assert [row["episode"]["episode_id"] for row in unscoped.json()["entries"]] == [current_episode]
    assert [row["episode_id"] for row in unscoped.json()["unavailable"]] == [unavailable_episode]
    assert runs.status_code == 200
    assert {current_episode, unavailable_episode} <= {row["episode_id"] for row in runs.json()}
    assert scoped.status_code == 200, scoped.text
    assert [entry["project_id"] for entry in scoped.json()["entries"]] == [healthy_project_id]
    assert scoped.json()["entries"][0]["episode"]["episode_id"] == current_episode
    assert unknown.status_code == 404


def test_experiment_index_reads_pre_identity_display_cache(manifest, tmp_path: Path) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200

    store = app.state.background_tasks.store
    with store.connection() as connection:
        connection.execute(
            "UPDATE projects SET home_space_id = NULL WHERE project_id = ?",
            (project_id,),
        )
    cache_path = app.state.catalog._cached_snapshot_path(project_id)
    envelope = json.loads(cache_path.read_text(encoding="utf-8"))
    del envelope["snapshot"]["home_space_id"]
    cache_path.write_text(json.dumps(envelope), encoding="utf-8")

    response = client.get("/api/episodes?mode=experiment_loop")

    assert response.status_code == 200
    assert response.json()["entries"][0]["control"]["episode_id"] == current_episode
    assert "home_space_id" not in json.loads(cache_path.read_text(encoding="utf-8"))["snapshot"]


def test_experiment_index_completes_cache_without_control_map(manifest, tmp_path: Path) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200

    cache_path = app.state.catalog._cached_snapshot_path(project_id)
    envelope = json.loads(cache_path.read_text(encoding="utf-8"))
    del envelope["snapshot"]["experiment_control"]
    cache_path.write_text(json.dumps(envelope), encoding="utf-8")

    response = client.get("/api/episodes?mode=experiment_loop")

    assert response.status_code == 200
    assert response.json()["entries"][0]["control"]["episode_id"] == current_episode


@pytest.mark.parametrize(
    ("cache", "status"),
    [("missing", "running"), ("invalid", "running"), ("wrong_shape", "needs_action")],
)
def test_unusable_project_cache_degrades_its_live_loops_to_unavailable_rows(
    manifest, tmp_path: Path, cache: str, status: str
) -> None:
    """An exhausted or human-paused loop still waits on a person."""
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    with app.state.background_tasks.store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET status = ? WHERE episode_id = ?", (status, current_episode)
        )
    cache_path = app.state.catalog._cached_snapshot_path(project_id)
    if cache == "missing":
        cache_path.unlink()
    elif cache == "invalid":
        cache_path.write_text("{", encoding="utf-8")
    else:
        cache_path.write_text('{"schema_version": []}', encoding="utf-8")

    index = client.get("/api/episodes?mode=experiment_loop")
    runs = client.get("/api/space/runs")

    assert index.status_code == 200
    assert index.json()["entries"] == []
    assert [row["episode_id"] for row in index.json()["unavailable"]] == [current_episode]
    assert runs.status_code == 200
    row = next(row for row in runs.json() if row["episode_id"] == current_episode)
    assert row["health_tone"] == "degraded"
    assert status != "running" or row["run_section"] == "running"
    assert row["experiment_id"] == "exp/launched"


@pytest.mark.parametrize("failure", ["load", "binding", "summary"])
@pytest.mark.parametrize("live", [False, True])
def test_index_reports_live_branch_failures_and_skips_historical_failures(
    manifest, tmp_path, monkeypatch, caplog, failure, live
):
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, main_id = _seed_indexed_project(app)
    _parent, child = _record_branch_target_child_experiment(app)
    store = app.state.background_tasks.store
    assert child.root_operation_id is not None
    store.complete_agent_task(child.root_operation_id, applied_revision=None, result={})
    if not live:
        store.end_episode_without_report(child.episode_id, ending="completed")
    with signed_in_client(app) as client:
        assert client.get(f"/api/projects/{project_id}").status_code == 200
        if failure == "load":

            def unavailable(*args, **kwargs):
                raise OSError("fixture branch unavailable")

            monkeypatch.setattr(app.state.service, "for_graph_target", unavailable)
        elif failure == "binding":
            monkeypatch.setattr(
                api_index_module, "child_experiment_on_owned_branch", lambda *args: False
            )
        else:

            def unbound(*args, **kwargs):
                raise ValueError("fixture missing branch owner")

            monkeypatch.setattr(api_index_module, "graph_branch_summary", unbound)
        for path in (
            "/api/episodes?mode=experiment_loop",
            f"/api/projects/{project_id}/experiment-episodes?mode=experiment_loop",
        ):
            response = client.get(path)
            assert response.status_code == 200
            index = response.json()
            assert [row["episode"]["episode_id"] for row in index["entries"]] == [main_id]
            if live:
                assert len(index["unavailable"]) == 1
                unavailable = index["unavailable"][0]
                assert unavailable["project_id"] == project_id
                assert unavailable["project_name"] == index["entries"][0]["project_name"]
                assert unavailable["control_node_id"] == child.control_node_id
                assert unavailable["episode_id"] == child.episode_id
                assert unavailable["graph_target"] == child.graph_target.model_dump(mode="json")
                assert unavailable["detail"]
            else:
                assert index["unavailable"] == []
        runs = client.get("/api/space/runs")
        assert runs.status_code == 200
        assert main_id in {row["episode_id"] for row in runs.json()}
    assert any(
        record.name == "rcp.api.index"
        and record.levelname == "WARNING"
        and child.graph_target.key in record.getMessage()
        for record in caplog.records
    )


def test_runs_keeps_archived_current_episode_projection(manifest, tmp_path, monkeypatch):
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, episode_id = _seed_indexed_project(app)
    store = app.state.background_tasks.store
    store.end_episode_without_report(episode_id, ending="completed")
    actor = authorized_human(store)
    store.set_episode_archived(project_id, episode_id, actor.user_id, archived=True)
    historical = api_index_module._space_archived_run

    def archived_row(episode, **kwargs):
        assert episode.episode_id != episode_id
        return historical(episode, **kwargs)

    monkeypatch.setattr(api_index_module, "_space_archived_run", archived_row)
    with signed_in_client(app) as client:
        assert client.get(f"/api/projects/{project_id}").status_code == 200
        response = client.get("/api/space/runs")
    assert response.status_code == 200
    rows = [row for row in response.json() if row["episode_id"] == episode_id]
    assert len(rows) == 1
    assert rows[0]["archived"] is True
    assert rows[0]["experiment_id"] == "exp/launched"


def test_node_chat_dock_shows_a_run_as_runs_and_space_runs_do(manifest, tmp_path: Path) -> None:
    """One presentation reaches the dock, the episode list, the Experiment index, and Space Runs."""
    from .test_storage import _task_record

    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id, current_episode = _seed_indexed_project(app)
    store = app.state.background_tasks.store
    store.create_agent_task(
        _task_record(
            store.now(),
            operation_id="node-turn",
            project_id=project_id,
            kind="node_chat",
            request={"chat_id": "node-chat", "chat_scope": "node", "node_id": "exp/launched"},
        )
    )
    client = signed_in_client(app)
    assert client.get(f"/api/projects/{project_id}").status_code == 200

    index = client.get("/api/episodes?mode=experiment_loop").json()["entries"]
    control = next(
        entry["control"] for entry in index if entry["episode"]["episode_id"] == current_episode
    )
    dock = client.get(f"/api/projects/{project_id}/chats/node-chat/cards").json()["episodes"]
    shown = {row["episode"]["episode_id"]: row for row in dock}
    space = {row["episode_id"]: row for row in client.get("/api/space/runs").json()}
    listed = {
        row["episode_id"]: row for row in client.get(f"/api/projects/{project_id}/episodes").json()
    }
    single = client.get(
        f"/api/projects/{project_id}/episodes", params={"episode_id": current_episode}
    ).json()

    presentation = control["presentation"]
    assert shown[current_episode]["source"] == "node"
    assert shown[current_episode]["episode"]["presentation"] == presentation
    assert control["episode"]["presentation"] == presentation
    assert listed[current_episode]["presentation"] == presentation
    assert single[0]["presentation"] == presentation
    assert shown[current_episode]["title"] == presentation["title"] == "Launched loop"
    assert space[current_episode]["health_label"] == presentation["label"]
    assert space[current_episode]["health_tone"] == presentation["tone"]
    assert presentation["needs_you"] == (control["run_section"] == "actionable")
    older = [row for episode_id, row in shown.items() if episode_id != current_episode]
    assert [row["episode"]["presentation"]["title"] for row in older] == ["Launched loop"]
    assert [row["episode"]["presentation"]["section"] for row in older] == ["ended"]
