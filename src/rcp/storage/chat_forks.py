"""Immutable origins for human-created conversations that fork a native session."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rcp.core.transition_models import GraphTargetRef
from rcp.storage.agents import ensure_agent
from rcp.storage.chat_names import initialize_chat_name
from rcp.storage.mixin_base import StoreMixinBase

if TYPE_CHECKING:
    from rcp.storage import AppStore


class ChatForkOrigin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_chat_id: str
    source_operation_id: str
    source_graph_target: GraphTargetRef
    source_title: str
    provider: str
    model: str | None
    reasoning: str | None
    fast: bool = False
    run_on: str


_RETIRED_RECORD_FIELDS = frozenset({"native_session_id", "source_cwd", "source_host", "runtime_id"})


class ChatForkRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    chat_id: str
    graph_target: GraphTargetRef
    kind: Literal["node_chat", "project_chat", "space_chat"]
    node_id: str | None
    created_at: str
    origin: ChatForkOrigin
    # Restore detaches the fork intent; the origin stays for the origin link.
    detached: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="before")
    @classmethod
    def drop_retired_session_fields(cls, value: Any) -> Any:
        # Pre-release rows also pinned the source session; the launch now reads it live.
        if not isinstance(value, dict):
            return value
        return {key: item for key, item in value.items() if key not in _RETIRED_RECORD_FIELDS}


class ChatForkRefused(ValueError):
    """A forking turn's source moved or lost its session; the code is the refusal."""


# The source turn's launch profile a fork's first turn keeps.
FORK_PROFILE_FIELDS = ("provider", "model", "reasoning", "fast", "run_on")


def migrate_chat_forks(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS chat_forks (project_id TEXT NOT NULL, chat_id TEXT NOT NULL, "
        "record_json TEXT NOT NULL, PRIMARY KEY (project_id, chat_id))"
    )


class ChatForkStoreMixin(StoreMixinBase):
    @staticmethod
    def _latest_session_turn_id(
        connection: sqlite3.Connection, project_id: str, native_session_id: str
    ) -> str | None:
        row = connection.execute(
            "SELECT operation_id FROM graph_runs WHERE project_id = ? "
            "AND native_session_id = ? "
            "AND COALESCE(json_extract(request_json, '$.artifact_edit.origin_bound'), 0) = 0 "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (project_id, native_session_id),
        ).fetchone()
        return row[0] if row else None

    def chat_session_last_operation_ids(
        self, project_id: str, native_session_ids: list[str]
    ) -> set[str]:
        with self.connection() as connection:
            return {
                row[0]
                for row in connection.execute(
                    "SELECT operation_id FROM (SELECT operation_id, ROW_NUMBER() OVER "
                    "(PARTITION BY native_session_id ORDER BY created_at DESC, rowid DESC) AS rank "
                    "FROM graph_runs WHERE project_id = ? AND native_session_id IN "
                    "(SELECT value FROM json_each(?)) AND COALESCE("
                    "json_extract(request_json, '$.artifact_edit.origin_bound'), 0) = 0) "
                    "WHERE rank = 1",
                    (project_id, json.dumps(native_session_ids)),
                )
            }

    def _chat_fork_source(
        self,
        connection: sqlite3.Connection,
        project_id: str,
        source_chat_id: str,
        operation_id: str,
    ) -> sqlite3.Row:
        row = cast("AppStore", self)._usable_chat_fork_source(connection, operation_id)
        if (
            row["project_id"] != project_id
            or json.loads(row["request_json"]).get("chat_id") != source_chat_id
        ):
            raise ValueError("The pinned turn does not belong to the source chat.")
        if (
            not row["native_cut_point"]
            and self._latest_session_turn_id(connection, project_id, row["native_session_id"])
            != operation_id
        ):
            raise ChatForkRefused("chat_fork_source_moved")
        return row

    def _chat_fork_record(
        self, connection: sqlite3.Connection, project_id: str, chat_id: str
    ) -> ChatForkRecord | None:
        row = connection.execute(
            "SELECT record_json FROM chat_forks WHERE project_id = ? AND chat_id = ?",
            (project_id, chat_id),
        ).fetchone()
        return None if row is None else ChatForkRecord.model_validate_json(row[0])

    def _chat_fork_refusal(
        self, connection: sqlite3.Connection, fork: ChatForkRecord, carried: dict[str, object]
    ) -> str | None:
        """Why a later attempt may not fork the source its first message recorded.

        A recorded cut tolerates later turns. Without one, a later turn in
        the same session refuses the fork. An unavailable session always refuses.
        """

        operation_id = carried.get("fork_source_operation_id")
        if not isinstance(operation_id, str):
            return "chat_fork_source_unavailable"
        try:
            self._chat_fork_source(
                connection, fork.project_id, fork.origin.source_chat_id, operation_id
            )
        except ChatForkRefused as exc:
            return (
                "chat_fork_source_moved"
                if str(exc) == "chat_fork_source_moved"
                else "chat_fork_source_unavailable"
            )
        except ValueError:
            return "chat_fork_source_unavailable"
        return None

    def chat_fork_launch_refusal(self, operation_id: str) -> str | None:
        """Recheck a forking turn's source right before its provider starts.

        Admission recorded the source position, but a queued or slow-starting turn
        would otherwise fork whatever the source holds by then.
        """
        record = cast("AppStore", self).agent_task(operation_id)
        if record is None:
            return None
        with self.connection() as connection:
            return self._carried_chat_fork_refusal(connection, record.project_id, record.request)

    def _carried_chat_fork_refusal(
        self, connection: sqlite3.Connection, project_id: str, request: dict[str, object]
    ) -> str | None:
        """The refusal for a turn that carries its chat's fork, or None."""
        chat_id = request.get("chat_id")
        if not isinstance(chat_id, str):
            return None
        fork = self._chat_fork_record(connection, project_id, chat_id)
        if fork is None or fork.detached:
            return None
        return self._chat_fork_refusal(connection, fork, request)

    @staticmethod
    def detach_chat_forks_for_restore(connection: sqlite3.Connection) -> None:
        """A restored branched chat that has not forked yet starts a fresh session."""
        connection.execute(
            "UPDATE chat_forks SET record_json = json_set(record_json, '$.detached', json('true'))"
        )

    def _pending_chat_fork(
        self, connection: sqlite3.Connection, project_id: str, chat_id: str
    ) -> tuple[ChatForkRecord, sqlite3.Row] | None:
        """A branched chat's origin and the source turn its first turn forks.

        The pinned turn supplies the session and its immutable cut point.
        """
        fork = self._chat_fork_record(connection, project_id, chat_id)
        if fork is None or fork.detached:
            return None
        return fork, self._chat_fork_source(
            connection, project_id, fork.origin.source_chat_id, fork.origin.source_operation_id
        )

    def pending_chat_fork_profile(self, project_id: str, chat_id: str) -> dict[str, object] | None:
        """The launch profile and scope a branched chat's first turn must use."""
        with self.connection() as connection:
            if connection.execute(
                "SELECT 1 FROM graph_runs WHERE project_id = ? "
                "AND json_extract(request_json, '$.chat_id') = ? LIMIT 1",
                (project_id, chat_id),
            ).fetchone():
                return None
            pending = self._pending_chat_fork(connection, project_id, chat_id)
        if pending is None:
            return None
        fork, _source = pending
        request = fork.origin.model_dump()
        return {
            **{field: request.get(field) for field in FORK_PROFILE_FIELDS},
            "node_id": fork.node_id,
            "chat_scope": "node" if fork.kind == "node_chat" else "project",
        }

    def chat_scope(
        self, project_id: str, chat_id: str
    ) -> tuple[Literal["node", "project"], str | None] | None:
        """The scope and node a chat's ordinary turns keep, or None before its first turn.

        A node chat stays on its node: a turn once mislabelled a project turn does
        not move it, and a branched chat keeps the scope its pending fork names. An
        episode turn's node is the episode's, not the chat's.
        """
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT json_extract(request_json, '$.chat_scope'),
                       json_extract(request_json, '$.node_id') FROM graph_runs
                WHERE project_id = ? AND json_extract(request_json, '$.chat_id') = ?
                  AND episode_id IS NULL
                  AND json_extract(request_json, '$.chat_scope') IN ('node', 'project')
                ORDER BY json_extract(request_json, '$.chat_scope') = 'node' DESC,
                         created_at DESC LIMIT 1
                """,
                (project_id, chat_id),
            ).fetchone()
        if row is not None:
            return ("node", str(row[1])) if row[0] == "node" else ("project", None)
        fork = self.pending_chat_fork_profile(project_id, chat_id)
        if fork is None:
            return None
        node_id = fork["node_id"]
        scope = "node" if fork["chat_scope"] == "node" else "project"
        return scope, str(node_id) if node_id else None

    def create_chat_fork(
        self,
        project_id: str,
        source_chat_id: str,
        operation_id: str,
        request_id: str,
        *,
        target_node_ids: set[str] | None = None,
    ) -> ChatForkRecord:
        """Capture a pinned settled turn without launching or changing its session.

        The request id names the new chat, so a replayed request returns that chat.
        """
        chat_id = str(uuid.uuid5(uuid.UUID(source_chat_id), request_id))
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            replay = connection.execute(
                "SELECT record_json FROM chat_forks WHERE project_id = ? AND chat_id = ?",
                (project_id, chat_id),
            ).fetchone()
            if replay is not None:
                record = ChatForkRecord.model_validate_json(replay[0])
                if record.origin.source_operation_id != operation_id:
                    raise ChatForkRefused("chat_branch_request_reused")
                return record
            try:
                source = self._chat_fork_source(
                    connection, project_id, source_chat_id, operation_id
                )
            except ValueError as exc:
                if str(exc) == "chat_session_expired":
                    raise
                raise ChatForkRefused("chat_turn_not_branchable") from exc
            request = json.loads(source["request_json"])
            source_target = GraphTargetRef.model_validate_json(source["graph_target_json"])
            graph_target = source_target
            if graph_target.kind == "branch":
                branch = connection.execute(
                    "SELECT archived FROM graph_branches WHERE project_id = ? AND branch_id = ?",
                    (project_id, graph_target.branch_id),
                ).fetchone()
                if branch is None or branch["archived"]:
                    raise ValueError("Choose an existing, non-archived graph branch.")
            title_row = connection.execute(
                "SELECT title FROM chat_display WHERE project_id = ? AND chat_id = ?",
                (project_id, source_chat_id),
            ).fetchone()
            title = title_row[0] if title_row and title_row[0] else "Chat"
            node_id = request.get("node_id")
            kind = source["kind"]
            if (
                node_id is not None
                and target_node_ids is not None
                and node_id not in target_node_ids
            ):
                kind, node_id = "project_chat", None
            record = ChatForkRecord(
                project_id=project_id,
                chat_id=chat_id,
                graph_target=graph_target,
                kind=kind,
                node_id=node_id,
                created_at=self.now(),
                origin=ChatForkOrigin(
                    source_chat_id=source_chat_id,
                    source_operation_id=source["operation_id"],
                    source_graph_target=source_target,
                    source_title=title,
                    provider=request["provider"],
                    model=request.get("model"),
                    reasoning=request.get("reasoning"),
                    fast=request.get("fast", False),
                    run_on=request["run_on"],
                ),
            )
            connection.execute(
                "INSERT INTO chat_forks VALUES (?, ?, ?)",
                (project_id, record.chat_id, record.model_dump_json()),
            )
            owner = connection.execute(
                "SELECT user_id, kind, project_id FROM agent_threads WHERE thread_id=?",
                (source_chat_id,),
            ).fetchone()
            if owner is not None:
                connection.execute(
                    "INSERT INTO agent_threads(thread_id,user_id,kind,project_id,created_at,"
                    "is_default,agent_provider,agent_model,agent_reasoning,agent_fast,agent_run_on) "
                    "VALUES(?,?,?,?,?,0,?,?,?,?,?)",
                    (
                        record.chat_id,
                        owner["user_id"],
                        owner["kind"],
                        owner["project_id"],
                        record.created_at,
                        *(getattr(record.origin, field) for field in FORK_PROFILE_FIELDS),
                    ),
                )
            ensure_agent(
                connection,
                record.chat_id,
                project_id=owner["project_id"] if owner is not None else project_id,
                owner_user_id=owner[0] if owner is not None else None,
                created_at=record.created_at,
            )
            message = request.get("message") if request.get("trigger", "human") == "human" else None
            initialize_chat_name(connection, project_id, record.chat_id, str(message or title))
        return record
