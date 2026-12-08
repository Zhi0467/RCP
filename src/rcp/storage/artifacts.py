from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, cast

from rcp.artifacts import html_document_title
from rcp.core.models import AuthorizedHuman
from rcp.limits import ARTIFACT_MAX_VERSION_BYTES, ARTIFACT_RECENT_VERSIONS
from rcp.live_artifacts import ResolvedLiveVersion
from rcp.server_ops._local_primitives import fsync_directory
from rcp.storage.artifact_imports import ArtifactImportStoreMixin
from rcp.storage.artifact_models import (
    Artifact,
    ArtifactFile,
    ArtifactOperationConflict,
    ArtifactVersion,
    ArtifactVersionConflict,
    artifact_version_files,
)
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.models import ACTIVE_AGENT_TASK_STATUSES

if TYPE_CHECKING:
    from rcp.storage import AppStore

_EDIT_RETENTION_STATUSES = (*sorted(ACTIVE_AGENT_TASK_STATUSES), "paused", "interrupted")
# The artifact a turn comments on: its context, or the edit of an older answer turn.
_COMMENTED_ARTIFACT_SQL = (
    "COALESCE(json_extract({row}.request_json, '$.artifact_context.artifact_id'), "
    "json_extract({row}.request_json, '$.artifact_edit.artifact_id'))"
)

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_CAPTURE_GUARDS: dict[str, _CaptureGuard] = {}


def migrate_saved_episode_reports(connection: sqlite3.Connection) -> None:
    """Reports outside an Auto-research chain were saved as they ended; they stay saved."""
    connection.execute(
        """UPDATE artifacts SET metadata=json_set(
               metadata,'$.kept_at',json_extract(metadata,'$.created_at'))
           WHERE json_extract(metadata,'$.supplier')='episode_ending'
             AND json_extract(metadata,'$.kept_at') IS NULL
             AND COALESCE(json_extract(metadata,'$.episode_id'),'') NOT IN (
                 SELECT child_episode_id FROM auto_research_child_experiments)"""
    )


class ArtifactByteLimitError(ValueError):
    """The retained artifact versions cannot fit within their storage byte cap."""


class ArtifactDeleteRefused(ValueError):
    """Another lifecycle still depends on the artifact's bytes."""


class ArtifactDeleted(ValueError):
    """A member deleted this identity; nothing may recreate it."""


class ArtifactDeletionHolds(NamedTuple):
    """Artifacts in use, and episodes whose report is still publishing."""

    artifact_ids: frozenset[str]
    publishing_episode_ids: frozenset[str]


class _CaptureGuard:
    """Allow overlapping captures; exclude deletion until every capture exits."""

    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.captures = 0

    @contextmanager
    def capture(self) -> Iterator[None]:
        with self.condition:
            self.captures += 1
        try:
            yield
        finally:
            with self.condition:
                self.captures -= 1
                self.condition.notify_all()

    @contextmanager
    def deletion(self, *, wait: bool) -> Iterator[bool]:
        """Yield whether no capture runs; with `wait`, block until none does."""
        with self.condition:
            if wait:
                self.condition.wait_for(lambda: self.captures == 0)
            yield self.captures == 0


def _capture_guard(root: Path) -> _CaptureGuard:
    with _LOCKS_GUARD:
        return _CAPTURE_GUARDS.setdefault(str(root.resolve()), _CaptureGuard())


def _lock(root: Path, artifact_id: str) -> threading.RLock:
    key = str(root.resolve()) + "/" + artifact_id
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _page_title(data: bytes) -> str | None:
    return html_document_title(data.decode("utf-8", errors="replace"))


def write_artifact_file(root: Path, entry: ArtifactFile, data: bytes) -> Path:
    if len(data) != entry.size_bytes or hashlib.sha256(data).hexdigest() != entry.sha256:
        raise ValueError("artifact bytes do not match their inventory")
    path = root / "artifacts" / entry.artifact_id / entry.file_id
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError("immutable artifact file differs from its digest")
        return path
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".artifact-")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


def insert_artifact(
    connection: sqlite3.Connection, artifact: Artifact, versions: list[ArtifactVersion]
) -> None:
    connection.execute(
        "INSERT INTO artifacts VALUES (?, ?, ?)",
        (artifact.artifact_id, artifact.project_id, artifact.model_dump_json()),
    )
    for version in versions:
        connection.execute(
            "INSERT INTO artifact_versions VALUES (?, ?, ?, ?, ?)",
            (
                artifact.artifact_id,
                version.version_id,
                version.sequence,
                version.operation_id,
                version.model_dump_json(),
            ),
        )


def artifact_alias_in(connection: sqlite3.Connection, artifact_id: str) -> str | None:
    """The artifact a folded report artifact id now names."""
    row = connection.execute(
        "SELECT artifact_id FROM artifact_aliases WHERE alias_id = ?", (artifact_id,)
    ).fetchone()
    return row[0] if row else None


def readable_artifact_in(
    connection: sqlite3.Connection, project_id: str, artifact_id: str, *, now: str
) -> Artifact | None:
    """This project's artifact while it may be read: unexpired, or held past expiry
    by an active edit or an unfinished legacy import. Kept artifacts never expire."""
    row = connection.execute(
        "SELECT metadata FROM artifacts WHERE artifact_id = ? AND project_id = ?",
        (artifact_id, project_id),
    ).fetchone()
    if row is None:
        merged = artifact_alias_in(connection, artifact_id)
        if merged is None:
            return None
        return readable_artifact_in(connection, project_id, merged, now=now)
    artifact = Artifact.model_validate_json(row[0])
    if (
        artifact.expires_at is not None
        and artifact.expires_at <= now
        and artifact_id
        not in ArtifactStoreMixin._protected_edit_artifact_ids(connection)
        | ArtifactImportStoreMixin._legacy_artifact_import_ids(connection)
    ):
        return None
    return artifact


class ArtifactStoreMixin(StoreMixinBase):
    @contextmanager
    def artifact_capture(self) -> Iterator[None]:
        with _capture_guard(self.path.parent).capture():
            yield

    @contextmanager
    def artifact_lock(self, artifact_id: str) -> Iterator[None]:
        with _lock(self.path.parent, artifact_id):
            yield

    def artifact(self, artifact_id: str) -> Artifact | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT metadata FROM artifacts WHERE artifact_id = ?", (artifact_id,)
            ).fetchone()
        return Artifact.model_validate_json(row[0]) if row else None

    def artifact_alias(self, artifact_id: str) -> str | None:
        with self.connection() as connection:
            return artifact_alias_in(connection, artifact_id)

    def readable_artifact(self, project_id: str, artifact_id: str) -> Artifact | None:
        with self.connection() as connection:
            return readable_artifact_in(connection, project_id, artifact_id, now=self.now())

    def artifacts(self, project_id: str) -> list[Artifact]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT metadata FROM artifacts WHERE project_id = ? ORDER BY artifact_id",
                (project_id,),
            ).fetchall()
        return [Artifact.model_validate_json(row[0]) for row in rows]

    def artifact_versions(self, artifact_id: str) -> list[ArtifactVersion]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT metadata FROM artifact_versions WHERE artifact_id = ? ORDER BY sequence",
                (artifact_id,),
            ).fetchall()
        return [ArtifactVersion.model_validate_json(row[0]) for row in rows]

    def artifact_inventory(self, project_id: str | None = None) -> list[ArtifactFile]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT v.metadata FROM artifact_versions v JOIN artifacts a USING(artifact_id)"
                + (" WHERE a.project_id = ?" if project_id else ""),
                (project_id,) if project_id else (),
            ).fetchall()
        entries = [ArtifactVersion.model_validate_json(row[0]) for row in rows]
        return artifact_version_files(entries)

    def artifact_file_path(self, entry: ArtifactFile) -> Path:
        entry = ArtifactFile.model_validate(
            entry.model_dump(include=set(ArtifactFile.model_fields))
        )
        return self.path.parent / "artifacts" / entry.artifact_id / entry.file_id

    def create_artifact(self, artifact: Artifact, *, data: bytes) -> Artifact:
        with self.artifact_lock(artifact.artifact_id):
            existing = self.artifact(artifact.artifact_id)
            if existing is None:
                with self.connection() as connection:
                    tombstone = connection.execute(
                        "SELECT 1 FROM artifact_imports WHERE artifact_id = ? AND state = 'deleted'",
                        (artifact.artifact_id,),
                    ).fetchone()
                if tombstone is not None:
                    raise ArtifactDeleted(artifact.artifact_id)
            if existing is not None:
                if (
                    self.read_artifact_bytes(
                        existing.artifact_id,
                        self.artifact_versions(existing.artifact_id)[0].version_id,
                    )
                    != data
                ):
                    raise ArtifactVersionConflict(
                        "artifact identity already has different original bytes"
                    )
                return existing
            digest = hashlib.sha256(data).hexdigest()
            if len(data) > ARTIFACT_MAX_VERSION_BYTES:
                raise ValueError("artifact exceeds version storage byte limit")
            version = ArtifactVersion(
                artifact_id=artifact.artifact_id,
                file_id=digest,
                sha256=digest,
                size_bytes=len(data),
                version_id=digest,
                operation_id=artifact.supplier_id,
                created_at=artifact.created_at,
                sequence=0,
            )
            artifact = artifact.model_copy(update={"current_version": version.version_id})
            write_artifact_file(self.path.parent, version, data)
            with self.connection() as connection:
                insert_artifact(connection, artifact, [version])
            return artifact

    def read_artifact_bytes(self, artifact_id: str, version_id: str | None = None) -> bytes:
        artifact = self.artifact(artifact_id)
        if artifact is None:
            raise KeyError(artifact_id)
        version = next(
            (
                v
                for v in self.artifact_versions(artifact_id)
                if v.version_id == (version_id or artifact.current_version)
            ),
            None,
        )
        if version is None:
            raise KeyError(version_id)
        data = self.artifact_file_path(version).read_bytes()
        if len(data) != version.size_bytes or hashlib.sha256(data).hexdigest() != version.sha256:
            raise ValueError("stored artifact bytes differ from inventory")
        return data

    def set_artifact_version_live(
        self, artifact_id: str, version_id: str, live: ResolvedLiveVersion
    ) -> None:
        with self.artifact_lock(artifact_id):
            version = self._artifact_version(artifact_id, version_id)
            version = version.model_copy(update={"live": ResolvedLiveVersion.model_validate(live)})
            self._save_artifact_version_metadata(version)

    def save_artifact_live_snapshot(
        self, artifact_id: str, version_id: str, data: bytes
    ) -> ArtifactFile:
        """Publish immutable captured bytes before their version's reference."""
        with self.artifact_lock(artifact_id):
            version = self._artifact_version(artifact_id, version_id)
            if version.live_snapshot is not None:
                if self.read_artifact_live_snapshot(artifact_id, version_id) != data:
                    raise ArtifactVersionConflict("final live snapshot is already saved")
                return version.live_snapshot
            digest = hashlib.sha256(data).hexdigest()
            entry = ArtifactFile(
                artifact_id=artifact_id, file_id=digest, sha256=digest, size_bytes=len(data)
            )
            inventory = artifact_version_files(self.artifact_versions(artifact_id))
            additional = 0 if entry in inventory else entry.size_bytes
            if sum(item.size_bytes for item in inventory) + additional > ARTIFACT_MAX_VERSION_BYTES:
                raise ValueError("live snapshot exceeds artifact storage byte limit")
            write_artifact_file(self.path.parent, entry, data)
            self._save_artifact_version_metadata(
                version.model_copy(update={"live_snapshot": entry})
            )
            return entry

    def read_artifact_live_snapshot(self, artifact_id: str, version_id: str) -> bytes | None:
        with self.artifact_lock(artifact_id):
            entry = self._artifact_version(artifact_id, version_id).live_snapshot
            if entry is None:
                return None
            data = self.artifact_file_path(entry).read_bytes()
            if len(data) != entry.size_bytes or hashlib.sha256(data).hexdigest() != entry.sha256:
                raise ValueError("stored live snapshot bytes differ from inventory")
            return data

    def keep_artifact(
        self, artifact_id: str, *, resolved_by: AuthorizedHuman | None = None
    ) -> Artifact:
        with self.artifact_lock(artifact_id):
            artifact = self.artifact(artifact_id)
            if artifact is None:
                raise KeyError(artifact_id)
            with self.connection() as connection:
                return self._keep_artifact(connection, artifact, resolved_by=resolved_by)

    def _keep_artifact(
        self,
        connection: sqlite3.Connection,
        artifact: Artifact,
        *,
        resolved_by: AuthorizedHuman | None = None,
    ) -> Artifact:
        """A human Keep: retain the artifact and close the Inbox review it settles."""
        artifact = self._retain_artifact(connection, artifact)
        connection.execute(
            "UPDATE consolidation_runs SET state='kept', resolved_by_json=?, resolved_at=? "
            "WHERE report_artifact_id=? AND kind='report' AND state='open'",
            (
                resolved_by.model_dump_json() if resolved_by else None,
                self.now(),
                artifact.artifact_id,
            ),
        )
        return artifact

    def _retain_artifact(self, connection: sqlite3.Connection, artifact: Artifact) -> Artifact:
        """Save an artifact from expiry. Retention alone settles no human review."""
        artifact = artifact.model_copy(
            update={"kept_at": artifact.kept_at or self.now(), "expires_at": None}
        )
        connection.execute(
            "UPDATE artifacts SET metadata = ? WHERE artifact_id = ?",
            (artifact.model_dump_json(), artifact.artifact_id),
        )
        return artifact

    def rename_artifact(self, artifact_id: str, display_title: str | None) -> Artifact:
        """Set the one name every surface shows; None restores the default.

        The default is the file name, or a report's own title. A human's name holds
        until a human clears it. The stored file, its name and its path never change.
        """
        with self.artifact_lock(artifact_id):
            artifact = self.artifact(artifact_id)
            if artifact is None:
                raise KeyError(artifact_id)
            by_human = display_title is not None
            if display_title is None and artifact.supplier == "episode_ending":
                display_title = _page_title(self.read_artifact_bytes(artifact_id))
            artifact = artifact.model_copy(
                update={"display_title": display_title, "display_title_by_human": by_human}
            )
            with self.connection() as connection:
                connection.execute(
                    "UPDATE artifacts SET metadata = ? WHERE artifact_id = ?",
                    (artifact.model_dump_json(), artifact_id),
                )
                connection.execute(
                    "UPDATE episode_reports SET display_title = ? WHERE artifact_id = ?",
                    (display_title, artifact_id),
                )
            return artifact

    def session_artifacts(
        self, project_id: str, stage_machine_id: str, stage_root: str
    ) -> list[Artifact]:
        """Live artifacts whose origin task ran on this exact stage, whatever made them."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT a.metadata FROM artifacts a JOIN graph_runs g "
                "ON g.operation_id = json_extract(a.metadata, '$.origin_operation_id') "
                "WHERE a.project_id = ? "
                "AND COALESCE(g.stage_machine_id, '') = ? AND g.stage_root = ? ORDER BY a.artifact_id",
                (project_id, stage_machine_id, stage_root),
            ).fetchall()
        now = datetime.fromisoformat(self.now())
        artifacts = [Artifact.model_validate_json(row[0]) for row in rows]
        return [
            artifact
            for artifact in artifacts
            if artifact.kept_at
            or not artifact.expires_at
            or datetime.fromisoformat(artifact.expires_at) > now
        ]

    def synced_artifact_digest(self, artifact: Artifact) -> str:
        """What RCP last knows is at the tracked file; old records: the first version."""
        return artifact.synced_sha256 or self.artifact_versions(artifact.artifact_id)[0].sha256

    def record_artifact_sync(self, artifact_id: str, sha256: str) -> None:
        with self.artifact_lock(artifact_id):
            artifact = self.artifact(artifact_id)
            if artifact is None or artifact.synced_sha256 == sha256:
                return
            with self.connection() as connection:
                connection.execute(
                    "UPDATE artifacts SET metadata = ? WHERE artifact_id = ?",
                    (
                        artifact.model_copy(update={"synced_sha256": sha256}).model_dump_json(),
                        artifact_id,
                    ),
                )

    def artifact_edit_operation_id(self, project_id: str, artifact_id: str) -> str | None:
        """The latest admitted, nonterminal edit, without loading task history."""
        statuses = sorted(ACTIVE_AGENT_TASK_STATUSES)
        with self.connection() as connection:
            row = connection.execute(
                "SELECT operation_id FROM graph_runs WHERE project_id = ? "
                f"AND status IN ({','.join('?' for _ in statuses)}) "
                f"AND {_COMMENTED_ARTIFACT_SQL.format(row='graph_runs')} = ? "
                "ORDER BY created_at DESC, operation_id DESC LIMIT 1",
                (project_id, *statuses, artifact_id),
            ).fetchone()
        return row[0] if row else None

    def artifact_edit_failure(self, project_id: str, artifact_id: str) -> str | None:
        """Why the latest edit of this artifact failed, while no later edit replaced it."""
        with self.connection() as connection:
            row = connection.execute(
                "SELECT status, error, status_message FROM graph_runs WHERE project_id = ? "
                f"AND {_COMMENTED_ARTIFACT_SQL.format(row='graph_runs')} = ? "
                "ORDER BY created_at DESC, operation_id DESC LIMIT 1",
                (project_id, artifact_id),
            ).fetchone()
        if row is None or row[0] not in {"failed", "interrupted"}:
            return None
        return row[1] or row[2] or row[0]

    def protected_edit_artifact_ids(self) -> frozenset[str]:
        with self.connection() as connection:
            return self._protected_edit_artifact_ids(connection)

    @staticmethod
    def _protected_edit_artifact_ids(connection: sqlite3.Connection) -> frozenset[str]:
        # A rebound answer turn carries its edit without an artifact context.
        rows = connection.execute(
            "SELECT json_extract(request_json, '$.artifact_context.artifact_id'), "
            "json_extract(request_json, '$.artifact_edit.artifact_id') "
            "FROM graph_runs WHERE status IN "
            f"({','.join('?' for _ in _EDIT_RETENTION_STATUSES)})",
            _EDIT_RETENTION_STATUSES,
        ).fetchall()
        return frozenset(value for row in rows for value in row if isinstance(value, str))

    @staticmethod
    def _artifact_ancestors(
        current: ArtifactVersion, versions: list[ArtifactVersion]
    ) -> list[ArtifactVersion]:
        # Older versions formed one linear history. New versions carry the
        # bounded retained ancestry, so pinned abandoned edits never become Undo targets.
        return [
            v
            for v in versions
            if (
                v.version_id in current.ancestors
                if current.ancestors is not None
                else v.sequence < current.sequence
            )
        ]

    def undo_artifact(self, artifact_id: str) -> Artifact:
        """Move to the preceding retained version without ever dropping the original."""
        with self.artifact_lock(artifact_id):
            artifact = self.artifact(artifact_id)
            if artifact is None:
                raise KeyError(artifact_id)
            versions = self.artifact_versions(artifact_id)
            current = next(v for v in versions if v.version_id == artifact.current_version)
            previous = self._artifact_ancestors(current, versions)
            if not previous:
                raise ArtifactVersionConflict("artifact is already at its original version")
            artifact = artifact.model_copy(update={"current_version": previous[-1].version_id})
            with self.connection() as connection:
                connection.execute(
                    "UPDATE artifacts SET metadata = ? WHERE artifact_id = ?",
                    (artifact.model_dump_json(), artifact_id),
                )
            return artifact

    def artifact_operation_version(
        self, artifact_id: str, operation_id: str
    ) -> ArtifactVersion | None:
        """The version `operation_id` published of this artifact, if it published one."""
        with self.connection() as connection:
            receipt = connection.execute(
                "SELECT metadata FROM artifact_operations WHERE artifact_id = ? AND operation_id = ?",
                (artifact_id, operation_id),
            ).fetchone()
        if receipt is None:
            return None
        outcome = json.loads(receipt[0])
        return ArtifactVersion.model_validate({**outcome, "file_id": outcome["sha256"]})

    def publish_artifact_version(
        self, artifact_id: str, *, base_version: str, operation_id: str, data: bytes
    ) -> ArtifactVersion:
        with self.artifact_lock(artifact_id):
            artifact = self.artifact(artifact_id)
            if artifact is None:
                raise KeyError(artifact_id)
            versions = self.artifact_versions(artifact_id)
            published = self.artifact_operation_version(artifact_id, operation_id)
            if published is not None:
                if published.sha256 != hashlib.sha256(data).hexdigest():
                    raise ArtifactOperationConflict(
                        "operation was already published with different bytes"
                    )
                return published
            if artifact.current_version != base_version:
                raise ArtifactVersionConflict("artifact changed since the operation started")
            digest = hashlib.sha256(data).hexdigest()
            version = ArtifactVersion(
                artifact_id=artifact_id,
                file_id=digest,
                sha256=digest,
                size_bytes=len(data),
                version_id="edit:" + hashlib.sha256(operation_id.encode()).hexdigest(),
                operation_id=operation_id,
                created_at=self.now(),
                sequence=max(v.sequence for v in versions) + 1,
            )
            current = next(v for v in versions if v.version_id == base_version)
            lineage = self._artifact_ancestors(current, versions) + [current]
            version = version.model_copy(update={"ancestors": [v.version_id for v in lineage]})
            ancestors = [v for v in lineage if v.sequence > 0]
            statuses = _EDIT_RETENTION_STATUSES
            with self.connection() as connection:
                # Only a comment's own first attempt edits its base; a retry or a
                # continuation edits the current version, so once one exists the
                # interrupted attempt no longer needs the base retained.
                pending = connection.execute(
                    "SELECT COALESCE(json_extract(g.request_json, '$.artifact_edit.base_version'), "
                    "json_extract(g.request_json, '$.artifact_context.base_version')) "
                    "FROM graph_runs g "
                    f"WHERE {_COMMENTED_ARTIFACT_SQL.format(row='g')} = ? "
                    f"AND g.status IN ({','.join('?' for _ in statuses)}) "
                    "AND g.parent_operation_id IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM graph_runs later "
                    "WHERE later.parent_operation_id = g.operation_id)",
                    (artifact_id, *statuses),
                ).fetchall()
                reports = connection.execute(
                    "SELECT artifact_version_id FROM episode_reports WHERE artifact_id = ?",
                    (artifact_id,),
                ).fetchall()
            pinned = {row[0] for row in [*pending, *reports]}

            retained = [
                versions[0],
                *(
                    ancestors[-(ARTIFACT_RECENT_VERSIONS - 1) :]
                    if ARTIFACT_RECENT_VERSIONS > 1
                    else []
                ),
                version,
            ]
            retained = sorted(
                {
                    v.version_id: v
                    for v in [*retained, *(v for v in versions if v.version_id in pinned)]
                }.values(),
                key=lambda v: v.sequence,
            )
            while (
                len(retained) > 2
                and sum(v.size_bytes for v in artifact_version_files(retained))
                > ARTIFACT_MAX_VERSION_BYTES
            ):
                removable = next((v for v in retained[1:-1] if v.version_id not in pinned), None)
                if removable is None:
                    break
                retained.remove(removable)
            if (
                sum(v.size_bytes for v in artifact_version_files(retained))
                > ARTIFACT_MAX_VERSION_BYTES
            ):
                raise ArtifactByteLimitError(
                    "original and new artifact version exceed storage byte limit"
                )
            renamed = artifact.media_type == "text/html" and not artifact.display_title_by_human
            title = _page_title(data) if renamed else None
            renamed = renamed and title != _page_title(
                self.read_artifact_bytes(artifact_id, base_version)
            )
            write_artifact_file(self.path.parent, version, data)
            artifact = artifact.model_copy(
                update={
                    "current_version": version.version_id,
                    **({"display_title": title} if renamed else {}),
                }
            )
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "UPDATE artifacts SET metadata = ? WHERE artifact_id = ?",
                    (artifact.model_dump_json(), artifact_id),
                )
                if renamed:
                    connection.execute(
                        "UPDATE episode_reports SET display_title = ? WHERE artifact_id = ?",
                        (title, artifact_id),
                    )
                connection.execute(
                    "DELETE FROM artifact_versions WHERE artifact_id = ?", (artifact_id,)
                )
                for item in retained:
                    connection.execute(
                        "INSERT INTO artifact_versions VALUES (?, ?, ?, ?, ?)",
                        (
                            artifact_id,
                            item.version_id,
                            item.sequence,
                            item.operation_id,
                            item.model_dump_json(),
                        ),
                    )
                connection.execute(
                    "INSERT INTO artifact_operations VALUES (?, ?, ?)",
                    (artifact_id, operation_id, version.model_dump_json(exclude={"file_id"})),
                )
            kept_files = {v.file_id for v in artifact_version_files(retained)}
            folder = self.path.parent / "artifacts" / artifact_id
            obsolete = [
                path
                for path in folder.iterdir()
                if (
                    re.fullmatch(r"[a-f0-9]{64}", path.name)
                    and path.name not in kept_files
                    and path.is_file()
                    and not path.is_symlink()
                )
            ]
            if obsolete:
                with _capture_guard(self.path.parent).deletion(wait=True):
                    for path in obsolete:
                        path.unlink(missing_ok=True)
            return version

    def artifact_deletion_holds(self) -> ArtifactDeletionHolds:
        """Artifacts a running turn reads or edits, reports still publishing, and pending legacy imports.

        A paused or interrupted edit holds nothing: Delete is the human's call, and a
        resumed turn finds its artifact unavailable. A report's lineage row commits with
        its ready wrap-up, so until then there is no row to mark deleted.
        """
        statuses = sorted(ACTIVE_AGENT_TASK_STATUSES)
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT json_extract(request_json, '$.artifact_context.artifact_id'), "
                "json_extract(request_json, '$.artifact_edit.artifact_id') FROM graph_runs "
                f"WHERE status IN ({','.join('?' for _ in statuses)})",
                statuses,
            ).fetchall()
            publishing = connection.execute(
                "SELECT episode_id FROM episodes WHERE wrapup_state IN ('pending', 'running')"
            ).fetchall()
            chain_reports = connection.execute(
                """
                WITH RECURSIVE chain(episode_id) AS (
                    SELECT continues_episode_id FROM episodes
                    WHERE wrapup_state IN ('pending', 'running')
                    AND continues_episode_id IS NOT NULL
                    UNION
                    SELECT episodes.continues_episode_id FROM episodes
                    JOIN chain ON episodes.episode_id = chain.episode_id
                    WHERE episodes.continues_episode_id IS NOT NULL
                )
                SELECT episode_reports.artifact_id FROM episode_reports
                JOIN chain ON episode_reports.episode_id = chain.episode_id
                """
            ).fetchall()
        running = frozenset(
            value for row in [*rows, *chain_reports] for value in row if isinstance(value, str)
        )
        return ArtifactDeletionHolds(
            running | cast("AppStore", self).legacy_artifact_import_ids(),
            frozenset(row[0] for row in publishing),
        )

    def artifact_delete_refusal(
        self, artifact: Artifact, holds: ArtifactDeletionHolds
    ) -> str | None:
        """Why Delete refuses this artifact; `holds` is `artifact_deletion_holds()`."""
        if artifact.artifact_id in holds.artifact_ids or (
            artifact.supplier == "episode_ending"
            and artifact.episode_id in holds.publishing_episode_ids
        ):
            return "An agent turn or import is using this artifact."
        if cast("AppStore", self).consolidation_report_is_pending(artifact):
            return "This consolidation report awaits review."
        return None

    def delete_artifact(self, project_id: str, artifact_id: str) -> None:
        """Remove every version of a project artifact, permanently.

        Deleting one that expiry or an earlier Delete already removed succeeds and
        leaves it `deleted`, so nothing recreates it.
        """
        with self.artifact_lock(artifact_id):
            artifact = self.artifact(artifact_id)
            if artifact is None:
                with self.connection() as connection:
                    marked = connection.execute(
                        "UPDATE artifact_imports SET state = 'deleted', reason = ? "
                        "WHERE artifact_id = ? AND project_id = ? AND state IN ('missing', 'deleted')",
                        ("Artifact deleted.", artifact_id, project_id),
                    ).rowcount
                if not marked:
                    raise KeyError(artifact_id)
                return
            if artifact.project_id != project_id:
                raise KeyError(artifact_id)
            refusal = self.artifact_delete_refusal(artifact, self.artifact_deletion_holds())
            if refusal is not None:
                raise ArtifactDeleteRefused(refusal)
            # A member's request never waits on a backup or transfer copying files.
            if not self._remove_artifact(artifact, "deleted", "Artifact deleted.", wait=False):
                raise ArtifactDeleteRefused("A backup or transfer is copying artifacts.")

    def expire_artifacts(
        self, *, as_of: datetime | None = None, protected_artifact_ids: frozenset[str] = frozenset()
    ) -> int:
        """Serialize expiry with Keep and hold off deletion during captures."""
        removed = 0
        with self.connection() as connection:
            rows = connection.execute("SELECT artifact_id FROM artifacts").fetchall()
        now = as_of or datetime.fromisoformat(self.now())
        for row in rows:
            artifact_id = row[0]
            with self.artifact_lock(artifact_id):
                artifact = self.artifact(artifact_id)
                if (
                    artifact is None
                    or artifact_id in protected_artifact_ids
                    or artifact.kept_at
                    or not artifact.expires_at
                    or datetime.fromisoformat(artifact.expires_at) > now
                    or self.artifact_edit_operation_id(artifact.project_id, artifact_id) is not None
                    or artifact_id in self.protected_edit_artifact_ids()
                    or cast("AppStore", self).consolidation_report_is_pending(artifact)
                ):
                    continue
                self._remove_artifact(artifact, "missing", "Artifact expired.", wait=True)
                removed += 1
        return removed

    def _remove_artifact(self, artifact: Artifact, state: str, reason: str, *, wait: bool) -> bool:
        """Drop an artifact under its lock, leaving a tombstone that stops re-import.

        A `deleted` tombstone also stops discovery from recreating the identity.

        Kept chat descriptors lose their kept binding, so backup inventory and the
        saved list stop expecting the bytes; pins go for every member. Without
        `wait`, a running capture leaves everything in place and returns False.
        """
        from rcp.storage.comments import delete_comments_by_target

        artifact_id = artifact.artifact_id
        with _capture_guard(self.path.parent).deletion(wait=wait) as idle:
            if not idle:
                return False
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "INSERT OR REPLACE INTO artifact_imports VALUES (?, ?, ?, 0, NULL, ?)",
                    (artifact_id, artifact.project_id, state, reason),
                )
                delete_comments_by_target(connection, artifact.project_id, "artifact", artifact_id)
                for table in (
                    "artifact_operations",
                    "artifact_versions",
                    "artifacts",
                    "research_view_pins",
                ):
                    connection.execute(f"DELETE FROM {table} WHERE artifact_id = ?", (artifact_id,))
                # A report keeps its lineage row, so its lifecycle never writes another.
                connection.execute(
                    "UPDATE episode_reports SET deleted_at = ? WHERE artifact_id = ?",
                    (self.now(), artifact_id),
                )
                tasks = connection.execute(
                    "SELECT operation_id, result_json FROM graph_runs r WHERE project_id = ? "
                    "AND EXISTS (SELECT 1 FROM json_each(r.result_json, '$.artifacts') d "
                    "WHERE d.type = 'object' AND json_extract(d.value, '$.artifact_id') = ? "
                    "AND json_extract(d.value, '$.kept_at') IS NOT NULL)",
                    (artifact.project_id, artifact_id),
                ).fetchall()
                for task in tasks:
                    result = json.loads(task["result_json"])
                    result["artifacts"] = [
                        {**raw, "kept_at": None, "kept_filename": None}
                        if isinstance(raw, dict) and raw.get("artifact_id") == artifact_id
                        else raw
                        for raw in result["artifacts"]
                    ]
                    connection.execute(
                        "UPDATE graph_runs SET result_json = ?, updated_at = ? WHERE operation_id = ?",
                        (
                            cast("AppStore", self)._bounded_result_json(result),
                            self.now(),
                            task["operation_id"],
                        ),
                    )
            folder = self.path.parent / "artifacts" / artifact_id
            if folder.exists():
                shutil.rmtree(folder)
        return True

    def _artifact_version(self, artifact_id: str, version_id: str) -> ArtifactVersion:
        for version in self.artifact_versions(artifact_id):
            if version.version_id == version_id:
                return version
        raise KeyError(version_id)

    def _save_artifact_version_metadata(self, version: ArtifactVersion) -> None:
        with self.connection() as connection:
            connection.execute(
                "UPDATE artifact_versions SET metadata = ? WHERE artifact_id = ? AND version_id = ?",
                (version.model_dump_json(), version.artifact_id, version.version_id),
            )


def migrate_artifacts(connection: sqlite3.Connection, file_root: Path) -> None:
    connection.execute(
        "CREATE TABLE artifacts (artifact_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, metadata TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE artifact_versions (artifact_id TEXT NOT NULL, version_id TEXT NOT NULL, sequence INTEGER NOT NULL, operation_id TEXT NOT NULL, metadata TEXT NOT NULL, PRIMARY KEY (artifact_id, version_id), UNIQUE(artifact_id, operation_id))"
    )
    connection.execute(
        "CREATE TABLE artifact_operations (artifact_id TEXT NOT NULL, operation_id TEXT NOT NULL, metadata TEXT NOT NULL, PRIMARY KEY(artifact_id, operation_id))"
    )
    connection.execute("ALTER TABLE episode_reports ADD COLUMN artifact_id TEXT")
    connection.execute("ALTER TABLE episode_reports ADD COLUMN artifact_version_id TEXT")
    for row in connection.execute(
        "SELECT r.*, e.project_id FROM episode_reports r JOIN episodes e USING(episode_id)"
    ).fetchall():
        data = row["html"].encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        artifact = Artifact(
            artifact_id=hashlib.sha256(row["report_id"].encode()).hexdigest()[:24],
            project_id=row["project_id"],
            supplier="episode_ending",
            live_data_allowed=False,
            supplier_id=row["episode_id"],
            source_name="episode-report.html",
            media_type="text/html",
            created_at=row["created_at"],
            current_version=digest,
            episode_id=row["episode_id"],
            origin_operation_id=row["allocation_operation_id"],
            display_title=row["display_title"],
        )
        version = ArtifactVersion(
            artifact_id=artifact.artifact_id,
            file_id=digest,
            sha256=digest,
            size_bytes=len(data),
            version_id=digest,
            sequence=0,
            operation_id=artifact.supplier_id,
            created_at=artifact.created_at,
        )
        write_artifact_file(file_root, version, data)
        insert_artifact(connection, artifact, [version])
        connection.execute(
            "UPDATE episode_reports SET artifact_id = ?, artifact_version_id = ? WHERE report_id = ?",
            (artifact.artifact_id, digest, row["report_id"]),
        )
    if connection.execute(
        "SELECT 1 FROM episode_reports WHERE artifact_id IS NULL LIMIT 1"
    ).fetchone():
        raise ValueError("Artifact migration refused: an episode report has no owning episode.")
    connection.execute("ALTER TABLE episode_reports DROP COLUMN html")
    for row in connection.execute("SELECT * FROM result_views").fetchall():
        data = row["html"].encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        artifact = Artifact(
            artifact_id=row["view_id"],
            project_id=row["project_id"],
            supplier="turn",
            supplier_id=row["origin_operation_id"],
            origin_operation_id=row["origin_operation_id"],
            chat_id=row["chat_id"],
            source_name=row["source_name"],
            media_type="text/html",
            created_at=row["created_at"],
            expires_at=None if row["kept_at"] else row["expires_at"],
            kept_at=row["kept_at"],
            current_version=digest,
        )
        version = ArtifactVersion(
            artifact_id=artifact.artifact_id,
            file_id=digest,
            sha256=digest,
            size_bytes=len(data),
            version_id=digest,
            sequence=0,
            operation_id=artifact.supplier_id,
            created_at=artifact.created_at,
        )
        write_artifact_file(file_root, version, data)
        insert_artifact(connection, artifact, [version])
    connection.execute("DROP TABLE result_views")
    connection.execute(
        "UPDATE graph_runs SET request_json = json_remove(request_json, '$.result_view') WHERE json_valid(request_json) AND json_type(request_json, '$.result_view') = 'null'"
    )
