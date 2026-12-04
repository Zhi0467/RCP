"""Proposals a member parked for later, outside graph data.

Parking is project-wide and local: the Proposal stays pending in the graph, and
only its Needs you counts and its card's collapsed state read this table.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.resource_versions import install_project_versions


def migrate_proposal_parks(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS proposal_parks (project_id TEXT NOT NULL, proposal_id TEXT NOT NULL, "
        "parked_at TEXT NOT NULL, parked_by TEXT NOT NULL, "
        "PRIMARY KEY(project_id, proposal_id))"
    )
    for event in ("insert", "update", "delete"):
        connection.execute(f"DROP TRIGGER IF EXISTS resource_proposal_parks_{event}")
    install_project_versions(connection, "proposal_parks", ("chats", "questions", "digest"))


class ProposalParkStoreMixin(StoreMixinBase):
    def set_proposal_parked(
        self, project_id: str, proposal_id: str, *, parked: bool, user_id: str
    ) -> None:
        with self.connection() as connection:
            if parked:
                connection.execute(
                    "INSERT INTO proposal_parks VALUES (?,?,?,?) "
                    "ON CONFLICT(project_id, proposal_id) DO NOTHING",
                    (project_id, proposal_id, self.now(), user_id),
                )
            else:
                connection.execute(
                    "DELETE FROM proposal_parks WHERE project_id=? AND proposal_id=?",
                    (project_id, proposal_id),
                )

    def forget_proposal_parks_except(self, project_id: str, pending: Iterable[str]) -> None:
        """Drop the park marks of Proposals no longer pending, once they are decided."""
        with self.connection() as connection:
            connection.execute(
                "DELETE FROM proposal_parks WHERE project_id=? "
                "AND proposal_id NOT IN (SELECT value FROM json_each(?))",
                (project_id, json.dumps(sorted(pending))),
            )

    def parked_proposal_ids(self, project_id: str) -> frozenset[str]:
        with self.connection() as connection:
            return frozenset(
                str(row[0])
                for row in connection.execute(
                    "SELECT proposal_id FROM proposal_parks WHERE project_id=?", (project_id,)
                )
            )
