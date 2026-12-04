"""One report artifact per episode continuation chain, for reports written before the rule.

Each continuation's report used to become its own artifact. The upgrade folds a chain's
surviving report artifacts into its oldest one as later versions, keeping every version's
bytes and id, comments, pins and Keep, and records each folded id as an alias of the
chain artifact so a citation of it still resolves.
"""

from __future__ import annotations

import sqlite3
from hashlib import sha256
from itertools import groupby
from pathlib import Path

from rcp.storage.artifact_models import Artifact, ArtifactVersion, artifact_version_files
from rcp.storage.artifacts import ArtifactStoreMixin, write_artifact_file


def migrate_chain_report_artifacts(connection: sqlite3.Connection, file_root: Path) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS artifact_aliases "
        "(alias_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL)"
    )
    fold_chain_report_artifacts(connection, file_root)


def fold_chain_report_artifacts(connection: sqlite3.Connection, file_root: Path) -> None:
    rows = connection.execute(
        """
        WITH RECURSIVE chain(episode_id, root_id) AS (
            SELECT episode_id, episode_id FROM episodes WHERE continues_episode_id IS NULL
            UNION ALL
            SELECT episode.episode_id, chain.root_id FROM episodes AS episode
            JOIN chain ON episode.continues_episode_id = chain.episode_id
        )
        SELECT chain.root_id, report.artifact_id FROM episode_reports AS report
        JOIN chain USING (episode_id)
        JOIN artifacts USING (artifact_id)
        WHERE report.deleted_at IS NULL
        ORDER BY chain.root_id, report.created_at, report.report_id
        """
    ).fetchall()
    for _root, members in groupby(rows, key=lambda row: row[0]):
        artifact_ids = list(dict.fromkeys(row[1] for row in members))
        for source_id in artifact_ids[1:]:
            _fold(connection, file_root, artifact_ids[0], source_id)


def _fold(connection: sqlite3.Connection, root: Path, target_id: str, source_id: str) -> None:
    target = _artifact(connection, target_id)
    source = _artifact(connection, source_id)
    target_versions = _versions(connection, target_id)
    source_versions = _versions(connection, source_id)
    if target.project_id != source.project_id or not target_versions or not source_versions:
        return
    taken = {version.version_id for version in target_versions}
    operations = {version.operation_id for version in target_versions}
    if any(
        version.operation_id in operations and version.version_id not in taken
        for version in source_versions
    ):
        return
    source_files = artifact_version_files(source_versions)
    contents = {}
    for entry in source_files:
        path = _file(root, source_id, entry.file_id)
        data = path.read_bytes() if path.is_file() else None
        if (
            data is None
            or len(data) != entry.size_bytes
            or sha256(data).hexdigest() != entry.sha256
        ):
            return
        contents[entry.file_id] = data

    current = next(v for v in target_versions if v.version_id == target.current_version)
    lineage = [
        v.version_id for v in ArtifactStoreMixin._artifact_ancestors(current, target_versions)
    ] + [current.version_id]
    offset = max(v.sequence for v in target_versions) + 1
    for entry in source_files:
        write_artifact_file(
            root, entry.model_copy(update={"artifact_id": target_id}), contents[entry.file_id]
        )
    for version in source_versions:
        if version.version_id in taken:
            continue
        update: dict[str, object] = {
            "artifact_id": target_id,
            "sequence": offset + version.sequence,
            "ancestors": lineage
            + [
                v.version_id
                for v in ArtifactStoreMixin._artifact_ancestors(version, source_versions)
            ],
        }
        if version.live_snapshot is not None:
            update["live_snapshot"] = version.live_snapshot.model_copy(
                update={"artifact_id": target_id}
            )
        folded = version.model_copy(update=update)
        connection.execute(
            "INSERT INTO artifact_versions VALUES (?, ?, ?, ?, ?)",
            (
                target_id,
                folded.version_id,
                folded.sequence,
                folded.operation_id,
                folded.model_dump_json(),
            ),
        )
    merged = target.model_copy(
        update={
            "current_version": source.current_version,
            "kept_at": target.kept_at or source.kept_at,
            **(
                {}
                if target.display_title_by_human
                else {
                    "display_title": source.display_title,
                    "display_title_by_human": source.display_title_by_human,
                }
            ),
        }
    )
    connection.execute(
        "UPDATE artifacts SET metadata = ? WHERE artifact_id = ?",
        (merged.model_dump_json(), target_id),
    )
    connection.execute(
        "INSERT OR IGNORE INTO artifact_operations "
        "SELECT ?, operation_id, metadata FROM artifact_operations WHERE artifact_id = ?",
        (target_id, source_id),
    )
    connection.execute(
        "UPDATE comment_threads SET target_id = ? WHERE target_kind = 'artifact' AND target_id = ?",
        (target_id, source_id),
    )
    connection.execute(
        "UPDATE OR IGNORE research_view_pins SET artifact_id = ? WHERE artifact_id = ?",
        (target_id, source_id),
    )
    connection.execute(
        "UPDATE episode_reports SET artifact_id = ? WHERE artifact_id = ?", (target_id, source_id)
    )
    for table in ("research_view_pins", "artifact_operations", "artifact_versions", "artifacts"):
        connection.execute(f"DELETE FROM {table} WHERE artifact_id = ?", (source_id,))
    connection.execute(
        "UPDATE artifact_aliases SET artifact_id = ? WHERE artifact_id = ?", (target_id, source_id)
    )
    connection.execute(
        "INSERT OR REPLACE INTO artifact_aliases VALUES (?, ?)", (source_id, target_id)
    )


def _artifact(connection: sqlite3.Connection, artifact_id: str) -> Artifact:
    row = connection.execute(
        "SELECT metadata FROM artifacts WHERE artifact_id = ?", (artifact_id,)
    ).fetchone()
    return Artifact.model_validate_json(row[0])


def _versions(connection: sqlite3.Connection, artifact_id: str) -> list[ArtifactVersion]:
    rows = connection.execute(
        "SELECT metadata FROM artifact_versions WHERE artifact_id = ? ORDER BY sequence",
        (artifact_id,),
    ).fetchall()
    return [ArtifactVersion.model_validate_json(row[0]) for row in rows]


def _file(root: Path, artifact_id: str, file_id: str) -> Path:
    return root / "artifacts" / artifact_id / file_id
