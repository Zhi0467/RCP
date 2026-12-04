from __future__ import annotations

from uuid import uuid4

from tests import test_api_questions as api_fixtures
from tests.lifecycles.proposals import (
    EV,
    PROPOSAL,
    append_agent_patch,
    file_proposal,
    proposal_filing,
)
from tests.test_approval_cards import _decide, _raised_proposals, _thread_turn

questions_api = api_fixtures.questions_api

_REWORD = [{"op": "update_nodes", "nodes": [{"id": EV, "changes": {"observation": "N."}}]}]


def _shared_chat_proposal(questions_api, proposal_id="prop/shared"):
    from tests.helpers import authorized_human

    app, _client, store, project_id = questions_api
    service = app.state.catalog.open(project_id)
    if PROPOSAL not in service.history.state().proposals:
        file_proposal(service)
    chat_id = str(uuid4())
    operation_id = f"turn-{chat_id}"
    _thread_turn(store, project_id, operation_id, human=authorized_human(app), thread_id=chat_id)
    append_agent_patch(service, [proposal_filing(proposal_id)], source_operation_id=operation_id)
    return service, chat_id


def _park(client, project_id, proposal_id, parked):
    return client.post(
        f"/api/projects/{project_id}/proposals/{proposal_id}/park", json={"parked": parked}
    )


def _versions(client, project_id):
    body = client.post(
        "/api/resource-watermarks",
        json={
            "client_id": "cards",
            "open": [],
            "due": [project_id],
            "agent_threads": True,
            "agent_cards": True,
        },
    ).json()
    return body["agent_threads"]["version"], body["agent_cards"]["version"]


def test_a_parked_proposal_stays_pending_and_shown_but_leaves_needs_you(questions_api):
    from rcp.runs.approval_cards import chats_with_pending_proposals

    app, client, store, project_id = questions_api
    service, chat_id = _shared_chat_proposal(questions_api)
    project = store.project(project_id)
    dock = f"/api/projects/{project_id}/chats/{chat_id}/cards"
    before = _versions(client, project_id)

    assert _park(client, project_id, "prop/shared", True).json() == {"parked": True}

    assert service.history.state().proposals["prop/shared"].status == "pending"
    [card] = client.get(dock).json()["proposal_cards"]
    assert (card["proposal"]["id"], card["parked"]) == ("prop/shared", True)
    assert chats_with_pending_proposals(store, project, service.history.state()) == set()
    after = _versions(client, project_id)
    assert after[0] != before[0] and after[1] != before[1]

    assert _park(client, project_id, "prop/shared", False).json() == {"parked": False}
    assert client.get(dock).json()["proposal_cards"][0]["parked"] is False
    assert chats_with_pending_proposals(store, project, service.history.state()) == {chat_id}
    assert _decide(client, project_id, "prop/shared", "rejected").status_code == 200
    assert _park(client, project_id, "prop/shared", True).status_code == 409


def test_a_parked_proposal_raised_by_a_member_thread_leaves_its_needs_you(questions_api):
    app, client, store, project_id = questions_api
    _raised_proposals(questions_api)

    def state():
        threads = client.get("/api/agent-threads").json()["threads"]
        return next(row for row in threads if row["thread_id"] == "private")["chat_state"]

    with store.connection() as connection:
        connection.execute("UPDATE questions SET state='dismissed'")
    for proposal_id in ("prop/raised/first", "prop/raised/retried", "prop/raised/later"):
        assert state() == "needs_you"
        _park(client, project_id, proposal_id, True)
    assert state() != "needs_you"


def test_a_stale_proposal_can_be_rejected_but_not_approved(questions_api):
    """Rejecting a stale Proposal withdraws it, as an Inbox Sync always did."""
    app, client, store, project_id = questions_api
    service = _raised_proposals(questions_api)
    append_agent_patch(service, _REWORD)
    assert _decide(client, project_id, PROPOSAL).json()["detail"] == {"code": "proposal_stale"}
    response = _decide(client, project_id, PROPOSAL, "rejected")
    assert response.json() == {"proposal_id": PROPOSAL, "status": "withdrawn"}, response.text


def test_the_project_card_list_is_the_union_of_the_docks_plus_raiserless_proposals(
    questions_api,
):
    app, client, store, project_id = questions_api
    _raised_proposals(questions_api)
    _service, chat_id = _shared_chat_proposal(questions_api)
    with store.connection() as connection:
        connection.execute("UPDATE approval_cards SET shelved_at=?", (store.now(),))
    _park(client, project_id, "prop/raised/first", True)

    def ids(cards, key):
        return {card["proposal"]["id"] if key == "proposal" else card[key] for card in cards}

    thread_dock = client.get("/api/agent-threads/cards", params={"thread_id": "private"}).json()
    chat_dock = client.get(f"/api/projects/{project_id}/chats/{chat_id}/cards").json()
    listed = client.get(f"/api/projects/{project_id}/cards").json()

    docked = ids(thread_dock["proposal_cards"] + chat_dock["proposal_cards"], "proposal")
    raiserless = {
        card["proposal"]["id"] for card in listed["proposal_cards"] if card["thread_id"] is None
    }
    assert raiserless == {PROPOSAL, "prop/raised/other"}
    assert ids(listed["proposal_cards"], "proposal") == docked | raiserless
    assert {card["parked"] for card in listed["proposal_cards"]} == {True, False}
    asked = thread_dock["asked_cards"] + chat_dock["asked_cards"]
    assert asked and ids(listed["asked_cards"], "question_id") == ids(asked, "question_id")
    assert {card["card"]["state"] for card in listed["asked_cards"]} == {"parked"}
    assert set(listed) == {"proposal_cards", "asked_cards", "questions"}
    times = [card["turn_created_at"] for card in listed["proposal_cards"]]
    assert times == sorted(times, reverse=True)


def test_a_stale_proposal_queues_one_refresh_turn_in_its_chat_unless_parked(questions_api):
    from rcp.runs.proposal_auto_refresh import queue_stale_proposal_refreshes

    app, client, store, project_id = questions_api
    app.state.catalog.on_accepted_transition = None
    service, chat_id = _shared_chat_proposal(questions_api)
    _service, parked_chat = _shared_chat_proposal(questions_api, "prop/shared/parked")
    _park(client, project_id, "prop/shared/parked", True)
    catalog = app.state.catalog
    assert queue_stale_proposal_refreshes(store, catalog, project_id) == []

    append_agent_patch(service, _REWORD)

    assert queue_stale_proposal_refreshes(store, catalog, project_id) == [chat_id]
    assert queue_stale_proposal_refreshes(store, catalog, project_id) == []
    [queued] = store.agent_thread_queue(chat_id)
    assert queued.user_id == store.agent_task(f"turn-{chat_id}").authorized_by.user_id
    assert "prop/shared" in queued.message
    assert store.agent_thread_queue(parked_chat) == []


def test_auto_refresh_skips_proposals_already_stale_when_the_upgrade_lands(questions_api):
    from rcp.runs.proposal_auto_refresh import queue_stale_proposal_refreshes
    from rcp.storage.proposal_refresh_baselines import migrate_proposal_refresh_baselines

    app, _client, store, project_id = questions_api
    catalog = app.state.catalog
    catalog.on_accepted_transition = None
    service, stale_before = _shared_chat_proposal(questions_api)
    append_agent_patch(service, _REWORD)
    with store.connection() as connection:
        migrate_proposal_refresh_baselines(connection)

    assert queue_stale_proposal_refreshes(store, catalog, project_id) == []

    _service, stale_after = _shared_chat_proposal(questions_api, "prop/shared/after")
    append_agent_patch(
        service, [{"op": "update_nodes", "nodes": [{"id": EV, "changes": {"observation": "M."}}]}]
    )

    assert queue_stale_proposal_refreshes(store, catalog, project_id) == [stale_after]
    assert queue_stale_proposal_refreshes(store, catalog, project_id) == []
    assert store.agent_thread_queue(stale_before) == []
