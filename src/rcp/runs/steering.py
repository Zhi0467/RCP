from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from rcp.background import BackgroundAgentTasks
from rcp.limits import PROVIDER_STEER_ACK_TIMEOUT_SECONDS
from rcp.providers import ProviderRuntime, ProviderSteeringState, ProviderSteerReceipt, profile_for
from rcp.runs.chat import (
    _append_chat_records,
    _chat_path,
    question_answer_message_id,
    question_answer_text,
)
from rcp.runs.question_snapshots import answered_question_part
from rcp.runs.space_chat import (
    SpaceThreadOwner,
    append_space_message,
    append_space_records,
    space_transcript_lock,
)
from rcp.runs.task_policy import load_stored_request
from rcp.service import (
    ChatMessage,
    ChatSentComments,
    ProjectService,
    RunRequest,
    SteeringReceipt,
    _chat_message_from_record,
    _fold_chat_receipts,
    _StoredChatRecord,
    canonical_space_chat_path,
    read_space_chat_records,
)
from rcp.storage import AgentTaskRecord, AppStore
from rcp.storage.models import AutoResearchMessageRecord
from rcp.storage.question_models import QuestionRecord
from rcp.storage.questions import question_receiver_binds

logger = logging.getLogger(__name__)


def chat_steering_visible(store: AppStore, record: AgentTaskRecord) -> bool:
    """Any turn of a member's chat takes their steer, never orchestrator-routed work."""
    return (
        record.kind in {"node_chat", "project_chat", "space_chat"}
        and record.request.get("trigger", "human") != "orchestrator"
        and store.auto_research_child_work_for_operation(record.operation_id) is None
    )


def _recorded_runtime(record: AgentTaskRecord) -> ProviderRuntime | None:
    try:
        return profile_for(str(record.request.get("provider"))).runtime(record.runtime_id)
    except ValueError:
        return None


def chat_steer_action_label(record: AgentTaskRecord) -> str:
    runtime = _recorded_runtime(record)
    return (runtime.steer_action_label or "") if runtime is not None else ""


def chat_steering_state(
    background: BackgroundAgentTasks, record: AgentTaskRecord
) -> ProviderSteeringState:
    if not chat_steering_visible(background.store, record):
        return ProviderSteeringState(False, "Only human conversation turns can be steered.", None)
    return _live_steering_state(background, record)


def provider_takes_steers(record: AgentTaskRecord) -> bool:
    try:
        profile = profile_for(str(record.request.get("provider")))
    except ValueError:
        return False
    return profile.runtime(profile.configured_runtime_id(None)).supports_steering


def _live_steering_state(
    background: BackgroundAgentTasks, record: AgentTaskRecord
) -> ProviderSteeringState:
    if record.history_only or record.status != "running":
        return ProviderSteeringState(False, "This task attempt is not running.", None)
    runtime = _recorded_runtime(record)
    if runtime is None:
        return ProviderSteeringState(False, "The recorded provider runtime is unavailable.", None)
    if not runtime.supports_steering:
        return ProviderSteeringState(
            False, f"{record.runtime_label} does not support live steering.", None
        )
    control = background.live_control(record.operation_id)
    if control is None:
        return ProviderSteeringState(False, "This task attempt has no live provider process.", None)
    return control.steering_state()


def _receipt(attempt: int, turn_id: str, status: str, reason: str | None) -> SteeringReceipt:
    return SteeringReceipt(
        attempt=attempt,
        turn_id=turn_id,
        status=status,
        label={
            "delivered": "Delivered",
            "refused": "Refused",
            "unknown": "Delivery unknown",
            "queued": "Queued",
        }[status],
        reason=reason,
    )


def _chat_records(
    service: ProjectService | SpaceThreadOwner, path: Path
) -> list[_StoredChatRecord]:
    if isinstance(service, SpaceThreadOwner):
        thread = service.thread
        return read_space_chat_records(service.catalog.data_dir, thread.user_id, thread.thread_id)
    if not path.exists():
        return []
    return _fold_chat_receipts(
        [
            _StoredChatRecord.model_validate_json(line)
            for line in path.read_text().split("\n")
            if line
        ]
    )


def _steering_path(service: ProjectService | SpaceThreadOwner, request: RunRequest) -> Path:
    if isinstance(service, SpaceThreadOwner):
        return canonical_space_chat_path(
            service.catalog.data_dir, service.thread.user_id, service.thread_id
        )
    return _chat_path(service, request)


def _steering_transaction(
    service: ProjectService | SpaceThreadOwner,
) -> AbstractContextManager[object]:
    if isinstance(service, SpaceThreadOwner):
        return space_transcript_lock(service.store, service.thread_id)
    return service.history.workspace.transaction()


def _append_steering_records(
    service: ProjectService | SpaceThreadOwner,
    path: Path,
    records: list[dict[str, object]],
    *,
    reserve_prompt: bool = False,
) -> None:
    if isinstance(service, SpaceThreadOwner):
        records = [
            {key: value for key, value in record.items() if key not in {"nodeId", "graphTarget"}}
            for record in records
        ]
        append_space_records(
            service.store,
            service.catalog.data_dir,
            service.thread,
            records,
            reserve_prompt=reserve_prompt,
        )
    else:
        _append_chat_records(service, path, records, reserve_prompt=reserve_prompt)


def _record_steer(
    service: ProjectService | SpaceThreadOwner,
    request: RunRequest,
    record: AgentTaskRecord,
    *,
    message_id: str,
    text: str,
    receipt: SteeringReceipt,
    question_id: str | None = None,
    sent_comments: ChatSentComments | None = None,
) -> _StoredChatRecord:
    """Append one steer to the transcript inside the caller's transaction, once.

    Reads the transcript for identity only: whether this steer or the turn's
    prompt is recorded.
    """
    path = _steering_path(service, request)
    records = _chat_records(service, path)
    existing = next((item for item in records if item.uuid == message_id), None)
    if existing is not None and (existing.steering is None or existing.steering.status != "queued"):
        return existing
    timestamp = datetime.now(UTC).isoformat()
    common = {
        "sessionId": request.chat_id,
        "nativeSessionId": record.native_session_id,
        "nodeId": request.node_id,
        "chatScope": request.chat_scope,
        "provider": request.provider,
        "model": request.model or "provider-default",
        "reasoning": request.reasoning,
        "fast": bool(request.fast),
        "executionMachine": request.run_on,
        "cwd": str(service.catalog.data_dir)
        if isinstance(service, SpaceThreadOwner)
        else str(service.manifest.research_dir.parent),
        "timestamp": timestamp,
        "operationId": record.operation_id,
        "mode": request.mode,
        "trigger": "human",
        **({"source": request.source} if request.source is not None else {}),
        "type": "user",
        "role": "user",
    }
    if isinstance(service, SpaceThreadOwner):
        common.update({"chatScope": "space", "privateOwner": service.thread.user_id})
        common.pop("nodeId", None)
    stored = _StoredChatRecord.model_validate(
        {
            **common,
            "uuid": message_id,
            "text": text,
            "steering": receipt.model_dump(),
            "questionId": question_id,
            "sentComments": sent_comments,
        }
    )
    # The normal exchange arrives only on completion. Reserve its prompt first
    # so a steer cannot become the conversation title or precede its own turn.
    if isinstance(service, SpaceThreadOwner):
        # Once for the whole turn, as at launch, so a Retry adds no second copy.
        append_space_message(
            service, request, record.operation_id, role="user", text=request.message or ""
        )
    elif not any(
        item.operation_id == record.operation_id and item.role == "user" and item.steering is None
        for item in records
    ):
        _append_steering_records(
            service,
            path,
            [
                {
                    **common,
                    "trigger": request.trigger,
                    "uuid": str(uuid.uuid4()),
                    "text": request.message,
                    "timestamp": record.created_at,
                    "attachments": [item.model_dump(mode="json") for item in request.attachments],
                }
            ],
            reserve_prompt=True,
        )
    _append_steering_records(service, path, [stored.model_dump(mode="json", by_alias=True)])
    return stored


def _require_same_steer(
    existing: _StoredChatRecord,
    operation_id: str,
    text: str,
    attempt: int,
    expected_turn_id: str,
) -> None:
    if (
        existing.operation_id != operation_id
        or existing.text != text
        or existing.steering is None
        or existing.steering.attempt != attempt
        or existing.steering.turn_id != expected_turn_id
    ):
        raise ValueError("The steering message UUID was already used for a different request.")


def _steer_receipt(
    background: BackgroundAgentTasks,
    operation_id: str,
    place: ChatDelivery,
    attempt: int,
    expected_turn_id: str,
) -> tuple[AgentTaskRecord, SteeringReceipt]:
    """The current attempt, and the receipt a new steer of it is recorded with."""
    current = background.store.agent_task(operation_id)
    assert current is not None
    state = chat_steering_state(background, current)
    refusal = (
        "The task attempt does not match."
        if current.attempt != attempt
        else state.reason
        if not state.can_steer
        else "The provider turn does not match."
        if state.turn_id != expected_turn_id
        else "An earlier message still waits."
        if not place.is_first()
        or background.store.waiting_sent_messages(str(current.request.get("chat_id") or ""))
        else None
    )
    return current, _receipt(
        attempt,
        expected_turn_id,
        "refused" if refusal else "unknown",
        refusal
        or "Provider acknowledgment has not been recorded; this message will not be resent.",
    )


class ChatDelivery:
    """One message's place among those being handed to a chat's turn."""

    def __init__(self, chat_id: str) -> None:
        self._chat_id = chat_id
        self.sent_at = datetime.now(UTC).isoformat()

    def is_first(self) -> bool:
        return _DELIVERIES[self._chat_id][0] is self


_DELIVERIES: dict[str, list[ChatDelivery]] = {}
_DELIVERIES_LOCK = threading.Lock()


@contextmanager
def chat_delivery(chat_id: str) -> Iterator[ChatDelivery]:
    """Held from before a message is written until it is accepted or back in the queue.

    Only the first may write, so none passes one whose outcome is still open. Nothing waits
    here: a later one stays in the queue. The acknowledgment timeout bounds the hold, and a
    new process starts with none, since a message written by the old one is never resent.
    """
    with _DELIVERIES_LOCK:
        place = ChatDelivery(chat_id)
        _DELIVERIES.setdefault(chat_id, []).append(place)
    try:
        yield place
    finally:
        with _DELIVERIES_LOCK:
            _DELIVERIES[chat_id].remove(place)
            if not _DELIVERIES[chat_id]:
                del _DELIVERIES[chat_id]


def chat_delivery_open(chat_id: str) -> bool:
    return chat_id in _DELIVERIES


SteerDelivery = tuple[_StoredChatRecord, Future[ProviderSteerReceipt] | None]


def begin_chat_steer(
    service: ProjectService | SpaceThreadOwner,
    background: BackgroundAgentTasks,
    record: AgentTaskRecord,
    place: ChatDelivery,
    *,
    message_id: str,
    attempt: int,
    expected_turn_id: str,
    text: str,
    sent_comments: ChatSentComments | None = None,
) -> tuple[_StoredChatRecord, Future[ProviderSteerReceipt] | None]:
    """Record once in the chat transcript, address one live attempt, never re-send."""
    if not chat_steering_visible(background.store, record):
        raise ValueError("Only human conversation turns can be steered.")
    request = load_stored_request(RunRequest, record.request, operation_id=record.operation_id)
    path = _steering_path(service, request)
    with _steering_transaction(service):
        records = _chat_records(service, path)
        existing = next((item for item in records if item.uuid == message_id), None)
        if existing is not None:
            _require_same_steer(existing, record.operation_id, text, attempt, expected_turn_id)
            return existing, None
        current, receipt = _steer_receipt(
            background, record.operation_id, place, attempt, expected_turn_id
        )
        stored = _record_steer(
            service,
            request,
            current,
            message_id=message_id,
            text=text,
            receipt=receipt,
            sent_comments=sent_comments,
        )
    # Recorded before delivery, so other members see a queued steer too.
    background.bump_steer_revision(record.operation_id)
    assert stored.steering is not None
    if stored.steering.status == "refused":
        return stored, None
    return stored, _write_steer(background, record, stored)


def _write_steer(
    background: BackgroundAgentTasks, record: AgentTaskRecord, stored: _StoredChatRecord
) -> Future[ProviderSteerReceipt]:
    assert stored.steering is not None
    control = background.live_control(record.operation_id)
    try:
        if control is not None:
            return control.steer(stored.steering.turn_id, stored.uuid, stored.text)
        result = ProviderSteerReceipt("refused", "The provider process completed before delivery.")
    except Exception:
        result = ProviderSteerReceipt(
            "unknown", "Provider acknowledgment was lost; this message will not be resent."
        )
    future: Future[ProviderSteerReceipt] = Future()
    future.set_result(result)
    return future


def steer_waiting_message(
    service: ProjectService | SpaceThreadOwner,
    background: BackgroundAgentTasks,
    record: AgentTaskRecord,
    *,
    message_id: str,
    text: str,
    sent_comments: ChatSentComments | None,
    waiting: Callable[[], bool],
    claim: Callable[[], bool],
    release: Callable[[], None],
) -> bool:
    """Steer a waiting message into the turn, or leave it waiting.

    The transcript names it before `claim` takes it from the queue, and only a claimed
    message is written, so an unclaimed one was never sent and can be delivered again.
    `waiting` says, once its place is taken, that it is still the chat's oldest.
    """
    request = load_stored_request(RunRequest, record.request, operation_id=record.operation_id)
    state = chat_steering_state(background, record)
    if not state.can_steer or state.turn_id is None:
        return False
    receipt = _receipt(
        record.attempt,
        state.turn_id,
        "unknown",
        "Provider acknowledgment has not been recorded; this message will not be resent.",
    )

    def reserve() -> _StoredChatRecord:
        with _steering_transaction(service):
            return _record_steer(
                service,
                request,
                record,
                message_id=message_id,
                text=text,
                receipt=receipt,
                sent_comments=sent_comments,
            )

    with chat_delivery(str(request.chat_id)) as place:
        if not place.is_first() or not waiting():
            return False
        stored = reserve()
        if stored.steering != receipt or stored.operation_id != record.operation_id:
            settle_steer_as_queued(service, background, record, (stored, None))
            stored = reserve()
        if not claim():
            settle_steer_as_queued(service, background, record, (stored, None))
            return False
        delivery = (stored, _write_steer(background, record, stored))
        background.bump_steer_revision(record.operation_id)
        message = finish_chat_steer(service, background, record, delivery)
        if message.steering is None or message.steering.status != "refused":
            return True
        settle_steer_as_queued(service, background, record, delivery)
        release()
        return False


def finish_chat_steer(
    service: ProjectService | SpaceThreadOwner,
    background: BackgroundAgentTasks,
    record: AgentTaskRecord,
    delivery: tuple[_StoredChatRecord, Future[ProviderSteerReceipt] | None],
) -> ChatMessage:
    """Wait without project/canonical locks; a disconnect never triggers a resend."""
    stored, future = delivery
    if future is None:
        return _chat_message_from_record(stored)
    assert stored.steering is not None
    try:
        result = future.result(timeout=PROVIDER_STEER_ACK_TIMEOUT_SECONDS)
    except TimeoutError:
        # Cancel only the receipt waiter, not the provider turn. The durable
        # reservation still prevents a retry from sending the message again.
        future.cancel()
        result = ProviderSteerReceipt(
            "unknown", "Provider acknowledgment timed out; this message will not be resent."
        )
    except Exception:
        result = ProviderSteerReceipt(
            "unknown", "Provider acknowledgment was lost; this message will not be resent."
        )
    receipt = _receipt(
        stored.steering.attempt, stored.steering.turn_id, result.status, result.reason
    )
    stored = stored.model_copy(update={"steering": receipt})
    with _steering_transaction(service):
        path = _steering_path(
            service,
            load_stored_request(RunRequest, record.request, operation_id=record.operation_id),
        )
        _append_steering_records(service, path, [stored.model_dump(mode="json", by_alias=True)])
    message = _chat_message_from_record(stored)
    # The final receipt replaces the queued one other members may already show.
    background.bump_steer_revision(record.operation_id)
    return message


def settle_steer_as_queued(
    service: ProjectService | SpaceThreadOwner,
    background: BackgroundAgentTasks,
    record: AgentTaskRecord,
    delivery: SteerDelivery,
) -> ChatMessage:
    """Mark a steer the live turn could not take as moved to the chat's queue."""
    stored = delivery[0]
    assert stored.steering is not None
    with _steering_transaction(service):
        path = _steering_path(
            service,
            load_stored_request(RunRequest, record.request, operation_id=record.operation_id),
        )
        stored = stored.model_copy(
            update={
                "steering": _receipt(
                    stored.steering.attempt, stored.steering.turn_id, "queued", None
                )
            }
        )
        _append_steering_records(service, path, [stored.model_dump(mode="json", by_alias=True)])
    background.bump_steer_revision(record.operation_id)
    return _chat_message_from_record(stored)


_ANSWER_STEERS_LOCK = threading.Lock()
_ANSWER_STEERS_IN_FLIGHT: set[str] = set()


def steer_question_answer(
    service: ProjectService,
    store: AppStore,
    background: BackgroundAgentTasks,
    question: QuestionRecord,
) -> Literal["steered", "in_flight", "not_steered"]:
    """Deliver a chat answer into the chat's running turn instead of queueing a new one.

    Only a later turn bound exactly like the asker can receive it, so the receipt
    rule that retires the follow-up accepts it. Neither the asking turn nor any
    turn whose ask call is still waiting on the question is steered: that call
    returns the answer, and both would deliver it twice.
    The transcript records the answer only after the provider acknowledges it, as
    that turn's steer; refused or unknown delivery leaves the answer to its
    ordinary projection and follow-up turn, so the chat never shows a refusal for
    an answer that still arrives. While one steer awaits acknowledgment, other
    reconcilers see `in_flight` and must leave the answer alone.
    """
    origin = question.origin
    if origin.owner_kind != "chat" or question.state != "answered":
        return "not_steered"
    # Claimed before looking for a target: a reconciler that runs as the target
    # settles finds no running turn, and must not fall back mid-steer.
    with _ANSWER_STEERS_LOCK:
        if question.question_id in _ANSWER_STEERS_IN_FLIGHT:
            return "in_flight"
        _ANSWER_STEERS_IN_FLIGHT.add(question.question_id)
    try:
        # An ask call still polling this question, or just handing back its
        # answer, delivers it itself, whichever turn made it; a steer as well
        # would deliver it twice.
        if store.question_activity.ask_holds_answer(question.question_id):
            return "not_steered"
        target = store.running_chat_task(origin.project_id, origin.owner_id)
        if (
            target is None
            or target.operation_id == origin.operation_id
            or not question_receiver_binds(origin, target)
        ):
            return "not_steered"
        if (turn_id := _steered_turn(store, question, target)) is not None:
            # Delivered earlier, but its transcript record did not land: repair it.
            _record_answer_steer(service, background, question, target, turn_id)
            return "steered"
        state = chat_steering_state(background, target)
        control = background.live_control(target.operation_id)
        if not state.can_steer or state.turn_id is None or control is None:
            return "not_steered"
        return _steer_answer(service, store, background, question, target, state.turn_id, control)
    finally:
        with _ANSWER_STEERS_LOCK:
            _ANSWER_STEERS_IN_FLIGHT.discard(question.question_id)


def repair_received_answer_steer(
    service: ProjectService,
    store: AppStore,
    background: BackgroundAgentTasks,
    question: QuestionRecord,
) -> bool:
    """Restore a steered answer's record after its receiving turn settled.

    A failed transcript write can outlive the turn; the settled turn's receipt
    still names the steer, so the chat keeps the answer on that turn.
    """
    receiver = (
        store.agent_task(question.client_receipt_operation_id)
        if question.client_receipt_operation_id
        else None
    )
    turn_id = _steered_turn(store, question, receiver) if receiver is not None else None
    if receiver is None or turn_id is None:
        return False
    _record_answer_steer(service, background, question, receiver, turn_id)
    return True


def _steered_turn(store: AppStore, question: QuestionRecord, target: AgentTaskRecord) -> str | None:
    """The provider turn an acknowledged steer of this answer reached, if any."""
    # Only this answer's own steer: an ask call that returned it has another request id.
    return next(
        (
            str(receipt.payload["turn_id"])
            for receipt in store.agent_task_receipts_by_category(
                target.operation_id, "question_answer_acknowledged"
            )
            if receipt.payload.get("question_id") == question.question_id
            and receipt.payload.get("answer_revision") == question.answer_revision
            and receipt.payload.get("request_id") == question_answer_message_id(question)
            and receipt.payload.get("turn_id")
        ),
        None,
    )


def _record_answer_steer(
    service: ProjectService,
    background: BackgroundAgentTasks,
    question: QuestionRecord,
    target: AgentTaskRecord,
    turn_id: str,
) -> None:
    """Project a delivered answer as the target turn's steer, once."""
    request = load_stored_request(RunRequest, target.request, operation_id=target.operation_id)
    with service.history.workspace.transaction():
        _record_steer(
            service,
            request,
            target,
            message_id=question_answer_message_id(question),
            text=question_answer_text(question),
            receipt=_receipt(target.attempt, turn_id, "delivered", None),
            question_id=question.question_id,
        )
    background.bump_steer_revision(target.operation_id)


def _steer_answer(
    service: ProjectService,
    store: AppStore,
    background: BackgroundAgentTasks,
    question: QuestionRecord,
    target: AgentTaskRecord,
    turn_id: str,
    control,
) -> Literal["steered", "not_steered"]:
    from rcp.runs.questions import reconcile_question_receipt

    message_id = question_answer_message_id(question)
    text = answered_question_part(store, question)
    try:
        delivered = (
            control.steer(turn_id, message_id, text)
            .result(timeout=PROVIDER_STEER_ACK_TIMEOUT_SECONDS)
            .status
            == "delivered"
        )
    except Exception:
        delivered = False
    if not delivered:
        return "not_steered"
    # Acknowledgment first: the provider consumed the answer, so a failed
    # transcript write below must never let the answer fall back to a follow-up.
    store.record_agent_task_receipt(
        target.operation_id,
        "question_answer_acknowledged",
        {
            "question_id": question.question_id,
            "answer_revision": question.answer_revision,
            "request_id": message_id,
            "turn_id": turn_id,
        },
        tier="diagnostic",
    )
    # The turn may have settled while the steer awaited acknowledgment; its
    # settlement then saw no receipt, so replay the receipt rule now, before
    # the fallible transcript write.
    reconcile_question_receipt(store, question.question_id)
    _record_answer_steer(service, background, question, target, turn_id)
    return "steered"


def steer_episode_mail(background: BackgroundAgentTasks, task: AgentTaskRecord) -> bool:
    """Steer the next mail batch into a running Experiment invocation or chat turn.

    An Experiment invocation takes its chain's mail, a parent chat's turn its
    chat's. The batch is claimed for that turn before the write, so its chat shows
    the mail on that turn. The provider's acknowledgment settles in the background,
    so callers holding the project admission fence never wait on it. A refused
    steer returns the batch to the next turn; an unknown one keeps it, because a
    steer is never resent.
    """
    recipient = (
        ("episode", task.episode_id)
        if task.episode_id is not None
        else ("chat", str(task.request.get("chat_id") or ""))
    )
    state = _live_steering_state(background, task)
    control = background.live_control(task.operation_id)
    if not recipient[1] or not state.can_steer or state.turn_id is None or control is None:
        return False
    store = background.store
    mail = store.claim_steered_episode_mail(*recipient, task.operation_id)
    if not mail:
        return False
    message_ids = [item.message_id for item in mail]
    try:
        sent = control.steer(state.turn_id, str(uuid.uuid4()), _episode_mail_text(mail))
    except Exception:
        logger.exception("Episode mail steer for %s was not sent", task.operation_id)
        store.release_steered_episode_mail(message_ids, task.operation_id)
        return False

    def refused(outcome: Future[ProviderSteerReceipt]) -> bool:
        return outcome.exception() is None and outcome.result().status == "refused"

    def settle(outcome: Future[ProviderSteerReceipt]) -> None:
        if refused(outcome):
            store.release_steered_episode_mail(message_ids, task.operation_id)

    sent.add_done_callback(settle)
    return not (sent.done() and refused(sent))


def _episode_mail_text(mail: list[AutoResearchMessageRecord]) -> str:
    return "\n\n".join(
        [
            "New mail in your episode mailbox:",
            *(
                f"From {item.authorized_by.display_name if item.authorized_by else item.sender_role}"
                f" ({_mail_label(item)}):\n{item.body}"
                for item in mail
            ),
        ]
    )


def _mail_label(item: AutoResearchMessageRecord) -> str:
    if item.recipient_kind != "chat":
        return item.item_kind
    ref = f" {item.source_ref}" if item.source_ref else ""
    return f"{item.item_kind}{ref}, episode {item.episode_id}"
