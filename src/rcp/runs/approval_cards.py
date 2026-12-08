"""Approval preparation reads live facts; only the human HTTP route executes them."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple, get_args, get_origin

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel

from rcp.agents.agent_owner import is_chat_turn
from rcp.agents.command_protocol import AskCommandRequest
from rcp.approval_actions import (
    ApprovalAction,
    ApprovalOutcome,
    AutoResearchAction,
    ExperimentStartAction,
    MergeBranchAction,
    MergeEpisodeAction,
    ProposalAction,
    TruthScopeAction,
)
from rcp.control import governing_links
from rcp.core.attention import project_graph_attention, proposal_action_lines
from rcp.core.models import AuthorizedHuman, Decision, GraphState, Proposal
from rcp.core.operations import (
    ProposalContentChangeOperation,
    ProposalOperation,
    ProposalStatusChangeOperation,
)
from rcp.core.transition_models import GraphTargetRef, ProposalActionLine
from rcp.core.validation.approval import is_decision_choice
from rcp.core.validation.proposals import proposal_is_stale
from rcp.history import HistoryManager, ReplayHalted
from rcp.history.branches import BranchHistoryManager, BranchReadSnapshot
from rcp.limits import ASK_MAX_ATTEMPTS, ASK_QUESTION_MAX_LENGTH, COMMAND_CLIENT_WAIT_SECONDS
from rcp.runs.experiment_admission import experiment_node
from rcp.runs.proposal_refresh import proposal_auto_refresh_key, proposal_refresh_key
from rcp.runs.shared import turn_first_attempt
from rcp.runs.work_episode_controls import sha256_uuid4
from rcp.service import ProjectService
from rcp.storage import AgentTaskRecord, AppStore
from rcp.storage.agent_threads import AgentThreadRecord, bound_thread, thread_binds_task
from rcp.storage.chat_names import chat_titles
from rcp.storage.models import GraphBranchRecord, ProjectRecord
from rcp.storage.question_models import QuestionOrigin, QuestionRecord
from rcp.transport.state import StateUnavailable

logger = logging.getLogger(__name__)

PROPOSAL_CARD_SHOWN = "proposal_card_shown"
AUTO_RESEARCH_USES_PLAN_FILE = "auto_research_uses_plan_file"
"""A new Auto-research ask's refusal; stored Auto-research cards still render and settle."""
EXPERIMENT_START_USES_PLAN_FILE = "experiment_start_uses_plan_file"
PLAN_CARD_KINDS = frozenset({"experiment_start", "auto_research"})


class DecisionBallotView(BaseModel):
    """The Decision a Proposal chooses, as it reads once approved."""

    node_id: str
    node_title: str
    question: str
    options: list[str]
    selected_option: str | None
    rationale: str | None
    consequences: list[str]


class ProposalCardView(BaseModel):
    """A pending Proposal, drawn live in the chat whose turn raised it and in the Inbox."""

    project_id: str
    project_name: str
    graph_target: GraphTargetRef
    branch_name: str | None
    thread_id: str | None
    chat_title: str | None = None
    parked: bool
    turn_id: str
    turn_created_at: str
    proposal: dict[str, Any]
    stale: bool
    refreshable: bool
    refreshing_chat_id: str | None = None
    changes: list[ProposalActionLine]
    decision: DecisionBallotView | None = None


def _decision_ballot(
    proposal: Proposal, state: GraphState
) -> tuple[DecisionBallotView, list[ProposalOperation]] | None:
    """The first Decision choice a Proposal records, and its other operations."""

    for index, operation in enumerate(proposal.ops):
        if not isinstance(
            operation, (ProposalContentChangeOperation, ProposalStatusChangeOperation)
        ):
            continue
        for update in operation.nodes:
            node = state.nodes.get(update.id)
            if not isinstance(node, Decision) or not is_decision_choice(update.changes):
                continue
            chosen = node.model_copy(update=update.changes)
            others = [other for other in operation.nodes if other is not update]
            rest = [
                *proposal.ops[:index],
                *([operation.model_copy(update={"nodes": others})] if others else []),
                *proposal.ops[index + 1 :],
            ]
            ballot = DecisionBallotView(
                node_id=node.id,
                node_title=node.title,
                question=chosen.question,
                options=chosen.options,
                selected_option=chosen.selected_option,
                rationale=chosen.rationale,
                consequences=chosen.consequences,
            )
            return ballot, rest
    return None


@dataclass(frozen=True)
class CardTarget:
    """One graph whose pending Proposals draw cards: main, or an open branch with the
    revision it handed off through and the stale Proposals its merges left behind."""

    graph_target: GraphTargetRef
    state: GraphState
    history: HistoryManager | BranchHistoryManager
    branch_name: str | None = None
    handoff_revision: int = -1
    uncarried_proposal_ids: frozenset[str] = frozenset()

    def draws(self, proposal: Proposal) -> bool:
        """Main draws every pending Proposal; a branch only those past its fork point and
        merged-through revision, or one a merge left behind."""
        return (
            proposal.raised_rev > self.handoff_revision
            or proposal.id in self.uncarried_proposal_ids
        )


def main_card_target(history: HistoryManager) -> CardTarget:
    return CardTarget(GraphTargetRef(), history.state(), history)


def _branch_card_target(
    history: HistoryManager, record: GraphBranchRecord, snapshot: BranchReadSnapshot
) -> CardTarget:
    merged_through = max(
        (receipt.provenance.branch_head.revision for receipt in snapshot.receipts), default=-1
    )
    return CardTarget(
        graph_target=GraphTargetRef(kind="branch", branch_id=record.branch_id),
        state=snapshot.state,
        history=BranchHistoryManager(history, snapshot.metadata),
        branch_name=record.name,
        handoff_revision=max(snapshot.metadata.effective_parent_head.revision, merged_through),
        uncarried_proposal_ids=frozenset(
            proposal_id
            for receipt in snapshot.receipts
            for proposal_id in receipt.provenance.uncarried_proposal_ids
        ),
    )


_BRANCH_READ_ERRORS = (StateUnavailable, ReplayHalted, ValueError, OSError)


def _identity(record: GraphBranchRecord) -> tuple[str, str | None, str]:
    return (record.branch_id, record.owner_episode_id, record.project_id)


def branch_card_targets(
    store: AppStore, history: HistoryManager, project_id: str
) -> list[CardTarget]:
    """Every open branch, read in one pinned batch; when the batch fails each branch is
    read alone, and a branch that still fails or has no snapshot is skipped and logged."""
    records = [record for record in store.graph_branches(project_id) if not record.archived]
    if not records:
        return []
    try:
        snapshots = history.branch_read_snapshots([_identity(record) for record in records])
    except _BRANCH_READ_ERRORS as exc:
        logger.warning("Proposal cards read branches of %s one by one: %s", project_id, exc)
        snapshots = {}
        for record in records:
            try:
                snapshots |= history.branch_read_snapshots([_identity(record)])
            except _BRANCH_READ_ERRORS as error:
                logger.warning(
                    "Proposal cards skipped branch %s/%s: %s", project_id, record.branch_id, error
                )
    targets = []
    for record in records:
        snapshot = snapshots.get(record.branch_id)
        if snapshot is None:
            logger.warning(
                "Proposal cards skipped branch %s/%s: no snapshot", project_id, record.branch_id
            )
            continue
        targets.append(_branch_card_target(history, record, snapshot))
    return targets


def branch_card_target(
    store: AppStore, history: HistoryManager, project_id: str, branch_id: str
) -> CardTarget | None:
    """One open branch read alone, or None when it is archived, unknown or has no
    snapshot; a failing read raises."""
    record = store.graph_branch(project_id, branch_id)
    if record is None or record.archived:
        return None
    snapshot = history.branch_read_snapshots([_identity(record)]).get(branch_id)
    return _branch_card_target(history, record, snapshot) if snapshot is not None else None


def card_targets(store: AppStore, history: HistoryManager, project_id: str) -> list[CardTarget]:
    """Main and every readable open branch. An unreadable main raises."""
    return [main_card_target(history), *branch_card_targets(store, history, project_id)]


class RaisedProposal(NamedTuple):
    """A drawn pending Proposal, its target, the task that filed it, and the chat that task
    is a turn of."""

    proposal: Proposal
    target: CardTarget
    task: AgentTaskRecord | None
    chat_id: str | None
    parked: bool


def raising_chat(store: AppStore, project_id: str, task: AgentTaskRecord) -> str | None:
    """The chat `task` is a turn of: a node or project chat turn of this project, bound to
    its member thread when the chat is one. An Experiment a chat started carries its chat id
    but is no turn of it."""
    chat_id = task.request.get("chat_id")
    if task.project_id != project_id or not is_chat_turn(task) or not isinstance(chat_id, str):
        return None
    thread = store.agent_thread(chat_id)
    return chat_id if thread is None or thread_binds_task(thread, task, store.space_id) else None


def raising_turn(
    store: AppStore, proposal: Proposal
) -> tuple[AgentTaskRecord, AgentThreadRecord] | None:
    """The task that raised a Proposal and the member thread it is a turn of, if any."""
    operation_id = proposal.created_by_operation_id
    task = store.agent_task(operation_id) if operation_id else None
    thread = bound_thread(store, task) if task is not None else None
    return (task, thread) if task is not None and thread is not None else None


def raised_proposals(
    store: AppStore, project: ProjectRecord, targets: Iterable[CardTarget]
) -> list[RaisedProposal]:
    """Every pending Proposal each target draws, with its raising chat, if any, and its
    park mark on that target.

    Reads each state's pending set directly and the filing tasks in one batch, so a polled
    chat list pays for neither attention nor a read per Proposal.
    """
    parked = store.parked_proposals(project.project_id)
    pending = [
        (target, proposal)
        for target in targets
        for proposal in sorted(target.state.proposals.values(), key=lambda item: item.id)
        if proposal.status == "pending" and target.draws(proposal)
    ]
    tasks = {
        operation_id: task
        for operation_id, task in store.agent_tasks_by_ids(
            {
                proposal.created_by_operation_id
                for _target, proposal in pending
                if proposal.created_by_operation_id
            }
        ).items()
        if task.project_id == project.project_id
    }
    chats = {
        operation_id: raising_chat(store, project.project_id, task)
        for operation_id, task in tasks.items()
    }
    return [
        RaisedProposal(
            proposal,
            target,
            tasks.get(proposal.created_by_operation_id or ""),
            chats.get(proposal.created_by_operation_id or ""),
            (target.graph_target.key, proposal.id) in parked,
        )
        for target, proposal in pending
    ]


def proposal_cards(
    store: AppStore,
    project: ProjectRecord,
    targets: list[CardTarget],
    threads: list[AgentThreadRecord],
) -> list[ProposalCardView]:
    """Cards for the pending Proposals that turns of `threads` raised; writes nothing."""
    wanted = {thread.thread_id for thread in threads}
    return _cards(store, project, targets, lambda chat_id: chat_id in wanted)


def chat_proposal_cards(
    store: AppStore, project: ProjectRecord, targets: list[CardTarget], chat_id: str
) -> list[ProposalCardView]:
    """Cards for the pending Proposals that this chat's own turns raised, stale and parked
    ones too, exactly as the Inbox lists them; writes nothing."""
    return _cards(store, project, targets, lambda raiser: raiser == chat_id)


def project_proposal_cards(
    store: AppStore,
    project: ProjectRecord,
    targets: list[CardTarget],
    viewer_id: str,
) -> list[ProposalCardView]:
    """Every pending Proposal each target draws, raised by any chat or none, each naming
    its chat's title when the viewer can open that chat; writes nothing. A Proposal no
    task filed takes its filing revision's time on its target."""
    cards = _cards(store, project, targets, lambda _chat_id: True)
    raisers = [card.thread_id for card in cards if card.thread_id is not None]
    histories = {target.graph_target.key: target.history for target in targets}
    with store.connection() as connection:
        titles = chat_titles(connection, project.project_id, raisers)
    return [
        card.model_copy(
            update={
                "chat_title": titles.get(card.thread_id)
                if card.thread_id is not None
                and store.private_chat_owner(card.thread_id) in {None, viewer_id}
                else None,
                "turn_created_at": card.turn_created_at
                or _filed_at(histories[card.graph_target.key], int(card.proposal["raised_rev"])),
            }
        )
        for card in cards
    ]


def _filed_at(history: HistoryManager | BranchHistoryManager, revision: int) -> str:
    filed = history.slice(revision, revision)
    return str(filed[0]["created_at"]) if filed else ""


def chats_with_pending_proposals(
    store: AppStore, project: ProjectRecord, targets: list[CardTarget]
) -> set[str]:
    """The chats whose own turns raised an unparked Proposal still pending, the ones whose
    card counts in Needs you."""
    return {
        item.chat_id
        for item in raised_proposals(store, project, targets)
        if item.chat_id is not None and not item.parked
    }


def _cards(
    store: AppStore,
    project: ProjectRecord,
    targets: list[CardTarget],
    shown: Callable[[str | None], bool],
) -> list[ProposalCardView]:
    attention = {}
    cards = []
    for item in raised_proposals(store, project, targets):
        if not shown(item.chat_id):
            continue
        key = item.target.graph_target.key
        if key not in attention:
            attention[key] = project_graph_attention(item.target.state)
        seen = attention[key]
        proposal_id = item.proposal.id
        turn = turn_first_attempt(store, item.task) if item.task is not None else None
        changes = seen.proposal_actions.get(proposal_id, [])
        ballot = _decision_ballot(item.proposal, item.target.state)
        if ballot is not None:
            rest = item.proposal.model_copy(update={"ops": ballot[1]})
            changes = proposal_action_lines(rest, item.target.state) if rest.ops else []
        stale = proposal_id in seen.stale_proposal_ids
        cards.append(
            ProposalCardView(
                project_id=project.project_id,
                project_name=project.name,
                graph_target=item.target.graph_target,
                branch_name=item.target.branch_name,
                thread_id=item.chat_id,
                parked=item.parked,
                turn_id=turn.operation_id if turn is not None else "",
                turn_created_at=turn.created_at if turn is not None else "",
                proposal=item.proposal.model_dump(mode="json"),
                stale=stale,
                refreshable=proposal_id in seen.refreshable_proposal_ids,
                refreshing_chat_id=_refreshing_chat(store, project.project_id, item)
                if stale
                else None,
                changes=changes,
                decision=ballot[0] if ballot is not None else None,
            )
        )
    return cards


def _refreshing_chat(store: AppStore, project_id: str, item: RaisedProposal) -> str | None:
    """The chat whose refresh turn for this Proposal is queued or running: the card's own
    Refresh chat, or the automatic turn queued in the chat that raised it."""
    graph_target = item.target.graph_target
    receipt = store.client_request(
        project_id, str(proposal_refresh_key(item.proposal.id, graph_target.branch_id))
    )
    task = store.agent_task(receipt.operation_id) if receipt and receipt.operation_id else None
    if task is not None and task.active:
        chat_id = task.request.get("chat_id")
        return chat_id if isinstance(chat_id, str) else None
    if item.chat_id is None:
        return None
    row = store.agent_thread_queue_for_key(
        item.chat_id, proposal_auto_refresh_key(item.proposal, graph_target)
    )
    if row is None:
        return None
    if row.operation_id is None:
        return item.chat_id
    turn = store.agent_task(row.operation_id)
    return item.chat_id if turn is not None and turn.active else None


def approval_card_member(store: AppStore, task: AgentTaskRecord) -> AuthorizedHuman | None:
    """The member whose own Work turn in their open private thread, project or Space, may ask
    a card.

    Work and the Space handler resolve it once with their verbs; the prompt and the ask
    handler read that value.
    """
    thread = bound_thread(store, task)
    return task.authorized_by if thread is not None and thread.closed_at is None else None


def plan_card_actor(store: AppStore, question: QuestionRecord, identity: AuthorizedHuman) -> bool:
    """Whether `identity`, a Patch-capable member, may tap this episode plan card.

    A private chat's card is its owner's; a shared or node chat's card is any project
    member's, since the Start takes the project's write admission itself.
    """
    owner = store.private_chat_owner(question.origin.owner_id)
    if owner is not None:
        return owner == identity.user_id
    return store.is_project_member(question.origin.project_id, identity.user_id)


def plan_card_episode_id(
    request_id: str, kind: Literal["experiment_start", "auto_research"]
) -> str:
    """The stable episode id for repeated taps and interrupted-start recovery."""
    if kind == "experiment_start":
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:experiment-card:{request_id}"))
    return sha256_uuid4(f"rcp:auto-research-card:{request_id}")


_ACTION_MODELS: tuple[type[BaseModel], ...] = get_args(get_args(ApprovalAction)[0])


def _action_kind(model: type[BaseModel]) -> str:
    return get_args(model.model_fields["kind"].annotation)[0]


THREAD_CARD_KINDS: dict[str, frozenset[str]] = {
    "project": frozenset(_action_kind(model) for model in _ACTION_MODELS)
    - {"auto_research", "experiment_start"},
    "space": frozenset({"proposal", "truth_scope", "merge_branch", "merge_episode"}),
}


def card_project_allowed(store: AppStore, thread: AgentThreadRecord, project_id: str) -> bool:
    """A project thread's card names its own project; a Space thread's any of its member's."""
    if thread.kind == "project":
        return project_id == thread.project_id
    return store.is_project_member(project_id, thread.user_id)


def draws_proposal_cards(store: AppStore, thread: AgentThreadRecord) -> bool:
    """Whether the member's docks draw this thread's Proposal cards: an open, shown project
    thread."""
    return (
        thread.kind == "project"
        and thread.project_id is not None
        and thread.closed_at is None
        and not store.chat_archived(thread.project_id, thread.thread_id)
    )


def _proposal_card_drawn(
    store: AppStore, asker: AgentThreadRecord, raiser: AgentThreadRecord
) -> bool:
    """A project thread's dock draws its own raised Proposals; Pip's dock draws every one."""
    if asker.kind == "project":
        return raiser.thread_id == asker.thread_id
    return raiser.user_id == asker.user_id and draws_proposal_cards(store, raiser)


def action_graph(
    service: ProjectService, action: ProposalAction | ExperimentStartAction
) -> ProjectService:
    """The graph a Proposal or plan card acts on: live main, or the graph branch it names."""
    if action.branch_id is None:
        return service
    try:
        return service.for_graph_target(
            GraphTargetRef(kind="branch", branch_id=action.branch_id), initialize=False
        )
    except (KeyError, ValueError, FileNotFoundError) as exc:
        raise ValueError("branch_not_found") from exc


def _asking_thread(
    store: AppStore,
    origin: QuestionOrigin,
    member: AuthorizedHuman | None,
    action: ApprovalAction,
    *,
    replay: bool,
) -> AgentThreadRecord | None:
    """The member's open thread that asks, when its grant covers this action's kind and project."""
    thread = store.agent_thread(origin.owner_id) if origin.owner_kind == "chat" else None
    if (
        member is None
        or thread is None
        or thread.closed_at is not None
        or thread.user_id != member.user_id
    ):
        return None
    allowed = replay or action.kind in THREAD_CARD_KINDS[thread.kind]
    return thread if allowed and card_project_allowed(store, thread, action.project_id) else None


def approval_card_for_ask(
    store: AppStore,
    request: AskCommandRequest,
    origin: QuestionOrigin,
    service: ProjectService | None,
    member: AuthorizedHuman | None,
) -> dict[str, Any]:
    """The card a member's own open private thread asks for; any other asker is refused.

    `member` is the turn's resolved `approval_card_member` and `service` the action's
    project. A repeated key keeps the pins it first presented.
    """
    action = request.arguments.action
    assert action is not None
    previous = next(
        (
            item
            for item in store.list_questions(
                project_id=origin.project_id, owner_kind="chat", owner_id=origin.owner_id
            )
            if item.key == request.idempotency_key
        ),
        None,
    )
    existing = store.approval_card(previous.question_id) if previous else None
    if existing is None and action.kind == "auto_research":
        raise ValueError(AUTO_RESEARCH_USES_PLAN_FILE)
    if action.kind == "experiment_start":
        raise ValueError(EXPERIMENT_START_USES_PLAN_FILE)
    thread = _asking_thread(store, origin, member, action, replay=existing is not None)
    if service is None or member is None or thread is None:
        raise ValueError("approval_requires_own_thread")
    if existing is None and action.kind == "proposal":
        _refuse_drawn_proposal(store, service, action, thread)
    try:
        pinned = existing["pinned"] if existing else approval_pins(service, store, action, member)
    except KeyError as exc:
        raise ValueError("approval_target_not_found") from exc
    return {"action": action.model_dump(mode="json"), "pinned": pinned}


def _refuse_drawn_proposal(
    store: AppStore, service: ProjectService, action: ProposalAction, thread: AgentThreadRecord
) -> None:
    """Refuse asking for a Proposal whose card the asking thread's dock already draws on
    the graph the action names."""
    main = service.for_graph_target(GraphTargetRef(), initialize=False).history
    if action.branch_id is None:
        target = main_card_target(main)
    else:
        try:
            target = branch_card_target(store, main, action.project_id, action.branch_id)
        except _BRANCH_READ_ERRORS:
            return
    proposal = target.state.proposals.get(action.proposal_id) if target else None
    if target is None or proposal is None or proposal.status != "pending":
        return
    raised = raising_turn(store, proposal) if target.draws(proposal) else None
    if raised is not None and _proposal_card_drawn(store, thread, raised[1]):
        raise ValueError(PROPOSAL_CARD_SHOWN)


def settle_interrupted_approval_cards(
    store: AppStore, *, service_for: Callable[[str], ProjectService], claimed_before: str
) -> None:
    """Settle cards an earlier process claimed and left without a result, never rerunning them.

    Only claims older than `claimed_before`, this process's start, count: this
    process may already serve taps, and a live tap's claim is not interrupted.

    The action's durable effect proves it committed: a request-id receipt for
    episode start and merges, or the live Proposal status or truth membership.
    A message queued under the card's request id is a Run in this chat that committed.
    Without one the card fails as interrupted. When the graph cannot be read the
    claim is released, so a later tap rechecks the pins instead.
    """
    for card in store.interrupted_approval_cards(claimed_before):
        if (ran_here := _run_here_receipt(store, card)) is not None:
            store.settle_approval_card(
                card["question_id"],
                {"outcome": PLAN_RUN_HERE, "result": ran_here},
                received_by_operation_id=ran_here["operation_id"],
            )
            continue
        try:
            receipt = committed_receipt(store, service_for, card)
        except (StateUnavailable, ReplayHalted, OSError, KeyError):
            store.release_approval_card(card["question_id"])
            continue
        store.settle_approval_card(
            card["question_id"],
            {"outcome": "approved", "result": with_started(store, receipt)}
            if receipt is not None
            else {"outcome": "failed", "reason": "interrupted"},
        )


def with_started(store: AppStore, receipt: dict[str, Any]) -> dict[str, Any]:
    """Add what a started episode's first turn launched with, read from that turn."""

    episode = store.episode(receipt["episode_id"]) if receipt.get("episode_id") else None
    root = (
        store.agent_task(episode.root_operation_id)
        if episode and episode.root_operation_id
        else None
    )
    if episode is None or root is None:
        return receipt
    request = root.request
    started = {
        "goal": request.get("message") or request.get("instruction"),
        "invocation_ceiling": episode.invocation_ceiling,
        "provider": request.get("provider"),
        "model": request.get("model"),
        "reasoning": request.get("reasoning"),
        "fast": bool(request.get("fast", False)),
    }
    return {**receipt, "started": {key: value for key, value in started.items() if value}}


def run_here_receipt(queue_id: str) -> dict[str, Any]:
    """The member turn a Run in this chat sent, named before it starts."""
    from rcp.runs.agent_thread_queue import queued_turn_operation_id

    return {"operation_id": queued_turn_operation_id(queue_id), "queue_id": queue_id}


def _run_here_receipt(store: AppStore, card: dict[str, Any]) -> dict[str, Any] | None:
    if card["action"]["kind"] != "experiment_start":
        return None
    queued = store.agent_thread_queue_for_key(card["chat_id"], card["request_id"])
    return run_here_receipt(queued.queue_id) if queued is not None else None


def committed_receipt(
    store: AppStore, service_for: Callable[[str], ProjectService], card: dict[str, Any]
) -> dict[str, Any] | None:
    """The receipt an action's durable effect leaves, or None when it never committed."""
    action = card["action"]
    if action["kind"] in {"proposal", "truth_scope"}:
        return _graph_receipt(service_for(action["project_id"]), action)
    return _request_receipt(store, card)


def _graph_receipt(service: ProjectService, action: dict[str, Any]) -> dict[str, Any] | None:
    if action["kind"] == "proposal":
        decision = ProposalAction.model_validate(action)
        try:
            graph = action_graph(service, decision)
        except ValueError:
            return None
        proposal = graph.history.state().proposals.get(decision.proposal_id)
        decided = proposal is not None and proposal.status == decision.decision
        return {"proposal_id": decision.proposal_id} if decided else None
    state = service.history.state()
    return {} if (action["alias"] in state.project_truth_scope) == action["writable"] else None


def _request_receipt(store: AppStore, card: dict[str, Any]) -> dict[str, Any] | None:
    from rcp.runs.branch_merge_admission import member_merge_operation_id

    action, request_id = card["action"], card["request_id"]
    project_id = action["project_id"]
    if action["kind"] in PLAN_CARD_KINDS:
        episode = store.episode(plan_card_episode_id(request_id, action["kind"]))
        if episode is not None:
            return {"episode_id": episode.episode_id}
        if action["kind"] == "experiment_start":
            return None
    if action["kind"] == "auto_research":
        admitted = store.client_request(project_id, request_id)
        return {"episode_id": admitted.episode_id} if admitted and admitted.episode_id else None
    if action["kind"] == "merge_branch":
        if card["user_id"] is None:
            return None
        operation_id = member_merge_operation_id(project_id, card["user_id"], request_id)
        return {"operation_id": operation_id} if store.agent_task(operation_id) else None
    with store.connection() as connection:
        row = connection.execute(
            """SELECT accepted_task_id FROM episode_merge_request_receipts
            WHERE project_id=? AND request_id=? AND accepted_task_id IS NOT NULL""",
            (project_id, request_id),
        ).fetchone()
    return {"operation_id": row["accepted_task_id"]} if row else None


def approved_receipt(response: object) -> dict[str, Any]:
    """The ids an approved action created, from its human handler's response."""
    data = jsonable_encoder(response)
    if not isinstance(data, dict):
        return {}
    receipt = {key: data[key] for key in ("episode_id", "operation_id") if data.get(key)}
    if isinstance(task := data.get("accepted_merge_task"), dict) and task.get("operation_id"):
        receipt["operation_id"] = task["operation_id"]
    return receipt


#: What each card outcome means to the asking agent, keyed by `ApprovalOutcome`.
APPROVAL_OUTCOMES: dict[ApprovalOutcome, str] = {
    "approved": "RCP ran the action as the member; result names any episode_id or "
    "operation_id it created. A plan card's result.started is the plan the member "
    "started, which may differ from the card's action: report that, not the action.",
    "declined": "the member said no; do not ask again unless they change their mind. "
    "Declining a card that approves a Proposal also tries to reject that Proposal; read "
    "its status from graph state.",
    "stale": "the pinned facts changed before the tap, or a newer card replaced it; recheck "
    "and raise it again with a new key.",
    "expired": "nobody tapped in time or the thread closed; raise it again with a new key if "
    "it still matters.",
    "failed": "the action was refused or interrupted; the answer carries the reason. "
    "Fix the cause and raise it again with a new key.",
}


PLAN_RUN_HERE = "run_here"
PLAN_RUN_HERE_MEANING = (
    "the human chose to run this plan in this chat instead of as an episode. No episode "
    "started; their message with the handoff, design and done-when follows, so do that work "
    "in this chat."
)


def _action_usage(model: type[BaseModel]) -> str:
    fields = []
    for name, field in model.model_fields.items():
        if name in {"kind", "project_id"}:
            continue
        choices = get_args(field.annotation) if get_origin(field.annotation) is Literal else ()
        text = f"{name} ({'/'.join(map(str, choices))})" if choices else name
        fields.append(text if field.is_required() else f"optional {text}")
    kind = get_args(model.model_fields["kind"].annotation)[0]
    return f"{kind} ({', '.join(fields)})"


def _card_contract(thread_kind: str) -> str:
    """The action kinds this thread kind's grant accepts and what a card's tap means."""
    kinds = THREAD_CARD_KINDS[thread_kind]
    outcomes = "; ".join(f"{outcome}: {meaning}" for outcome, meaning in APPROVAL_OUTCOMES.items())
    return (
        "Do not supply choices or multiple; RCP creates Approve and Decline controls. "
        "Action kind is "
        + "; ".join(
            _action_usage(model) for model in _ACTION_MODELS if _action_kind(model) in kinds
        )
        + ". A proposal pending on a graph branch names that branch_id; one on main omits it. "
        "Only the member's card tap executes the action; a plain answer grants no authority. "
        f"Outcomes: {outcomes}"
    )


def approval_card_usage(client: str) -> str:
    return (
        f"Protected actions in this private project thread use {client} ask --key <key> "
        "--question <reason> --action '<JSON>'. "
        + _card_contract("project")
        + " Every action includes this thread's project_id. The member already gets a card "
        "for every Proposal this thread's turns raise once it is pending on this chat's graph, "
        "so never ask for one; that ask is refused with "
        f"{PROPOSAL_CARD_SHOWN}. Ask a proposal card only when the member names a pending "
        "Proposal this thread did not raise. Experiment and Auto-research plan cards come "
        "only from plans/ files; asking for one is refused with "
        f"{EXPERIMENT_START_USES_PLAN_FILE} or {AUTO_RESEARCH_USES_PLAN_FILE}. "
        "The question snapshot shows each card's action and result."
    )


def space_card_usage() -> str:
    """The Space thread's ask, rendered from the grant its handler enforces."""
    return (
        f"Keep the reason within {ASK_QUESTION_MAX_LENGTH} characters. "
        "ask --key <key> --question <reason> --action '<JSON>' (raises an approval card in "
        "this thread's dock. When the member wants to decide, approve or merge something that "
        "would otherwise need a project's Inbox, branch view or Settings, raise its card here "
        "and never send them into the project. Every action names the project_id of one of "
        "the member's projects. "
        + _card_contract("space")
        + f" A pending Proposal one of the member's project threads raised already has its card "
        f"in this dock; that ask is refused with {PROPOSAL_CARD_SHOWN}, so point the member to "
        "it. A decision no action kind covers is handed off to the project thread, or say "
        "plainly that it cannot be done here. Never say a card exists unless ask returned its "
        f"question_id. A call waits up to {COMMAND_CLIENT_WAIT_SECONDS:g} seconds; repeat the "
        f"exact same call to keep waiting. After attempt {ASK_MAX_ATTEMPTS} with no answer, end "
        "your turn: the card stays in the dock and the tap still runs it, and the same call in "
        "a later turn reads its outcome.)"
    )


def approval_pins(
    service: ProjectService,
    store: AppStore,
    action: ApprovalAction,
    human: AuthorizedHuman,
    *,
    state: GraphState | None = None,
) -> dict[str, Any]:
    """Pin content and authority-relevant facts, excluding volatile probe timestamps.

    Graph pins read `state` when given, so a caller pairs them with that state's revision;
    a Proposal's state is its `action_graph`.
    """
    if action.kind == "proposal":
        return _proposal_pins(state or action_graph(service, action).history.state(), action)
    if action.kind == "truth_scope":
        return _truth_scope_pins(service, state or service.history.state(), action)
    if action.kind == "auto_research":
        return _auto_research_pins(service, store, action)
    if action.kind == "experiment_start":
        return _experiment_start_pins(
            state or action_graph(service, action).history.state(), action
        )
    return _merge_pins(service, store, action, human)


def _proposal_pins(state: GraphState, action: ProposalAction) -> dict[str, Any]:
    proposal = state.proposals.get(action.proposal_id)
    if proposal is None or proposal.status != "pending" or proposal_is_stale(state, proposal):
        raise ValueError("proposal_not_pending_or_stale")
    return {"proposal": proposal.model_dump(mode="json")}


def _truth_scope_pins(
    service: ProjectService, state: GraphState, action: TruthScopeAction
) -> dict[str, Any]:
    repository = service.manifest.repository_map.get(action.alias)
    if repository is None:
        raise ValueError("repository_not_found")
    writable = action.alias in state.project_truth_scope
    if writable == action.writable:
        raise ValueError("truth_scope_unchanged")
    return {"repository": repository.model_dump(mode="json"), "writable": writable}


def _experiment_start_pins(state: GraphState, action: ExperimentStartAction) -> dict[str, Any]:
    """The node, where it lives, and its governing choices, never the node's revision.

    Node edits show live on the card; a governing Decision the card does not show
    changing its choice makes the card stale, so Start never runs under it unseen.
    """
    node = experiment_node(state, action.node_id)
    if node is None:
        raise ValueError("experiment_not_found")
    target = GraphTargetRef(kind="branch", branch_id=action.branch_id) if action.branch_id else None
    return {
        "node_id": action.node_id,
        "type": node.type,
        "graph_target": (target or GraphTargetRef()).model_dump(mode="json"),
        "governing": [list(link) for link in governing_links(state, action.node_id)],
    }


def _auto_research_pins(
    service: ProjectService, store: AppStore, action: AutoResearchAction
) -> dict[str, Any]:
    return {"graph_target": GraphTargetRef().model_dump(mode="json")}


def _merge_pins(
    service: ProjectService,
    store: AppStore,
    action: MergeBranchAction | MergeEpisodeAction,
    human: AuthorizedHuman,
) -> dict[str, Any]:
    from rcp.runs.branch_merge_context import merge_history
    from rcp.runs.episodes.merge import branch_merge_preview, merge_owner, merge_preview

    if isinstance(action, MergeBranchAction):
        try:
            source = merge_history(
                service, GraphTargetRef(kind="branch", branch_id=action.branch_id)
            )
            preview = branch_merge_preview(service, store, action.branch_id, authorized_by=human)
        except KeyError as exc:
            raise ValueError("branch_not_found") from exc
    else:
        episode = store.episode(action.episode_id)
        if episode is None or episode.project_id != action.project_id:
            raise ValueError("episode_not_found")
        owner = merge_owner(store, episode)
        source = merge_history(service, owner.graph_target)
        preview = merge_preview(
            service, store, owner, authorized_by=human, target_branch=action.target_branch
        )
    # Main is not pinned: the merge plans against live main, and the preview
    # already pins main's value of every field the source changed.
    return {
        "source_head": source.head_ref().model_dump(mode="json"),
        "preview": preview.model_dump(mode="json"),
    }
