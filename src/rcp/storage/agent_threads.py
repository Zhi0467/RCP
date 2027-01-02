"""Private thread identities, durable handoffs, queued messages and Space-turn project bindings."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

from pydantic import BaseModel, Field, model_validator

from rcp.providers import RETIRED_PROVIDERS
from rcp.storage.agents import ensure_agent
from rcp.storage.artifact_models import Artifact
from rcp.storage.chat_names import normalize_chat_name
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.models import AgentTaskRecord
from rcp.storage.resource_versions import (
    install_agent_thread_version,
    install_agent_thread_versions,
)

if TYPE_CHECKING:
    from rcp.storage import AppStore


def private_artifact_owner(connection: sqlite3.Connection, artifact: Artifact) -> str | None:
    """Resolve saved output privacy from its chat or producing task, including old rows."""
    row = connection.execute(
        "SELECT user_id FROM agent_threads WHERE thread_id = ? OR thread_id IN ("
        "SELECT json_extract(request_json, '$.chat_id') FROM graph_runs "
        "WHERE operation_id IN (?, ?)) LIMIT 1",
        (
            artifact.chat_id,
            artifact.origin_operation_id,
            artifact.supplier_id if artifact.supplier == "turn" else None,
        ),
    ).fetchone()
    return str(row[0]) if row is not None else None


class ThreadAgentPick(TypedDict, total=False):
    provider: str | None
    model: str | None
    reasoning: str | None
    fast: bool
    run_on: str | None


class AgentThreadRecord(BaseModel):
    thread_id: str
    user_id: str
    kind: Literal["space", "project"]
    project_id: str | None = None
    created_at: str
    closed_at: str | None = None
    closed_reason: str | None = None
    agent_provider: str | None = None
    agent_model: str | None = None
    agent_reasoning: str | None = None
    agent_fast: bool = False
    agent_run_on: str | None = None
    is_default: bool = True

    @property
    def agent(self) -> ThreadAgentPick | None:
        """The member's stored agent pick; None until one is made, or once RCP retired it."""
        if self.agent_provider is None or self.agent_provider in RETIRED_PROVIDERS:
            return None
        return {
            "provider": self.agent_provider,
            "model": self.agent_model,
            "reasoning": self.agent_reasoning,
            "fast": self.agent_fast,
            "run_on": self.agent_run_on,
        }


def thread_binds_task(thread: AgentThreadRecord, task: AgentTaskRecord, space_id: str) -> bool:
    """The task is a turn of this thread: its kind and scope, authorized by its member."""
    return (
        task.request.get("chat_id") == thread.thread_id
        and task.kind == ("space_chat" if thread.kind == "space" else "project_chat")
        and task.project_id == (thread.project_id or space_id)
        and task.authorized_by is not None
        and task.authorized_by.user_id == thread.user_id
    )


def space_thread_task(
    store: AppStore, thread: AgentThreadRecord, operation_id: str
) -> AgentTaskRecord | None:
    """A visible turn of this Space thread."""
    task = store.agent_task(operation_id)
    if (
        thread.project_id is not None
        or task is None
        or not task.visible
        or not thread_binds_task(thread, task, store.space_id)
    ):
        return None
    return task


def bound_thread(store: AppStore, task: AgentTaskRecord) -> AgentThreadRecord | None:
    """The member thread this task is a turn of; callers add their own conditions."""
    chat_id = task.request.get("chat_id")
    thread = store.agent_thread(chat_id) if isinstance(chat_id, str) else None
    return thread if thread and thread_binds_task(thread, task, store.space_id) else None


class AgentHandoffRecord(BaseModel):
    handoff_id: str
    source_thread_id: str
    source_operation_id: str
    idempotency_key: str
    target_thread_id: str
    message: str
    created_at: str
    target_operation_id: str | None = None
    settled_at: str | None = None
    notified_operation_id: str | None = None
    #: Why a handoff settled without delivery; None for a delivered turn.
    refusal_reason: str | None = None


class QueuedTurnPicks(BaseModel):
    """The agent and skills a member picked when queueing; empty keeps the drain's own resolution."""

    provider: str | None = None
    model: str | None = None
    reasoning: str | None = None
    fast: bool | None = None
    invoked_workflow_ids: list[str] = Field(default_factory=list)
    invoked_skill_ids: list[str] = Field(default_factory=list)
    invoked_provider_skill_names: list[str] = Field(default_factory=list)
    comment_thread_ids: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    sent: bool = Field(default=False, exclude_if=lambda value: not value)


class AgentThreadQueueRecord(BaseModel):
    queue_id: str
    thread_id: str
    user_id: str
    idempotency_key: str
    message: str
    attachment_set_id: str | None = None
    attachment_client_id: str | None = None
    attachment_count: int = 0
    request_sha256: str
    created_at: str
    operation_id: str | None = None
    refusal_reason: str | None = None
    deferred_at: str | None = None
    removed_at: str | None = None
    picks: QueuedTurnPicks = Field(default_factory=QueuedTurnPicks)

    @model_validator(mode="before")
    @classmethod
    def read_picks_column(cls, data: Any) -> Any:
        """A stored row carries its picks as JSON; a row queued before migration 94 has none."""
        if isinstance(data, dict) and "picks_json" in data:
            data = dict(data)
            stored = data.pop("picks_json")
            if stored is not None:
                data["picks"] = json.loads(stored)
        return data


class AgentThreadQueueFull(Exception):
    """The thread already holds its limit of unstarted queued messages."""


def _unused_name(names: tuple[str, ...], used: set[str]) -> str:
    """The first unused seeded name, then numbered suffixes."""
    suffix = 1
    while True:
        candidates = [name if suffix == 1 else f"{name} {suffix}" for name in names]
        if name := next((candidate for candidate in candidates if candidate not in used), None):
            return normalize_chat_name(name)
        suffix += 1


def migrate_agent_threads(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE agent_threads (
        thread_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('space', 'project')),
        project_id TEXT, created_at TEXT NOT NULL, closed_at TEXT, closed_reason TEXT,
        agent_provider TEXT, agent_model TEXT, agent_reasoning TEXT, agent_run_on TEXT,
        CHECK((kind='space' AND project_id IS NULL) OR
              (kind='project' AND project_id IS NOT NULL)))""")
    connection.execute(
        "CREATE UNIQUE INDEX agent_threads_space ON agent_threads(user_id) WHERE kind='space'"
    )
    connection.execute(
        "CREATE UNIQUE INDEX agent_threads_project ON agent_threads(user_id, project_id) WHERE kind='project'"
    )

    install_agent_thread_versions(connection)


def migrate_agent_handoffs(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE agent_handoffs (
        handoff_id TEXT PRIMARY KEY, source_thread_id TEXT NOT NULL,
        source_operation_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
        target_thread_id TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL,
        target_operation_id TEXT, settled_at TEXT, notified_operation_id TEXT,
        refusal_reason TEXT, message_projected_at TEXT, delivery_deferred_at TEXT,
        UNIQUE(source_operation_id, idempotency_key))""")
    # Partial indexes keep each dispatcher pass to the unsettled and unreported rows.
    connection.execute("""CREATE INDEX agent_handoffs_pending ON agent_handoffs(target_thread_id, created_at)
        WHERE target_operation_id IS NULL AND settled_at IS NULL""")
    connection.execute("""CREATE INDEX agent_handoffs_delivered ON agent_handoffs(target_operation_id)
        WHERE target_operation_id IS NOT NULL AND settled_at IS NULL""")
    connection.execute("""CREATE INDEX agent_handoffs_owed_wake ON agent_handoffs(settled_at, handoff_id)
        WHERE settled_at IS NOT NULL AND notified_operation_id IS NULL""")

    install_agent_thread_version(
        connection,
        "agent_handoffs",
        "SELECT user_id FROM agent_threads WHERE thread_id=ROW.target_thread_id",
    )


def migrate_agent_thread_queue(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE agent_thread_queue (
        queue_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, user_id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL, message TEXT NOT NULL,
        attachment_set_id TEXT, attachment_client_id TEXT,
        attachment_count INTEGER NOT NULL DEFAULT 0, request_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL, operation_id TEXT, refusal_reason TEXT, deferred_at TEXT,
        removed_at TEXT, UNIQUE(thread_id, idempotency_key))""")
    connection.execute("""CREATE INDEX agent_thread_queue_pending ON agent_thread_queue(thread_id, created_at)
        WHERE operation_id IS NULL AND refusal_reason IS NULL AND removed_at IS NULL""")
    install_agent_thread_version(connection, "agent_thread_queue", "ROW.user_id")


def migrate_agent_thread_queue_picks(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(agent_thread_queue)")}
    if "picks_json" not in columns:
        connection.execute("ALTER TABLE agent_thread_queue ADD COLUMN picks_json TEXT")


def migrate_space_turn_project_bindings(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE space_turn_project_bindings (
        operation_id TEXT NOT NULL, project_id TEXT NOT NULL,
        dispatch_authority_json TEXT NOT NULL, write_scope_fingerprint TEXT NOT NULL,
        graph_target_json TEXT NOT NULL, PRIMARY KEY(operation_id, project_id))""")


class AgentThreadStoreMixin(StoreMixinBase):
    def space_turn_project_ids(self, operation_id: str) -> list[str]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT project_id FROM space_turn_project_bindings "
                "WHERE operation_id=? ORDER BY project_id",
                (operation_id,),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def bump_agent_threads_version(self, user_id: str) -> None:
        """A file-only transcript append (voice) moves no SQL row, so it bumps directly."""
        with self.connection() as connection:
            connection.execute(
                "INSERT INTO resource_versions(scope,resource,entity,generation) "
                "VALUES('', 'agent_threads', ?, 1) ON CONFLICT(scope,resource,entity) "
                "DO UPDATE SET generation=generation+1",
                (f"member:{user_id}",),
            )

    def via_agent(self, operation_id: str | None) -> dict[str, str] | None:
        with self.connection() as connection:
            return agent_thread_attribution(connection, operation_id)

    def agent_thread(self, thread_id: str) -> AgentThreadRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM agent_threads WHERE thread_id=?", (thread_id,)
            ).fetchone()
        return AgentThreadRecord.model_validate(dict(row)) if row is not None else None

    def agent_threads(self, user_id: str) -> list[AgentThreadRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_threads WHERE user_id=? "
                "ORDER BY kind DESC, project_id, is_default DESC, created_at",
                (user_id,),
            ).fetchall()
        return [AgentThreadRecord.model_validate(dict(row)) for row in rows]

    def private_chat_owner(self, chat_id: str) -> str | None:
        thread = self.agent_thread(chat_id)
        return thread.user_id if thread else None

    def private_chat_ids_except(self, user_id: str) -> set[str]:
        with self.connection() as connection:
            return {
                str(row[0])
                for row in connection.execute(
                    "SELECT thread_id FROM agent_threads WHERE user_id != ?", (user_id,)
                )
            }

    def ensure_agent_threads(
        self, user_id: str, project_ids: list[str], *, default_names: tuple[str, ...]
    ) -> list[AgentThreadRecord]:
        """Create each identity once; initialize name and browser grant atomically."""
        if not default_names:
            raise ValueError("default names must not be empty")
        names = tuple(normalize_chat_name(name) for name in default_names)
        # The common call finds every thread open and shown; it takes no write lock.
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT t.* FROM agent_threads t "
                "WHERE t.user_id=? ORDER BY t.kind DESC, t.project_id, t.is_default DESC, t.created_at",
                (user_id,),
            ).fetchall()
        shown = {
            row["project_id"] for row in rows if row["is_default"] and row["closed_at"] is None
        }
        if {None, *project_ids} <= shown and not any(
            row["project_id"] in project_ids and row["closed_reason"] == "access_lost"
            for row in rows
        ):
            return [AgentThreadRecord.model_validate(dict(row)) for row in rows]
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            space_id = str(
                connection.execute(
                    "SELECT space_id FROM space_identity WHERE singleton=1"
                ).fetchone()[0]
            )
            used = {
                str(row[0])
                for row in connection.execute(
                    "SELECT d.title FROM agent_threads t JOIN chat_display d ON d.chat_id=t.thread_id AND d.project_id=coalesce(t.project_id, ?) WHERE t.user_id=?",
                    (space_id, user_id),
                )
            }
            for project_id in [None, *sorted(set(project_ids))]:
                row = connection.execute(
                    "SELECT thread_id FROM agent_threads WHERE user_id=? AND project_id IS ? "
                    "AND is_default=1",
                    (user_id, project_id),
                ).fetchone()
                if row is not None:
                    connection.execute(
                        "UPDATE agent_threads SET closed_at=NULL, closed_reason=NULL "
                        "WHERE thread_id=? OR (user_id=? AND project_id IS ? "
                        "AND closed_reason='access_lost')",
                        (row[0], user_id, project_id),
                    )
                    continue
                name = _unused_name(names, used)
                used.add(name)
                thread_id = str(uuid.uuid4())
                connection.execute(
                    "INSERT INTO agent_threads(thread_id,user_id,kind,project_id,created_at) VALUES(?,?,?,?,?)",
                    (
                        thread_id,
                        user_id,
                        "project" if project_id is not None else "space",
                        project_id,
                        self.now(),
                    ),
                )
                ensure_agent(
                    connection,
                    thread_id,
                    project_id=project_id,
                    owner_user_id=user_id,
                    created_at=self.now(),
                )
                scope_id = project_id or space_id
                connection.execute(
                    "INSERT INTO chat_display(project_id,chat_id,title) VALUES(?,?,?)",
                    (scope_id, thread_id, name),
                )
                connection.execute(
                    "INSERT INTO chat_browser_preferences(project_id,chat_id,browser_requested) VALUES(?,?,1)",
                    (scope_id, thread_id),
                )
        return self.agent_threads(user_id)

    def set_agent_thread_pick(
        self,
        thread_id: str,
        *,
        provider: str,
        model: str | None,
        reasoning: str | None,
        run_on: str | None,
        fast: bool = False,
    ) -> None:
        """Every later turn on the thread runs this pick: sends, Retry, wakes and handoffs."""
        with self.connection() as connection:
            connection.execute(
                "UPDATE agent_threads SET agent_provider=?, agent_model=?, agent_reasoning=?, "
                "agent_fast=?, agent_run_on=? WHERE thread_id=?",
                (provider, model, reasoning, fast, run_on, thread_id),
            )

    def close_agent_thread(self, thread_id: str, *, reason: str) -> None:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cast("AppStore", self).cancel_agent_watchers(thread_id, by="rcp", connection=connection)
            connection.execute(
                "UPDATE agent_threads SET closed_at=coalesce(closed_at,?),closed_reason=? WHERE thread_id=?",
                (self.now(), reason, thread_id),
            )
            connection.execute(
                "UPDATE agent_schedules SET state='disabled', disabled_reason='access_lost', "
                "pending_since=NULL, next_fire_at=NULL WHERE thread_id=? AND state='active'",
                (thread_id,),
            )

    def create_agent_handoff(
        self,
        *,
        source_thread_id: str,
        source_operation_id: str,
        idempotency_key: str,
        target_thread_id: str,
        message: str,
    ) -> AgentHandoffRecord:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            owners = connection.execute(
                "SELECT 1 FROM agent_threads source JOIN agent_threads target ON source.user_id=target.user_id WHERE source.thread_id=? AND source.kind='space' AND target.thread_id=? AND target.kind='project' AND target.is_default=1 AND source.closed_at IS NULL AND target.closed_at IS NULL",
                (source_thread_id, target_thread_id),
            ).fetchone()
            if owners is None:
                raise ValueError(
                    "handoff must target the same member's open default project thread"
                )
            existing = connection.execute(
                "SELECT * FROM agent_handoffs WHERE source_operation_id=? AND idempotency_key=?",
                (source_operation_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                record = AgentHandoffRecord.model_validate(dict(existing))
                if (record.source_thread_id, record.target_thread_id, record.message) != (
                    source_thread_id,
                    target_thread_id,
                    message,
                ):
                    raise ValueError("handoff idempotency key reused with different arguments")
                return record
            record = AgentHandoffRecord(
                handoff_id=str(uuid.uuid4()),
                source_thread_id=source_thread_id,
                source_operation_id=source_operation_id,
                idempotency_key=idempotency_key,
                target_thread_id=target_thread_id,
                message=message,
                created_at=self.now(),
            )
            connection.execute(
                "INSERT INTO agent_handoffs(handoff_id,source_thread_id,source_operation_id,idempotency_key,target_thread_id,message,created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    record.handoff_id,
                    source_thread_id,
                    source_operation_id,
                    idempotency_key,
                    target_thread_id,
                    message,
                    record.created_at,
                ),
            )
            return record

    def pending_agent_handoffs(
        self, target_thread_id: str | None = None
    ) -> list[AgentHandoffRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_handoffs WHERE target_operation_id IS NULL AND settled_at IS NULL AND (? IS NULL OR target_thread_id=?) ORDER BY created_at,handoff_id",
                (target_thread_id, target_thread_id),
            ).fetchall()
        return [AgentHandoffRecord.model_validate(dict(row)) for row in rows]

    def refuse_agent_handoff(self, handoff_id: str, reason: str) -> None:
        """A settled handoff without a target turn is a final delivery refusal."""
        with self.connection() as connection:
            connection.execute(
                "UPDATE agent_handoffs SET settled_at=?, refusal_reason=? "
                "WHERE handoff_id=? AND target_operation_id IS NULL AND settled_at IS NULL",
                (self.now(), reason, handoff_id),
            )

    def defer_agent_handoff_delivery(self, handoff_id: str) -> str:
        """Note a transiently refused delivery; return when deferral first began."""
        with self.connection() as connection:
            connection.execute(
                "UPDATE agent_handoffs SET delivery_deferred_at=coalesce(delivery_deferred_at,?) "
                "WHERE handoff_id=?",
                (self.now(), handoff_id),
            )
            row = connection.execute(
                "SELECT delivery_deferred_at FROM agent_handoffs WHERE handoff_id=?", (handoff_id,)
            ).fetchone()
        return str(row[0])

    def mark_agent_handoff_message_projected(self, handoff_id: str) -> None:
        """The request message reached the project transcript; later passes skip it."""
        with self.connection() as connection:
            connection.execute(
                "UPDATE agent_handoffs SET message_projected_at=coalesce(message_projected_at,?) "
                "WHERE handoff_id=?",
                (self.now(), handoff_id),
            )

    def agent_handoff_delivered_as(self, operation_id: str) -> AgentHandoffRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM agent_handoffs WHERE target_operation_id=?", (operation_id,)
            ).fetchone()
        return AgentHandoffRecord.model_validate(dict(row)) if row is not None else None

    def agent_handoff_for_key(
        self, source_operation_id: str, idempotency_key: str
    ) -> AgentHandoffRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM agent_handoffs WHERE source_operation_id=? AND idempotency_key=?",
                (source_operation_id, idempotency_key),
            ).fetchone()
        return AgentHandoffRecord.model_validate(dict(row)) if row is not None else None

    def agent_handoff(self, handoff_id: str) -> AgentHandoffRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM agent_handoffs WHERE handoff_id=?", (handoff_id,)
            ).fetchone()
        return AgentHandoffRecord.model_validate(dict(row)) if row is not None else None

    def queue_agent_thread_message(
        self,
        *,
        queue_id: str,
        thread_id: str,
        user_id: str,
        idempotency_key: str,
        message: str,
        attachment_set_id: str | None = None,
        attachment_client_id: str | None = None,
        attachment_count: int = 0,
        request_sha256: str,
        picks: QueuedTurnPicks | None = None,
        rendered_through: Mapping[str, str] | None = None,
        sent_operation_id: str = "",
        sent_at: str | None = None,
    ) -> AgentThreadQueueRecord:
        """Store one member message for the thread's next free turn; a replayed key returns it.

        `sent_at` places a message a turn refused before those sent after it.

        A removed message keeps its key, so a late retry of its request finds it removed.
        Its comment threads resolve under the key and `sent_operation_id` in the same
        transaction, or nothing is stored when another send already took one.
        """
        from rcp.limits import AGENT_THREAD_QUEUE_MAX_ITEMS
        from rcp.storage.comments import claim_threads_sent_in

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = _queue_row_for_key(connection, thread_id, idempotency_key)
            if existing is not None:
                if (existing.user_id, existing.request_sha256) != (user_id, request_sha256):
                    raise ValueError("Queue idempotency key reused with a different request")
                return existing
            waiting = connection.execute(
                "SELECT count(*) FROM agent_thread_queue WHERE thread_id=? AND operation_id IS NULL "
                "AND removed_at IS NULL",
                (thread_id,),
            ).fetchone()[0]
            if waiting >= AGENT_THREAD_QUEUE_MAX_ITEMS:
                raise AgentThreadQueueFull(
                    f"This thread already has {AGENT_THREAD_QUEUE_MAX_ITEMS} queued messages"
                )
            record = AgentThreadQueueRecord(
                queue_id=queue_id,
                thread_id=thread_id,
                user_id=user_id,
                idempotency_key=idempotency_key,
                message=message,
                attachment_set_id=attachment_set_id,
                attachment_client_id=attachment_client_id,
                attachment_count=attachment_count,
                request_sha256=request_sha256,
                created_at=sent_at or self.now(),
                picks=picks or QueuedTurnPicks(),
            )
            connection.execute(
                "INSERT INTO agent_thread_queue(queue_id,thread_id,user_id,idempotency_key,message,"
                "attachment_set_id,attachment_client_id,attachment_count,request_sha256,created_at,"
                "picks_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record.queue_id,
                    thread_id,
                    user_id,
                    idempotency_key,
                    message,
                    attachment_set_id,
                    attachment_client_id,
                    attachment_count,
                    request_sha256,
                    record.created_at,
                    record.picks.model_dump_json(),
                ),
            )
            if rendered_through:
                claim_threads_sent_in(
                    connection,
                    rendered_through,
                    sent_operation_id,
                    idempotency_key,
                    user_id,
                    record.created_at,
                )
            return record

    def agent_thread_queue_for_key(
        self, thread_id: str, idempotency_key: str
    ) -> AgentThreadQueueRecord | None:
        with self.connection() as connection:
            return _queue_row_for_key(connection, thread_id, idempotency_key)

    def agent_thread_queue_with_key_prefix(
        self, thread_id: str, key_prefix: str
    ) -> list[AgentThreadQueueRecord]:
        """The thread's messages whose key starts with `key_prefix`, started or not,
        removed ones left out."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_thread_queue WHERE thread_id=? AND removed_at IS NULL "
                "AND substr(idempotency_key,1,?)=?",
                (thread_id, len(key_prefix), key_prefix),
            ).fetchall()
        return [AgentThreadQueueRecord.model_validate(dict(row)) for row in rows]

    def agent_thread_queue_item(self, queue_id: str) -> AgentThreadQueueRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM agent_thread_queue WHERE queue_id=?", (queue_id,)
            ).fetchone()
        return AgentThreadQueueRecord.model_validate(dict(row)) if row is not None else None

    def agent_thread_queue(self, thread_id: str) -> list[AgentThreadQueueRecord]:
        """The thread's unstarted messages, waiting or refused, oldest first."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_thread_queue WHERE thread_id=? AND operation_id IS NULL "
                "AND removed_at IS NULL ORDER BY created_at,queue_id",
                (thread_id,),
            ).fetchall()
        return [AgentThreadQueueRecord.model_validate(dict(row)) for row in rows]

    def waiting_sent_messages(self, thread_id: str) -> list[AgentThreadQueueRecord]:
        """Messages sent, not queued, that no turn has taken yet, oldest first."""
        return [
            row
            for row in self.agent_thread_queue(thread_id)
            if row.picks.sent and row.refusal_reason is None
        ]

    def chats_with_sent_messages(self) -> list[str]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT thread_id FROM agent_thread_queue WHERE operation_id IS NULL "
                "AND refusal_reason IS NULL AND removed_at IS NULL "
                "AND json_extract(picks_json, '$.sent')=1 ORDER BY thread_id"
            ).fetchall()
        return [str(row[0]) for row in rows]

    def claim_steered_queue_item(self, queue_id: str, operation_id: str) -> bool:
        """Bind a waiting message to the running turn before it is written there."""
        with self.connection() as connection:
            row = connection.execute(
                "UPDATE agent_thread_queue SET operation_id=? WHERE queue_id=? "
                "AND operation_id IS NULL AND refusal_reason IS NULL AND removed_at IS NULL "
                "RETURNING queue_id",
                (operation_id, queue_id),
            ).fetchone()
        return row is not None

    def release_steered_queue_item(self, queue_id: str, operation_id: str) -> None:
        """Return a message the running turn refused to its place in the queue."""
        with self.connection() as connection:
            connection.execute(
                "UPDATE agent_thread_queue SET operation_id=NULL WHERE queue_id=? AND operation_id=?",
                (queue_id, operation_id),
            )

    def pending_agent_thread_queue(self) -> list[AgentThreadQueueRecord]:
        """Each thread's oldest message that is neither started nor refused."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_thread_queue q WHERE operation_id IS NULL "
                "AND refusal_reason IS NULL AND removed_at IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM agent_thread_queue o WHERE o.thread_id=q.thread_id "
                "AND o.operation_id IS NULL AND o.refusal_reason IS NULL AND o.removed_at IS NULL "
                "AND (o.created_at,o.queue_id) < (q.created_at,q.queue_id)) "
                "ORDER BY created_at,queue_id"
            ).fetchall()
        return [AgentThreadQueueRecord.model_validate(dict(row)) for row in rows]

    def remove_agent_thread_queue_item(self, queue_id: str) -> AgentThreadQueueRecord | None:
        """Mark an unstarted message removed; None when it is missing, removed or started."""
        with self.connection() as connection:
            row = connection.execute(
                "UPDATE agent_thread_queue SET removed_at=? WHERE queue_id=? "
                "AND operation_id IS NULL AND removed_at IS NULL RETURNING *",
                (self.now(), queue_id),
            ).fetchone()
        return AgentThreadQueueRecord.model_validate(dict(row)) if row is not None else None

    def refuse_agent_thread_queue_item(
        self, queue_id: str, reason: str
    ) -> AgentThreadQueueRecord | None:
        """Refuse a waiting message for good; None when it already started or was refused."""
        with self.connection() as connection:
            row = connection.execute(
                "UPDATE agent_thread_queue SET refusal_reason=? WHERE queue_id=? "
                "AND operation_id IS NULL AND refusal_reason IS NULL AND removed_at IS NULL "
                "RETURNING *",
                (reason, queue_id),
            ).fetchone()
        return AgentThreadQueueRecord.model_validate(dict(row)) if row is not None else None

    def clear_agent_thread_queue_deferral(self, queue_id: str) -> None:
        """A busy thread is ordinary waiting, so the delivery timeout restarts when it frees."""
        with self.connection() as connection:
            connection.execute(
                "UPDATE agent_thread_queue SET deferred_at=NULL WHERE queue_id=? AND operation_id IS NULL",
                (queue_id,),
            )

    def defer_agent_thread_queue_item(self, queue_id: str) -> str:
        """Note a transiently refused start; return when deferral first began."""
        with self.connection() as connection:
            row = connection.execute(
                "UPDATE agent_thread_queue SET deferred_at=coalesce(deferred_at,?) "
                "WHERE queue_id=? RETURNING deferred_at",
                (self.now(), queue_id),
            ).fetchone()
        if row is None:
            raise KeyError(queue_id)
        return str(row[0])


def agent_thread_attribution(
    connection: sqlite3.Connection, operation_id: str | None
) -> dict[str, str] | None:
    """Project provenance names a thread without exposing its private contents."""
    if operation_id is None:
        return None
    row = connection.execute(
        """WITH RECURSIVE origins(operation_id, parent_operation_id, chat_id) AS (
            SELECT operation_id, coalesce(parent_operation_id, json_extract(request_json, '$.started_from_operation_id')), json_extract(request_json, '$.chat_id')
            FROM graph_runs WHERE operation_id=?
            UNION
            SELECT t.operation_id, coalesce(t.parent_operation_id, json_extract(t.request_json, '$.started_from_operation_id')), json_extract(t.request_json, '$.chat_id')
            FROM graph_runs t JOIN origins o ON t.operation_id=o.parent_operation_id
        )
        SELECT a.thread_id, d.title FROM origins o
        JOIN agent_threads a ON a.thread_id=o.chat_id
        JOIN chat_display d ON d.chat_id=a.thread_id
          AND d.project_id=coalesce(a.project_id, (SELECT space_id FROM space_identity WHERE singleton=1))
        LIMIT 1""",
        (operation_id,),
    ).fetchone()
    return {"thread_id": str(row[0]), "name": str(row[1])} if row is not None else None


def claim_handoff_turn(
    connection: sqlite3.Connection,
    record: AgentTaskRecord,
    *,
    handoff_id: str | None,
    handoff_wake_id: str | None,
) -> bool:
    """Bind delivery or its wake inside the transaction inserting the exact task."""
    if handoff_id is not None and handoff_wake_id is not None:
        raise ValueError("A turn cannot both deliver and report a handoff")
    selected = handoff_id or handoff_wake_id
    if selected is None:
        return False
    wake = handoff_wake_id is not None
    row = _require_handoff_turn(connection, selected, record, wake=wake)
    column = "notified_operation_id" if wake else "target_operation_id"
    previous = row[column]
    if previous is not None:
        if previous != record.operation_id:
            raise ValueError("Handoff was already claimed")
        return True
    connection.execute(
        f"UPDATE agent_handoffs SET {column}=? WHERE handoff_id=?", (record.operation_id, selected)
    )
    return False


def _queue_row_for_key(
    connection: sqlite3.Connection, thread_id: str, idempotency_key: str
) -> AgentThreadQueueRecord | None:
    row = connection.execute(
        "SELECT * FROM agent_thread_queue WHERE thread_id=? AND idempotency_key=?",
        (thread_id, idempotency_key),
    ).fetchone()
    return AgentThreadQueueRecord.model_validate(dict(row)) if row is not None else None


def claim_queued_turn(
    connection: sqlite3.Connection, record: AgentTaskRecord, queue_id: str | None
) -> bool:
    """Bind a queued message to the exact task its transaction inserts.

    Returns True when this task already claimed it, so a replayed or racing
    drain reuses the task. A removed, refused or out-of-order message raises.
    """
    if queue_id is None:
        return False
    row = connection.execute(
        "SELECT * FROM agent_thread_queue WHERE queue_id=?", (queue_id,)
    ).fetchone()
    if row is None:
        raise ValueError("Queued message not found")
    if row["removed_at"] is not None:
        raise ValueError("Queued message was removed")
    if row["refusal_reason"] is not None:
        raise ValueError("Queued message was refused")
    if row["operation_id"] is not None:
        if row["operation_id"] != record.operation_id:
            raise ValueError("Queued message was already claimed")
        return True
    _require_queued_turn(connection, row, record)
    older = connection.execute(
        "SELECT 1 FROM agent_thread_queue WHERE thread_id=? AND operation_id IS NULL "
        "AND refusal_reason IS NULL AND removed_at IS NULL AND (created_at,queue_id) < (?,?) "
        "LIMIT 1",
        (row["thread_id"], row["created_at"], queue_id),
    ).fetchone()
    if older is not None:
        raise ValueError("An older queued message of this thread starts first")
    connection.execute(
        "UPDATE agent_thread_queue SET operation_id=? WHERE queue_id=?",
        (record.operation_id, queue_id),
    )
    return False


def _require_queued_turn(
    connection: sqlite3.Connection, row: sqlite3.Row, record: AgentTaskRecord
) -> None:
    """The turn is the member's own ordinary Work turn on the open thread, with this text and files.

    A row with comment threads leads with its text; the drain renders the threads after it.
    """
    from rcp.storage.agents import agent

    owner = agent(connection, row["thread_id"])
    message = record.request.get("message")
    same_text = (
        isinstance(message, str) and message.strip().startswith(row["message"].strip())
        if json.loads(row["picks_json"] or "{}").get("comment_thread_ids")
        else message == row["message"]
    )
    closed = connection.execute(
        "SELECT closed_at FROM agent_threads WHERE thread_id=?", (row["thread_id"],)
    ).fetchone()
    request = record.request
    if (
        owner is None
        or (closed is not None and closed[0] is not None)
        or (owner.owner_user_id is not None and owner.owner_user_id != row["user_id"])
        or record.authorized_by is None
        or record.authorized_by.user_id != row["user_id"]
        or record.project_id != (owner.project_id or owner.space_id)
        or request.get("chat_id") != row["thread_id"]
        or request.get("mode") != "work"
        or request.get("trigger", "human") != "human"
        or request.get("source") is not None
        or not same_text
        or request.get("attachment_batch_id") != row["attachment_set_id"]
    ):
        raise ValueError("Queued turn changed its member, thread or request")


def _require_handoff_turn(
    connection: sqlite3.Connection, handoff_id: str, record: AgentTaskRecord, *, wake: bool
) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM agent_handoffs WHERE handoff_id=?", (handoff_id,)
    ).fetchone()
    if row is None:
        raise ValueError("Handoff not found")
    _require_handoff_thread(connection, row, record, wake=wake)
    if wake and row["settled_at"] is None:
        raise ValueError("Handoff has not settled")
    if not wake:
        _require_handoff_delivery(row, record)
    return row


def _require_handoff_thread(
    connection: sqlite3.Connection, row: sqlite3.Row, record: AgentTaskRecord, *, wake: bool
) -> None:
    """The turn runs on the open thread it names, authorized by that thread's member."""
    column, kind = ("source_thread_id", "space") if wake else ("target_thread_id", "project")
    thread = connection.execute(
        "SELECT * FROM agent_threads WHERE thread_id=? AND closed_at IS NULL", (row[column],)
    ).fetchone()
    space_id = connection.execute(
        "SELECT space_id FROM space_identity WHERE singleton=1"
    ).fetchone()[0]
    if (
        thread is None
        or thread["kind"] != kind
        or record.request.get("mode") != "work"
        or not thread_binds_task(AgentThreadRecord.model_validate(dict(thread)), record, space_id)
    ):
        raise ValueError("Handoff turn changed its member or thread binding")


def _require_handoff_delivery(row: sqlite3.Row, record: AgentTaskRecord) -> None:
    if row["settled_at"] is not None and row["target_operation_id"] is None:
        raise ValueError("Handoff was refused")
    if (
        record.request.get("source") != "handoff"
        or record.request.get("trigger", "human") != "human"
        or record.request.get("message") != row["message"]
    ):
        raise ValueError("Handoff turn changed its request")


def migrate_agent_fast_mode(connection: sqlite3.Connection) -> None:
    if "agent_fast" not in {
        row[1] for row in connection.execute("PRAGMA table_info(agent_threads)")
    }:
        connection.execute(
            "ALTER TABLE agent_threads ADD COLUMN agent_fast INTEGER NOT NULL DEFAULT 0"
        )
    for event in ("insert", "update", "delete"):
        connection.execute(f"DROP TRIGGER IF EXISTS resource_agent_threads_agent_threads_{event}")
    install_agent_thread_version(connection, "agent_threads", "ROW.user_id")
