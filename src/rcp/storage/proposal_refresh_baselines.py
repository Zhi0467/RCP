"""The stale Proposals each graph target already had when automatic refresh reached it.

Migration 105 gave every existing project an untaken main baseline, and
migration 107 gave every open branch one, keyed by `GraphTargetRef.key`. A
target's first sweep records the refresh keys of its stale pending Proposals
there, and no sweep queues a turn for them, so an upgrade never starts a burst
of paid turns. A target with no row, such as a project or branch created
later, skips nothing.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

from rcp.core.transition_models import GraphTargetRef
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


def migrate_proposal_refresh_baseline_targets(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE proposal_refresh_baselines_v2 (project_id TEXT NOT NULL, "
        "target TEXT NOT NULL, handled_keys TEXT, PRIMARY KEY(project_id, target))"
    )
    connection.execute(
        "INSERT INTO proposal_refresh_baselines_v2(project_id, target, handled_keys) "
        "SELECT project_id, 'main', handled_keys FROM proposal_refresh_baselines"
    )
    connection.execute(
        "INSERT OR IGNORE INTO proposal_refresh_baselines_v2(project_id, target, handled_keys) "
        "SELECT project_id, 'branch:' || branch_id, NULL FROM graph_branches WHERE archived=0"
    )
    connection.execute("DROP TABLE proposal_refresh_baselines")
    connection.execute(
        "ALTER TABLE proposal_refresh_baselines_v2 RENAME TO proposal_refresh_baselines"
    )


class ProposalRefreshBaselineStoreMixin(StoreMixinBase):
    def proposal_refresh_baseline(
        self, project_id: str, target: GraphTargetRef, stale_keys: Iterable[str]
    ) -> frozenset[str]:
        """The keys the target's baseline holds, taking it from `stale_keys` on the
        first call after the migration."""
        with self.connection() as connection:
            row = connection.execute(
                "SELECT handled_keys FROM proposal_refresh_baselines "
                "WHERE project_id=? AND target=?",
                (project_id, target.key),
            ).fetchone()
            if row is None:
                return frozenset()
            if row[0] is not None:
                return frozenset(json.loads(row[0]))
            keys = sorted(set(stale_keys))
            connection.execute(
                "UPDATE proposal_refresh_baselines SET handled_keys=? "
                "WHERE project_id=? AND target=? AND handled_keys IS NULL",
                (json.dumps(keys), project_id, target.key),
            )
            return frozenset(keys)
