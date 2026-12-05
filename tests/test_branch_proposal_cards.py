from __future__ import annotations

import uuid
from urllib.parse import quote

import pytest

from rcp.agents import AgentEvent
from rcp.core.models import Patch
from rcp.core.transition_models import GraphTargetRef
from tests import test_branch_merge_api as merge_api
from tests.helpers import authorized_human, wait_for_task
from tests.lifecycles.proposals import EV, PROPOSAL, file_proposal, proposal_filing
from tests.test_api_tasks import _event_frame

_REWORD = [{"op": "update_nodes", "nodes": [{"id": EV, "changes": {"observation": "N."}}]}]


def _agent(ops, operation_id=None):
    return Patch(
        kind="work",
        author="agent",
        summary="Agent change.",
        run_truth_scope=["repo-a"],
        repositories_read=["repo-a"],
        source_operation_id=operation_id,
        ops=ops,
    )


def _branch_turn(store, project_id, operation_id, human, chat_id, branch_id):
    """A finished Work turn of a shared chat on a graph branch."""
    from rcp.service import RunRequest, resolve_dispatch_authority
    from rcp.storage import AgentTaskRecord

    request = RunRequest(
        chat_scope="project",
        chat_id=chat_id,
        message="File it.",
        mode="work",
        provider="codex",
        run_truth_scope=["repo-a"],
    )
    store.create_agent_task(
        AgentTaskRecord(
            operation_id=operation_id,
            project_id=project_id,
            kind="project_chat",
            graph_target=GraphTargetRef(kind="branch", branch_id=branch_id),
            status="succeeded",
            request=request.model_dump(mode="json"),
            created_at=store.now(),
            updated_at=store.now(),
            status_message="Done",
            authorized_by=human,
            dispatch_authority=resolve_dispatch_authority("project_chat", request),
        )
    )


@pytest.fixture
def merge_branch(manifest, tmp_path, monkeypatch):
    seed = merge_api.append_fixture_patch

    def seeded(service, patch, **kwargs):
        result = seed(service, patch, **kwargs)
        file_proposal(service)
        return result

    monkeypatch.setattr(merge_api, "append_fixture_patch", seeded)
    harness = merge_api._create_branch_harness(manifest, tmp_path, change="none")
    harness.app.state.catalog.on_accepted_transition = None
    harness.app.state.catalog.on_accepted_branch_transition = None
    return harness


def _branch_proposal(harness, *, stale=False):
    """A shared chat on the episode branch files `prop/branch` there; returns the chat."""
    chat_id = str(uuid.uuid4())
    branch_id = harness.branch.graph_target.branch_id
    human = authorized_human(harness.app)
    _branch_turn(harness.store, harness.project_id, "turn-b", human, chat_id, branch_id)
    harness.branch.append(_agent([proposal_filing("prop/branch")], "turn-b"))
    if stale:
        harness.branch.append(_agent(_REWORD, "turn-b"))
    return chat_id


def _listed(harness):
    cards = harness.client.get(f"/api/projects/{harness.project_id}/cards").json()
    return {
        (card["proposal"]["id"], GraphTargetRef.model_validate(card["graph_target"]).key)
        for card in cards["proposal_cards"]
    }


def _merge_keeping_the_branch_open(harness):
    merged = harness.client.post(
        f"/api/projects/{harness.project_id}/episodes/{harness.episode.episode_id}/merge",
        json={},
    )
    assert merged.status_code == 202, merged.text
    with harness.store.connection() as connection:
        connection.execute("UPDATE graph_branches SET archived=0")


def _decide(harness, proposal_id, branch_id=None):
    return harness.client.post(
        f"/api/approval-cards/proposals/{harness.project_id}/{quote(proposal_id, safe='')}",
        json={"decision": "rejected", "branch_id": branch_id},
    )


def _park(harness, proposal_id, parked, branch_id=None):
    return harness.client.post(
        f"/api/projects/{harness.project_id}/proposals/{proposal_id}/park",
        json={"parked": parked, "branch_id": branch_id},
    )


def test_a_branch_chat_proposal_draws_on_its_branch_then_once_on_main_after_merge(
    merge_branch,
):
    from rcp.runs.approval_cards import card_targets, chats_with_pending_proposals

    harness = merge_branch
    chat_id = _branch_proposal(harness)
    branch = harness.branch.graph_target

    assert _listed(harness) == {(PROPOSAL, "main"), ("prop/branch", branch.key)}
    [card] = harness.client.get(f"/api/projects/{harness.project_id}/chats/{chat_id}/cards").json()[
        "proposal_cards"
    ]
    assert (card["thread_id"], card["graph_target"]) == (chat_id, branch.model_dump(mode="json"))
    assert (
        card["branch_name"] == harness.store.graph_branch(harness.project_id, branch.branch_id).name
    )
    targets = card_targets(harness.store, harness.service.history, harness.project_id)
    project = harness.store.project(harness.project_id)
    assert chats_with_pending_proposals(harness.store, project, targets) == {chat_id}

    _merge_keeping_the_branch_open(harness)

    assert _listed(harness) == {(PROPOSAL, "main"), ("prop/branch", "main")}
    assert _decide(harness, "prop/branch").status_code == 200
    assert _listed(harness) == {(PROPOSAL, "main")}


def test_a_stale_proposal_the_merge_left_behind_still_draws_on_its_branch(merge_branch):
    harness = merge_branch
    _branch_proposal(harness, stale=True)

    _merge_keeping_the_branch_open(harness)

    assert _listed(harness) == {
        (PROPOSAL, "main"),
        ("prop/branch", harness.branch.graph_target.key),
    }


def test_park_decide_and_refresh_act_on_the_branch_they_name(merge_branch):
    harness = merge_branch
    _branch_proposal(harness, stale=True)
    branch_id = harness.branch.graph_target.branch_id

    assert _park(harness, "prop/branch", True).status_code == 409
    assert _park(harness, "prop/branch", True, branch_id).status_code == 200
    assert _park(harness, PROPOSAL, True, branch_id).status_code == 200
    cards = harness.client.get(f"/api/projects/{harness.project_id}/cards").json()
    parked = {card["proposal"]["id"]: card["parked"] for card in cards["proposal_cards"]}
    assert parked == {PROPOSAL: False, "prop/branch": True}

    launches = []

    async def stream(project_id, kind, request, execution):
        launches.append(kind)
        yield _event_frame(AgentEvent(event="done"))

    harness.app.state.background_tasks.stream = stream
    harness.service.launcher.cached_readiness = lambda *_args, **_kwargs: None
    url = f"/api/projects/{harness.project_id}/proposals/prop/branch/refresh"
    assert harness.client.post(url, json={}).status_code == 409
    refreshed = harness.client.post(url, params={"branch_id": branch_id}, json={})
    assert refreshed.status_code == 200, refreshed.text
    task = wait_for_task(harness.store, refreshed.json()["operation_id"], expect="succeeded")
    assert task.graph_target == harness.branch.graph_target

    assert _decide(harness, "prop/branch", branch_id).status_code == 200
    assert harness.branch.state().proposals["prop/branch"].status == "withdrawn"
    assert harness.service.history.state().proposals[PROPOSAL].status == "pending"


def test_auto_refresh_queues_once_for_a_stale_branch_proposal_while_it_is_drawn(merge_branch):
    from rcp.runs.proposal_auto_refresh import (
        proposal_auto_refresh_due,
        queue_stale_proposal_refreshes,
    )

    harness = merge_branch
    store, catalog, project_id = harness.store, harness.app.state.catalog, harness.project_id
    chat_id = _branch_proposal(harness, stale=True)
    branch_id = harness.branch.graph_target.branch_id

    assert queue_stale_proposal_refreshes(store, catalog, project_id) == [chat_id]
    assert queue_stale_proposal_refreshes(store, catalog, project_id) == []
    [queued] = store.agent_thread_queue(chat_id)
    assert proposal_auto_refresh_due(store, catalog, queued) is True
    _park(harness, "prop/branch", True, branch_id)
    assert proposal_auto_refresh_due(store, catalog, queued) is False
    _park(harness, "prop/branch", False, branch_id)
    assert proposal_auto_refresh_due(store, catalog, queued) is True

    _park(harness, "prop/branch", True, branch_id)
    with store.connection() as connection:
        connection.execute("UPDATE graph_branches SET archived=1")
    assert proposal_auto_refresh_due(store, catalog, queued) is False
    queue_stale_proposal_refreshes(store, catalog, project_id)
    assert store.parked_proposals(project_id) == frozenset()


def test_main_refresh_keys_keep_their_pre_branch_form():
    from rcp.core.models import Proposal
    from rcp.runs.proposal_auto_refresh import proposal_auto_refresh_key
    from rcp.runs.proposal_refresh import proposal_refresh_key

    proposal = Proposal.model_construct(id="prop/a", raised_rev=7)
    branch = GraphTargetRef(kind="branch", branch_id=str(uuid.uuid4()))
    assert proposal_refresh_key("prop/a") == uuid.uuid5(
        uuid.NAMESPACE_URL, "rcp:proposal-refresh:prop/a"
    )
    assert proposal_refresh_key("prop/a", branch.branch_id) != proposal_refresh_key("prop/a")
    assert proposal_auto_refresh_key(proposal, GraphTargetRef()) == (
        "rcp:proposal-auto-refresh:prop/a:7"
    )
    assert proposal_auto_refresh_key(proposal, branch) != proposal_auto_refresh_key(
        proposal, GraphTargetRef()
    )
