"""Messages a member queued on a project thread, each started later as their own turn."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from rcp.agents.agent_owner import chat_turn_kind
from rcp.attachments import ChatAttachmentStore
from rcp.comments.send import CommentSend, chat_turn_send, thread_send_text
from rcp.core.models import AuthorizedHuman
from rcp.limits import (
    AGENT_HANDOFF_DELIVERY_TIMEOUT_SECONDS,
    AGENT_THREAD_QUEUE_MAX_CHARS,
    AGENT_THREAD_QUEUE_RETRY_SECONDS,
    SENT_MESSAGE_LAUNCH_SECONDS,
    SENT_MESSAGE_OPENING_SECONDS,
)
from rcp.projects import ProjectCatalog
from rcp.providers import RETIRED_PROVIDERS
from rcp.runs.agent_thread_commands import _TRANSIENT_DELIVERY, _thread_request
from rcp.runs.agent_threads import (
    agent_turn_active,
    agent_turn_busy,
    latest_agent_turn,
    task_owner,
)
from rcp.runs.proposal_auto_refresh import proposal_auto_refresh_due
from rcp.runs.steering import (
    chat_delivery_open,
    chat_steering_state,
    chat_steering_visible,
    provider_takes_steers,
    steer_waiting_message,
)
from rcp.runs.turn_attachments import claim_turn_attachments
from rcp.storage import AgentTaskRecord, AppStore
from rcp.storage.agent_threads import AgentThreadQueueRecord, QueuedTurnPicks
from rcp.storage.agents import AgentRecord

if TYPE_CHECKING:
    from rcp.background import BackgroundAgentTasks
    from rcp.service import ArtifactContextRequest, ProjectService, RunRequest

logger = logging.getLogger(__name__)


def queued_turn_operation_id(queue_id: str) -> str:
    """The one task id a queued message can start as, so every drain names the same turn."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:agent-thread-queue:{queue_id}"))


def queue_attachment_store(catalog: ProjectCatalog) -> ChatAttachmentStore:
    return ChatAttachmentStore(catalog.data_dir / "chat-attachments")


def release_queued_message(
    store: AppStore, attachment_store: ChatAttachmentStore, row: AgentThreadQueueRecord
) -> None:
    """Reopen a removed or refused message's comment threads, return its uploads to their
    set, and drop its reference copies."""
    operation_id = queued_turn_operation_id(row.queue_id)
    store.reopen_unsent_threads(row.picks.comment_thread_ids, operation_id, row.idempotency_key)
    if row.attachment_set_id is None:
        return
    try:
        attachment_store.release(row.attachment_set_id, operation_id)
    except (ValueError, OSError) as exc:
        logger.warning("Queued message %s kept its files: %s", row.queue_id, exc)


class QueuedComments(NamedTuple):
    """A queued turn's comment send, its text and context, and for artifact comments the
    origin graph target's service."""

    sent: CommentSend
    text: str
    context: ArtifactContextRequest | None
    service: ProjectService | None


def admit_queued_comments(
    store: AppStore,
    catalog: ProjectCatalog,
    thread: AgentRecord,
    user_id: str,
    thread_ids: list[str],
    key: str,
    message: str,
) -> QueuedComments:
    """Admit a queued turn's comments at queue time and again at drain; under the queue's
    key the threads render the snapshot the queue accepted."""
    from rcp.api.dependencies import get_graph_service
    from rcp.runs.artifact_edit_admission import (
        admit_chat_artifact_comment,
        admit_space_artifact_comment,
    )
    from rcp.service import RunRequest

    latest = latest_agent_turn(store, thread.agent_id)
    project_id = thread.project_id or store.space_id
    sent = chat_turn_send(
        store,
        project_id,
        user_id,
        thread_ids,
        key,
        message=message,
        chat_id=thread.agent_id,
        paper=latest is not None and latest.request.get("focus") == "paper",
    )
    if sent.context is None:
        return QueuedComments(sent, sent.text, None, None)
    if thread.project_id is None:
        private_thread = store.agent_thread(thread.agent_id)
        assert private_thread is not None
        context, text = admit_space_artifact_comment(store, private_thread, sent.context, sent.text)
        return QueuedComments(sent, text, context, None)
    origin = store.agent_task(sent.context.operation_id or "")
    service = get_graph_service(catalog, project_id, origin and origin.graph_target.branch_id)
    admitted = admit_chat_artifact_comment(
        store,
        service,
        project_id,
        RunRequest(chat_id=thread.agent_id, message=sent.text, artifact_context=sent.context),
    )
    if admitted.artifact_edit is not None:
        raise ValueError("The artifact's chat takes no human turns now")
    return QueuedComments(sent, admitted.message or "", admitted.artifact_context, service)


def dispatch_thread_queue(
    store: AppStore,
    catalog: ProjectCatalog,
    background: BackgroundAgentTasks,
    *,
    project_admission: Callable[[str], AbstractContextManager[object]],
) -> list[str]:
    """Start each free thread's oldest queued message; one bad row never blocks the others.

    A deferred message arms one later pass, so it starts or times out without another event.
    """
    rows = store.pending_agent_thread_queue()
    admitted = _start_waiting(store, catalog, background, rows, project_admission)
    held = {row.thread_id for row in rows if chat_delivery_open(row.thread_id)}
    for chat_id in sorted(held.union(store.chats_with_sent_messages())):
        _schedule_sent_messages(store, catalog, background, chat_id, 0, project_admission)
    return admitted


def _start_waiting(
    store: AppStore,
    catalog: ProjectCatalog,
    background: BackgroundAgentTasks,
    rows: list[AgentThreadQueueRecord],
    project_admission: Callable[[str], AbstractContextManager[object]],
) -> list[str]:
    admitted: list[str] = []
    for row in rows:
        try:
            if operation_id := admit_queued_message(
                store, catalog, background, row, project_admission
            ):
                admitted.append(operation_id)
        except Exception:
            logger.exception("Queued message %s could not be deferred", row.queue_id)
    if any(row.deferred_at is not None for row in store.pending_agent_thread_queue()):
        background.schedule_deferred_pass(
            "thread_queue",
            AGENT_THREAD_QUEUE_RETRY_SECONDS,
            lambda: dispatch_thread_queue(
                store, catalog, background, project_admission=project_admission
            ),
        )
    return admitted


SentMessageWait = Literal["files", "skills", "agent", "earlier"]


def _next_turn_only(row: AgentThreadQueueRecord) -> SentMessageWait | None:
    """What a steer cannot carry, so the message has to start a turn."""
    picks = row.picks
    if row.attachment_set_id is not None:
        return "files"
    if picks.invoked_workflow_ids or picks.invoked_skill_ids or picks.invoked_provider_skill_names:
        return "skills"
    return None


def _active_turn(store: AppStore, chat_id: str) -> AgentTaskRecord | None:
    latest = latest_agent_turn(store, chat_id)
    if latest is None:
        return None
    if latest.status in {"queued", "running"}:
        return latest
    return store.running_chat_task(latest.project_id, chat_id)


def _turn_takes_messages(store: AppStore, turn: AgentTaskRecord) -> bool:
    return chat_steering_visible(store, turn) and provider_takes_steers(turn)


def sent_message_waits(
    store: AppStore, chat_id: str, rows: list[AgentThreadQueueRecord]
) -> dict[str, SentMessageWait]:
    """Why each sent message waits out the active turn; one that only needs it to open is absent."""
    sent = [row for row in rows if row.picks.sent and row.refusal_reason is None]
    turn = _active_turn(store, chat_id) if sent else None
    if turn is None:
        return {}
    if not _turn_takes_messages(store, turn):
        return {row.queue_id: "agent" for row in sent}
    waits: dict[str, SentMessageWait] = {}
    for row in sent:
        if reason := _next_turn_only(row) or ("earlier" if waits else None):
            waits[row.queue_id] = reason
    return waits


def _schedule_sent_messages(
    store: AppStore,
    catalog: ProjectCatalog,
    background: BackgroundAgentTasks,
    chat_id: str,
    delay: float,
    project_admission: Callable[[str], AbstractContextManager[object]],
) -> None:
    def deliver() -> None:
        again = deliver_sent_messages(store, catalog, background, chat_id)
        if again is not None:
            _schedule_sent_messages(store, catalog, background, chat_id, again, project_admission)
            return
        rows = [row for row in store.pending_agent_thread_queue() if row.thread_id == chat_id]
        if _start_waiting(store, catalog, background, rows, project_admission):
            _schedule_sent_messages(store, catalog, background, chat_id, 0, project_admission)

    background.schedule_deferred_pass(f"sent_messages:{chat_id}", delay, deliver)


def deliver_sent_messages(
    store: AppStore,
    catalog: ProjectCatalog,
    background: BackgroundAgentTasks,
    chat_id: str,
) -> float | None:
    """Steer a chat's waiting sent messages into its running turn, in the order sent.

    One the turn cannot take holds every later one back, so none arrives out of order.
    Returns when to look again, or None when the rest can only start a turn.
    """
    if chat_delivery_open(chat_id):
        return SENT_MESSAGE_OPENING_SECONDS
    for row in store.waiting_sent_messages(chat_id):
        turn = _active_turn(store, chat_id)
        if turn is None or _next_turn_only(row) or not _turn_takes_messages(store, turn):
            return None
        control = background.live_control(turn.operation_id)
        if control is None:
            return SENT_MESSAGE_LAUNCH_SECONDS
        state = control.steering_state()
        if state.ended:
            return None
        if not chat_steering_state(background, turn).can_steer:
            return SENT_MESSAGE_OPENING_SECONDS
        if refusal := _member_refusal(store, store.agent(chat_id), row):
            _refuse(store, catalog, row, refusal)
            continue
        if not _steer_row(store, catalog, background, turn, row):
            return SENT_MESSAGE_OPENING_SECONDS
    return None


def _steer_row(
    store: AppStore,
    catalog: ProjectCatalog,
    background: BackgroundAgentTasks,
    turn: AgentTaskRecord,
    row: AgentThreadQueueRecord,
) -> bool:
    if turn.project_id != store.space_id:
        store.require_project_accepts_new_work(turn.project_id)
    sent = (
        thread_send_text(
            store,
            turn.project_id,
            row.user_id,
            row.picks.comment_thread_ids,
            row.idempotency_key,
            message=row.message,
            chat_id=row.thread_id,
            paper=turn.request.get("focus") == "paper",
        )
        if row.picks.comment_thread_ids
        else None
    )
    service = task_owner(store, turn, catalog=catalog)
    delivered = steer_waiting_message(
        service,
        background,
        turn,
        message_id=queued_turn_operation_id(row.queue_id),
        text=sent.text if sent is not None else row.message,
        sent_comments=sent.shown if sent is not None else None,
        waiting=lambda: (
            [item.queue_id for item in store.waiting_sent_messages(row.thread_id)[:1]]
            == [row.queue_id]
        ),
        claim=lambda: store.claim_steered_queue_item(row.queue_id, turn.operation_id),
        release=lambda: store.release_steered_queue_item(row.queue_id, turn.operation_id),
    )
    if delivered and sent is not None:
        store.mark_threads_sent(
            sent.rendered_through, turn.operation_id, row.idempotency_key, row.user_id
        )
    return delivered


def admit_queued_message(
    store: AppStore,
    catalog: ProjectCatalog,
    background: BackgroundAgentTasks,
    row: AgentThreadQueueRecord,
    project_admission: Callable[[str], AbstractContextManager[object]],
) -> str | None:
    """Start the message as the member's own turn, refuse it for good, or leave it waiting.

    An unexpected failure defers it like a transient one, so the delivery timeout refuses it.
    """
    try:
        return _admit_queued_message(store, catalog, background, row, project_admission)
    except Exception as exc:
        logger.exception("Queued message %s admission failed", row.queue_id)
        _defer(store, catalog, row, type(exc).__name__)
        return None


def _admit_queued_message(
    store: AppStore,
    catalog: ProjectCatalog,
    background: BackgroundAgentTasks,
    row: AgentThreadQueueRecord,
    project_admission: Callable[[str], AbstractContextManager[object]],
) -> str | None:
    due = proposal_auto_refresh_due(store, catalog, row)
    if due is False:
        store.remove_agent_thread_queue_item(row.queue_id)
        return None
    if due is None:
        return None
    thread = store.agent(row.thread_id)
    ready = _queue_ready(store, thread, row)
    if isinstance(ready, str):
        _refuse(store, catalog, row, ready)
        return None
    if ready is None:
        if row.deferred_at is not None:
            store.clear_agent_thread_queue_deferral(row.queue_id)
        return None
    assert thread is not None
    try:
        return _start_queued_turn(store, catalog, background, row, thread, ready, project_admission)
    except _TRANSIENT_DELIVERY as exc:
        _defer(store, catalog, row, str(exc))
    except (ValueError, KeyError) as exc:
        if agent_turn_busy(store, thread.agent_id):
            logger.warning("Queued message %s waits: another turn took the thread", row.queue_id)
        else:
            _refuse(store, catalog, row, str(exc) or type(exc).__name__)
    return None


def _queue_ready(
    store: AppStore, thread: AgentRecord | None, row: AgentThreadQueueRecord
) -> AuthorizedHuman | str | None:
    """The member to start as, a final refusal reason, or None while the thread is busy.

    A sent message does not wait out a paused turn: like any send there, it starts the next.
    The turn is looked at before the open deliveries, since none can open once it is over.
    """
    if refusal := _member_refusal(store, thread, row):
        return refusal
    assert thread is not None
    member = store.space_user(row.user_id)
    assert member is not None
    if (
        agent_turn_active(store, thread.agent_id)
        if row.picks.sent
        else agent_turn_busy(store, thread.agent_id)
    ):
        return None
    if chat_delivery_open(row.thread_id) or not _is_oldest_waiting(store, row):
        return None
    return AuthorizedHuman(
        space_id=store.space_id, user_id=row.user_id, display_name=member.display_name or ""
    )


def _is_oldest_waiting(store: AppStore, row: AgentThreadQueueRecord) -> bool:
    """Whether no message a turn refused came back ahead of this one since it was read."""
    waiting = (
        item for item in store.agent_thread_queue(row.thread_id) if item.refusal_reason is None
    )
    oldest = next(waiting, None)
    return oldest is not None and oldest.queue_id == row.queue_id


def _member_refusal(
    store: AppStore, thread: AgentRecord | None, row: AgentThreadQueueRecord
) -> str | None:
    """Why this member can never send the message to this chat, if so."""
    private_thread = store.agent_thread(row.thread_id)
    if (
        thread is None
        or (private_thread is not None and private_thread.closed_at)
        or (thread.owner_user_id is not None and thread.owner_user_id != row.user_id)
    ):
        return "thread_closed"
    if refusal := store.chat_turn_refusal(thread.project_id or store.space_id, thread.agent_id):
        return refusal
    if thread.project_id and not store.is_project_member(thread.project_id, row.user_id):
        return "not_project_member"
    member = store.space_user(row.user_id)
    if member is None or member.removed_at or member.removal_started_at:
        return "member_removed"
    if not (member.display_name or "").strip():
        return "display_name_blank"
    return None


def _supported_agent(chosen: RunRequest | QueuedTurnPicks) -> dict[str, Any]:
    """The recorded agent, or nothing when RCP retired it so the default applies."""

    if chosen.provider is None or chosen.provider in RETIRED_PROVIDERS:
        return {}
    return {
        "provider": chosen.provider,
        "model": chosen.model,
        "reasoning": chosen.reasoning,
        "fast": chosen.fast or False,
    }


def _start_queued_turn(
    store: AppStore,
    catalog: ProjectCatalog,
    background: BackgroundAgentTasks,
    row: AgentThreadQueueRecord,
    thread: AgentRecord,
    member: AuthorizedHuman,
    project_admission: Callable[[str], AbstractContextManager[object]],
) -> str:
    from rcp.api.dependencies import get_graph_service
    from rcp.api.task_requests import _resolved_graph_request
    from rcp.runs.chat_admission import admit_fresh_chat_turn
    from rcp.service import RunRequest

    project_id = thread.project_id or store.space_id
    operation_id = queued_turn_operation_id(row.queue_id)
    previous = latest_agent_turn(store, thread.agent_id, ordinary=True)
    private_thread = store.agent_thread(thread.agent_id)
    if private_thread is not None:
        request = _thread_request(store, private_thread, row.message, wake=False)
        kind = "project_chat" if thread.project_id else "space_chat"
    elif previous is not None:
        last = RunRequest.model_validate(previous.request)
        scope = store.chat_scope(project_id, thread.agent_id)
        if scope is None:
            raise ValueError("The agent has no chat scope to continue")
        request = RunRequest(
            chat_id=thread.agent_id,
            chat_scope=scope[0],
            node_id=scope[1],
            mode="work",
            run_on=last.run_on,
            browser_requested=store.chat_browser_requested(project_id, thread.agent_id),
            **_supported_agent(last),
        )
        kind = chat_turn_kind(scope[0])
    else:
        raise ValueError("The agent has no ordinary turn to continue")
    request = request.model_copy(
        update={
            "message": row.message,
            "source": None,
            "trigger": "human",
            "session_id": None,
            "attachments": [],
            "references": [],
            "artifact_context": None,
            "artifact_edit": None,
            "attachment_batch_id": None,
            "attachment_set_id": row.attachment_set_id,
            "attachment_client_id": row.attachment_client_id,
            "watcher_ids": [],
            "check_in_watcher_ids": [],
            "invoked_workflow_ids": row.picks.invoked_workflow_ids,
            "invoked_skill_ids": row.picks.invoked_skill_ids,
            "invoked_provider_skill_names": row.picks.invoked_provider_skill_names,
            "resolved_provider_skills": [],
            **_supported_agent(row.picks),
        }
    )
    with project_admission(project_id) if thread.project_id else nullcontext():
        sent, service = None, None
        if row.picks.comment_thread_ids:
            sent, text, context, service = admit_queued_comments(
                store,
                catalog,
                thread,
                row.user_id,
                row.picks.comment_thread_ids,
                row.idempotency_key,
                row.message,
            )
            request = request.model_copy(
                update={"message": text, "artifact_context": context, "sent_comments": sent.shown}
            )
        if service is None and thread.project_id:
            service = get_graph_service(
                catalog, project_id, previous.graph_target.branch_id if previous else None
            )
        if service is not None:
            request = _resolved_graph_request(service, kind, request)
        admission = (
            admit_fresh_chat_turn(service, store, project_id, request)
            if service is not None
            else nullcontext(request)
        )
        with admission as request:
            request, _ = claim_turn_attachments(
                store,
                catalog,
                queue_attachment_store(catalog),
                project_id,
                request,
                operation_id=operation_id,
                viewer_id=row.user_id,
            )
            background.start(
                project_id,
                kind,
                request,
                operation_id=operation_id,
                authorized_by=member,
                queue_id=row.queue_id,
            )
    if sent is not None:
        store.mark_threads_sent(
            sent.rendered_through, operation_id, row.idempotency_key, row.user_id
        )
    return operation_id


def _defer(
    store: AppStore, catalog: ProjectCatalog, row: AgentThreadQueueRecord, detail: str
) -> None:
    """Keep the message for a later pass, refusing it once it has waited out the timeout."""
    since = datetime.fromisoformat(store.defer_agent_thread_queue_item(row.queue_id))
    waited = (datetime.fromisoformat(store.now()) - since).total_seconds()
    if waited >= AGENT_HANDOFF_DELIVERY_TIMEOUT_SECONDS:
        _refuse(store, catalog, row, f"delivery_timed_out: {detail}")
    else:
        logger.warning("Queued message %s start deferred: %s", row.queue_id, detail)


def _refuse(
    store: AppStore, catalog: ProjectCatalog, row: AgentThreadQueueRecord, reason: str
) -> None:
    """Refuse for good and release its files, including after a removal raced the claim."""
    refused = store.refuse_agent_thread_queue_item(
        row.queue_id, reason[:AGENT_THREAD_QUEUE_MAX_CHARS]
    )
    if refused is not None or store.agent_thread_queue_item(row.queue_id) is None:
        release_queued_message(store, queue_attachment_store(catalog), row)
