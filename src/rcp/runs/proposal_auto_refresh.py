"""One automatic refresh turn when a Proposal a member chat raised goes stale.

The turn is the member's own queued message in the raising chat, so the chat's
ordinary queue starts it, and its row under the per-filing key records it: a
second sweep or a restart finds the row and queues nothing. A Proposal that goes
stale again under the same filing keeps only the card's manual Refresh. A
Proposal already stale when the project's refresh baseline was taken gets no turn.
"""

from __future__ import annotations

import hashlib
import uuid

from rcp.core.attention import project_graph_attention
from rcp.core.models import Proposal
from rcp.history import ReplayHalted
from rcp.limits import AGENT_THREAD_QUEUE_MAX_CHARS
from rcp.projects import ProjectCatalog
from rcp.runs.agent_threads import agent_turn_busy
from rcp.runs.approval_cards import raised_proposals
from rcp.runs.proposal_refresh import proposal_refresh_message, proposal_refresh_skill_ids
from rcp.storage import AppStore
from rcp.storage.agent_threads import AgentThreadQueueFull, QueuedTurnPicks
from rcp.transport.state import StateUnavailable


def proposal_auto_refresh_key(proposal: Proposal) -> str:
    """One automatic turn per filing: a re-filed Proposal has a new id or `raised_rev`."""
    return f"rcp:proposal-auto-refresh:{proposal.id}:{proposal.raised_rev}"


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
