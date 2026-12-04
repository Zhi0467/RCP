"""One automatic refresh turn when a Proposal a member chat raised goes stale.

The turn is the member's own queued message in the raising chat, so the chat's
ordinary queue starts it, and its row under the per-filing key records it: a
second sweep or a restart finds the row and queues nothing. A Proposal that goes
stale again under the same filing keeps only the card's manual Refresh. A
Proposal already stale when the project's refresh baseline was taken gets no turn.

A chat holds at most one unstarted automatic turn, so a later stale Proposal there
waits for the sweep after that turn, and takes at most
`PROPOSAL_AUTO_REFRESH_MAX_PER_DAY` in a rolling day; past that the card's manual
Refresh stays. The same sweep drops the park marks of Proposals no longer pending.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta

from rcp.core.attention import project_graph_attention
from rcp.core.models import Proposal
from rcp.history import ReplayHalted
from rcp.limits import AGENT_THREAD_QUEUE_MAX_CHARS, PROPOSAL_AUTO_REFRESH_MAX_PER_DAY
from rcp.projects import ProjectCatalog
from rcp.runs.agent_threads import agent_turn_busy
from rcp.runs.approval_cards import raised_proposals
from rcp.runs.proposal_refresh import proposal_refresh_message, proposal_refresh_skill_ids
from rcp.storage import AppStore
from rcp.storage.agent_threads import (
    AgentThreadQueueFull,
    AgentThreadQueueRecord,
    QueuedTurnPicks,
)
from rcp.transport.state import StateUnavailable

_KEY_PREFIX = "rcp:proposal-auto-refresh:"


def proposal_auto_refresh_key(proposal: Proposal) -> str:
    """One automatic turn per filing: a re-filed Proposal has a new id or `raised_rev`."""
    return f"{_KEY_PREFIX}{proposal.id}:{proposal.raised_rev}"


def _chat_budget_spent(rows: list[AgentThreadQueueRecord], now: str) -> bool:
    since = datetime.fromisoformat(now) - timedelta(days=1)
    return (
        any(row.operation_id is None for row in rows)
        or sum(datetime.fromisoformat(row.created_at) > since for row in rows)
        >= PROPOSAL_AUTO_REFRESH_MAX_PER_DAY
    )


def proposal_auto_refresh_due(
    store: AppStore, catalog: ProjectCatalog, row: AgentThreadQueueRecord
) -> bool | None:
    """Whether a queued message may start now: any message but an automatic refresh may;
    a refresh only while its Proposal is still pending, unparked and refreshable under the
    filing its key names. None while the project state cannot be read."""
    if not row.idempotency_key.startswith(_KEY_PREFIX):
        return True
    proposal_id, _, raised_rev = row.idempotency_key.removeprefix(_KEY_PREFIX).rpartition(":")
    agent = store.agent(row.thread_id)
    if agent is None or agent.project_id is None:
        return False
    try:
        state = catalog.open_display(agent.project_id).history.state()
    except (StateUnavailable, ReplayHalted, OSError, KeyError):
        return None
    proposal = state.proposals.get(proposal_id)
    return (
        proposal is not None
        and proposal.status == "pending"
        and str(proposal.raised_rev) == raised_rev
        and proposal_id not in store.parked_proposal_ids(agent.project_id)
        and proposal_id in project_graph_attention(state).refreshable_proposal_ids
    )


def queue_stale_proposal_refreshes(
    store: AppStore, catalog: ProjectCatalog, project_id: str
) -> list[str]:
    """Queue the refresh message for each refreshable, unparked Proposal a member chat
    raised, as the member whose turn raised it, and return the chats queued.

    A chat that cannot take a turn, a member who left, or a running turn is skipped;
    the sweep after that turn settles queues it then.
    """
    project = store.project(project_id)
    if project is None:
        return []
    try:
        service = catalog.open_display(project_id)
        state = service.history.state()
    except (StateUnavailable, ReplayHalted, OSError, KeyError):
        return []
    store.forget_proposal_parks_except(
        project_id,
        (proposal.id for proposal in state.proposals.values() if proposal.status == "pending"),
    )
    attention = project_graph_attention(state)
    refreshable = set(attention.refreshable_proposal_ids)
    handled = store.proposal_refresh_baseline(
        project_id,
        (proposal_auto_refresh_key(state.proposals[id_]) for id_ in attention.stale_proposal_ids),
    )
    enabled = set(service.manifest.agent.skill_defaults.skill_ids)
    queued = []
    for item in raised_proposals(store, project, state):
        chat_id, task = item.chat_id, item.task
        if (
            item.parked
            or item.proposal.id not in refreshable
            or chat_id is None
            or task is None
            or task.authorized_by is None
        ):
            continue
        member = task.authorized_by.user_id
        key = proposal_auto_refresh_key(item.proposal)
        if (
            key in handled
            or store.agent_thread_queue_for_key(chat_id, key) is not None
            or _chat_budget_spent(
                store.agent_thread_queue_with_key_prefix(chat_id, _KEY_PREFIX), store.now()
            )
            or store.agent(chat_id) is None
            or store.chat_turn_refusal(project_id, chat_id) is not None
            or not store.is_project_member(project_id, member)
            or agent_turn_busy(store, chat_id)
        ):
            continue
        message = proposal_refresh_message(state, item.proposal)
        if len(message) > AGENT_THREAD_QUEUE_MAX_CHARS:
            continue
        skills = [skill for skill in proposal_refresh_skill_ids(item.proposal) if skill in enabled]
        try:
            store.queue_agent_thread_message(
                queue_id=str(uuid.uuid4()),
                thread_id=chat_id,
                user_id=member,
                idempotency_key=key,
                message=message,
                request_sha256=hashlib.sha256(message.encode()).hexdigest(),
                picks=QueuedTurnPicks(invoked_skill_ids=skills),
            )
        except (AgentThreadQueueFull, ValueError):
            continue
        queued.append(chat_id)
    return queued
