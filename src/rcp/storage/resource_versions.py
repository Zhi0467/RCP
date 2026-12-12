"""Transactional display invalidation owned by the operational tables.

Scopes are project ids, or the empty string for space-wide data. Entity keys
are empty for inventories, raw ids for details, and ``member:<id>`` for a
member's display preferences. Triggers also cover deletion and retention.
"""

from __future__ import annotations

import sqlite3
import uuid

from rcp.storage.resource_deadlines import migrate_resource_deadlines

# Explicit owners, rather than a naming convention that silently acquires new
# tables. Related entity tables are resolved through their retained parent.
# Migrations that rebuild an owner table or add a column touched only by their
# own writes must reinstall its triggers: UPDATE comparisons capture the schema
# at installation time.
_PROJECT_TABLES = {
    "agent_usage": ("usage",),
    "watchers": ("watchers", "episodes", "graph"),
    "compute_jobs": ("watchers", "episodes"),
    "graph_watcher_reconciliation": ("watchers",),
    "chat_display": ("chats",),
    "chat_browser_preferences": ("chats",),
    "chat_session_contexts": ("chats",),
    # The ref inventory marks branches with open questions.
    "questions": ("questions", "refs"),
    "notification_preferences": ("settings",),
    "consolidation_schedules": ("consolidation",),
    "consolidation_runs": ("consolidation",),
    "consolidation_apply_receipts": ("consolidation",),
    "digest_events": ("digest",),
    "digest_heads": ("digest",),
    "digest_marks": ("digest",),
    "operational_lessons": ("lessons",),
    "lesson_command_receipts": ("lessons",),
    "episodes": ("episodes", "graph", "refs", "watchers"),
    "auto_research_child_admissions": ("episodes",),
    "auto_research_child_experiments": ("episodes",),
    "auto_research_child_work": ("episodes",),
    "episode_isolations": ("episodes", "refs", "terminals"),
    # The digest reads branch archival to suppress archived attention.
    "episode_isolation_states": ("episodes", "refs", "graph", "digest", "terminals"),
    "branch_names": ("refs", "graph", "digest", "chats", "artifacts"),
    "branch_name_reservations": ("refs", "graph", "digest", "chats", "artifacts"),
    "conversation_worktrees": ("refs", "chats", "terminals"),
    "artifacts": ("artifacts", "tasks.status", "tasks.progress"),
    # migrate_episode_report_deletion adds a digest bump for removal tombstones.
    "artifact_imports": ("artifacts",),
    "artifact_revision_candidates": ("artifacts",),
    "compute_backend_probes": ("settings", "terminals"),
    "project_members": ("members",),
    "project_invitations": ("members",),
    "paper_drafts": ("paper",),
    "writing_sessions": ("paper",),
    "browser_owners": ("chats",),
    "client_requests": ("chats", "episodes"),
}
# migrate_episode_report_deletion reinstalls episode_reports with graph in every mode.
_EPISODE_TABLES = (
    "episode_archives",
    "episode_invocations",
    "episode_report_attempts",
    "episode_reports",
    "episode_wrapups",
    "experiment_episode_state",
    "auto_research_episodes",
    "auto_research_apply_results",
    "auto_research_command_files",
    "auto_research_finish_receipts",
    "auto_research_inbox_receipts",
    "auto_research_invocations",
    "auto_research_lifecycle_notices",
    "auto_research_messages",
    "auto_research_recoveries",
)
_TASK_TABLES = (
    "graph_run_events",
    "graph_run_receipts",
    "graph_run_outputs",
    "graph_run_contracts",
    "browser_turn_status",
)
_GLOBAL_TABLES = {
    "notification_devices": ("settings", "members"),
    "provider_login_states": ("settings",),
    "provider_readiness_snapshots": ("settings",),
    "provider_skill_inventories": ("settings",),
    "space_machines": ("settings", "members", "terminals"),
    "space_identity": ("members",),
    "space_users": ("members", "watchers"),
    "team_invitations": ("members",),
}


def _bump(scope: str, resource: str, entity: str = "''", predicate: str = "1") -> str:
    return (
        "INSERT INTO resource_versions(scope,resource,entity,generation) "
        f"SELECT {scope},'{resource}',COALESCE({entity},''),1 "
        f"WHERE ({scope}) IS NOT NULL AND ({predicate}) "
        "ON CONFLICT(scope,resource,entity) DO UPDATE SET generation=generation+1;"
    )


def _install(
    connection: sqlite3.Connection,
    table: str,
    statements: list[str],
    *,
    columns: tuple[str, ...] | None = None,
    suffix: str = "",
) -> None:
    """Use OLD before delete so parent resolution survives cascading deletion."""
    compared = columns or tuple(
        row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')
    )
    changed = " OR ".join(f'OLD."{name}" IS NOT NEW."{name}"' for name in compared)
    for event, row, timing in (
        ("INSERT", "NEW", "AFTER"),
        ("UPDATE", "NEW", "AFTER"),
        ("DELETE", "OLD", "BEFORE"),
    ):
        body = " ".join(statement.replace("ROW.", f"{row}.") for statement in statements)
        if event == "UPDATE":
            # Invalidating the old scope too makes reassignment safe.
            body += " " + " ".join(statement.replace("ROW.", "OLD.") for statement in statements)
        condition = f"WHEN {changed}" if event == "UPDATE" else ""
        connection.execute(
            f"CREATE TRIGGER resource_{table}{suffix}_{event.lower()} {timing} {event} "
            f'ON "{table}" {condition} BEGIN {body} END'
        )


def install_agent_thread_version(
    connection: sqlite3.Connection,
    table: str,
    owner: str,
    *,
    columns: tuple[str, ...] | None = None,
) -> None:
    """Invalidate only a resolved thread owner, including the old owner on update."""
    _install(
        connection,
        table,
        [_bump("''", "agent_threads", f"'member:' || ({owner})", f"({owner}) IS NOT NULL")],
        columns=columns,
        suffix="_agent_threads",
    )


def install_project_versions(
    connection: sqlite3.Connection, table: str, resources: tuple[str, ...]
) -> None:
    """Invalidate these resources of the row's own project."""
    _install(connection, table, [_bump("ROW.project_id", resource) for resource in resources])


def install_project_question_version(
    connection: sqlite3.Connection, table: str, scope: str
) -> None:
    """Invalidate the question list of the project `scope` resolves, when it resolves one."""
    _install(connection, table, [_bump(scope, "questions")], suffix="_questions")


_THREAD_SCOPE = "coalesce(t.project_id, (SELECT space_id FROM space_identity WHERE singleton=1))"


def _chat_owner(scope: str) -> str:
    return (
        "SELECT t.user_id FROM agent_threads t WHERE t.thread_id=ROW.chat_id "
        f"AND {scope}=ROW.project_id"
    )


def install_agent_thread_read_version(connection: sqlite3.Connection) -> None:
    """Read markers move only the unread rail, so reading reloads no transcript."""
    owner = _chat_owner(_THREAD_SCOPE) + " AND t.user_id=ROW.user_id"
    _install(
        connection,
        "chat_reads",
        [_bump("''", "agent_thread_reads", f"'member:' || ({owner})", f"({owner}) IS NOT NULL")],
        suffix="_agent_thread_reads",
    )


def migrate_agent_thread_reads_version(connection: sqlite3.Connection) -> None:
    for suffix in ("_agent_threads", "_agent_thread_reads"):
        for event in ("insert", "update", "delete"):
            connection.execute(f"DROP TRIGGER IF EXISTS resource_chat_reads{suffix}_{event}")
    install_agent_thread_read_version(connection)


def install_agent_thread_versions(connection: sqlite3.Connection) -> None:
    """Thread state and the existing chat/task owners share one member-scoped rail."""
    install_agent_thread_version(connection, "agent_threads", "ROW.user_id")
    # Joining or leaving a project adds or drops a project thread from the list.
    install_agent_thread_version(connection, "project_members", "ROW.user_id")
    scope = _THREAD_SCOPE
    for table in ("chat_display", "chat_browser_preferences"):
        install_agent_thread_version(connection, table, _chat_owner(scope))
    install_agent_thread_read_version(connection)
    # Both project_chat and space_chat name their thread in request_json.chat_id.
    # Transcripts are file-backed; the turn's completion publishes them. The list
    # shows a turn's status and finish, so progress writes poll the task instead.
    install_agent_thread_version(
        connection,
        "graph_runs",
        "SELECT t.user_id FROM agent_threads t "
        "WHERE t.thread_id=json_extract(ROW.request_json,'$.chat_id') "
        f"AND {scope}=ROW.project_id",
        columns=(
            "project_id",
            "operation_id",
            "request_json",
            "status",
            "finished_at",
            "visible",
            "history_only",
        ),
    )
    install_agent_thread_version(
        connection,
        "questions",
        "SELECT t.user_id FROM agent_threads t WHERE ROW.owner_kind='chat' "
        f"AND t.thread_id=ROW.owner_id AND {scope}=ROW.project_id",
    )


def install_paper_resource_versions(connection: sqlite3.Connection) -> None:
    """Saves, publication and holds change the Paper badge; edit stamps do not."""
    _install(
        connection,
        "paper_publication",
        [_bump("ROW.project_id", "paper")],
        columns=("saved_revision", "published_revision", "pending_since", "last_error", "hold"),
    )


def install_paper_state_versions(connection: sqlite3.Connection) -> None:
    """Every save and every scan that finds a change moves the Paper revision."""
    _install(connection, "paper_state", [_bump("ROW.project_id", "paper")], columns=("revision",))


# Migrations 49 and 54 retain their original same-ID branch/chat SQL.
_TASK_CHAT = (
    "CASE WHEN ROW.kind='auto_research' AND json_extract(ROW.request_json,'$.role')='orchestrator' "
    "THEN json_extract(ROW.graph_target_json,'$.branch_id') "
    "ELSE json_extract(ROW.request_json,'$.chat_id') END"
)
_BRANCH_TASK_CHAT = (
    "CASE WHEN ROW.kind='auto_research' AND json_extract(ROW.request_json,'$.role')='orchestrator' "
    "THEN (SELECT owner_episode_id FROM graph_branches WHERE project_id=ROW.project_id "
    "AND branch_id=json_extract(ROW.graph_target_json,'$.branch_id')) "
    "ELSE json_extract(ROW.request_json,'$.chat_id') END"
)


def _install_task_status(connection: sqlite3.Connection, chat: str = _TASK_CHAT) -> None:
    _install(
        connection,
        "graph_runs",
        [
            _bump("ROW.project_id", "tasks.status", predicate="ROW.visible=1"),
            _bump(
                "ROW.project_id",
                "artifacts",
                predicate="json_extract(ROW.request_json,'$.artifact_edit') IS NOT NULL",
            ),
            _bump("ROW.project_id", "refs", predicate="ROW.visible=1"),
            _bump(
                "ROW.project_id",
                "graph",
                predicate="ROW.visible=1 AND (json_extract(ROW.request_json,'$.patch_kind')='experiment_loop' "
                "OR EXISTS(SELECT 1 FROM episodes WHERE episode_id=ROW.episode_id AND mode='experiment_loop'))",
            ),
            _bump("ROW.project_id", "terminals"),
            _bump("ROW.project_id", "episodes", predicate="ROW.episode_id IS NOT NULL"),
            _bump(
                "ROW.project_id",
                "chats",
                predicate=f"({chat}) IS NOT NULL",
            ),
        ],
        columns=("project_id", "operation_id", "status", "finished_at", "visible", "history_only"),
        suffix="_status",
    )


def _install_task_progress(connection: sqlite3.Connection, chat: str = _TASK_CHAT) -> None:
    """Any change to a task row, in any column it has now, moves its progress views."""
    _install(
        connection,
        "graph_runs",
        [
            _bump("ROW.project_id", "tasks.progress", predicate="ROW.visible=1"),
            _bump("ROW.project_id", "task", "ROW.operation_id"),
            _bump("ROW.project_id", "episode", "ROW.episode_id", "ROW.episode_id IS NOT NULL"),
            _bump("ROW.project_id", "chat", chat, f"({chat}) IS NOT NULL"),
        ],
    )


def migrate_agent_live_status(connection: sqlite3.Connection) -> None:
    """A task's display-only live status; its progress triggers must compare the new column."""
    columns = {row[1] for row in connection.execute("PRAGMA table_info(graph_runs)")}
    # A pre-ledger table rebuilt from the current schema template already has it.
    if "agent_status_json" not in columns:
        connection.execute("ALTER TABLE graph_runs ADD COLUMN agent_status_json TEXT")
    for event in ("insert", "update", "delete"):
        connection.execute(f"DROP TRIGGER resource_graph_runs_{event}")
    _install_task_progress(connection)


def _human_mail_chat_bumps(
    scope: str,
    root: str = "(SELECT json_extract(graph_target_json,'$.branch_id') "
    "FROM episodes WHERE episode_id=ROW.episode_id)",
) -> list[str]:
    delivered = "ROW.sender_role='human' AND ROW.delivery_operation_id IS NOT NULL"
    return [_bump(scope, "chats", predicate=delivered), _bump(scope, "chat", root, delivered)]


_WORKER_CHAT = (
    "(SELECT coalesce(e.agent_id, p.agent_id) FROM episodes e "
    "LEFT JOIN episodes p ON p.episode_id=e.continues_episode_id WHERE e.episode_id=ROW.episode_id)"
)


def _install_auto_research_message_versions(
    connection: sqlite3.Connection, *, worker_chat: bool = False, parent_chat: bool = False
) -> None:
    scope = "(SELECT project_id FROM episodes WHERE episode_id=ROW.episode_id)"
    _install(
        connection,
        "auto_research_messages",
        [
            _bump(scope, "episodes"),
            _bump(scope, "episode", "ROW.episode_id"),
            *_human_mail_chat_bumps(
                scope,
                "(SELECT b.owner_episode_id FROM graph_branches b JOIN episodes e ON e.project_id=b.project_id "
                "AND b.branch_id=json_extract(e.graph_target_json,'$.branch_id') WHERE e.episode_id=ROW.episode_id)",
            ),
            *(
                [
                    _bump(
                        scope,
                        "chat",
                        _WORKER_CHAT,
                        f"ROW.recipient_kind='episode' AND {_WORKER_CHAT} IS NOT NULL",
                    )
                ]
                if worker_chat
                else []
            ),
            *(
                [
                    _bump(
                        scope,
                        "chat",
                        "ROW.recipient_chat_id",
                        "ROW.recipient_kind='chat' AND ROW.recipient_chat_id IS NOT NULL",
                    )
                ]
                if parent_chat
                else []
            ),
        ],
    )


def migrate_agent_mail_chat_versions(connection: sqlite3.Connection) -> None:
    """A worker chat's watermark moves when mail to its Experiment is stored or claimed.

    The member who owns that chat's thread or private agent also sees their thread
    rail move, which is what an open thread feed reloads on.
    """
    _install_mail_chat_versions(connection, parent_chat=False)


def migrate_parent_chat_mail_versions(connection: sqlite3.Connection) -> None:
    """Mail to the chat that started an episode also moves that chat's watermark and its
    owner's thread rail, which show the episode's pauses, endings, and failed turns."""
    _install_mail_chat_versions(connection, parent_chat=True)


def _install_mail_chat_versions(connection: sqlite3.Connection, *, parent_chat: bool) -> None:
    for event in ("insert", "update", "delete"):
        connection.execute(f"DROP TRIGGER resource_auto_research_messages_{event}")
        connection.execute(
            f"DROP TRIGGER IF EXISTS resource_auto_research_messages_agent_threads_{event}"
        )
    _install_auto_research_message_versions(connection, worker_chat=True, parent_chat=parent_chat)
    chat = (
        f"(CASE WHEN ROW.recipient_kind='chat' THEN ROW.recipient_chat_id ELSE {_WORKER_CHAT} END)"
        if parent_chat
        else _WORKER_CHAT
    )
    install_agent_thread_version(
        connection,
        "auto_research_messages",
        "SELECT coalesce("
        f"(SELECT t.user_id FROM agent_threads t WHERE t.thread_id={chat}), "
        f"(SELECT a.owner_user_id FROM agents a WHERE a.agent_id={chat})) "
        + (
            "WHERE ROW.recipient_kind IN ('episode', 'chat')"
            if parent_chat
            else "WHERE ROW.recipient_kind='episode'"
        ),
    )


def migrate_graph_branch_versions(connection: sqlite3.Connection) -> None:
    for table in ("graph_runs", "graph_runs_status", "auto_research_messages"):
        for event in ("insert", "update", "delete"):
            connection.execute(f"DROP TRIGGER resource_{table}_{event}")
    _install_task_status(connection, _BRANCH_TASK_CHAT)
    _install_task_progress(connection, _BRANCH_TASK_CHAT)
    _install_auto_research_message_versions(connection)
    _install(
        connection,
        "graph_branches",
        [
            _bump("ROW.project_id", resource)
            for resource in ("episodes", "refs", "graph", "digest", "chats", "artifacts")
        ],
    )


def migrate_resource_versions(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE resource_versions(scope TEXT NOT NULL,resource TEXT NOT NULL,"
        "entity TEXT NOT NULL DEFAULT '',generation INTEGER NOT NULL,"
        "PRIMARY KEY(scope,resource,entity)) WITHOUT ROWID"
    )
    connection.execute(
        "CREATE TABLE resource_watermark_epoch(singleton INTEGER PRIMARY KEY CHECK(singleton=1), epoch TEXT NOT NULL)"
    )
    connection.execute("INSERT INTO resource_watermark_epoch VALUES(1,?)", (str(uuid.uuid4()),))
    for table, resources in _PROJECT_TABLES.items():
        statements = [_bump("ROW.project_id", resource) for resource in resources]
        columns = {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}
        if "chat_id" in columns:
            statements.append(
                _bump("ROW.project_id", "chat", "ROW.chat_id", "ROW.chat_id IS NOT NULL")
            )
        if "episode_id" in columns:
            statements.append(
                _bump("ROW.project_id", "episode", "ROW.episode_id", "ROW.episode_id IS NOT NULL")
            )
        for episode_column in ("owner_episode_id", "auto_research_episode_id", "child_episode_id"):
            if episode_column in columns:
                statements.append(_bump("ROW.project_id", "episode", f"ROW.{episode_column}"))
        if table == "questions":
            statements.extend(
                [
                    _bump("ROW.project_id", "episode", "ROW.owner_id", "ROW.owner_kind='episode'"),
                    _bump("ROW.project_id", "chat", "ROW.owner_id", "ROW.owner_kind='chat'"),
                ]
            )
        if table == "agent_usage":
            statements.append(_bump("ROW.project_id", "task", "ROW.operation_id"))
        if table == "artifacts":
            task = "json_extract(ROW.metadata,'$.origin_operation_id')"
            statements.append(_bump("ROW.project_id", "task", task, f"{task} IS NOT NULL"))
        _install(connection, table, statements)
    for table in ("chat_reads", "chat_pins"):
        statements = [_bump("ROW.project_id", "chats", "'member:' || ROW.user_id")]
        if table == "chat_reads":
            statements.append(_bump("ROW.project_id", "digest"))
        _install(connection, table, statements)
    for table, resources in _GLOBAL_TABLES.items():
        _install(connection, table, [_bump("''", resource) for resource in resources])
    # Graph completion embeds Experiment episode details, including archive and
    # wrapup health. Allocation and Auto-research ledgers are not graph inputs.
    for table in _EPISODE_TABLES:
        scope = "(SELECT project_id FROM episodes WHERE episode_id=ROW.episode_id)"
        _install(
            connection,
            table,
            [
                _bump(scope, "episodes"),
                *(
                    [
                        _bump(
                            scope,
                            "graph",
                            predicate="EXISTS(SELECT 1 FROM episodes "
                            "WHERE episode_id=ROW.episode_id AND mode='experiment_loop')",
                        )
                    ]
                    if table
                    in {
                        "episode_archives",
                        "episode_reports",
                        "episode_wrapups",
                        "experiment_episode_state",
                    }
                    else []
                ),
                _bump(scope, "episode", "ROW.episode_id"),
                *(_human_mail_chat_bumps(scope) if table == "auto_research_messages" else []),
            ],
        )
    for table, entity in (
        ("auto_research_experiment_invocations", "auto_research_episode_id"),
        ("auto_research_child_work_attempts", "worker_id"),
    ):
        scope = (
            f"(SELECT project_id FROM episodes WHERE episode_id=ROW.{entity})"
            if entity != "worker_id"
            else "(SELECT project_id FROM auto_research_child_work WHERE worker_id=ROW.worker_id)"
        )
        episode = (
            f"ROW.{entity}"
            if entity != "worker_id"
            else "(SELECT episode_id FROM auto_research_child_work WHERE worker_id=ROW.worker_id)"
        )
        _install(connection, table, [_bump(scope, "episodes"), _bump(scope, "episode", episode)])
    for table in ("artifact_versions", "artifact_operations"):
        _install(
            connection,
            table,
            [
                _bump(
                    "(SELECT project_id FROM artifacts WHERE artifact_id=ROW.artifact_id)",
                    "artifacts",
                )
            ],
        )
    for table in _TASK_TABLES:
        scope = "(SELECT project_id FROM graph_runs WHERE operation_id=ROW.operation_id)"
        visible = (
            "EXISTS(SELECT 1 FROM graph_runs WHERE operation_id=ROW.operation_id AND visible=1)"
        )
        episode = "(SELECT episode_id FROM graph_runs WHERE operation_id=ROW.operation_id)"
        chat = "(SELECT json_extract(request_json,'$.chat_id') FROM graph_runs WHERE operation_id=ROW.operation_id)"
        _install(
            connection,
            table,
            [
                _bump(scope, "task", "ROW.operation_id"),
                # Terminals show running work from launch receipts only, the ones
                # naming repository roots; progress receipts must not move them.
                *(
                    [
                        _bump(
                            scope,
                            "terminals",
                            predicate="CASE WHEN json_valid(ROW.payload_json) THEN "
                            "json_extract(ROW.payload_json,'$.canonical_repository_roots') "
                            "END IS NOT NULL",
                        )
                    ]
                    if table == "graph_run_receipts"
                    else []
                ),
                _bump(scope, "tasks.progress", predicate=visible),
                _bump(scope, "episode", episode, f"{episode} IS NOT NULL"),
                _bump(scope, "chat", chat, f"{chat} IS NOT NULL"),
            ],
        )
    _install_task_status(connection)
    _install_task_progress(connection)
    # Project metadata used by settings changes independently of canonical files.
    _install(
        connection,
        "projects",
        [_bump("ROW.project_id", "settings")],
        columns=("name", "state_location", "state_remote", "locator"),
    )
    migrate_resource_deadlines(connection)


def migrate_episode_report_deletion(connection: sqlite3.Connection) -> None:
    """A deleted report keeps its lineage row; every view of it must refresh."""
    connection.execute("ALTER TABLE episode_reports ADD COLUMN deleted_at TEXT")
    for table in ("episode_reports", "artifact_imports"):
        for event in ("insert", "update", "delete"):
            connection.execute(f"DROP TRIGGER resource_{table}_{event}")
    scope = "(SELECT project_id FROM episodes WHERE episode_id=ROW.episode_id)"
    # History subscribes to graph in every mode, not only Experiment.
    _install(
        connection,
        "episode_reports",
        [
            _bump(scope, "episodes"),
            _bump(scope, "graph"),
            _bump(scope, "episode", "ROW.episode_id"),
        ],
    )
    # The digest drops a report whose artifact a member deleted.
    _install(
        connection,
        "artifact_imports",
        [
            _bump("ROW.project_id", "artifacts"),
            _bump("ROW.project_id", "digest", predicate="ROW.state='deleted'"),
        ],
    )
    # A publishing report holds Delete; the wrap-up settling releases it.
    _install(
        connection,
        "episodes",
        [_bump("ROW.project_id", "artifacts")],
        columns=("wrapup_state",),
        suffix="_wrapup",
    )


def migrate_episode_question_versions(connection: sqlite3.Connection) -> None:
    """A question card's offer reads its episode's lifecycle, so endings refresh it."""
    _install(
        connection,
        "episodes",
        [_bump("ROW.project_id", "questions")],
        columns=("status", "ending"),
        suffix="_questions",
    )


def install_bulletin_resource_versions(connection: sqlite3.Connection) -> None:
    """Posts and their live roster refresh through the existing project polling loop."""
    roster_columns = {
        "chat_display": ("project_id", "chat_id", "title", "archived_at"),
        "bulletin_posts": (
            "project_id",
            "target_key",
            "operation_id",
            "created_at",
            "text",
            "mentions_json",
            "refs_json",
            "edited_at",
            "deleted_at",
        ),
        "graph_branches": ("project_id", "branch_id", "name", "archived"),
        "project_members": ("project_id", "user_id"),
        "questions": ("project_id", "origin_json", "state", "withdrawn_readonly"),
        "graph_runs": (
            "project_id",
            "episode_id",
            "kind",
            "graph_target_json",
            "request_json",
            "status",
            "visible",
            "created_at",
        ),
        "episodes": (
            "project_id",
            "episode_id",
            "mode",
            "control_node_id",
            "continues_episode_id",
            "status",
        ),
        "auto_research_child_work": (
            "project_id",
            "episode_id",
            "current_operation_id",
            "control_node_id",
            "instruction",
            "stop_requested_at",
        ),
        "watchers": (
            "project_id",
            "episode_id",
            "worker_id",
            "chat_id",
            "graph_target_json",
            "status",
            "notified",
            "notification_operation_id",
        ),
    }
    for table, columns in roster_columns.items():
        _install(
            connection,
            table,
            [_bump("ROW.project_id", "bulletin")],
            columns=columns,
            # Posts own their table's triggers; the roster inputs share other owners' tables.
            suffix="" if table == "bulletin_posts" else "_bulletin",
        )

    _install(
        connection,
        "space_users",
        [
            "INSERT INTO resource_versions(scope,resource,entity,generation) SELECT project_id,'bulletin','',1 FROM project_members WHERE user_id=ROW.user_id ON CONFLICT(scope,resource,entity) DO UPDATE SET generation=generation+1;"
        ],
        columns=("user_id", "display_name", "removal_started_at"),
        suffix="_bulletin",
    )


def install_bulletin_artifact_versions(connection: sqlite3.Connection) -> None:
    """Posts resolve their artifact links at read time, so an artifact change refreshes them."""
    _install(connection, "artifacts", [_bump("ROW.project_id", "bulletin")], suffix="_bulletin")


def migrate_chat_name_versions(connection: sqlite3.Connection) -> None:
    """Reinstall the chat owner after adding persistent self-name state."""
    for event in ("insert", "update", "delete"):
        connection.execute(f"DROP TRIGGER resource_chat_display_{event}")
    _install(
        connection,
        "chat_display",
        [
            _bump("ROW.project_id", "chats"),
            _bump("ROW.project_id", "chat", "ROW.chat_id", "ROW.chat_id IS NOT NULL"),
        ],
    )


def migrate_space_machine_settings_versions(connection: sqlite3.Connection) -> None:
    """Reinstall the machine card owner after it gained machine settings columns."""
    for event in ("insert", "update", "delete"):
        connection.execute(f"DROP TRIGGER resource_space_machines_{event}")
    _install(
        connection,
        "space_machines",
        [_bump("''", resource) for resource in _GLOBAL_TABLES["space_machines"]],
    )


def install_consolidation_resource_versions(connection: sqlite3.Connection) -> None:
    for table in ("consolidation_schedules", "consolidation_targets", "consolidation_runs"):
        statements = [_bump("ROW.project_id", "consolidation")]
        if table == "consolidation_runs":
            statements.append(
                _bump("ROW.project_id", "chat", "ROW.chat_id", "ROW.chat_id IS NOT NULL")
            )
        _install(connection, table, statements)


def reinstall_project_settings_versions(connection: sqlite3.Connection) -> None:
    """Project metadata Settings shows: name, state card and path, and locator."""
    _install(
        connection,
        "projects",
        [_bump("ROW.project_id", "settings")],
        columns=("name", "state_machine_id", "state_path", "locator"),
    )


def forget_compared_column(connection: sqlite3.Connection, table: str, column: str) -> None:
    """Stop every owner trigger on `table` comparing `column`, before the column is dropped.

    UPDATE triggers compare the columns they captured at installation; SQLite
    drops a column without checking triggers, so a stale comparison would fail
    at the next write.
    """
    clause = f'OLD."{column}" IS NOT NEW."{column}"'
    triggers = connection.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?", (table,)
    ).fetchall()
    for name, sql in triggers:
        rewritten = str(sql).replace(f" OR {clause}", "").replace(f"{clause} OR ", "")
        if rewritten == sql:
            continue
        if f'"{column}"' in rewritten or f".{column}" in rewritten:
            raise RuntimeError(f"trigger {name} still reads {table}.{column}")
        connection.execute(f'DROP TRIGGER "{name}"')
        connection.execute(rewritten)


def compare_added_column(connection: sqlite3.Connection, trigger: str, column: str) -> None:
    """Make an all-column UPDATE trigger compare a column added after it was installed.

    A fresh install compares every column in table order; appending the new last
    column's comparison gives an upgraded store the same trigger.
    """
    sql = str(
        connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?", (trigger,)
        ).fetchone()[0]
    )
    clause = f'OLD."{column}" IS NOT NEW."{column}"'
    if clause in sql:
        return
    head, separator, body = sql.partition(" BEGIN ")
    if not separator:
        raise RuntimeError(f"trigger {trigger} has no body")
    connection.execute(f'DROP TRIGGER "{trigger}"')
    connection.execute(f"{head} OR {clause}{separator}{body}")


def install_provider_login_versions(connection: sqlite3.Connection) -> None:
    """Rebuilt login/cache tables and member settings publish Settings changes."""
    for event in ("insert", "update", "delete"):
        connection.execute(f"DROP TRIGGER IF EXISTS resource_graph_runs_{event}")
    _install_task_progress(connection, _BRANCH_TASK_CHAT)
    for table in (
        "provider_login_states",
        "provider_readiness_snapshots",
        "provider_login_settings",
    ):
        _install(connection, table, [_bump("''", "settings")])


def install_comment_resource_versions(connection: sqlite3.Connection) -> None:
    for table in ("comment_threads", "comment_posts"):
        _install(connection, table, [_bump("ROW.project_id", "comments")])
    _install(
        connection,
        "comment_mentions",
        [_bump("ROW.project_id", "comments")],
        columns=("project_id", "post_id", "thread_id", "user_id", "created_at"),
    )


def install_watcher_versions(connection: sqlite3.Connection) -> None:
    """Watchers and their checks publish the project's watcher, episode, chat, and roster views."""
    episode = "(SELECT episode_id FROM graph_runs WHERE operation_id=ROW.origin_turn_id)"
    _install(
        connection,
        "watchers",
        [
            *(
                _bump("ROW.project_id", resource)
                for resource in ("watchers", "episodes", "graph", "bulletin")
            ),
            _bump("ROW.project_id", "chat", "ROW.agent_id"),
            _bump("ROW.project_id", "episode", episode, f"{episode} IS NOT NULL"),
        ],
    )
    scope = "(SELECT project_id FROM watchers WHERE watcher_id=ROW.watcher_id)"
    agent = "(SELECT agent_id FROM watchers WHERE watcher_id=ROW.watcher_id)"
    _install(
        connection,
        "watcher_checks",
        [
            *(_bump(scope, resource) for resource in ("watchers", "episodes", "graph")),
            _bump(scope, "chat", agent),
        ],
    )


def migrate_question_holder_versions(
    connection: sqlite3.Connection, columns: tuple[str, ...]
) -> None:
    """Holder changes invalidate every member projection in their writing transaction."""
    for column in columns:
        for trigger in ("resource_questions_update", "resource_questions_agent_threads_update"):
            compare_added_column(connection, trigger, column)
    for column in ("held_by", "held_at"):
        compare_added_column(connection, "resource_questions_bulletin_update", column)
