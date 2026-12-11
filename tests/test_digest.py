from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

import pytest

from rcp.core.models import Decision, Edge, GatedCard, GraphState, Patch, Proposal
from rcp.core.transition_models import GraphHeadRef, GraphTargetRef
from rcp.digest import DigestProjector, _merged_revision, assemble_digest, attribution, graph_event
from rcp.history.delta import semantic_delta
from rcp.history.engine import ProjectHistoryEngine
from rcp.history.queries import StepRecord
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.server_ops.maintenance import RuntimeAdmissionGate
from rcp.storage import AppStore, ProjectRecord
from rcp.storage.digest import append_digest_event, digest_event

from .helpers import authorized_human, signed_in_client, traced_connection


def _project_store(tmp_path):
    store = AppStore(tmp_path / "app.db")
    store.upsert_project(
        ProjectRecord(
            project_id="p",
            locator=str(tmp_path / "research.yaml"),
            name="Project",
            state_machine_id=BACKEND_MACHINE_ID,
            state_path=str(tmp_path / ".research"),
            added_at=store.now(),
        )
    )
    return store


def _patch(revision=1, **kwargs):
    return Patch(kind="work", author="agent", summary="Update", ops=[], revision=revision, **kwargs)


def _decision(identifier="d/one", status="open"):
    return Decision(
        id=identifier, type="decision", title="Choice", question="Which?", status=status
    )


def _events(store):
    with store.connection() as conn:
        return [
            digest_event(row) for row in conn.execute("SELECT * FROM digest_events ORDER BY seq")
        ]


def _engine(boundaries, *, requested_ranges=None, streamed_revisions=None) -> ProjectHistoryEngine:
    def snapshot(_target):
        captured = tuple(boundaries)
        return SimpleNamespace(
            result=SimpleNamespace(state=captured[-1][2]),
            index=tuple(
                SimpleNamespace(patch=patch, accepted=patch.admission != "rejected")
                for _, patch, _ in captured
            ),
            head=lambda revision: GraphHeadRef(revision=revision),
            boundaries=captured,
        )

    def steps(generation, head, *, from_revision=1):
        if requested_ranges is not None:
            requested_ranges.append(from_revision)
        for before, patch, after in generation.boundaries:
            if not from_revision <= patch.revision <= head.revision:
                continue
            if streamed_revisions is not None:
                streamed_revisions.append(patch.revision)
            yield StepRecord(
                GraphHeadRef(revision=before.revision),
                GraphHeadRef(revision=patch.revision),
                before,
                after,
                patch,
                semantic_delta(before, after),
                frozenset(),
                frozenset(),
                patch.admission != "rejected",
            )

    return cast(ProjectHistoryEngine, SimpleNamespace(snapshot=snapshot, _steps=steps))


def test_projector_catches_missed_signal_and_rebaselines_changed_prefix(tmp_path):
    """Restart catch-up needs no surviving in-memory signal, and a restored history removes the
    previously projected ready Decision.
    """
    store = _project_store(tmp_path)
    state = GraphState(revision=1)
    patch = _patch()
    boundaries = [(GraphState(), patch, state)]
    requested_ranges, streamed_revisions = [], []
    history = _engine(
        boundaries, requested_ranges=requested_ranges, streamed_revisions=streamed_revisions
    )
    projector = DigestProjector(store, None, admission=RuntimeAdmissionGate())
    projector._project_history("p", "main", history)
    assert _events(store) == []
    assert requested_ranges == streamed_revisions == []
    projector._project_history("p", "main", history)
    assert streamed_revisions == []
    requested_ranges.clear()
    next_state = GraphState(revision=2, nodes={"d/one": _decision(status="ready")})
    boundaries.append((state, _patch(2), next_state))
    state = next_state
    DigestProjector(store, None, admission=RuntimeAdmissionGate())._project_history(
        "p", "main", history
    )
    assert len(_events(store)) == 1
    assert requested_ranges == [2]
    assert streamed_revisions == [2]
    mark = {"seq": 0, "marked_at": store.now()}
    assert assemble_digest("p", "me", _events(store), mark, 1)["needs_you"]
    state = GraphState(revision=1)
    boundaries[:] = [(GraphState(), patch.model_copy(update={"summary": "Restored"}), state)]
    projector._project_history("p", "main", history)
    assert [event["kind"] for event in _events(store)] == ["graph_change", "reset"]
    result = assemble_digest("p", "me", _events(store), mark, 2)
    assert result["needs_you"] == result["changed"] == []
    projector._project_history("p", "main", history)
    assert len(_events(store)) == 2
    with store.connection() as conn:
        accepted_head = tuple(conn.execute("SELECT revision,patch_id FROM digest_heads").fetchone())
    boundaries.append((state, _patch(2, admission="rejected"), state))
    projector._project_history("p", "main", history)
    assert len(_events(store)) == 2
    with store.connection() as conn:
        assert (
            tuple(conn.execute("SELECT revision,patch_id FROM digest_heads").fetchone())
            == accepted_head
        )


def test_slower_projection_cannot_move_checkpoint_backward(tmp_path):
    store = _project_store(tmp_path)
    initial, first, second = GraphState(), GraphState(revision=1), GraphState(revision=2)
    boundaries = [(initial, _patch(), first)]
    history = _engine(boundaries)
    fast = DigestProjector(store, None, admission=RuntimeAdmissionGate())
    slow = DigestProjector(store, None, admission=RuntimeAdmissionGate())
    fast._project_history("p", "main", history)
    newer_head = None

    def delayed_steps(generation, head, *, from_revision):
        nonlocal newer_head
        stale = history._steps(generation, head, from_revision=from_revision)
        boundaries.append((first, _patch(2), second))
        fast._project_history("p", "main", history)
        with store.connection() as conn:
            newer_head = tuple(
                conn.execute("SELECT revision,patch_id FROM digest_heads").fetchone()
            )
        return stale

    slow._project_history(
        "p",
        "main",
        cast(
            ProjectHistoryEngine,
            SimpleNamespace(snapshot=history.snapshot, _steps=delayed_steps),
        ),
    )
    with store.connection() as conn:
        assert (
            tuple(conn.execute("SELECT revision,patch_id FROM digest_heads").fetchone())
            == newer_head
        )
    assert newer_head[0] == 2
    assert [event["kind"] for event in _events(store)] == ["graph_change"]


def test_mark_checkpoints_main_before_commit_and_restart(manifest, tmp_path):
    """Nothing projects after commit, so restart must recover it from the durable head."""
    from rcp.digest import read_digest

    from .helpers import append_fixture_patch, create_named_app, seed_patch

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store, catalog = app.state.background_tasks.store, app.state.catalog
    project_id, user_id = app.state.default_project_id, store.local_owner.user_id
    app.state.digest_projector.run_pass()
    assert read_digest(store, catalog, project_id, user_id)["count"] == 0
    append_fixture_patch(catalog.open(project_id), seed_patch())
    DigestProjector(store, catalog, admission=RuntimeAdmissionGate()).run_pass()
    assert read_digest(store, catalog, project_id, user_id)["changed"]


def test_missing_episode_branch_does_not_block_main(manifest, tmp_path):
    """The periodic lag check also tolerates the missing branch."""
    from rcp.digest import read_digest

    from .helpers import append_fixture_patch
    from .test_branch_chats import _app_branch
    from .test_branch_history import _branch_patch

    app, main, episode, _ = _app_branch(manifest, tmp_path)
    store, catalog = app.state.background_tasks.store, app.state.catalog
    project_id, user_id = episode.project_id, store.local_owner.user_id
    app.state.digest_projector.run_pass()
    assert read_digest(store, catalog, project_id, user_id)["count"] == 0
    branch_root = main.history.root / "branches" / episode.graph_target.branch_id
    branch_root.rename(branch_root.with_name("absent-branch-fixture"))
    append_fixture_patch(main, _branch_patch("ev/main-digest"))
    projector = DigestProjector(store, catalog, admission=RuntimeAdmissionGate())
    projector.run_pass()
    assert read_digest(store, catalog, project_id, user_id)["changed"]
    assert not branch_root.exists()
    projector.run_pass()


def test_semantic_touches_and_attention_boundaries(tmp_path):
    store = AppStore(tmp_path / "app.db")
    before = GraphState(nodes={"d/one": _decision(), "d/two": _decision("d/two")})
    edge = Edge(id="e/one", source="d/one", target="d/two", relation="informs")
    after = before.model_copy(deep=True)
    after.edges[edge.id] = edge
    assert graph_event(store, "p", "main", before, _patch(), after)["node_ids"] == [
        "d/one",
        "d/two",
    ]
    removed = before.model_copy(deep=True)
    del removed.nodes["d/two"]
    assert graph_event(store, "p", "main", before, _patch(), removed)["node_ids"] == ["d/two"]
    proposal = Proposal(
        id="p/one", title="Review", card=GatedCard(), ops=[], related_node_ids=["d/one"]
    )
    proposed = before.model_copy(deep=True)
    proposed.proposals[proposal.id] = proposal
    event = graph_event(store, "p", "main", before, _patch(), proposed)
    assert event["node_ids"] == ["d/one"] and event["payload"]["attention"][0]["kind"] == "proposal"
    for old, new in [
        (None, "ready"),
        ("open", "ready"),
        ("decided", "revisit"),
        ("ready", "ready"),
    ]:
        initial = GraphState(nodes={"d/one": _decision(status=old)}) if old else GraphState()
        final = GraphState(
            nodes={"d/one": _decision(status=new).model_copy(update={"title": "Changed"})}
        )
        entries = graph_event(store, "p", "main", initial, _patch(), final)["payload"]["attention"]
        assert bool(entries) == (old != new)


def test_attribution_precedence_and_missing_task(tmp_path):
    store = AppStore(tmp_path / "app.db")
    human = authorized_human(store)
    patch = _patch().model_copy(
        update={"producer": "human", "author": "human", "authorized_by": human, "kind": "refresh"}
    )
    assert attribution(store, "p", patch)["source_kind"] == "member"
    assert (
        attribution(store, "p", patch.model_copy(update={"authorized_by": None}))["source_kind"]
        == "unattributed"
    )
    assert (
        attribution(store, "p", _patch().model_copy(update={"producer": "system"}))["source_kind"]
        == "system"
    )
    assert attribution(store, "p", _patch(task_id="missing"))["source_kind"] == "agent"
    assert (
        attribution(store, "p", _patch().model_copy(update={"kind": "refresh"}))["source_kind"]
        == "ingestion"
    )
    task = SimpleNamespace(
        kind="project_chat", request={"chat_id": "chat", "mode": "work"}, authorized_by=human
    )
    store.agent_task = lambda _: task
    chat = attribution(store, "p", _patch(task_id="task"))
    assert (chat["source_kind"], chat["actor_user_id"]) == ("chat", human.user_id)
    store.consolidation_run_for_operation = lambda _: SimpleNamespace(
        operation_id="task",
        run_id="run",
        report_artifact_id="report",
        graph_target=GraphTargetRef(kind="branch", branch_id="branch"),
    )
    consolidated = attribution(store, "p", _patch(task_id="task"))
    assert consolidated["source_kind"] == "consolidation"
    assert "/targets/branch%3Abranch/" in consolidated["deep_link"]
    merge = SimpleNamespace(episode_id="episode")
    assert (
        attribution(store, "p", _patch(task_id="task").model_copy(update={"branch_merge": merge}))[
            "source_kind"
        ]
        == "episode"
    )


@pytest.mark.parametrize("legacy", [True, False])
def test_grouping_excludes_own_edit_retains_agent_touch_and_suppresses_merged_branch(
    tmp_path, legacy
):
    store = AppStore(tmp_path / "app.db")
    base = GraphState()
    live = GraphState(nodes={"d/one": _decision()})
    event = graph_event(store, "p", "main", base, _patch(), live)
    event.update(seq=1, source_key="agent:one")
    own = dict(
        event,
        seq=2,
        source_key="member:me",
        actor_user_id="me",
        payload=dict(event["payload"], source_kind="member"),
    )
    merge = dict(
        event,
        seq=3,
        source_key="episode:episode",
        payload=dict(
            event["payload"],
            source_kind="episode",
            merged_branch_revision=4,
            non_node_edits=1,
            edited_node_ids=[],
        ),
        node_ids=[],
    )
    branch = dict(
        event,
        seq=4,
        kind="branch_change",
        item_id="4",
        payload=dict(episode_id="episode", title="Episode", edits=2, deep_link=None),
    )
    if not legacy:
        cast(dict, merge["payload"])["merged_branch_id"] = "independent-branch"
        cast(dict, branch["payload"])["branch_id"] = "independent-branch"
    with store.connection() as conn:
        conn.execute("BEGIN")
        stored_merge: dict = {key: value for key, value in merge.items() if key != "seq"}
        append_digest_event(conn, **stored_merge)
        target = "episode" if legacy else "independent-branch"
        assert _merged_revision(conn, "p", f"branch:{target}") == 4
    result = assemble_digest(
        "p", "me", [event, own, merge, branch], {"seq": 0, "marked_at": "now"}, 4, live
    )
    assert result["changed_node_ids"] == ["d/one"]
    assert result["changed"][0]["node_ids"] == ["d/one"]
    assert len(result["changed"]) == 2


def test_branch_reset_drops_replaced_history_but_keeps_operational_attention(tmp_path):
    """A run's edits are its branch's changes, never main's."""
    store = AppStore(tmp_path / "app.db")
    live = GraphState(nodes={"d/one": _decision()})
    branch = graph_event(store, "p", "branch:b", GraphState(), _patch(), live)
    branch.update(seq=1, item_id="1")
    branch["payload"].update(episode_id="b", title="E", edits=1)
    waiting = dict(
        branch, seq=2, kind="episode_attention", item_id="b", payload=dict(active=True, title="E")
    )
    reset = dict(branch, seq=3, kind="reset", payload={})
    mark = {"seq": 0, "marked_at": "now"}
    runs = {"branch:b": "research-b"}
    assert assemble_digest("p", "me", [branch], mark, 1, live, runs=runs)["count"] == 0
    on_branch = assemble_digest("p", "me", [branch], mark, 1, live, runs=runs, target="branch:b")
    assert [group["edits"] for group in on_branch["changed"]] == [1]
    result = assemble_digest(
        "p", "me", [branch, waiting, reset], mark, 3, live, runs=runs, chain=frozenset({"b"})
    )
    assert [item["item_id"] for item in result["needs_you"]] == ["b"]
    assert result["count"] == 1


def test_branch_proposals_and_decisions_need_the_human_on_their_branch(tmp_path):
    store = AppStore(tmp_path / "app.db")
    proposal = Proposal(id="p/one", title="Review", card=GatedCard(), ops=[])
    opened = GraphState(
        nodes={"d/one": _decision(status="ready")}, proposals={proposal.id: proposal}
    )
    mark, runs = {"seq": 0, "marked_at": "now"}, {"branch:run": "research-run"}
    for branch, main_lines in [("branch:run", [("auto_research", "run")]), ("branch:exp", [])]:
        event = graph_event(store, "p", branch, GraphState(), _patch(), opened)
        event["seq"] = 1

        def lines(target, event=event):
            result = assemble_digest("p", "me", [event], mark, 1, runs=runs, target=target)
            return [(item["kind"], item["item_id"]) for item in result["needs_you"]]

        assert lines(branch) == [("decision", "d/one"), ("proposal", "p/one")]
        assert lines("main") == main_lines


def _event(seq, kind, item_id, target="main", **payload):
    return dict(
        seq=seq,
        kind=kind,
        item_id=item_id,
        target=target,
        source_key="",
        source_label="",
        actor_user_id=None,
        node_ids=[],
        payload=payload,
        created_at=f"2026-10-11T00:00:{seq:02d}+00:00",
    )


def test_a_run_surfaces_only_for_what_waits_on_its_branch_never_its_children():
    """Main shows its own question, report, and the run whose question waits; the run's branch shows
    its own. A child episode surfaces its run nowhere, and a continuation keeps its root's branch
    under a new id.
    """
    run, quiet, other = "branch:run", "branch:quiet", "branch:exp"
    events = [
        _event(1, "episode_attention", "child-1", run, active=True, title="Episode"),
        _event(2, "episode_attention", "child-2", quiet, active=True, title="Episode"),
        _event(3, "question_attention", "q-run", run, active=True, title="Which seed?"),
        _event(4, "episode_attention", "exp", other, active=True, title="Episode"),
        _event(5, "question_attention", "q-main", active=True, title="Ship it?"),
        _event(6, "episode_report", "report-run", run, title="Run report"),
        _event(7, "consolidation_report", "night", title="Nightly", report_artifact_id="a"),
        *(
            _event(8 + index, kind, kind, title=kind, status="failed")
            for index, kind in enumerate(
                ["episode_ended", "task_failed", "job_ended", "consolidation_failed"]
            )
        ),
    ]
    mark = {"seq": 0, "marked_at": "now"}
    runs = {run: "research-oct-11", quiet: "research-quiet"}
    chain = frozenset({"run", "quiet", "continuation"})

    def lines(target):
        result = assemble_digest("p", "me", events, mark, 11, runs=runs, target=target, chain=chain)
        return (
            [(item["kind"], item["item_id"]) for item in result["needs_you"]],
            [item["item_id"] for item in result["reports"]],
            result["count"],
        )

    assert lines("main") == ([("question", "q-main"), ("auto_research", "run")], ["night"], 3)
    assert lines(run) == ([("question", "q-run")], ["report-run"], 2)
    assert lines(quiet) == ([], [], 0)
    events.append(_event(12, "episode_attention", "run", run, active=True, title="Episode"))
    assert lines("main")[0] == [("question", "q-main"), ("auto_research", "run")]
    assert lines(run)[0] == [("question", "q-run"), ("auto_research", "run")]
    assert lines(other) == ([("episode", "exp")], [], 1)
    events.append(_event(13, "episode_attention", "continuation", quiet, active=True, title="E"))
    assert ("auto_research", "quiet") in lines("main")[0]


def test_an_archived_branch_needs_nothing_on_main_or_itself():
    run = "branch:run"
    events = [
        _event(1, "question_attention", "q-run", run, active=True, title="Which seed?"),
        _event(2, "question_attention", "q-main", active=True, title="Ship it?"),
    ]
    mark = {"seq": 0, "marked_at": "now"}

    def needs(target, archived):
        result = assemble_digest(
            "p", "me", events, mark, 2, runs={run: "r"}, target=target, archived=archived
        )
        return [(item["kind"], item["item_id"]) for item in result["needs_you"]]

    assert needs("main", frozenset()) == [("question", "q-main"), ("auto_research", "run")]
    assert needs("main", frozenset({run})) == [("question", "q-main")]
    assert needs(run, frozenset({run})) == []


def test_branch_accepted_hook_projects_without_main_changes(manifest, tmp_path):
    """A crash loses the signal but must not silently baseline a newly discovered branch; the cheap
    branch-head lag check repairs a missed signal.
    """
    from rcp.digest import read_digest

    from .test_branch_chats import _app_branch
    from .test_branch_history import _branch_patch

    app, main, episode, root = _app_branch(manifest, tmp_path)
    store = app.state.background_tasks.store
    projector = app.state.digest_projector
    projector._project_history(episode.project_id, "main", main.history_engine)
    user_id = store.local_owner.user_id
    assert read_digest(store, app.state.catalog, episode.project_id, user_id)["count"] == 0
    main_revision = main.history.current_accepted_revision()
    branch = main.for_graph_target(episode.graph_target).history
    branch.append(
        _branch_patch("ev/digest").model_copy(update={"source_operation_id": root.operation_id})
    )
    projector = DigestProjector(store, app.state.catalog, admission=RuntimeAdmissionGate())
    projector.run_pass()
    branch_id = episode.graph_target.branch_id
    result = read_digest(store, app.state.catalog, episode.project_id, user_id, branch_id)
    assert main.history.current_accepted_revision() == main_revision
    assert [group["edits"] for group in result["changed"]] == [1]
    assert read_digest(store, app.state.catalog, episode.project_id, user_id)["count"] == 0
    store.catch_up_digest(episode.project_id, user_id, result["cursor"])
    projector.run_pass()
    assert (
        read_digest(store, app.state.catalog, episode.project_id, user_id, branch_id)["count"] == 0
    )
    app.state.catalog.on_accepted_branch_transition = None
    branch.append_batch_from_state(
        lambda _state: [
            _branch_patch("ev/digest-missed").model_copy(
                update={"source_operation_id": root.operation_id}
            )
        ]
    )
    projector.run_pass()
    result = read_digest(store, app.state.catalog, episode.project_id, user_id, branch_id)
    assert [group["edits"] for group in result["changed"]] == [1]


def test_first_pass_baselines_existing_branches_before_main(manifest, tmp_path):
    """Branch history predating the digest, as on an upgraded project, is baselined first even when
    a main signal drives the pass.
    """
    from rcp.digest import read_digest

    from .test_branch_chats import _app_branch
    from .test_branch_history import _branch_patch

    app, main, episode, root = _app_branch(manifest, tmp_path)
    store = app.state.background_tasks.store
    main.for_graph_target(episode.graph_target).history.append(
        _branch_patch("ev/old").model_copy(update={"source_operation_id": root.operation_id})
    )
    projector = DigestProjector(store, app.state.catalog, admission=RuntimeAdmissionGate())
    projector.reconcile_project(episode.project_id, targets={"main"})
    user_id = store.local_owner.user_id
    assert read_digest(store, app.state.catalog, episode.project_id, user_id)["count"] == 0
    projector.run_pass()
    assert read_digest(store, app.state.catalog, episode.project_id, user_id)["count"] == 0


def test_episode_needing_action_after_the_first_mark_reaches_the_digest(
    manifest, tmp_path, monkeypatch
):
    """The member's mark lands before the projector's episode pass."""
    import rcp.digest as digest

    from .test_branch_chats import _app_branch

    app, _, episode, _ = _app_branch(manifest, tmp_path)
    store = app.state.background_tasks.store
    user_id = store.local_owner.user_id
    real = digest._episode_attention
    needs = {"value": False}

    def attention(store, project_id, episode_ids=None):
        episodes, active = real(store, project_id, episode_ids)
        return episodes, dict.fromkeys(active, needs["value"])

    monkeypatch.setattr(digest, "_episode_attention", attention)
    projector = DigestProjector(store, app.state.catalog, admission=RuntimeAdmissionGate())
    projector.reconcile_project(episode.project_id)
    digest.read_digest(store, app.state.catalog, episode.project_id, user_id)
    needs["value"] = True
    projector.run_pass()
    result = digest.read_digest(store, app.state.catalog, episode.project_id, user_id)
    [item] = result["needs_you"]
    name = store.branch_names(episode.project_id)[episode.graph_target.branch_id]
    assert (item["kind"], item["item_id"], item["title"]) == (
        "auto_research",
        episode.graph_target.branch_id,
        name,
    )
    assert f"chat={episode.episode_id}" in item["deep_link"]
    assert f"branch_id={episode.graph_target.branch_id}" in item["deep_link"]


def test_an_unchanged_episode_pass_takes_no_write_lock(manifest, tmp_path, monkeypatch):
    import rcp.digest as digest

    from .test_branch_chats import _app_branch

    app, _, episode, _ = _app_branch(manifest, tmp_path)
    store = app.state.background_tasks.store
    real = digest._episode_attention
    needs = {"value": False}

    def attention(store, project_id, episode_ids=None):
        episodes, active = real(store, project_id, episode_ids)
        return episodes, dict.fromkeys(active, needs["value"])

    monkeypatch.setattr(digest, "_episode_attention", attention)
    projector = DigestProjector(store, app.state.catalog, admission=RuntimeAdmissionGate())
    projector.reconcile_project(episode.project_id)
    statements: list[str] = []
    monkeypatch.setattr(store, "connection", traced_connection(store.connection, statements.append))
    projector._observe_episodes(episode.project_id)
    assert "BEGIN IMMEDIATE" not in statements
    needs["value"] = True
    projector._observe_episodes(episode.project_id)
    assert "BEGIN IMMEDIATE" in statements
    with store.connection() as connection:
        (revision,) = connection.execute(
            "SELECT revision FROM digest_heads WHERE project_id=? AND target=?",
            (episode.project_id, "episode:" + episode.episode_id),
        ).fetchone()
    assert revision == 1


def test_a_standalone_experiment_is_named_by_its_node_on_its_own_branch(
    manifest, tmp_path, monkeypatch
):
    import rcp.digest as digest

    from .test_branch_chats import _app_branch

    app, _, episode, _ = _app_branch(manifest, tmp_path, owner_mode="experiment_loop")
    real = digest._episode_attention
    needs = {"value": False}

    def attention(store, project_id, episode_ids=None):
        episodes, active = real(store, project_id, episode_ids)
        return episodes, dict.fromkeys(active, needs["value"])

    monkeypatch.setattr(digest, "_episode_attention", attention)
    app.state.digest_projector.run_pass()
    client = signed_in_client(app)
    url = f"/api/projects/{episode.project_id}/digest"
    assert client.get(url).json()["count"] == 0
    needs["value"] = True
    app.state.digest_projector.run_pass()
    branch = client.get(url, params={"branch_id": episode.graph_target.branch_id}).json()
    [item] = branch["needs_you"]
    assert (item["kind"], item["title"]) == ("episode", "Bounded loop")
    assert item["deep_link"].startswith(f"#/projects/{episode.project_id}?view=runs&experiment=")
    assert client.get(url).json()["needs_you"] == []
    assert client.get(url, params={"branch_id": "missing"}).status_code == 404


def test_viewer_does_not_see_their_own_chat_agent_edits_once_read(tmp_path):
    """A Work turn the member asked for leaves their digest once their chat read marker reaches it;
    one that finished after they left stays news until read. A teammate always sees it.
    """
    store = _project_store(tmp_path)
    live = GraphState(nodes={"d/one": _decision()})
    event = graph_event(store, "p", "main", GraphState(), _patch(), live)
    event.update(seq=1, source_key="agent:one", created_at="2026-10-07T10:00:00+00:00")
    own_chat = dict(
        event,
        seq=2,
        source_key="chat:mine",
        actor_user_id="me",
        created_at="2026-10-07T12:00:00+00:00",
        payload=dict(event["payload"], source_kind="chat"),
    )
    mark = {"seq": 0, "marked_at": "now"}

    def groups(user, reads):
        result = assemble_digest("p", user, [event, own_chat], mark, 2, live, reads)
        return [group["source_key"] for group in result["changed"]]

    seen = {"baseline": None, "reads": {"mine": "2026-10-07T12:00:05.000000+00:00"}}
    unseen = {"baseline": None, "reads": {"mine": "2026-10-07T11:00:00.000000+00:00"}}
    assert groups("me", seen) == ["agent:one"]
    assert groups("me", unseen) == ["chat:mine"]
    assert groups("me", {"baseline": None, "reads": {}}) == ["chat:mine"]
    assert groups("me", {"baseline": "2026-10-08T00:00:00+00:00", "reads": {}}) == ["agent:one"]
    assert groups("teammate", seen) == ["chat:mine"]

    store.mark_chat_read("p", "mine", "me", datetime(2026, 10, 7, 12, 0, 5, tzinfo=UTC))
    store.mark_chat_read("p", "mine", "teammate", datetime(2026, 10, 7, 9, tzinfo=UTC))
    markers = store.chat_read_markers("p", "me")
    assert markers["reads"] == {"mine": "2026-10-07T12:00:05.000000+00:00"}
    assert groups("me", markers) == ["agent:one"]


def test_failing_project_retries_on_the_next_recheck_not_at_once(tmp_path):
    store = _project_store(tmp_path)
    projector = DigestProjector(store, None, admission=RuntimeAdmissionGate())
    projector._dirty = set()
    attempts = []

    def fail(project_id, targets=None):
        attempts.append(targets)
        raise RuntimeError("state unavailable")

    projector.reconcile_project = fail
    projector.signal("p")
    projector._wake.clear()
    projector.run_pass()

    assert not projector._wake.is_set()
    projector.run_pass()
    assert attempts == [{"main"}, {"main"}]


def test_deleted_reports_leave_digest_and_count(manifest, tmp_path):
    import hashlib

    from rcp.digest import digest_counts, read_digest

    from .episode_report_helpers import stored_report
    from .helpers import create_named_app
    from .test_consolidation_storage_api import _report
    from .test_episode_report import _setup_report

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    history = app.state.catalog.open(project_id).history
    app.state.digest_projector._project_history(project_id, "main", history.history_engine)
    user_id = store.local_owner.user_id
    assert read_digest(store, app.state.catalog, project_id, user_id)["count"] == 0
    _service, _store, request, _execution, _stage = _setup_report(
        manifest, tmp_path, store=store, project_id=project_id
    )
    attempt = store.allocate_episode_report_attempt(request.episode_id)
    html = "<h1>Report</h1>"
    report = stored_report(
        store,
        html=html,
        report_id="episode-report",
        episode_id=request.episode_id,
        attempt_id=attempt.attempt_id,
        allocation_operation_id="report-allocation",
        ending="completed",
        sha256=hashlib.sha256(html.encode()).hexdigest(),
        created_at=store.now(),
    )
    store.finish_episode_report_ready(attempt.attempt_id, report)
    run = _report(store, project_id)
    store.resolve_consolidation_run(
        project_id, run.run_id, state="kept", resolved_by=authorized_human(store)
    )
    before = read_digest(store, app.state.catalog, project_id, user_id)
    assert {item["kind"] for item in before["reports"]} == {
        "episode_report",
        "consolidation_report",
    }
    count = digest_counts(store, [project_id], user_id)[project_id]
    store.delete_artifact(project_id, report.artifact_id)
    store.delete_artifact(project_id, run.report_artifact_id)
    after = read_digest(store, app.state.catalog, project_id, user_id)
    assert after["reports"] == []
    assert after["count"] == count - 2 == digest_counts(store, [project_id], user_id)[project_id]


def test_human_branch_inventory_projects_its_changes_and_archive(tmp_path):
    from rcp.digest import _archived_branches

    store = _project_store(tmp_path)
    branch_id = str(uuid.uuid4())
    store.create_graph_branch(
        project_id="p",
        branch_id=branch_id,
        owner_episode_id=None,
        parent_head=GraphHeadRef(revision=0),
        created_by=f"human:{branch_id}",
        name="human-fork",
    )
    projector = DigestProjector(store, None, admission=RuntimeAdmissionGate())
    assert projector._branch_targets("p") == {f"branch:{branch_id}": branch_id}
    event = graph_event(
        store,
        "p",
        f"branch:{branch_id}",
        GraphState(),
        _patch(),
        GraphState(revision=1, nodes={"d/one": _decision()}),
    )
    assert event["payload"]["branch_id"] == branch_id
    assert event["payload"]["episode_id"] is None
    event["seq"] = 1
    result = assemble_digest(
        "p", "viewer", [event], {"seq": 0, "marked_at": "now"}, 1, target=f"branch:{branch_id}"
    )
    assert len(result["changed"]) == 1
    store.set_branch_archived("p", branch_id, archived=True)
    with store.connection() as conn:
        assert _archived_branches(conn, "p") == {f"branch:{branch_id}"}


def test_old_digest_chat_group_uses_live_name_then_stored_fallback(tmp_path):
    from rcp.digest import _assemble_current

    store = _project_store(tmp_path)
    event = _event(1, "graph_change", "1", edits=1, source_kind="chat")
    event.update(source_key="chat:c1", source_label="Old writer")
    with store.connection() as connection:
        connection.execute("BEGIN")
        append_digest_event(
            connection, project_id="p", **{k: v for k, v in event.items() if k != "seq"}
        )

    def label():
        return _assemble_current(store, "p", "viewer", _events(store), None, 1)["changed"][0][
            "label"
        ]

    assert label() == "Old writer"
    store.set_chat_title("p", "c1", store.local_owner.user_id, "Renamed")
    assert label() == "Renamed"
    with store.connection() as connection:
        connection.execute("DELETE FROM chat_display WHERE project_id='p' AND chat_id='c1'")
    assert label() == "Old writer"
