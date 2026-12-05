"""Proposals a member parked for later, outside graph data.

Parking is project-wide and local to one graph target: the Proposal stays
pending in the graph, and only its Needs you counts and its card's collapsed
state read this table. A park names the target's `GraphTargetRef.key`, so the
same Proposal id on another target stays unparked.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

from rcp.core.transition_models import GraphTargetRef
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.resource_versions import install_project_versions


def _install_park_versions(connection: sqlite3.Connection) -> None:
    for event in ("insert", "update", "delete"):
        connection.execute(f"DROP TRIGGER IF EXISTS resource_proposal_parks_{event}")
    install_project_versions(connection, "proposal_parks", ("chats", "questions", "digest"))


def migrate_proposal_parks(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS proposal_parks (project_id TEXT NOT NULL, proposal_id TEXT NOT NULL, "
        "parked_at TEXT NOT NULL, parked_by TEXT NOT NULL, "
        "PRIMARY KEY(project_id, proposal_id))"
    )
    _install_park_versions(connection)


def migrate_proposal_park_targets(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE proposal_parks_v2 (project_id TEXT NOT NULL, target TEXT NOT NULL, "
        "proposal_id TEXT NOT NULL, parked_at TEXT NOT NULL, parked_by TEXT NOT NULL, "
        "PRIMARY KEY(project_id, target, proposal_id))"
    )
    connection.execute(
        "INSERT INTO proposal_parks_v2(project_id, target, proposal_id, parked_at, parked_by) "
        "SELECT project_id, 'main', proposal_id, parked_at, parked_by FROM proposal_parks"
    )
    connection.execute("DROP TABLE proposal_parks")
    connection.execute("ALTER TABLE proposal_parks_v2 RENAME TO proposal_parks")
    _install_park_versions(connection)


class ProposalParkStoreMixin(StoreMixinBase):
    def set_proposal_parked(
        self,
        project_id: str,
        target: GraphTargetRef,
        proposal_id: str,
        *,
        parked: bool,
        user_id: str,
    ) -> None:
        with self.connection() as connection:
            if parked:
                connection.execute(
                    "INSERT INTO proposal_parks VALUES (?,?,?,?,?) "
                    "ON CONFLICT(project_id, target, proposal_id) DO NOTHING",
                    (project_id, target.key, proposal_id, self.now(), user_id),
                )
            else:
                connection.execute(
                    "DELETE FROM proposal_parks WHERE project_id=? AND target=? AND proposal_id=?",
                    (project_id, target.key, proposal_id),
                )

    def forget_proposal_parks_except(
        self, project_id: str, drawn: Iterable[tuple[str, str]]
    ) -> None:
        """Drop the park marks of Proposals no target draws any more, once they are decided."""
        with self.connection() as connection:
            connection.execute(
                "DELETE FROM proposal_parks WHERE project_id=? AND NOT EXISTS ("
                "SELECT 1 FROM json_each(?) AS pair "
                "WHERE json_extract(pair.value, '$[0]')=proposal_parks.target "
                "AND json_extract(pair.value, '$[1]')=proposal_parks.proposal_id)",
                (project_id, json.dumps(sorted(set(drawn)))),
            )

    def parked_proposals(self, project_id: str) -> frozenset[tuple[str, str]]:
        """Each parked Proposal as its (target key, proposal id) pair."""
        with self.connection() as connection:
            return frozenset(
                (str(row[0]), str(row[1]))
                for row in connection.execute(
                    "SELECT target, proposal_id FROM proposal_parks WHERE project_id=?",
                    (project_id,),
                )
            )
