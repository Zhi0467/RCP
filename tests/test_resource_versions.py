"""Owner rows carry only the fields their schema requires, so every mutation exercises
the same commit and rollback contract. Unsubscribed tables are either ledgers no view
reads or are owned by another resource.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from rcp.storage import AppStore

_CASES = [
    (
        "graph_runs",
        "tasks.status",
        "status",
        {
            "operation_id": "task",
            "kind": "project_chat",
            "status": "running",
            "request_json": '{"chat_id":"chat"}',
            "status_message": "",
        },
    ),
    *[
        ("chat_display", resource, column, {"chat_id": "chat"})
        for resource, column in (
            ("chats", "title"),
            ("bulletin", "title"),
            ("bulletin", "archived_at"),
        )
    ],
    ("provider_login_states", "settings", "detail", {"state": "signed_in"}),
    ("chat_reads", "chats", "read_through", {"user_id": "member"}),
    ("chat_reads", "digest", "read_through", {"user_id": "member"}),
    *[("branch_names", resource, "name", {}) for resource in ("digest", "chats", "artifacts")],
    *[
        ("artifacts", resource, "metadata", {"metadata": '{"origin_operation_id":"task"}'})
        for resource in ("tasks.status", "tasks.progress", "task")
    ],
    ("paper_publication", "paper", "hold", {}),
    ("paper_state", "paper", "revision", {}),
]


def _insert(connection: sqlite3.Connection, table: str, overrides: dict, now: str) -> None:
    fields = {}
    for row in connection.execute(f"PRAGMA table_info({table})"):
        name, kind, required, default, primary = row[1:6]
        if (required or primary) and default is None:
            fields[name] = (
                0
                if kind == "INTEGER"
                else "{}"
                if name.endswith("json")
                else now
                if name.endswith("_at")
                else name
            )
    if any(row[1] == "project_id" for row in connection.execute(f"PRAGMA table_info({table})")):
        fields["project_id"] = "p"
    fields.update(overrides)
    connection.execute(
        f"INSERT INTO {table}({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",
        tuple(fields.values()),
    )


def _generation(connection: sqlite3.Connection, resource: str) -> int:
    return connection.execute(
        "SELECT COALESCE(SUM(generation),0) FROM resource_versions WHERE resource=?", (resource,)
    ).fetchone()[0]


@pytest.mark.parametrize(("table", "resource", "column", "fields"), _CASES)
def test_owner_writes_commit_atomically_and_pruning_invalidates(
    tmp_path: Path, table: str, resource: str, column: str, fields: dict
) -> None:
    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        initial = _generation(connection, resource)
    with store.connection() as connection:
        _insert(connection, table, fields, store.now())
        assert _generation(connection, resource) > initial
        with sqlite3.connect(store.path) as reader:
            assert _generation(reader, resource) == initial
    with store.connection() as connection:
        inserted = _generation(connection, resource)
        connection.execute("SAVEPOINT mutation")
        connection.execute(
            f"UPDATE {table} SET {column}=?",
            (
                '{"origin_operation_id":"task","kept_at":"now"}'
                if column == "metadata"
                else "changed",
            ),
        )
        assert _generation(connection, resource) > inserted
        connection.execute("ROLLBACK TO mutation")
        assert _generation(connection, resource) == inserted
        connection.execute(f"DELETE FROM {table}")
        assert _generation(connection, resource) > inserted


def test_paper_edit_stamps_do_not_invalidate_the_paper_badge(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        _insert(connection, "paper_publication", {}, store.now())
        before = _generation(connection, "paper")
        connection.execute("UPDATE paper_publication SET last_edit_at='later'")
        assert _generation(connection, "paper") == before
        connection.execute("UPDATE paper_publication SET saved_revision=1")
        assert _generation(connection, "paper") > before


@pytest.mark.parametrize("experiment", [False, True])
def test_task_progress_never_moves_status_and_entities_are_project_scoped(
    tmp_path: Path, experiment: bool
) -> None:
    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        _insert(
            connection,
            "graph_runs",
            {
                **_CASES[0][3],
                "episode_id": "episode",
                "request_json": json.dumps(
                    {"chat_id": "chat", "patch_kind": "experiment_loop" if experiment else "work"}
                ),
            },
            store.now(),
        )
    status = store.agent_task_status_signal("p")
    with store.connection() as connection:
        inventories = {
            name: _generation(connection, name)
            for name in ("tasks.status", "chats", "episodes", "terminals", "refs", "graph")
        }
        progress = _generation(connection, "tasks.progress")
        connection.execute(
            "UPDATE graph_runs SET status_message='checkpoint' WHERE operation_id='task'"
        )
        connection.execute(
            "INSERT INTO graph_run_events(operation_id,created_at,level,message) VALUES('task',?,'info','progress')",
            (store.now(),),
        )
        assert _generation(connection, "tasks.progress") > progress
        assert {name: _generation(connection, name) for name in inventories} == inventories
        assert connection.execute(
            "SELECT generation FROM resource_versions WHERE scope='p' AND resource='task' AND entity='task'"
        ).fetchone()
        assert (
            connection.execute(
                "SELECT generation FROM resource_versions WHERE scope='other' AND resource='task' AND entity='task'"
            ).fetchone()
            is None
        )
    assert store.agent_task_status_signal("p") == status
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status='succeeded',finished_at=? WHERE operation_id='task'",
            (store.now(),),
        )
        for name in ("tasks.status", "chats", "episodes", "terminals", "refs"):
            assert _generation(connection, name) > inventories[name]
        assert (_generation(connection, "graph") > inventories["graph"]) == experiment
    assert store.agent_task_status_signal("p") != status


def test_watermark_epoch_is_seeded_preserved_on_reopen_and_rotated_by_restore(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.db"
    store = AppStore(path)
    with store.connection() as connection:
        original = connection.execute("SELECT epoch FROM resource_watermark_epoch").fetchone()[0]
    store.close()
    store = AppStore(path)
    with store.connection() as connection:
        assert (
            connection.execute("SELECT epoch FROM resource_watermark_epoch").fetchone()[0]
            == original
        )
    store.detach_restored_lifecycle(diagnostic="test restore", confirmed_by="test member")
    with store.connection() as connection:
        assert (
            connection.execute("SELECT epoch FROM resource_watermark_epoch").fetchone()[0]
            != original
        )


def test_watermark_migration_backfills_existing_owner_deadlines(tmp_path: Path) -> None:
    path = tmp_path / "store.db"
    store = AppStore(path)
    with store.connection() as connection:
        _insert(connection, "graph_runs", {**_CASES[0][3], "finished_at": store.now()}, store.now())
        from tests.storage_helpers import downgrade_resource_watermarks

        downgrade_resource_watermarks(connection)
    store.close()
    store = AppStore(path)
    with store.connection() as connection:
        assert connection.execute("SELECT epoch FROM resource_watermark_epoch").fetchone()[0]
        assert connection.execute(
            "SELECT deadline FROM resource_deadlines WHERE scope='p' AND resource='tasks.status'"
        ).fetchone()[0]
        connection.execute("UPDATE graph_runs SET status='succeeded'")
        assert _generation(connection, "tasks.status") > 0


_EXEMPT_TABLES = {
    "agent_threads": "private thread index; thread views poll directly",
    "agents": "identity registry; no view reads it yet",
    "agent_sessions": "session pointer read at admission; task rows invalidate views",
    "agent_schedules": "private schedule state; thread views poll directly",
    "agent_schedule_command_receipts": "private schedule replay; schedule deletion owns cleanup",
    "approval_cards": "question-owned action; questions invalidate resolution",
    "agent_handoffs": "durable delivery",
    "agent_thread_queue": "member queue; the agent_threads rail invalidates it",
    "space_turn_project_bindings": "admitted authority",
    "memory_migrations": "migration",
    "memory_deletions": "cleanup receipt",
    "_legacy_campaign_invocations_archive": "legacy",
    "_legacy_campaign_messages_archive": "legacy",
    "_legacy_campaign_recoveries_archive": "legacy",
    "_legacy_campaign_reports_archive": "legacy",
    "_legacy_campaigns_archive": "legacy",
    "graph_seen_heads": "agent-context",
    "chat_forks": "immutable origin",
    "artifact_aliases": "written only by the chain-report migration; reads resolve through it",
    "share_links": "write-once token; no view lists or polls it",
    "proposal_refresh_baselines": "auto-refresh bookkeeping; no view reads it",
    "notification_episode_observations": "delivery",
    "notification_graph_markers": "delivery",
    "notification_outbox": "delivery",
    "notification_phone_pairings": "pairing",
    "notification_project_baselines": "delivery",
    "notification_question_events": "delivery",
    "notification_vapid_key": "credential",
    "notification_web_push_subscriptions": "transport",
    "owner_credentials": "credential",
    "owner_sign_in_codes": "credential",
    "project_aliases": "identity",
    "evidence_flag_command_receipts": "receipt",
    "evidence_flag_carries": "receipt",
    "episode_merge_request_receipts": "receipt",
    "bulletin_command_receipts": "receipt",
    "bulletin_mention_observations": "delivery",
    "bulletin_reads": "member-local read cursor",
    "bulletin_actor_reads": "agent-local read cursor",
    "bulletin_deltas": "per-turn delta snapshot",
    "bulletin_mention_wakes": "delivery",
    "project_provisioning_requests": "setup",
    "project_provisioning_step_receipts": "setup",
    "project_transfer_activations": "transfer",
    "project_transfer_import_configurations": "transfer",
    "project_transfer_imports": "transfer",
    "project_transfer_proofs": "transfer",
    "project_transfer_requests": "transfer",
    "project_transfer_restore_reentries": "transfer",
    "project_transfer_uploads": "transfer",
    "provider_login_assignments": "launch selection clocks; deliberately no view invalidation",
    "provider_limit_readings": "latest usage reading per sign-in; task reads join it",
    "resource_deadlines": "watermarks",
    "resource_versions": "watermarks",
    "resource_watermark_epoch": "watermarks",
    "sqlite_sequence": "sqlite",
    "storage_schema_migrations": "migration",
    "team_bootstrap_codes": "credential",
    "team_device_pairings": "pairing",
    "team_member_tokens": "credential",
    "team_sessions": "authentication",
    "paper_git_links": "machine-local Paper transport",
    "provider_session_sweeps": "backend-local provider cleanup",
    "provider_session_sweep_state": "backend-local provider cleanup",
    "paper_files": "paper content",
    "paper_updates": "paper content",
    "paper_doc_states": "paper content",
    "paper_blobs": "immutable paper body",
    "paper_version_texts": "immutable paper body",
    "paper_revisions": "paper history",
    "paper_saved_snapshots": "paper history",
    "paper_versions": "paper history",
    "paper_change_groups": "coach cards",
    "paper_changes": "coach cards",
    "paper_change_receipts": "receipt",
    "paper_coach_steers": "steer receipt; task rows carry it with steer_revision",
    "paper_turn_files": "turn file list; paper_state carries the revision",
    "paper_migrations": "migration",
}


def test_current_schema_classifies_every_table_and_installs_all_owner_triggers(tmp_path):
    from rcp.storage.resource_versions import (
        _EPISODE_TABLES,
        _GLOBAL_TABLES,
        _PROJECT_TABLES,
        _TASK_TABLES,
    )

    owners = (
        set(_PROJECT_TABLES)
        | set(_GLOBAL_TABLES)
        | set(_EPISODE_TABLES)
        | set(_TASK_TABLES)
        | {
            "provider_login_settings",
            "graph_runs",
            "graph_branches",
            "bulletin_posts",
            "comment_threads",
            "comment_posts",
            "comment_mentions",
            "projects",
            "project_groups",
            "chat_reads",
            "chat_pins",
            "research_view_pins",
            "evidence_flags",
            "consolidation_targets",
            "auto_research_experiment_invocations",
            "auto_research_child_work_attempts",
            "artifact_versions",
            "artifact_operations",
            "paper_publication",
            "paper_state",
            "watcher_checks",
            "proposal_parks",
        }
    )
    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert not owners & _EXEMPT_TABLES.keys()
        assert tables == owners | _EXEMPT_TABLES.keys()
        triggers = {
            row[0]: row[1]
            for row in connection.execute(
                "SELECT name, tbl_name FROM sqlite_master WHERE type='trigger'"
            )
        }
        assert "provider_login_assignments" not in triggers.values()
        for table in owners:
            for event in ("insert", "update", "delete"):
                assert triggers[f"resource_{table}_{event}"] == table
        for event in ("insert", "update", "delete"):
            assert triggers[f"resource_graph_runs_status_{event}"] == "graph_runs"


@pytest.mark.parametrize(
    "table,fields,changes_graph,changes_refs",
    [
        ("questions", {"owner_kind": "chat", "state": "pending", "multiple": 0}, False, True),
        ("episode_invocations", {"invocation_number": 1, "operation_id": "task"}, False, False),
        ("episode_reports", {"allocation_operation_id": "task"}, True, False),
        ("experiment_episode_state", {}, True, False),
    ],
)
def test_graph_invalidation_tracks_experiment_control_inputs(
    tmp_path, table, fields, changes_graph, changes_refs
):
    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        _insert(
            connection,
            "episodes",
            {"mode": "experiment_loop", "invocation_ceiling": 1},
            store.now(),
        )
        _insert(connection, "graph_runs", _CASES[0][3], store.now())
        if table == "episode_reports":
            _insert(
                connection,
                "episode_report_attempts",
                {
                    "attempt_number": 1,
                    "allocation_operation_id": "task",
                },
                store.now(),
            )
        graph, refs = _generation(connection, "graph"), _generation(connection, "refs")
        _insert(connection, table, fields, store.now())
        assert (_generation(connection, "graph") > graph) == changes_graph
        assert (_generation(connection, "refs") > refs) == changes_refs


def test_only_launch_receipts_move_terminals(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        _insert(connection, "graph_runs", _CASES[0][3], store.now())
        before = _generation(connection, "terminals")
        progress = {"receipt_id": 1, "operation_id": "task", "payload_json": "{}"}
        _insert(connection, "graph_run_receipts", progress, store.now())
        assert _generation(connection, "terminals") == before
        launch = '{"canonical_repository_roots": {"r": "/repo"}}'
        receipt = {"receipt_id": 2, "operation_id": "task", "payload_json": launch}
        _insert(connection, "graph_run_receipts", receipt, store.now())
        assert _generation(connection, "terminals") > before


def test_branch_archival_moves_the_digest(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO episode_isolation_states VALUES ('project', 'branch', '{}')"
        )
        before = _generation(connection, "digest")
        connection.execute(
            "UPDATE episode_isolation_states SET state_json='{\"graph_archived\": true}'"
        )
        assert _generation(connection, "digest") > before


def test_artifact_edit_lifecycle_invalidates_viewer(tmp_path):
    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        _insert(
            connection,
            "graph_runs",
            {
                **_CASES[0][3],
                "request_json": '{"artifact_edit":{"artifact_id":"artifact"}}',
                "status": "queued",
            },
            store.now(),
        )
        for status in ("running", "failed"):
            before = _generation(connection, "artifacts")
            connection.execute("UPDATE graph_runs SET status=?", (status,))
            assert _generation(connection, "artifacts") > before


@pytest.mark.parametrize("owner", ["graph_runs", "auto_research_messages"])
def test_orchestrator_chat_invalidates_chain_root(tmp_path, owner):
    store = AppStore(tmp_path / "store.db")
    target = '{"kind":"branch","branch_id":"independent-branch"}'
    with store.connection() as connection:
        _insert(
            connection,
            "graph_branches",
            {
                "branch_id": "independent-branch",
                "owner_episode_id": "root",
                "parent_target_json": '{"kind":"main","branch_id":null}',
            },
            store.now(),
        )
        for episode in ("root", "continuation"):
            _insert(
                connection,
                "episodes",
                {
                    "episode_id": episode,
                    "mode": "auto_research",
                    "invocation_ceiling": 1,
                    "graph_target_json": target,
                    "continues_episode_id": "root" if episode == "continuation" else None,
                },
                store.now(),
            )
        _insert(
            connection,
            "graph_runs",
            {
                **_CASES[0][3],
                "kind": "auto_research",
                "episode_id": "continuation",
                "graph_target_json": target,
                "request_json": '{"role":"orchestrator"}',
            },
            store.now(),
        )
        _insert(
            connection,
            "auto_research_messages",
            {
                "episode_id": "continuation",
                "sender_role": "human",
            },
            store.now(),
        )
        _insert(
            connection,
            "chat_display",
            {"chat_id": "root", "title": "Stored root name"},
            store.now(),
        )
        assert store._orchestrator_chat_summaries(connection, "p", None)[0]["chat_id"] == "root"
        assert (
            store._orchestrator_chat_summaries(connection, "p", None)[0]["graph_target"][
                "branch_id"
            ]
            == "independent-branch"
        )
        before = _generation(connection, "chats")
        root_before = connection.execute(
            "SELECT COALESCE(SUM(generation),0) FROM resource_versions "
            "WHERE scope='p' AND resource='chat' AND entity='root'"
        ).fetchone()[0]
        if owner == "graph_runs":
            connection.execute("UPDATE graph_runs SET status='succeeded', result_json='{}'")
        else:
            connection.execute("UPDATE auto_research_messages SET delivery_operation_id='task'")
        assert _generation(connection, "chats") > before
        assert (
            connection.execute(
                "SELECT generation FROM resource_versions "
                "WHERE scope='p' AND resource='chat' AND entity='root'"
            ).fetchone()[0]
            > root_before
        )


def test_report_delete_bumps_episode_graph_and_digest(manifest, tmp_path):
    from .helpers import create_named_app
    from .test_episode_api import create_terminal_auto_episode

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    episode, _, report = create_terminal_auto_episode(
        store,
        app.state.catalog.open(project_id).history,
        project_id,
        episode_id="deleted-report",
        report_html="<h1>Report</h1>",
    )

    def generations():
        with store.connection() as connection:
            return {
                (row["resource"], row["entity"]): row["generation"]
                for row in connection.execute(
                    "SELECT * FROM resource_versions WHERE scope = ?", (project_id,)
                )
            }

    before = generations()
    store.delete_artifact(project_id, report.artifact_id)
    after = generations()
    for key in (("episodes", ""), ("episode", episode.episode_id), ("graph", ""), ("digest", "")):
        assert after[key] > before.get(key, 0)


@pytest.mark.parametrize("version", [49, 54])
def test_historical_watermarks_work_before_branch_table(tmp_path: Path, version: int) -> None:
    from rcp.storage.resource_versions import migrate_agent_live_status, migrate_resource_versions
    from tests.storage_helpers import downgrade_resource_watermarks

    store = AppStore(tmp_path / "store.db")
    with store.connection() as connection:
        downgrade_resource_watermarks(connection)
        migrate_resource_versions(connection)
        if version == 54:
            migrate_agent_live_status(connection)
        _insert(
            connection, "episodes", {"invocation_ceiling": 1, "mode": "auto_research"}, store.now()
        )
        _insert(connection, "graph_runs", _CASES[0][3], store.now())
        _insert(
            connection,
            "auto_research_messages",
            {
                "sender_role": "human",
                "delivery_operation_id": "task",
            },
            store.now(),
        )
        assert _generation(connection, "tasks.progress") == 1
