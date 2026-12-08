from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import suppress
from typing import TYPE_CHECKING

from rcp.core.models import AuthorizedHuman
from rcp.limits import (
    AUTO_RESEARCH_LIFECYCLE_MAX_NOTICES,
    AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS,
)
from rcp.machine_sleep import seconds_until_automatic_launch
from rcp.runs.auto_research import AutoResearchRunRequest
from rcp.runs.auto_research_admission import (
    ensure_auto_research_child_work_spawned,
    ensure_auto_research_wake_spawned,
    pending_auto_research_mail,
    reconcile_committed_auto_research_dispatches,
    start_auto_research_child_work_message_wake,
    start_auto_research_child_work_watcher_wake,
    start_auto_research_turn,
)
from rcp.runs.auto_research_lifecycle import auto_research_lifecycle_delivery
from rcp.runs.auto_research_mail import auto_research_mail_claim_prefix
from rcp.runs.auto_research_questions import is_question_answer_mail
from rcp.runs.provider_login import AdmissionRefused
from rcp.storage import (
    AgentTaskRecord,
    AppStore,
    AutoResearchActorBusy,
    AutoResearchLifecycleNoticeRecord,
    AutoResearchMessageRecord,
    AutoResearchMessageRole,
    EpisodeInvocationCeilingReached,
    EpisodeNotRunning,
    EpisodeRecord,
    WatcherRecord,
)
from rcp.storage.models import _required_timestamp
from rcp.watchers import watcher_wake_message

if TYPE_CHECKING:
    from rcp.background import BackgroundAgentTasks
    from rcp.watchers import AdmissionFence


def record_auto_research_message(
    store: AppStore,
    *,
    message_id: str | None = None,
    episode_id: str,
    sender_role: AutoResearchMessageRole,
    sender_task_id: str | None,
    authorized_by: AuthorizedHuman | None,
    recipient_task_id: str,
    body: str,
    control_node_id: str | None = None,
) -> AutoResearchMessageRecord:
    """Persist one hearsay-only message before attempting its paid wake."""

    if message_id is not None and (not isinstance(message_id, str) or not message_id.strip()):
        raise ValueError("a auto_research message id must not be blank")
    return store.record_auto_research_message(
        AutoResearchMessageRecord(
            message_id=message_id if message_id is not None else str(uuid.uuid4()),
            episode_id=episode_id,
            sender_role=sender_role,
            sender_task_id=sender_task_id,
            authorized_by=authorized_by,
            recipient_task_id=recipient_task_id,
            control_node_id=control_node_id,
            body=body,
            created_at=store.now(),
        )
    )


def pending_auto_research_mail_recipients(
    store: AppStore,
    *,
    episode_id: str | None = None,
) -> list[tuple[str, str]]:
    """Enumerate undelivered mail by stable canonical auto_research actor."""

    episode_ids = set(store.auto_research_episode_ids(episode_id))
    recipients: set[tuple[str, str]] = set()
    for current_episode_id in episode_ids:
        recipient_ids = {
            message.recipient_task_id
            for message in store.auto_research_messages(current_episode_id)
            if message.delivered_at is None
            and message.recipient_kind == "actor"
            and message.recipient_task_id is not None
        }
        for recipient_task_id in sorted(recipient_ids):
            pending = store.pending_auto_research_messages(
                current_episode_id,
                recipient_task_id,
            )
            if not _standalone_mail_prefix(store, pending):
                continue
            child = store.auto_research_child_work(recipient_task_id)
            if child is not None:
                if child.episode_id != current_episode_id:
                    raise ValueError("auto_research mail recipient is outside the auto_research")
                if child.worker_id != recipient_task_id:
                    raise ValueError("ordinary child Work mail lost its stable worker identity")
                recipients.add((current_episode_id, child.worker_id))
                continue
            binding = store.auto_research_actor_binding(recipient_task_id)
            if binding.episode_id != current_episode_id:
                raise ValueError("auto_research mail recipient is outside the auto_research")
            if binding.actor_operation_id != recipient_task_id:
                raise ValueError("auto_research mail recipient is not its stable canonical actor")
            recipients.add((current_episode_id, binding.actor_operation_id))
    return sorted(recipients)


def reconcile_pending_auto_research_mail(
    background: BackgroundAgentTasks,
    *,
    episode_id: str | None = None,
) -> list[str]:
    """Retry the existing paid mail wake once for every pending canonical actor."""

    from rcp.runs.auto_research_questions import reconcile_auto_research_question_answers

    reconcile_auto_research_question_answers(background.store)
    started = _reconcile_committed_auto_research_wakes(
        background,
        episode_id=episode_id,
        wake_causes={"message"},
        include_child_work=True,
    )
    for current_episode_id, recipient_task_id in pending_auto_research_mail_recipients(
        background.store,
        episode_id=episode_id,
    ):
        operation_id = deliver_pending_auto_research_mail(
            background,
            episode_id=current_episode_id,
            recipient_task_id=recipient_task_id,
        )
        if operation_id is not None and operation_id not in started:
            started.append(operation_id)
    return started


def pending_auto_research_lifecycle_episodes(
    store: AppStore,
    *,
    episode_id: str | None = None,
) -> list[str]:
    """Enumerate wake-eligible Auto-research parents with pending lifecycle facts."""

    return store.pending_auto_research_lifecycle_episode_ids(episode_id)


def reconcile_pending_auto_research_lifecycle(
    background: BackgroundAgentTasks,
    *,
    episode_id: str | None = None,
) -> list[str]:
    """Retry committed watcher/lifecycle wakes, then claim pending lifecycle facts.

    Call this before ordinary mail reconciliation so pending root mail can share
    the same paid wake without being reclassified as lifecycle input.
    """

    started = _reconcile_committed_auto_research_wakes(
        background,
        episode_id=episode_id,
        wake_causes={"watcher", "graph_condition", "lifecycle"},
        include_child_work=False,
    )
    for current_episode_id in pending_auto_research_lifecycle_episodes(
        background.store,
        episode_id=episode_id,
    ):
        operation_id = deliver_pending_auto_research_lifecycle(
            background,
            episode_id=current_episode_id,
        )
        if operation_id is not None and operation_id not in started:
            started.append(operation_id)
    return started


def _reconcile_committed_auto_research_wakes(
    background: BackgroundAgentTasks,
    *,
    episode_id: str | None,
    wake_causes: set[str],
    include_child_work: bool,
) -> list[str]:
    """Dispatch already-paid queued wakes without reclaiming inputs or budget."""

    store = background.store
    proven_started = reconcile_committed_auto_research_dispatches(
        background,
        episode_id=episode_id,
    )
    episode_ids = store.auto_research_episode_ids(episode_id)
    started: list[str] = []
    for operation_id in proven_started:
        try:
            task = store.agent_task(operation_id)
            if task is None:
                continue
            if task.kind == "auto_research":
                request = AutoResearchRunRequest.model_validate(task.request)
                if request.wake_cause in wake_causes:
                    started.append(operation_id)
            elif include_child_work and any(
                message.delivery_operation_id == operation_id
                for message in store.auto_research_messages(task.episode_id or "")
            ):
                started.append(operation_id)
        except (KeyError, TypeError, ValueError):
            continue
    for current_episode_id in episode_ids:
        episode = store.episode(current_episode_id)
        if episode is None or episode.mode != "auto_research":
            continue
        for task in store.auto_research_tasks(current_episode_id):
            if task.status != "queued":
                continue
            try:
                request = AutoResearchRunRequest.model_validate(task.request)
                if request.wake_cause not in wake_causes:
                    continue
                ensure_auto_research_wake_spawned(
                    background,
                    current_episode_id,
                    operation_id=task.operation_id,
                )
            except (KeyError, TypeError, ValueError):
                continue
            started.append(task.operation_id)
        if not include_child_work:
            continue
        delivered_operation_ids = {
            message.delivery_operation_id
            for message in store.auto_research_messages(current_episode_id)
            if message.delivery_operation_id is not None
        }
        for route in store.auto_research_child_works(current_episode_id):
            if route.current_operation_id not in delivered_operation_ids:
                continue
            task = store.agent_task(route.current_operation_id)
            if task is None or task.status != "queued":
                continue
            try:
                ensure_auto_research_child_work_spawned(
                    background,
                    current_episode_id,
                    route.worker_id,
                    operation_id=task.operation_id,
                    continuation="message_wake",
                )
            except (KeyError, TypeError, ValueError):
                continue
            started.append(task.operation_id)
    return list(dict.fromkeys(started))


def deliver_pending_auto_research_lifecycle(
    background: BackgroundAgentTasks,
    *,
    episode_id: str,
) -> str | None:
    """Atomically claim lifecycle facts and pending root mail into one B wake.

    Lifecycle delivery is root-only. A busy or not-yet-checkpointed root, a
    stopped parent, an exhausted B allowance, or a machine that only just woke
    leaves both inputs unchanged.
    """

    if seconds_until_automatic_launch() > 0:
        return None
    store = background.store
    episode = store.episode(episode_id)
    if episode is None or episode.mode != "auto_research":
        raise KeyError(episode_id)
    root_operation_id = episode.root_operation_id
    if root_operation_id is None:
        return None
    notices = store.pending_auto_research_lifecycle_notices(
        episode_id,
        limit=AUTO_RESEARCH_LIFECYCLE_MAX_NOTICES,
    )
    if not notices:
        return None
    pending_mail = pending_auto_research_mail(
        background,
        episode_id=episode_id,
        recipient_task_id=root_operation_id,
    )
    # Measured from the oldest pending notice, so a steady stream of arrivals
    # cannot push the wake out indefinitely; the wait is at most one grace window.
    oldest_notice_at = min(_required_timestamp(notice.created_at) for notice in notices)
    if (
        not any(is_question_answer_mail(message.message_id) for message in pending_mail.messages)
        and (_required_timestamp(store.now()) - oldest_notice_at).total_seconds()
        < AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS
    ):
        return None
    binding = store.auto_research_actor_binding(root_operation_id)
    if (
        binding.episode_id != episode_id
        or binding.actor_operation_id != root_operation_id
        or binding.role != "orchestrator"
        or binding.control_node_id is not None
    ):
        raise ValueError("Auto-research lifecycle recipient is not the root orchestrator")
    if not binding.native_session_id or not binding.stage_root:
        return None
    current = store.agent_task(binding.current_operation_id)
    if current is None:
        return None
    request = AutoResearchRunRequest.model_validate(current.request).model_copy(
        update={
            "actor_operation_id": root_operation_id,
            "role": "orchestrator",
            "control_node_id": None,
            "session_id": binding.native_session_id,
            "instruction": None,
            "invoked_skill_ids": [],
            "invoked_workflow_ids": [],
            "invoked_provider_skill_names": [],
            "resolved_provider_skills": [],
            "wake_cause": "lifecycle",
            "watcher_ids": [],
        }
    )

    def admit(record, role, cause):
        if role != "orchestrator" or cause != "lifecycle":
            raise ValueError("Lifecycle wake admission changed its root-only policy")
        claim = _RootWakeClaim(
            store,
            episode_id=episode_id,
            root_operation_id=root_operation_id,
            record=record,
            notices=notices,
            pending_messages=pending_mail.messages,
        )
        if not claim.notice_ids:
            return None
        return store.create_auto_research_lifecycle_wake_task(
            record,
            lifecycle_notice_ids=claim.notice_ids,
            message_ids=claim.message_ids,
            expected_pending_notice_ids=claim.expected_pending_notice_ids,
            expected_pending_message_ids=claim.expected_pending_message_ids,
        )

    try:
        task = start_auto_research_turn(
            background,
            episode_id,
            request,
            parent_operation_id=binding.current_operation_id,
            wake_admission=admit,
        )
    except (
        AutoResearchActorBusy,
        EpisodeInvocationCeilingReached,
        EpisodeNotRunning,
        AdmissionRefused,
    ):
        return None
    return task.operation_id if task is not None else None


class _RootWakeClaim:
    """One root wake's notice and mail prefixes, plus the snapshot proving nothing newer arrived."""

    def __init__(
        self,
        store: AppStore,
        *,
        episode_id: str,
        root_operation_id: str,
        record: AgentTaskRecord,
        notices: list[AutoResearchLifecycleNoticeRecord],
        pending_messages: list[AutoResearchMessageRecord],
    ) -> None:
        selected_notices = _lifecycle_claim_prefix(
            episode_id=episode_id,
            recipient_task_id=root_operation_id,
            delivery_operation_id=record.operation_id,
            delivered_at=record.created_at,
            notices=notices,
        )
        # A running child's reply stays held until its attempt settles, so it
        # travels with that child's lifecycle notice instead of costing a wake.
        eligible_messages = _standalone_mail_prefix(store, pending_messages)
        selected_messages = auto_research_mail_claim_prefix(
            episode_id=episode_id,
            recipient_task_id=root_operation_id,
            delivery_operation_id=record.operation_id,
            delivered_at=record.created_at,
            messages=eligible_messages,
        )
        self.notice_ids = [notice.notice_id for notice in selected_notices]
        self.message_ids = [message.message_id for message in selected_messages]
        # When the bounds did not cut the prefix, the snapshot must still be the
        # whole pending set at admission; a row appended meanwhile belongs in this
        # wake, so the claim is refused and a later pass re-reads.
        self.expected_pending_notice_ids = (
            [notice.notice_id for notice in notices]
            if len(selected_notices) == len(notices)
            and len(notices) < AUTO_RESEARCH_LIFECYCLE_MAX_NOTICES
            else None
        )
        self.expected_pending_message_ids = (
            [message.message_id for message in pending_messages]
            if len(selected_messages) == len(eligible_messages)
            else None
        )


def _lifecycle_claim_prefix(
    *,
    episode_id: str,
    recipient_task_id: str,
    delivery_operation_id: str,
    delivered_at: str,
    notices: list[AutoResearchLifecycleNoticeRecord],
) -> list[AutoResearchLifecycleNoticeRecord]:
    """Select the largest deterministic prefix accepted by the wire schema."""

    selected: list[AutoResearchLifecycleNoticeRecord] = []
    for notice in notices:
        claimed = notice.model_copy(
            update={
                "state": "delivered",
                "delivered_at": delivered_at,
                "delivery_operation_id": delivery_operation_id,
            }
        )
        try:
            auto_research_lifecycle_delivery(
                episode_id=episode_id,
                recipient_task_id=recipient_task_id,
                delivery_operation_id=delivery_operation_id,
                notices=[*selected, claimed],
            )
        except ValueError:
            break
        selected.append(claimed)
    return selected


def deliver_pending_auto_research_mail(
    background: BackgroundAgentTasks,
    *,
    episode_id: str,
    recipient_task_id: str,
) -> str | None:
    """Atomically claim one recipient's pending batch and start its saved actor.

    Busy, not-yet-checkpointed, stopped, and exhausted actors, and a machine that
    only just woke, leave the durable messages untouched for a later pass.
    """

    if seconds_until_automatic_launch() > 0:
        return None
    delivery = pending_auto_research_mail(
        background,
        episode_id=episode_id,
        recipient_task_id=recipient_task_id,
    )
    eligible_messages = _standalone_mail_prefix(background.store, delivery.messages)
    if not eligible_messages:
        return None
    delivery = delivery.model_copy(update={"messages": eligible_messages})
    child = background.store.auto_research_child_work(recipient_task_id)
    if child is not None:
        if child.episode_id != episode_id or child.worker_id != recipient_task_id:
            raise ValueError("ordinary child Work mail recipient is outside the auto_research")
        operation_id = str(uuid.uuid4())
        created_at = background.store.now()
        selected_messages = auto_research_mail_claim_prefix(
            episode_id=episode_id,
            recipient_task_id=child.worker_id,
            delivery_operation_id=operation_id,
            delivered_at=created_at,
            messages=delivery.messages,
        )
        if not selected_messages:
            return None
        try:
            task = start_auto_research_child_work_message_wake(
                background,
                episode_id,
                child.worker_id,
                [message.message_id for message in selected_messages],
                operation_id=operation_id,
                created_at=created_at,
            )
        except (EpisodeInvocationCeilingReached, EpisodeNotRunning, AdmissionRefused):
            return None
        return task.operation_id if task is not None else None
    binding = background.store.auto_research_actor_binding(recipient_task_id)
    if binding.episode_id != episode_id:
        raise ValueError("auto_research mail recipient is outside the auto_research")
    if not binding.native_session_id or not binding.stage_root:
        return None
    episode = background.store.episode(episode_id)
    if (
        episode is not None
        and binding.actor_operation_id == episode.root_operation_id
        and background.store.pending_auto_research_lifecycle_notices(episode_id, limit=1)
    ):
        # The lifecycle wake claims root mail with its notices, so a separate mail
        # wake here would spend a second allocation; an answer skips the grace.
        if any(is_question_answer_mail(message.message_id) for message in eligible_messages):
            return deliver_pending_auto_research_lifecycle(background, episode_id=episode_id)
        return None
    current = background.store.agent_task(binding.current_operation_id)
    if current is None:
        return None
    request = AutoResearchRunRequest.model_validate(current.request).model_copy(
        update={
            "actor_operation_id": binding.actor_operation_id,
            "role": binding.role,
            "control_node_id": binding.control_node_id,
            "session_id": binding.native_session_id,
            "instruction": None,
            "invoked_skill_ids": [],
            "invoked_workflow_ids": [],
            "invoked_provider_skill_names": [],
            "resolved_provider_skills": [],
            "wake_cause": "message",
            "watcher_ids": [],
        }
    )
    try:
        task = start_auto_research_turn(
            background,
            episode_id,
            request,
            parent_operation_id=binding.current_operation_id,
            mail_delivery=delivery,
        )
    except (
        AutoResearchActorBusy,
        EpisodeInvocationCeilingReached,
        EpisodeNotRunning,
        AdmissionRefused,
    ):
        return None
    return task.operation_id if task is not None else None


def _standalone_mail_prefix(
    store: AppStore,
    messages: list[AutoResearchMessageRecord],
) -> list[AutoResearchMessageRecord]:
    """Hold a child reply until its exact attempt settles and emits lifecycle."""

    selected: list[AutoResearchMessageRecord] = []
    for message in messages:
        if message.sender_role == "worker" and message.sender_task_id is not None:
            child = store.auto_research_child_work_for_operation(message.sender_task_id)
            sender = store.agent_task(message.sender_task_id) if child is not None else None
            if sender is not None and sender.status in {"queued", "running", "pausing"}:
                break
        selected.append(message)
    return selected


def deliver_auto_research_watchers(
    background: BackgroundAgentTasks,
    agent_id: str,
    episode: EpisodeRecord,
    ready: list[WatcherRecord],
    fence: AdmissionFence | None,
) -> None:
    """Wake one Auto-research agent for its ready watchers on its saved session.

    A child Work route continues its saved Work turn unmetered. An actor wake
    spends one allocation; the root orchestrator's wake also carries its
    pending lifecycle notices and mail. A refused or lost claim leaves the
    watchers ready for a later pass.
    """

    if not ready:
        return
    watcher_ids = [item.watcher_id for item in ready]

    def claim(start: Callable[[], object]) -> None:
        def run() -> None:
            with (
                background._watcher_delivery_lock,
                suppress(
                    AutoResearchActorBusy,
                    EpisodeInvocationCeilingReached,
                    EpisodeNotRunning,
                    AdmissionRefused,
                ),
            ):
                if background._accepting_watcher_deliveries:
                    start()

        if fence is None:
            run()
        else:
            fence(run)

    store = background.store
    child = store.auto_research_child_work(agent_id)
    if child is not None:
        claim(
            lambda: start_auto_research_child_work_watcher_wake(
                background,
                child.episode_id,
                child.worker_id,
                watcher_ids,
                message=watcher_wake_message(ready),
            )
        )
        return
    actor_operation_id = agent_id if store.episode(agent_id) is None else episode.root_operation_id
    if actor_operation_id is None:
        return
    binding = store.auto_research_actor_binding(actor_operation_id)
    if not binding.native_session_id or not binding.stage_root:
        return
    current = store.agent_task(binding.current_operation_id)
    if current is None:
        return
    wake_cause = (
        "graph_condition"
        if all(check.definition == "graph" for item in ready for check in item.live_checks)
        else "watcher"
    )
    request = AutoResearchRunRequest.model_validate(current.request).model_copy(
        update={
            "episode_id": binding.episode_id,
            "actor_operation_id": binding.actor_operation_id,
            "role": binding.role,
            "control_node_id": binding.control_node_id,
            "session_id": binding.native_session_id,
            "instruction": None,
            "invoked_skill_ids": [],
            "invoked_workflow_ids": [],
            "invoked_provider_skill_names": [],
            "resolved_provider_skills": [],
            "wake_cause": wake_cause,
            "watcher_ids": watcher_ids,
        }
    )
    is_root = (
        binding.role == "orchestrator" and binding.actor_operation_id == episode.root_operation_id
    )
    notices = (
        store.pending_auto_research_lifecycle_notices(
            binding.episode_id, limit=AUTO_RESEARCH_LIFECYCLE_MAX_NOTICES
        )
        if is_root
        else []
    )
    pending_mail = (
        pending_auto_research_mail(
            background,
            episode_id=binding.episode_id,
            recipient_task_id=binding.actor_operation_id,
        )
        if is_root
        else None
    )

    def admit(record, _role, cause):
        continuation_cause = {
            "watcher": "watcher_wake",
            "graph_condition": "graph_condition_wake",
        }[cause]
        if pending_mail is None:
            return store.create_auto_research_watcher_wake_task(
                record, agent_id, watcher_ids, continuation_cause=continuation_cause
            )
        root_claim = _RootWakeClaim(
            store,
            episode_id=binding.episode_id,
            root_operation_id=binding.actor_operation_id,
            record=record,
            notices=notices,
            pending_messages=pending_mail.messages,
        )
        return store.create_auto_research_watcher_wake_task(
            record,
            agent_id,
            watcher_ids,
            continuation_cause=continuation_cause,
            lifecycle_notice_ids=root_claim.notice_ids,
            message_ids=root_claim.message_ids,
            expected_pending_notice_ids=root_claim.expected_pending_notice_ids,
            expected_pending_message_ids=root_claim.expected_pending_message_ids,
        )

    claim(
        lambda: start_auto_research_turn(
            background,
            binding.episode_id,
            request,
            parent_operation_id=binding.current_operation_id,
            wake_admission=admit,
        )
    )
