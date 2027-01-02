"""Durable provider authentication, selection clocks, and member preferences."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Literal
from uuid import uuid4

from rcp.limits import PROVIDER_LOGIN_DETAIL_MAX_CHARS, PROVIDER_LOGIN_LIMIT_HINT_SECONDS
from rcp.machine_cards import LoginKey
from rcp.providers.usage_limits import LimitReading, LimitWindow
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.models import (
    MACHINE_LOGIN_ID,
    ProviderLoginAssignmentRecord,
    ProviderLoginSetting,
    ProviderLoginSettingRecord,
    ProviderLoginStateRecord,
    ProviderReadinessSnapshotRecord,
)

RESTORED_LOGIN_DETAIL = (
    "This account was restored from an archive. Verify the sign-in on this machine."
)
_KEY_WHERE = "provider = ? AND machine_id = ? AND login_id = ?"


def migrate_per_member_provider_logins(connection: sqlite3.Connection) -> None:
    """Upgrade the old writer's machine rows without preserving readiness cache."""
    from rcp.providers import PROVIDER_IDS
    from rcp.storage.resource_deadlines import install_provider_readiness_deadline
    from rcp.storage.resource_versions import install_provider_login_versions

    columns = {row[1] for row in connection.execute("PRAGMA table_info(provider_login_states)")}
    if "login_id" not in columns:
        connection.execute("ALTER TABLE provider_login_states RENAME TO provider_login_states_old")
        connection.execute("""CREATE TABLE provider_login_states (
            provider TEXT NOT NULL, host TEXT NOT NULL, login_id TEXT NOT NULL DEFAULT '',
            member_id TEXT, added_by TEXT, added_at TEXT, draining_since TEXT, removed_at TEXT,
            state TEXT NOT NULL CHECK(state IN ('signed_in', 'signed_out')),
            generation INTEGER NOT NULL, detail TEXT, source TEXT,
            changed_at TEXT NOT NULL, changed_by TEXT,
            PRIMARY KEY(provider, host, login_id))""")
        connection.execute("""INSERT INTO provider_login_states
            (provider, host, state, generation, detail, source, changed_at, changed_by)
            SELECT provider, host, state, generation, detail, source, changed_at, changed_by
            FROM provider_login_states_old""")
        connection.execute("DROP TABLE provider_login_states_old")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS provider_login_states_member
        ON provider_login_states(provider, host, member_id) WHERE member_id IS NOT NULL AND removed_at IS NULL""")
    connection.execute("""CREATE TABLE IF NOT EXISTS provider_login_assignments (
        provider TEXT NOT NULL, host TEXT NOT NULL, login_id TEXT NOT NULL,
        last_assigned_at TEXT, limited_at TEXT, PRIMARY KEY(provider, host, login_id))""")
    connection.execute("DROP TABLE IF EXISTS provider_readiness_snapshots")
    connection.execute("""CREATE TABLE provider_readiness_snapshots (
        provider TEXT NOT NULL, host TEXT NOT NULL, login_id TEXT NOT NULL DEFAULT '',
        binary TEXT NOT NULL, version TEXT NOT NULL, readiness_json TEXT NOT NULL,
        probed_at TEXT NOT NULL, PRIMARY KEY(provider, host, login_id, binary))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS provider_login_settings (
        user_id TEXT NOT NULL, provider TEXT NOT NULL, host TEXT NOT NULL,
        setting TEXT NOT NULL CHECK(setting IN ('own','own_then_shared','shared_then_own','shared')),
        changed_at TEXT NOT NULL, PRIMARY KEY(user_id, provider, host))""")
    task_columns = {row[1] for row in connection.execute("PRAGMA table_info(graph_runs)")}
    if "login_id" not in task_columns:
        connection.execute("ALTER TABLE graph_runs ADD COLUMN login_id TEXT")
    connection.execute("UPDATE graph_runs SET login_id = '' WHERE login_id IS NULL")
    for provider in PROVIDER_IDS:
        connection.execute(
            """INSERT OR IGNORE INTO provider_login_settings
            SELECT user_id, ?, '*', 'own_then_shared', strftime('%Y-%m-%dT%H:%M:%fZ','now')
            FROM space_users WHERE identity_kind = 'team_member' AND removal_started_at IS NULL""",
            (provider,),
        )
    for table in (
        "provider_login_states",
        "provider_readiness_snapshots",
        "provider_login_settings",
    ):
        for event in ("insert", "update", "delete"):
            connection.execute(f"DROP TRIGGER IF EXISTS resource_{table}_{event}")
    install_provider_login_versions(connection)
    for event in ("insert", "update", "delete"):
        connection.execute(
            f"DROP TRIGGER IF EXISTS resource_deadline_provider_readiness_snapshots_settings_{event}"
        )
    connection.execute(
        "DELETE FROM resource_deadlines WHERE owner LIKE 'provider_readiness_snapshots:%'"
    )
    install_provider_readiness_deadline(connection)


def migrate_provider_limit_readings(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS provider_limit_readings (
        provider TEXT NOT NULL, machine_id TEXT NOT NULL, login_id TEXT NOT NULL,
        windows_json TEXT NOT NULL, observed_at TEXT NOT NULL,
        PRIMARY KEY(provider, machine_id, login_id))""")


class ProviderLoginStoreMixin(StoreMixinBase):
    limit_readings: dict[LoginKey, LimitReading] | None

    def _limit_readings(self) -> dict[LoginKey, LimitReading]:
        if self.limit_readings is None:
            with self.connection() as connection:
                rows = connection.execute(
                    "SELECT provider, machine_id, login_id, windows_json, observed_at "
                    "FROM provider_limit_readings"
                ).fetchall()
            self.limit_readings = {
                LoginKey(row[0], row[1], row[2]): LimitReading(
                    windows=json.loads(row[3]), observed_at=row[4]
                )
                for row in rows
            }
        return self.limit_readings

    def record_provider_limit_reading(self, key: LoginKey, windows: list[LimitWindow]) -> None:
        reading = LimitReading(windows=windows, observed_at=self.now())
        windows_json = json.dumps(reading.model_dump(mode="json")["windows"])
        with self.connection() as connection:
            connection.execute(
                """INSERT INTO provider_limit_readings VALUES(?,?,?,?,?)
                ON CONFLICT(provider,machine_id,login_id) DO UPDATE SET
                windows_json=excluded.windows_json, observed_at=excluded.observed_at""",
                (*key, windows_json, reading.observed_at),
            )
        self._limit_readings()[key] = reading

    def provider_limit_reading(self, key: LoginKey) -> LimitReading | None:
        return self._limit_readings().get(key)

    @contextmanager
    def _login_connection(
        self, connection: sqlite3.Connection | None
    ) -> Iterator[sqlite3.Connection]:
        if connection is not None:
            yield connection
        else:
            with self.connection() as opened:
                yield opened

    def provider_login_state(
        self, key: LoginKey, *, connection: sqlite3.Connection | None = None
    ) -> ProviderLoginStateRecord:
        with self._login_connection(connection) as db:
            row = db.execute(
                f"SELECT * FROM provider_login_states WHERE {_KEY_WHERE}", key
            ).fetchone()
        if row:
            return ProviderLoginStateRecord(**dict(row))
        if key.login_id != MACHINE_LOGIN_ID:
            raise ValueError("Unknown provider login.")
        return ProviderLoginStateRecord(
            provider=key.provider,
            machine_id=key.machine_id,
            login_id=key.login_id,
        )

    def queued_agent_task_ids(self, project_id: str) -> list[str]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT operation_id FROM graph_runs WHERE project_id = ? AND status = 'queued' ORDER BY created_at, operation_id",
                (project_id,),
            ).fetchall()
        return [str(row["operation_id"]) for row in rows]

    def provider_login_states(self) -> list[ProviderLoginStateRecord]:
        """Every kept login of a supported provider; a retired provider's rows stay stored."""
        from rcp.providers import PROVIDERS

        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM provider_login_states WHERE removed_at IS NULL ORDER BY provider, machine_id, login_id"
            ).fetchall()
        return [
            ProviderLoginStateRecord(**dict(row)) for row in rows if row["provider"] in PROVIDERS
        ]

    def provider_logins(
        self, provider: str, machine_id: str, *, connection: sqlite3.Connection | None = None
    ) -> list[ProviderLoginStateRecord]:
        with self._login_connection(connection) as db:
            rows = db.execute(
                "SELECT * FROM provider_login_states WHERE provider=? AND machine_id=? AND removed_at IS NULL ORDER BY login_id",
                (provider, machine_id),
            ).fetchall()
        result = [ProviderLoginStateRecord(**dict(row)) for row in rows]
        if not any(row.login_id == MACHINE_LOGIN_ID for row in result):
            result.insert(0, ProviderLoginStateRecord(provider=provider, machine_id=machine_id))
        return result

    def add_provider_login(
        self, provider: str, machine_id: str, *, member_id: str | None = None, added_by: str
    ) -> ProviderLoginStateRecord:
        from rcp.providers import profile_for

        if not profile_for(provider).authentication.manages_login:
            raise ValueError(f"{profile_for(provider).label} only supports the machine sign-in.")
        record = ProviderLoginStateRecord(
            provider=provider,
            machine_id=machine_id,
            login_id=str(uuid4()),
            member_id=member_id,
            added_by=added_by,
            added_at=self.now(),
            state="signed_out",
            changed_at=self.now(),
        )
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                member_id is not None
                and connection.execute(
                    "SELECT 1 FROM provider_login_states WHERE provider=? AND machine_id=? AND member_id=? AND removed_at IS NULL",
                    (provider, machine_id, member_id),
                ).fetchone()
            ):
                raise ValueError(
                    "This member already has an own login for this provider and machine."
                )
            self._write_provider_login_state(connection, record)
        return record

    def mark_provider_login_failed(
        self,
        key: LoginKey,
        *,
        generation: int,
        detail: str,
        source: Literal["turn", "report", "probe"],
    ) -> ProviderLoginStateRecord:
        if source not in {"turn", "report", "probe"}:
            raise ValueError("unknown provider login failure source")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = self.provider_login_state(key, connection=connection)
            if generation < current.generation or current.removed_at:
                return current
            record = current.model_copy(
                update={
                    "state": "signed_out",
                    "detail": " ".join(detail.split())[:PROVIDER_LOGIN_DETAIL_MAX_CHARS],
                    "source": source,
                    "changed_at": self.now(),
                    "changed_by": None,
                }
            )
            self._write_provider_login_state(connection, record)
            connection.execute(f"DELETE FROM provider_readiness_snapshots WHERE {_KEY_WHERE}", key)
        return record

    def mark_provider_login_verified(
        self, key: LoginKey, *, member_id: str, detail: str, signed_in: bool = False
    ) -> ProviderLoginStateRecord:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = self.provider_login_state(key, connection=connection)
            if current.removed_at:
                raise ValueError("A removed provider login cannot be verified.")
            record = current.model_copy(
                update={
                    "state": "signed_in",
                    "generation": current.generation + 1,
                    "detail": " ".join(detail.split())[:PROVIDER_LOGIN_DETAIL_MAX_CHARS],
                    "source": "verify",
                    "changed_at": self.now(),
                    "changed_by": member_id,
                    "signed_in_by": member_id if signed_in else current.signed_in_by,
                }
            )
            self._write_provider_login_state(connection, record)
            connection.execute(
                f"UPDATE provider_login_assignments SET limited_at=NULL, limit_resets_at=NULL WHERE {_KEY_WHERE}",
                key,
            )
        return record

    def mark_provider_login_signed_out(
        self,
        key: LoginKey,
        *,
        member_id: str | None,
        source: Literal["sign_out", "restore"],
        detail: str,
    ) -> ProviderLoginStateRecord:
        if source not in {"sign_out", "restore"}:
            raise ValueError("unknown provider sign-out source")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = self.provider_login_state(key, connection=connection)
            if current.removed_at:
                # Already fenced; its detail may be the pending-cleanup marker.
                return current
            record = current.model_copy(
                update={
                    "state": "signed_out",
                    "generation": current.generation + 1,
                    "detail": " ".join(detail.split())[:PROVIDER_LOGIN_DETAIL_MAX_CHARS],
                    "source": source,
                    "changed_at": self.now(),
                    "changed_by": member_id,
                    "signed_in_by": None,
                }
            )
            self._write_provider_login_state(connection, record)
        return record

    def set_provider_login_draining(self, key: LoginKey) -> ProviderLoginStateRecord:
        if not key.login_id:
            raise ValueError("The machine sign-in cannot be removed.")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = self.provider_login_state(key, connection=connection)
            if current.removed_at:
                raise ValueError("Provider login has already been removed.")
            record = current.model_copy(
                update={"draining_since": current.draining_since or self.now()}
            )
            self._write_provider_login_state(connection, record)
        return record

    def finish_provider_login_removal(
        self, key: LoginKey, *, member_id: str | None = None
    ) -> ProviderLoginStateRecord:
        if not key.login_id:
            raise ValueError("The machine sign-in cannot be removed.")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = self.provider_login_state(key, connection=connection)
            if current.removed_at:
                return current
            record = current.model_copy(
                update={
                    "state": "signed_out",
                    "generation": current.generation + 1,
                    "removed_at": self.now(),
                    "changed_at": self.now(),
                    "changed_by": member_id,
                    "source": "sign_out",
                }
            )
            self._write_provider_login_state(connection, record)
            connection.execute(f"DELETE FROM provider_readiness_snapshots WHERE {_KEY_WHERE}", key)
        return record

    def provider_readiness_snapshot(
        self, key: LoginKey, binary: str
    ) -> ProviderReadinessSnapshotRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                f"SELECT * FROM provider_readiness_snapshots WHERE {_KEY_WHERE} AND binary=?",
                (*key, binary),
            ).fetchone()
        return ProviderReadinessSnapshotRecord(**dict(row)) if row else None

    def save_provider_readiness_snapshot(
        self, key: LoginKey, record: ProviderReadinessSnapshotRecord
    ) -> None:
        with self.connection() as connection:
            connection.execute(
                """INSERT INTO provider_readiness_snapshots
                (provider,machine_id,login_id,binary,version,readiness_json,probed_at) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(provider,machine_id,login_id,binary) DO UPDATE SET version=excluded.version,
                readiness_json=excluded.readiness_json,probed_at=excluded.probed_at""",
                (*key, record.binary, record.version, record.readiness_json, record.probed_at),
            )

    def detach_provider_logins_for_restore(
        self, connection: sqlite3.Connection, *, now: str
    ) -> None:
        rows = connection.execute(
            "SELECT * FROM provider_login_states WHERE state='signed_in'"
        ).fetchall()
        for row in rows:
            current = ProviderLoginStateRecord(**dict(row))
            self._write_provider_login_state(
                connection,
                current.model_copy(
                    update={
                        "state": "signed_out",
                        "generation": current.generation + 1,
                        "detail": RESTORED_LOGIN_DETAIL,
                        "source": "restore",
                        "changed_at": now,
                        "changed_by": None,
                    }
                ),
            )
        connection.execute("DELETE FROM provider_readiness_snapshots")

    def delete_provider_readiness_snapshots(self, key: LoginKey) -> int:
        with self.connection() as connection:
            cursor = connection.execute(
                f"DELETE FROM provider_readiness_snapshots WHERE {_KEY_WHERE}", key
            )
        return cursor.rowcount

    def forget_provider_readiness_snapshots(self, provider: str, machine_id: str) -> None:
        with self.connection() as connection:
            connection.execute(
                "DELETE FROM provider_readiness_snapshots WHERE provider=? AND machine_id=?",
                (provider, machine_id),
            )

    def provider_login_setting(
        self,
        user_id: str,
        provider: str,
        machine_id: str,
        *,
        connection: sqlite3.Connection | None = None,
    ) -> ProviderLoginSettingRecord:
        with self._login_connection(connection) as db:
            row = db.execute(
                "SELECT * FROM provider_login_settings WHERE user_id=? AND provider=? AND machine_id IN (?, '*') ORDER BY CASE WHEN machine_id=? THEN 0 ELSE 1 END LIMIT 1",
                (user_id, provider, machine_id, machine_id),
            ).fetchone()
            if row:
                return ProviderLoginSettingRecord(**dict(row))
            kind = db.execute("SELECT space_kind FROM space_identity WHERE singleton=1").fetchone()[
                0
            ]
        return ProviderLoginSettingRecord(
            user_id=user_id,
            provider=provider,
            machine_id=machine_id,
            setting="own_then_shared" if kind == "team" else "shared_then_own",
        )

    def set_provider_login_setting(
        self, user_id: str, provider: str, machine_id: str, setting: ProviderLoginSetting
    ) -> ProviderLoginSettingRecord:
        if machine_id == "*":
            raise ValueError("Only the migration may write fallback settings.")
        record = ProviderLoginSettingRecord(
            user_id=user_id,
            provider=provider,
            machine_id=machine_id,
            setting=setting,
            changed_at=self.now(),
        )
        with self.connection() as connection:
            connection.execute(
                """INSERT INTO provider_login_settings VALUES(?,?,?,?,?)
                ON CONFLICT(user_id,provider,machine_id) DO UPDATE SET setting=excluded.setting,changed_at=excluded.changed_at""",
                tuple(record.model_dump().values()),
            )
        return record

    def provider_login_assignment(
        self, key: LoginKey, *, connection: sqlite3.Connection | None = None
    ) -> ProviderLoginAssignmentRecord:
        with self._login_connection(connection) as db:
            row = db.execute(
                f"SELECT * FROM provider_login_assignments WHERE {_KEY_WHERE}", key
            ).fetchone()
        return (
            ProviderLoginAssignmentRecord(**dict(row))
            if row
            else ProviderLoginAssignmentRecord(
                provider=key.provider, machine_id=key.machine_id, login_id=key.login_id
            )
        )

    def provider_login_limit_estimated(self, key: LoginKey, resets_at: str | None) -> bool:
        with self.connection() as connection:
            receipt = connection.execute(
                "SELECT json_extract(receipt.payload_json, '$.estimated') "
                "FROM graph_run_receipts receipt JOIN graph_runs task "
                "ON task.operation_id=receipt.operation_id "
                "WHERE receipt.category='provider_terminal_error' "
                "AND json_extract(receipt.payload_json, '$.classification')='session_limit' "
                "AND json_extract(receipt.payload_json, '$.resets_at')=? "
                "AND json_extract(task.request_json, '$.provider')=? "
                "AND COALESCE(task.stage_machine_id, '')=? AND task.login_id=? "
                "ORDER BY receipt.receipt_id DESC LIMIT 1",
                (resets_at, *key),
            ).fetchone()
        return receipt is None or receipt[0] != 0

    def provider_login_limited(
        self,
        key: LoginKey,
        *,
        now: str | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        return self.provider_login_limit_lapses_in(key, connection=connection, now=now) > 0

    def provider_login_limit_lapses_in(
        self,
        key: LoginKey,
        *,
        now: str | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> float:
        """Seconds until this login's limit mark lapses; 0 when it has none or it lapsed."""
        assignment = self.provider_login_assignment(key, connection=connection)
        if assignment.limited_at is None:
            return 0.0
        current = datetime.fromisoformat(now or self.now())
        if assignment.limit_resets_at is not None:
            return max(
                0.0, (datetime.fromisoformat(assignment.limit_resets_at) - current).total_seconds()
            )
        elapsed = current - datetime.fromisoformat(assignment.limited_at)
        return max(0.0, PROVIDER_LOGIN_LIMIT_HINT_SECONDS - elapsed.total_seconds())

    def set_provider_login_limit(
        self,
        key: LoginKey,
        *,
        provider_started_at: str,
        limited: bool,
        resets_at: str | None = None,
    ) -> bool:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = self.provider_login_assignment(key, connection=connection)
            if current.limited_at is not None and datetime.fromisoformat(
                provider_started_at
            ) <= datetime.fromisoformat(current.limited_at):
                return False
            connection.execute(
                """INSERT INTO provider_login_assignments(provider,machine_id,login_id,limited_at,limit_resets_at) VALUES(?,?,?,?,?)
                ON CONFLICT(provider,machine_id,login_id) DO UPDATE SET limited_at=excluded.limited_at,limit_resets_at=excluded.limit_resets_at""",
                (*key, self.now() if limited else None, resets_at if limited else None),
            )
        return True

    def record_provider_login_refusal(self, operation_id: str, key: LoginKey) -> None:
        """Retain the concrete refused binding without advancing the assignment clock."""
        with self.connection() as connection:
            cursor = connection.execute(
                "UPDATE graph_runs SET login_id=? WHERE operation_id=?",
                (key.login_id, operation_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Unknown agent task.")

    def assign_provider_login(
        self, operation_id: str, select: Callable[[sqlite3.Connection], LoginKey | None]
    ) -> LoginKey | None:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            key = select(connection)
            if key is None:
                return None
            cursor = connection.execute(
                "UPDATE graph_runs SET login_id=? WHERE operation_id=?",
                (key.login_id, operation_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Unknown agent task.")
            if (
                key.login_id == MACHINE_LOGIN_ID
                and not connection.execute(
                    f"SELECT 1 FROM provider_login_states WHERE {_KEY_WHERE}", key
                ).fetchone()
            ):
                self._write_provider_login_state(
                    connection, self.provider_login_state(key, connection=connection)
                )
            connection.execute(
                """INSERT INTO provider_login_assignments(provider,machine_id,login_id,last_assigned_at) VALUES(?,?,?,?)
                ON CONFLICT(provider,machine_id,login_id) DO UPDATE SET last_assigned_at=excluded.last_assigned_at""",
                (*key, self.now()),
            )
        return key

    @staticmethod
    def _write_provider_login_state(
        connection: sqlite3.Connection, record: ProviderLoginStateRecord
    ) -> None:
        fields = record.model_dump()
        columns = ", ".join(fields)
        updates = ", ".join(
            f"{name}=excluded.{name}"
            for name in fields
            if name not in {"provider", "machine_id", "login_id"}
        )
        connection.execute(
            f"INSERT INTO provider_login_states ({columns}) VALUES ({', '.join('?' for _ in fields)}) ON CONFLICT(provider,machine_id,login_id) DO UPDATE SET {updates}",
            tuple(fields.values()),
        )
