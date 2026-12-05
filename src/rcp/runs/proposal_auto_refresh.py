"""One automatic refresh turn when a Proposal a member chat raised goes stale.

The turn is the member's own queued message in the raising chat, so the chat's
ordinary queue starts it, and its row under the per-filing key records it: a
second sweep or a restart finds the row and queues nothing. A Proposal that goes
stale again under the same filing keeps only the card's manual Refresh. A
Proposal already stale when its target's refresh baseline was taken gets no turn.
The sweep covers main and every open branch, and only the Proposals each target draws,
so a fork's inherited copy never gets its own turn.

A chat holds at most one unstarted automatic turn, so a later stale Proposal there
waits for the sweep after that turn, and takes at most
`PROPOSAL_AUTO_REFRESH_MAX_PER_DAY` in a rolling day; past that the card's manual
Refresh stays. The same sweep drops the park marks of Proposals no target draws.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta

from rcp.core.attention import project_graph_attention
from rcp.core.models import Proposal
from rcp.core.transition_models import GraphTargetRef
from rcp.history import ReplayHalted
from rcp.limits import AGENT_THREAD_QUEUE_MAX_CHARS, PROPOSAL_AUTO_REFRESH_MAX_PER_DAY
from rcp.projects import ProjectCatalog
from rcp.runs.agent_threads import agent_turn_busy
from rcp.runs.approval_cards import (
    CardTarget,
    RaisedProposal,
    branch_card_target,
    card_targets,
    main_card_target,
    raised_proposals,
)
from rcp.runs.proposal_refresh import proposal_refresh_message, proposal_refresh_skill_ids
from rcp.storage import AppStore
from rcp.storage.agent_threads import (
    AgentThreadQueueFull,
    AgentThreadQueueRecord,
    QueuedTurnPicks,
)
from rcp.transport.state import StateUnavailable

_KEY_PREFIX = "rcp:proposal-auto-refresh:"


def proposal_auto_refresh_key(proposal: Proposal, target: GraphTargetRef) -> str:
    """One automatic turn per filing on one target: a re-filed Proposal has a new id or
    `raised_rev`. Main's key is unchanged from before branches; a branch's appends it."""
    branch = "" if target.branch_id is None else f"@{target.branch_id}"
    return f"{_KEY_PREFIX}{proposal.id}:{proposal.raised_rev}{branch}"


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
    a refresh only while its Proposal is still drawn, pending, unparked and refreshable on
    its target under the filing its key names. None while that target cannot be read."""
    if not row.idempotency_key.startswith(_KEY_PREFIX):
        return True
    proposal_id, _, tail = row.idempotency_key.removeprefix(_KEY_PREFIX).rpartition(":")
    raised_rev, _, branch_id = tail.partition("@")
    agent = store.agent(row.thread_id)
    if agent is None or agent.project_id is None:
        return False
    try:
        history = catalog.open_display(agent.project_id).history
        target = (
            branch_card_target(store, history, agent.project_id, branch_id)
            if branch_id
            else main_card_target(history)
        )
    except (StateUnavailable, ReplayHalted, OSError, KeyError, ValueError):
        return None
    if target is None:
        return False
    proposal = target.state.proposals.get(proposal_id)
    return (
        proposal is not None
        and proposal.status == "pending"
        and str(proposal.raised_rev) == raised_rev
        and target.draws(proposal)
        and (target.graph_target.key, proposal_id) not in store.parked_proposals(agent.project_id)
        and proposal_id in project_graph_attention(target.state).refreshable_proposal_ids
    )


def queue_stale_proposal_refreshes(
    store: AppStore, catalog: ProjectCatalog, project_id: str
) -> list[str]:
    """Queue the refresh message for each drawn, refreshable, unparked Proposal a member
    chat raised on any target, as the member whose turn raised it, and return the chats
    queued.

    A chat that cannot take a turn, a member who left, or a running turn is skipped;
    the sweep after that turn settles queues it then.
    """
    project = store.project(project_id)
    if project is None:
        return []
    try:
        service = catalog.open_display(project_id)
        targets = card_targets(store, service.history, project_id)
    except (StateUnavailable, ReplayHalted, OSError, KeyError):
        return []
    raised = raised_proposals(store, project, targets)
    _forget_undrawn_parks(store, project_id, targets, raised)
    refreshable: set[tuple[str, str]] = set()
    handled: set[str] = set()
    by_key = {target.graph_target.key: target for target in targets}
    for target in targets:
        attention = project_graph_attention(target.state)
        drawn = [
            item.proposal
            for item in raised
            if item.target.graph_target.key == target.graph_target.key
        ]
        refreshable |= {
            (target.graph_target.key, proposal.id)
            for proposal in drawn
            if proposal.id in attention.refreshable_proposal_ids
        }
        handled |= store.proposal_refresh_baseline(
            project_id,
            target.graph_target,
            (
                proposal_auto_refresh_key(proposal, target.graph_target)
                for proposal in drawn
                if proposal.id in attention.stale_proposal_ids
            ),
        )
    enabled = set(service.manifest.agent.skill_defaults.skill_ids)
    queued = []
    for item in raised:
        chat_id, task = item.chat_id, item.task
        graph_target = item.target.graph_target
        if (
            item.parked
            or (graph_target.key, item.proposal.id) not in refreshable
            or chat_id is None
            or task is None
            or task.authorized_by is None
        ):
            continue
        member = task.authorized_by.user_id
        key = proposal_auto_refresh_key(item.proposal, graph_target)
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
        message = proposal_refresh_message(by_key[graph_target.key].state, item.proposal)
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


def _forget_undrawn_parks(
    store: AppStore, project_id: str, targets: list[CardTarget], raised: list[RaisedProposal]
) -> None:
    """Drop the park marks no target draws; an open branch that could not be read keeps
    its marks until it can."""
    read = {target.graph_target.key for target in targets}
    unread = {
        GraphTargetRef(kind="branch", branch_id=record.branch_id).key
        for record in store.graph_branches(project_id)
        if not record.archived
    } - read
    store.forget_proposal_parks_except(
        project_id,
        [(item.target.graph_target.key, item.proposal.id) for item in raised]
        + [pair for pair in store.parked_proposals(project_id) if pair[0] in unread],
    )
