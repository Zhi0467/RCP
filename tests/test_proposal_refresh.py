from __future__ import annotations

import asyncio
import threading
import uuid

import pytest

from rcp.agents import AgentEvent
from rcp.agents.launcher import ProviderReadiness
from rcp.core.attention import project_graph_attention
from rcp.core.models import GatedCard, Proposal
from rcp.core.validation.proposals import proposal_is_stale
from rcp.providers.base import ModelChoice
from rcp.runs.proposal_refresh import proposal_refresh_key
from tests.helpers import (
    append_fixture_patch,
    create_named_app,
    seed_patch,
    signed_in_client,
    wait_for_task,
)
from tests.lifecycles.proposals import EV, HYP, PROPOSAL, append_agent_patch, file_proposal
from tests.test_api_tasks import _event_frame


@pytest.fixture
def filed(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    file_proposal(app.state.service)
    return app


def _reword_evidence(service):
    append_agent_patch(
        service,
        [{"op": "update_nodes", "nodes": [{"id": EV, "changes": {"observation": "Narrower."}}]}],
    )


def test_rewording_cause_evidence_stales_rule_two_and_newer_proposals(filed):
    service = filed.state.service
    proposal = service.history.state().proposals[PROPOSAL]
    assert proposal.dependency_rule == 2
    assert project_graph_attention(service.history.state()).stale_proposal_ids == []

    _reword_evidence(service)

    state = service.history.state()
    assert project_graph_attention(state).stale_proposal_ids == [PROPOSAL]
    merge_review = proposal.model_copy(update={"dependency_rule": 3})
    assert proposal_is_stale(state, merge_review)
    legacy = Proposal.model_validate(proposal.model_dump(mode="json") | {"dependency_rule": 1})
    assert not proposal_is_stale(state, legacy)


def test_refresh_starts_one_light_work_chat_only_when_stale(filed):
    service = filed.state.service
    store = filed.state.background_tasks.store
    launches = []

    async def stream(project_id, kind, request, execution):
        launches.append(kind)
        yield _event_frame(AgentEvent(event="done"))

    filed.state.background_tasks.stream = stream
    catalog = ProviderReadiness(
        provider=service.resolve_agent_profile("node_chat").provider,
        installed=True,
        authenticated=True,
        models=[ModelChoice(id="probed", label="Probed", reasoning=["minimal", "low", "high"])],
    )
    service.launcher.cached_readiness = lambda *_args, **_kwargs: catalog
    client = signed_in_client(filed)
    url = f"/api/projects/{filed.state.default_project_id}/proposals/{PROPOSAL}/refresh"

    fresh = client.post(url, json={})
    assert fresh.status_code == 409
    assert fresh.json()["detail"]["code"] == "proposal_not_stale"

    project_id = filed.state.default_project_id
    preclaim = client.post(
        f"/api/projects/{project_id}/tasks/node_chat",
        json={"node_id": HYP, "chat_id": str(uuid.uuid4()), "mode": "work", "message": "Mine."},
        headers={"Idempotency-Key": str(proposal_refresh_key(PROPOSAL))},
    )
    assert preclaim.status_code == 422

    _reword_evidence(service)
    result = client.post(url, json={}).json()
    assert client.post(url, json={}).json() == result

    task = wait_for_task(store, result["operation_id"], expect="succeeded")
    assert task.kind == "node_chat"
    assert task.request["mode"] == "work"
    assert task.request["node_id"] == HYP
    assert task.request["chat_id"] == result["chat_id"]
    assert task.request["reasoning"] == "minimal"
    assert task.request["invoked_skill_ids"] == ["evidence-triage"]
    assert PROPOSAL in task.request["message"] and EV in task.request["message"]
    assert launches == ["node_chat"]

    append_agent_patch(
        service,
        [{"op": "withdraw_proposals", "proposals": [{"id": PROPOSAL, "reason": "Refiled."}]}],
    )
    assert client.post(url, json={}).json() == result
    with store.connection() as connection:
        connection.execute("UPDATE client_requests SET user_id='another-member'")
    assert client.post(url, json={}).json() == result


def test_cause_evidence_counts_when_its_edge_follows_the_proposal(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    append_fixture_patch(service, seed_patch())
    append_agent_patch(
        service,
        [
            {
                "op": "create_proposals",
                "proposals": [
                    {
                        "id": PROPOSAL,
                        "title": "Activate the replanning hypothesis",
                        "card": {
                            "situation_cold": "s",
                            "why_human_now": "w",
                            "consequences": "c",
                            "decision_needed": "d",
                        },
                        "ops": [
                            {
                                "op": "update_nodes",
                                "intent": "status_change",
                                "nodes": [
                                    {
                                        "id": HYP,
                                        "changes": {"status": "active"},
                                        "cause": {"kind": "evidence_edge", "ref_id": "edge/replan"},
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
            {
                "op": "create_nodes",
                "nodes": [
                    {
                        "id": EV,
                        "type": "evidence",
                        "title": "Replanning ablation",
                        "observation": "Replanning recovers most plasticity.",
                        "origin": "analytic",
                    }
                ],
            },
            {
                "op": "create_edges",
                "edges": [
                    {
                        "id": "edge/replan",
                        "source": EV,
                        "target": HYP,
                        "relation": "supports",
                        "assessment": {"relevance": "direct", "weight": "moderate"},
                    }
                ],
            },
        ],
    )
    assert project_graph_attention(service.history.state()).stale_proposal_ids == []
    _reword_evidence(service)
    assert project_graph_attention(service.history.state()).stale_proposal_ids == [PROPOSAL]


def test_a_stale_form_work_cannot_file_is_not_refreshable(filed):
    service = filed.state.service
    state = service.history.state()
    hypothesis = state.nodes[HYP].model_copy(update={"updated_rev": state.revision + 1})
    standing = Proposal(
        id="prop/merge-standing",
        title="Accept the hypothesis",
        card=GatedCard(decision_needed="d"),
        ops=[
            {
                "op": "set_standing",
                "intent": "standing_change",
                "node_id": HYP,
                "standing": "accepted",
            }
        ],
        related_node_ids=[HYP],
        raised_rev=state.revision,
    )
    filed_ops = state.proposals[PROPOSAL].ops
    bundle = state.proposals[PROPOSAL].model_copy(
        update={"id": "prop/merge-bundle", "ops": [*filed_ops, *filed_ops]}
    )
    legacy = standing.model_copy(
        update={
            "id": "prop/replay-legacy",
            "ops": Proposal.model_validate(
                {
                    **standing.model_dump(mode="json"),
                    "ops": [
                        {"op": "upsert_glossary", "intent": "legacy_upsert_glossary", "terms": []}
                    ],
                }
            ).ops,
        }
    )
    orphan = Proposal.model_validate_json(
        state.proposals[PROPOSAL]
        .model_dump_json()
        .replace(PROPOSAL, "prop/orphan")
        .replace(HYP, "hyp/gone")
        .replace(EV, "ev/gone")
    )
    others = {item.id: item for item in (standing, bundle, legacy, orphan)}
    moved = state.model_copy(
        update={
            "nodes": {**state.nodes, HYP: hypothesis},
            "proposals": {**state.proposals, **others},
        }
    )
    attention = project_graph_attention(moved)
    assert attention.stale_proposal_ids == sorted([PROPOSAL, *others])
    assert attention.refreshable_proposal_ids == [PROPOSAL]


def test_a_refresh_chat_opens_before_its_turn_writes_anything(filed):
    service = filed.state.service
    store = filed.state.background_tasks.store
    release = threading.Event()

    async def stream(project_id, kind, request, execution):
        await asyncio.to_thread(release.wait, 30)
        yield _event_frame(AgentEvent(event="done"))

    filed.state.background_tasks.stream = stream
    client = signed_in_client(filed)
    project_id = filed.state.default_project_id
    _reword_evidence(service)
    result = client.post(f"/api/projects/{project_id}/proposals/{PROPOSAL}/refresh", json={})
    try:
        opened = client.get(f"/api/projects/{project_id}/chats/{result.json()['chat_id']}")
        assert opened.status_code == 200
        assert opened.json()["messages"] == []
    finally:
        release.set()
    wait_for_task(store, result.json()["operation_id"], expect="succeeded")


def test_a_stale_proposal_an_episode_raised_starts_one_refresh_chat(filed):
    from rcp.service import RunRequest, resolve_dispatch_authority
    from rcp.storage import AgentTaskRecord
    from tests.helpers import authorized_human, wait_until
    from tests.lifecycles.proposals import proposal_filing

    service = filed.state.service
    store = filed.state.background_tasks.store
    project_id = filed.state.default_project_id
    launches = []
    release = threading.Event()

    async def stream(project_id, kind, request, execution):
        launches.append(request.message)
        await asyncio.to_thread(release.wait, 30)
        yield _event_frame(AgentEvent(event="done"))

    filed.state.background_tasks.stream = stream
    member = authorized_human(filed)
    [runner, *_] = [
        thread
        for thread in store.ensure_agent_threads(
            member.user_id, [project_id], default_names=("Runner",)
        )
        if thread.project_id == project_id
    ]
    request = RunRequest(
        chat_scope="node", node_id=HYP, chat_id=runner.thread_id, message="Run.", mode="work"
    )
    store.create_agent_task(
        AgentTaskRecord(
            operation_id="episode-turn",
            project_id=project_id,
            kind="node_chat",
            status="succeeded",
            request=request.model_dump(mode="json"),
            created_at=store.now(),
            updated_at=store.now(),
            status_message="Done",
            authorized_by=member,
            dispatch_authority=resolve_dispatch_authority("node_chat", request),
        )
    )
    append_agent_patch(
        service, [proposal_filing("prop/episode")], source_operation_id="episode-turn"
    )

    catalog = filed.state.catalog
    _reword_evidence(service)
    catalog.on_accepted_transition(project_id, 0)

    key = str(proposal_refresh_key("prop/episode"))
    receipt = wait_until(lambda: store.client_request(project_id, key), timeout=10)
    client = signed_in_client(filed)

    def card():
        cards = client.get(f"/api/projects/{project_id}/cards").json()["proposal_cards"]
        return next(c for c in cards if c["proposal"]["id"] == "prop/episode")

    try:
        chat_id = store.agent_task(receipt.operation_id).request["chat_id"]
        assert wait_until(lambda: card()["refreshing_chat_id"]) == chat_id
    finally:
        release.set()
    task = wait_for_task(store, receipt.operation_id, expect="succeeded")
    assert card()["refreshing_chat_id"] is None
    assert task.authorized_by.user_id == member.user_id
    assert "prop/episode" in task.request["message"]
    background = filed.state.background_tasks
    catalog.on_accepted_transition(project_id, 0)
    wait_until(
        lambda: not background._deferred_pass_timers and not background._deferred_passes_running
    )
    assert [message for message in launches if "prop/episode" in message] == [
        task.request["message"]
    ]
