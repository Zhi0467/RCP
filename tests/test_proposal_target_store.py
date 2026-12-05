from __future__ import annotations

from rcp.core.transition_models import GraphTargetRef
from rcp.storage import AppStore
from rcp.storage.proposal_parks import migrate_proposal_parks
from rcp.storage.proposal_refresh_baselines import migrate_proposal_refresh_baselines

MAIN = GraphTargetRef()
BRANCH = GraphTargetRef(kind="branch", branch_id="b1")


def _add_branch(store: AppStore, branch_id: str, *, archived: int = 0) -> None:
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO graph_branches(project_id,branch_id,parent_target_json,parent_revision,"
            "created_by,created_at,name,archived) VALUES('p',?,'{}',0,'member',?,?,?)",
            (branch_id, store.now(), branch_id, archived),
        )


def _downgrade_to_v1(store: AppStore) -> None:
    with store.connection() as connection:
        connection.execute("DROP TABLE proposal_parks")
        connection.execute("DROP TABLE proposal_refresh_baselines")
        migrate_proposal_parks(connection)
        migrate_proposal_refresh_baselines(connection)
        connection.execute("DELETE FROM storage_schema_migrations WHERE migration_version>=106")


def test_upgrade_reads_old_parks_and_baselines_as_main(tmp_path):
    store = AppStore(tmp_path / "rcp.sqlite3")
    _add_branch(store, "b1")
    _add_branch(store, "gone", archived=1)
    _downgrade_to_v1(store)
    with store.connection() as connection:
        connection.execute("INSERT INTO proposal_parks VALUES ('p','prop/a','t','member')")
        connection.execute(
            "INSERT INTO proposal_refresh_baselines VALUES ('p', '[\"k1\"]'), ('q', NULL)"
        )

    reopened = AppStore(store.path)

    assert reopened.parked_proposals("p") == {("main", "prop/a")}
    assert reopened.proposal_refresh_baseline("p", MAIN, ["new"]) == {"k1"}
    assert reopened.proposal_refresh_baseline("q", MAIN, ["s"]) == {"s"}
    assert reopened.proposal_refresh_baseline("p", BRANCH, ["b"]) == {"b"}
    assert reopened.proposal_refresh_baseline("p", BRANCH, ["later"]) == {"b"}
    archived = GraphTargetRef(kind="branch", branch_id="gone")
    assert reopened.proposal_refresh_baseline("p", archived, ["x"]) == frozenset()


def test_a_park_belongs_to_one_target(tmp_path):
    store = AppStore(tmp_path / "rcp.sqlite3")
    store.set_proposal_parked("p", BRANCH, "prop/a", parked=True, user_id="u")

    assert store.parked_proposals("p") == {(BRANCH.key, "prop/a")}

    store.set_proposal_parked("p", MAIN, "prop/a", parked=True, user_id="u")
    store.set_proposal_parked("p", BRANCH, "prop/a", parked=False, user_id="u")

    assert store.parked_proposals("p") == {("main", "prop/a")}


def test_forget_keeps_only_drawn_pairs(tmp_path):
    store = AppStore(tmp_path / "rcp.sqlite3")
    for target in (MAIN, BRANCH):
        for proposal_id in ("prop/a", "prop/b"):
            store.set_proposal_parked("p", target, proposal_id, parked=True, user_id="u")
    store.set_proposal_parked("other", MAIN, "prop/a", parked=True, user_id="u")

    store.forget_proposal_parks_except("p", [("main", "prop/a"), (BRANCH.key, "prop/b")])

    assert store.parked_proposals("p") == {("main", "prop/a"), (BRANCH.key, "prop/b")}
    assert store.parked_proposals("other") == {("main", "prop/a")}


def test_a_target_without_a_baseline_skips_nothing(tmp_path):
    store = AppStore(tmp_path / "rcp.sqlite3")
    _add_branch(store, "b1")

    assert store.proposal_refresh_baseline("p", BRANCH, ["k"]) == frozenset()
