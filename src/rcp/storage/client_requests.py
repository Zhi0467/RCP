"""Voice request identity, recorded by the admitted task's own transaction."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from pydantic import BaseModel

from rcp.keyed_locks import KeyedLocks
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.models import AgentTaskRecord


class ClientRequestConflict(ValueError):
    """A request key already belongs to another member or admission route."""


class ClientRequestRecord(BaseModel):
    project_id: str
    user_id: str
    key: str
    route: str
    operation_id: str | None = None
    episode_id: str | None = None


class _Admission(BaseModel):
    project_id: str
    user_id: str
    key: str
    route: str
    result_kind: Literal["operation", "episode"]


# Synchronous route scope only: never attach request identity to provider requests
# or their subsequent continuations. The process owns its database (invariant 8).
_ADMISSION: ContextVar[tuple[object, _Admission] | None] = ContextVar(
    "client_request_admission", default=None
)
_LOCKS = KeyedLocks()


class ClientRequestStoreMixin(StoreMixinBase):
    def client_request(self, project_id: str, key: str) -> ClientRequestRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM client_requests WHERE project_id = ? AND key = ?",
                (project_id, key),
            ).fetchone()
        return ClientRequestRecord.model_validate(dict(row)) if row is not None else None

    @contextmanager
    def client_request_admission(
        self,
        project_id: str,
        user_id: str,
        key: str | None,
        route: str,
        *,
        result_kind: Literal["operation", "episode"] = "operation",
        any_member: bool = False,
    ) -> Iterator[ClientRequestRecord | None]:
        """`any_member` lets every member's repeat of a derived key return the first result."""
        if key is None:
            yield None
            return
        with _LOCKS(f"{self.path.resolve()}:{project_id}:{key}"):
            existing = self.client_request(project_id, key)
            if existing is not None:
                if existing.route != route or (existing.user_id != user_id and not any_member):
                    raise ClientRequestConflict("Request key belongs to another member or route.")
                yield existing
                return
            admission = _Admission(
                project_id=project_id,
                user_id=user_id,
                key=key,
                route=route,
                result_kind=result_kind,
            )
            token = _ADMISSION.set((self, admission))
            try:
                yield None
            finally:
                _ADMISSION.reset(token)

    def bind_client_request(self, operation_id: str) -> None:
        """Record the open request as answered by a turn an earlier request admitted."""
        scope = _ADMISSION.get()
        if scope is None or scope[0] is not self:
            raise RuntimeError("Binding a client request requires its admission scope.")
        admission = scope[1]
        with self.connection() as connection:
            try:
                connection.execute(
                    """INSERT INTO client_requests
                    (project_id, user_id, key, route, operation_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        admission.project_id,
                        admission.user_id,
                        admission.key,
                        admission.route,
                        operation_id,
                        self.now(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ClientRequestConflict("Request key has already been admitted.") from exc


def record_client_request(
    store: object,
    connection: sqlite3.Connection,
    task: AgentTaskRecord,
) -> None:
    """Called inside task insertion; any later admission failure rolls this back too."""
    scope = _ADMISSION.get()
    if scope is None or scope[0] is not store:
        return
    admission = scope[1]
    # The receipt belongs to the requesting member. Episode continuations retain
    # their original human authorizer, independently of who requested recovery.
    if task.project_id != admission.project_id:
        raise ClientRequestConflict("Request admission identity changed.")
    if not connection.in_transaction:
        raise RuntimeError("Client request recording requires an admission transaction.")
    episode_id = task.episode_id if admission.result_kind == "episode" else None
    if admission.result_kind == "episode" and episode_id is None:
        raise ValueError("Client request admission requires an episode.")
    # Rows are never pruned: a resumed transcript renews its own retention, so no
    # fixed window outlives every receipt that can resend its key.
    try:
        connection.execute(
            """INSERT INTO client_requests
            (project_id, user_id, key, route, operation_id, episode_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                admission.project_id,
                admission.user_id,
                admission.key,
                admission.route,
                task.operation_id if episode_id is None else None,
                episode_id,
                task.created_at,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise ClientRequestConflict("Request key has already been admitted.") from exc


def migrate_client_requests(connection: sqlite3.Connection) -> None:
    connection.execute(
        """CREATE TABLE IF NOT EXISTS client_requests (
            project_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            key TEXT NOT NULL,
            route TEXT NOT NULL,
            operation_id TEXT REFERENCES graph_runs(operation_id) ON DELETE CASCADE,
            episode_id TEXT REFERENCES episodes(episode_id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            PRIMARY KEY (project_id, user_id, key),
            UNIQUE (project_id, key),
            CHECK ((operation_id IS NOT NULL) != (episode_id IS NOT NULL))
        )"""
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS client_requests_created ON client_requests(created_at)"
    )
