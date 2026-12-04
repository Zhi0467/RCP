"""The stale Proposals each project already had when automatic refresh arrived.

The migration gives every existing project an untaken baseline. The project's
first sweep records the refresh keys of its stale pending Proposals there, and
no sweep queues a turn for them, so an upgrade never starts a burst of paid
turns. A project created later has no row and skips nothing.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

from rcp.storage.mixin_base import StoreMixinBase


def migrate_proposal_refresh_baselines(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS proposal_refresh_baselines "
        "(project_id TEXT PRIMARY KEY, handled_keys TEXT)"
    )
    connection.execute(
        "INSERT OR IGNORE INTO proposal_refresh_baselines(project_id, handled_keys) "
        "SELECT project_id, NULL FROM projects"
    )


class ProposalRefreshBaselineStoreMixin(StoreMixinBase):
    def proposal_refresh_baseline(
        self, project_id: str, stale_keys: Iterable[str]
    ) -> frozenset[str]:
        """The keys the project's baseline holds, taking it from `stale_keys` on the
        first call after the migration."""
        with self.connection() as connection:
            row = connection.execute(
                "SELECT handled_keys FROM proposal_refresh_baselines WHERE project_id=?",
                (project_id,),
            ).fetchone()
            if row is None:
                return frozenset()
            if row[0] is not None:
                return frozenset(json.loads(row[0]))
            keys = sorted(set(stale_keys))
            connection.execute(
                "UPDATE proposal_refresh_baselines SET handled_keys=? "
                "WHERE project_id=? AND handled_keys IS NULL",
                (json.dumps(keys), project_id),
            )
            return frozenset(keys)
