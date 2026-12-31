from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import pytest

from tests import test_api_questions as api_fixtures
from tests.lifecycles.proposals import (
    EV,
    PROPOSAL,
    api_card,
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
    from rcp.runs.approval_cards import chats_with_pending_proposals, main_card_target

    app, client, store, project_id = questions_api
    service, chat_id = _shared_chat_proposal(questions_api)
    project = store.project(project_id)

    def raising_chats():
        return chats_with_pending_proposals(store, project, [main_card_target(service.history)])

    dock = f"/api/projects/{project_id}/chats/{chat_id}/cards"
    before = _versions(client, project_id)

    assert _park(client, project_id, "prop/shared", True).json() == {"parked": True}

    assert service.history.state().proposals["prop/shared"].status == "pending"
    [card] = client.get(dock).json()["proposal_cards"]
    assert (card["proposal"]["id"], card["parked"]) == ("prop/shared", True)
    assert raising_chats() == set()
    after = _versions(client, project_id)
    assert after[0] != before[0] and after[1] != before[1]

    assert _park(client, project_id, "prop/shared", False).json() == {"parked": False}
    assert client.get(dock).json()["proposal_cards"][0]["parked"] is False
    assert raising_chats() == {chat_id}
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
    times = [datetime.fromisoformat(card["turn_created_at"]) for card in listed["proposal_cards"]]
    assert times == sorted(times, reverse=True)


def test_another_members_private_chat_keeps_its_cards_and_title_out_of_the_inbox(
    questions_api,
):
    app, client, store, project_id = questions_api
    _raised_proposals(questions_api)
    question, _card = api_card(questions_api)
    listed = client.get(f"/api/projects/{project_id}/cards").json()
    assert question.question_id in {row["question_id"] for row in listed["asked_cards"]}

    with store.connection() as connection:
        connection.execute("UPDATE agent_threads SET user_id=? WHERE thread_id='private'", ("bo",))
    listed = client.get(f"/api/projects/{project_id}/cards").json()

    assert listed["asked_cards"] == []
    assert listed["proposal_cards"]
    assert {card["chat_title"] for card in listed["proposal_cards"]} == {None}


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

    app, _client, store, project_id = questions_api
    catalog = app.state.catalog
    catalog.on_accepted_transition = None
    service, stale_before = _shared_chat_proposal(questions_api)
    append_agent_patch(service, _REWORD)
    with store.connection() as connection:
        connection.execute(
            "INSERT OR REPLACE INTO proposal_refresh_baselines VALUES (?, 'main', NULL)",
            (project_id,),
        )

    assert queue_stale_proposal_refreshes(store, catalog, project_id) == []

    _service, stale_after = _shared_chat_proposal(questions_api, "prop/shared/after")
    append_agent_patch(
        service, [{"op": "update_nodes", "nodes": [{"id": EV, "changes": {"observation": "M."}}]}]
    )

    assert queue_stale_proposal_refreshes(store, catalog, project_id) == [stale_after]
    assert queue_stale_proposal_refreshes(store, catalog, project_id) == []
    assert store.agent_thread_queue(stale_before) == []


def test_a_chat_holds_one_unstarted_auto_refresh_and_a_daily_cap(questions_api):
    from rcp.limits import PROPOSAL_AUTO_REFRESH_MAX_PER_DAY
    from rcp.runs.proposal_auto_refresh import queue_stale_proposal_refreshes

    app, _client, store, project_id = questions_api
    catalog = app.state.catalog
    catalog.on_accepted_transition = None
    service, chat_id = _shared_chat_proposal(questions_api)
    operation_id = f"turn-{chat_id}"
    for index in range(PROPOSAL_AUTO_REFRESH_MAX_PER_DAY):
        append_agent_patch(
            service, [proposal_filing(f"prop/shared/{index}")], source_operation_id=operation_id
        )
    append_agent_patch(service, _REWORD)

    def sweep_and_start():
        swept = queue_stale_proposal_refreshes(store, catalog, project_id)
        assert queue_stale_proposal_refreshes(store, catalog, project_id) == []
        assert len(store.agent_thread_queue(chat_id)) == len(swept)
        with store.connection() as connection:
            connection.execute(
                "UPDATE agent_thread_queue SET operation_id=queue_id WHERE thread_id=?",
                (chat_id,),
            )
        return swept

    started = [sweep_and_start() for _ in range(PROPOSAL_AUTO_REFRESH_MAX_PER_DAY + 1)]

    assert started == [[chat_id]] * PROPOSAL_AUTO_REFRESH_MAX_PER_DAY + [[]]


def test_deciding_a_parked_proposal_drops_its_park_mark(questions_api):
    from rcp.runs.proposal_auto_refresh import queue_stale_proposal_refreshes

    app, client, store, project_id = questions_api
    app.state.catalog.on_accepted_transition = None
    _shared_chat_proposal(questions_api)
    _shared_chat_proposal(questions_api, "prop/shared/kept")
    _park(client, project_id, "prop/shared", True)
    _park(client, project_id, "prop/shared/kept", True)
    assert _decide(client, project_id, "prop/shared", "rejected").status_code == 200

    queue_stale_proposal_refreshes(store, app.state.catalog, project_id)

    assert store.parked_proposals(project_id) == {("main", "prop/shared/kept")}


def test_a_queued_auto_refresh_whose_proposal_was_parked_or_declined_never_starts(
    questions_api,
):
    from rcp.runs.agent_thread_queue import dispatch_thread_queue
    from rcp.runs.proposal_auto_refresh import (
        proposal_auto_refresh_due,
        queue_stale_proposal_refreshes,
    )

    app, client, store, project_id = questions_api
    catalog = app.state.catalog
    catalog.on_accepted_transition = None
    service, chat_id = _shared_chat_proposal(questions_api)
    _service, declined_chat = _shared_chat_proposal(questions_api, "prop/shared/declined")
    append_agent_patch(service, _REWORD)
    assert sorted(queue_stale_proposal_refreshes(store, catalog, project_id)) == sorted(
        [chat_id, declined_chat]
    )
    [queued] = store.agent_thread_queue(chat_id)
    assert proposal_auto_refresh_due(store, catalog, queued) is True
    _park(client, project_id, "prop/shared", True)
    assert _decide(client, project_id, "prop/shared/declined", "rejected").status_code == 200

    admitted = dispatch_thread_queue(store, catalog, None, project_admission=None)

    assert admitted == []
    assert store.agent_thread_queue(chat_id) == store.agent_thread_queue(declined_chat) == []
    _park(client, project_id, "prop/shared", False)
    assert queue_stale_proposal_refreshes(store, catalog, project_id) == []


def test_a_proposal_that_records_a_decision_choice_carries_its_ballot(questions_api):
    app, client, store, project_id = questions_api
    service, _chat_id = _shared_chat_proposal(questions_api)
    options = ["Prefill pairs", "Synthetic traces"]
    append_agent_patch(
        service,
        [
            {
                "op": "create_nodes",
                "nodes": [
                    {
                        "id": "dec/vector",
                        "type": "decision",
                        "title": "How v is built",
                        "question": "How should v be built?",
                        "options": options,
                        "rationale": "Prefill needs no generation.",
                        "consequences": ["No generation."],
                        "status": "ready",
                    }
                ],
            },
            {
                "op": "create_proposals",
                "proposals": [
                    {
                        "id": "prop/choose",
                        "title": "Record the choice",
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
                                        "id": "dec/vector",
                                        "changes": {
                                            "selected_option": options[0],
                                            "status": "decided",
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        ],
    )

    cards = {
        card["proposal"]["id"]: card
        for card in client.get(f"/api/projects/{project_id}/cards").json()["proposal_cards"]
    }

    ballot = cards["prop/choose"]["decision"]
    assert ballot["node_id"] == "dec/vector"
    assert ballot["options"] == options
    assert ballot["selected_option"] == options[0]
    assert ballot["consequences"] and ballot["rationale"]
    assert cards["prop/choose"]["changes"] == []
    assert cards["prop/shared"]["decision"] is None
    assert cards["prop/shared"]["changes"]


def _private_thread(client, store, project_id):
    """The member's project thread that ran the chat's turns, and a reader of its state."""
    rows = client.get("/api/agent-threads").json()["threads"]
    thread_id = next(row["thread_id"] for row in rows if row["project_id"] == project_id)

    def state():
        listed = client.get("/api/agent-threads").json()["threads"]
        return next(row for row in listed if row["thread_id"] == thread_id)["chat_state"]

    return thread_id, state


@pytest.mark.parametrize("closed", ["completed", "abandoned"])
def test_a_run_paused_at_its_limit_needs_the_member_until_its_experiment_closes(
    questions_api, closed, monkeypatch
):
    from functools import partial

    from rcp.api.chats import runs_needing_member
    from rcp.runs.agent_threads import thread_projection
    from tests.helpers import (
        append_fixture_patch,
        authorized_human,
        seed_patch,
        start_experiment_episode,
    )

    app, client, store, project_id = questions_api
    service = app.state.catalog.open(project_id)
    append_fixture_patch(service, seed_patch())
    node = {
        "id": "exp/sweep",
        "type": "experiment",
        "title": "Sweep",
        "objective": "Test it.",
        "status": "running",
    }
    append_agent_patch(service, [{"op": "create_nodes", "nodes": [node]}])
    thread_id, state = _private_thread(client, store, project_id)
    _thread_turn(store, project_id, "kickoff", human=authorized_human(store), thread_id=thread_id)
    run_id = str(uuid4())
    start_experiment_episode(
        store,
        "root",
        run_id,
        project_id=project_id,
        control_node_id="exp/sweep",
        request_fields={"started_from_operation_id": "kickoff"},
    )
    store.complete_agent_task("root", applied_revision=None, result={})
    store.end_episode_without_report(run_id, ending="exhausted")
    with store.connection() as connection:
        connection.execute("UPDATE episodes SET wrapup_state='ready'")

    def card_needs():
        assert app.state.services.project_display_cache.rebuild_cached_snapshot(project_id)
        dock = client.get("/api/agent-threads/cards", params={"thread_id": thread_id}).json()
        [run] = dock["episodes"]
        return run["episode"]["presentation"]["needs_you"]

    assert (card_needs(), state()) == (True, "needs_you")
    thread = store.agent_thread(thread_id)
    connect = store._connect
    opened = []
    monkeypatch.setattr(store, "_connect", lambda: opened.append(1) or connect())
    needing = partial(runs_needing_member, store, app.state.catalog)
    assert thread_projection(store, thread, runs_needing=needing)["chat_state"] == "needs_you"
    assert opened == []
    append_agent_patch(
        service,
        [
            {
                "op": "update_nodes",
                "nodes": [{"id": "exp/sweep", "changes": {"status": closed}}],
            }
        ],
    )
    assert (card_needs(), state()) == (False, "done")


def test_a_child_question_its_agent_holds_does_not_need_the_member(questions_api):
    from tests.test_api_questions import _child_of_chat, _question

    _app, client, store, project_id = questions_api
    thread_id, state = _private_thread(client, store, project_id)
    _child_of_chat(store, project_id, thread_id)
    with store.connection() as connection:
        connection.execute("UPDATE graph_runs SET status='succeeded'")
    question = _question(store, project_id, owner_kind="episode", owner_id="child")

    def hold(held_by):
        with store.connection() as connection:
            connection.execute(
                "UPDATE questions SET held_by=? WHERE question_id=?",
                (held_by, question.question_id),
            )

    hold("parent")
    assert state() != "needs_you"
    hold("human")
    assert state() == "needs_you"
