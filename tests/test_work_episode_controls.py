"""A member's Work chat runs their Auto-research controls on the episodes it started."""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from unittest.mock import Mock

from rcp.agents import AgentEvent, AgentProcessControl
from rcp.agents.command_mailbox import CommandTurnIdentity
from rcp.agents.command_protocol import EpisodeCommandRequest
from rcp.background import AgentTaskExecution
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.auto_research import AutoResearchRunRequest
from rcp.runs.questions import work_command_handler
from rcp.runs.shared import _sse
from rcp.service import RunRequest, resolve_dispatch_authority
from rcp.storage import AgentTaskRecord
from rcp.transport.workspace_mailbox import RunStageMailbox

from .helpers import (
    TASK_SETTLE_TIMEOUT,
    async_wait_until,
    authorized_human,
    signed_in_client,
    wait_for_task,
    wait_until,
)
from .helpers import create_named_app as create_app

THREAD_CHAT = str(uuid.uuid4())
OTHER_CHAT = str(uuid.uuid4())


def _episode(key: str, arguments: dict[str, object]) -> EpisodeCommandRequest:
    return EpisodeCommandRequest.model_validate(
        {
            "mailbox_id": "a" * 32,
            "request_id": uuid.uuid4().hex,
            "credential": "b" * 64,
            "verb": "episode",
            "idempotency_key": key,
            "arguments": arguments,
        }
    )


class _Member:
    """The member's app, with Work turns in their thread and in another chat."""

    def __init__(self, manifest, tmp_path: Path, monkeypatch) -> None:
        self.monkeypatch = monkeypatch
        self.app = create_app(str(manifest.path), data_dir=tmp_path / "data")
        self.app.state.reconcile_question_answers = Mock()
        self.client = signed_in_client(self.app)
        self.executions = {}
        self.background = self.app.state.background_tasks
        self.store = self.background.store
        self.project_id = self.app.state.default_project_id
        self.human = authorized_human(self.store)
        self.workspace = tmp_path / "workspace"
        self.workspace.mkdir()
        (self.workspace / "goal.md").write_text("Find why warmup diverges.", encoding="utf-8")
        (self.workspace / "note.md").write_text("Try the smaller batch first.", encoding="utf-8")
        self.stage = tmp_path / "orchestrator-stage"
        self.stage.mkdir()

    def provider_ready(self) -> None:
        self.monkeypatch.setattr(
            "rcp.api.work_episodes.require_auto_research_provider_ready",
            lambda *_args, **_kwargs: None,
        )

    def turn(self, operation_id: str, chat_id: str = THREAD_CHAT, *, run_on: str | None = None):
        request = RunRequest(
            run_on=run_on,
            provider="codex",
            run_truth_scope=["repo-a"],
            chat_scope="project",
            chat_id=chat_id,
            message="Run Auto-research on warmup.",
            mode="work",
        )
        now = self.store.now()
        self.store.create_agent_task(
            AgentTaskRecord(
                operation_id=operation_id,
                project_id=self.project_id,
                kind="project_chat",
                status="running",
                request=request.model_dump(mode="json"),
                created_at=now,
                updated_at=now,
                status_message="Working.",
                native_session_id="session",
                stage_root=str(self.workspace),
                write_scope_fingerprint="a" * 64,
                authorized_by=self.human,
                dispatch_authority=resolve_dispatch_authority("project_chat", request),
            )
        )
        execution = AgentTaskExecution(
            operation_id=operation_id,
            store=self.store,
            control=AgentProcessControl(),
            experiment_card_raiser=self.background.experiment_card_raiser,
            episode_controls=self.background.episode_controls,
        )
        self.executions[operation_id] = execution
        handler = work_command_handler(
            execution, None, mailbox=RunStageMailbox(self.workspace, None)
        )
        identity = CommandTurnIdentity(
            episode_id=None, task_id=operation_id, turn_id="turn", authority="broker"
        )
        return lambda key, arguments: handler(_episode(key, arguments), identity)

    def propose(self, operation_id: str, name: str = "go") -> str | None:
        """Write an Auto-research plan file in this turn's plans/ and record it."""

        from rcp.plan_folder import record_plan_folder, stage_plan_folder

        chat_id = self.store.agent_task(operation_id).request["chat_id"]  # type: ignore[union-attr]
        stage_plan_folder(self.store, operation_id, self.project_id, chat_id, self.workspace, None)
        goal = (self.workspace / "goal.md").read_text(encoding="utf-8")
        body = {"kind": "auto_research", "goal": goal, "invocation_limit": 3}
        target = self.workspace / "plans" / f"{name}.json"
        for staged in (self.workspace / "plans").glob("*.json"):
            held = json.loads(staged.read_text(encoding="utf-8"))
            if held["kind"] == "auto_research":
                target, body = staged, {**held, **body}
        target.write_text(json.dumps(body), encoding="utf-8")
        return record_plan_folder(self.executions[operation_id], self.workspace, None)

    def land(self, operation_id: str):
        self.store.complete_agent_task(operation_id, applied_revision=None, result={"messages": []})
        self.background.experiment_card_raiser(self.executions[operation_id])
        return next(
            question
            for question in self.store.list_questions(project_id=self.project_id)
            if question.origin.operation_id == operation_id
        )

    def start(self, question, **overrides):
        card = self.store.approval_card(question.question_id)
        assert card is not None
        return self.client.post(
            f"/api/approval-cards/{question.question_id}",
            json={
                "decision": "approve",
                "pinned_sha256": card["pinned_sha256"],
                "start": {
                    "kind": "auto_research",
                    "starting_instruction": "Find why warmup diverges.",
                    "invocation_ceiling": 3,
                    **overrides,
                },
            },
        )

    def pausable_orchestrator(self) -> None:
        stage = str(self.stage)

        async def stream(_project_id, _kind, request, execution):
            execution.checkpoint_stage(BACKEND_MACHINE_ID, stage)
            yield _sse(AgentEvent(event="session", session_id="orchestrator-session"))
            await async_wait_until(execution.control.pause_requested.is_set)
            yield _sse(AgentEvent(event="paused", text="Provider process paused."))

        self.background.stream = stream

    def failing_orchestrator(self) -> None:
        stage = str(self.stage)

        async def stream(_project_id, kind, _request, execution):
            if kind != "auto_research":
                yield _sse(AgentEvent(event="done"))
                return
            execution.checkpoint_stage(BACKEND_MACHINE_ID, stage)
            yield _sse(AgentEvent(event="session", session_id="orchestrator-session"))
            yield _sse(AgentEvent(event="error", text="Watcher handoff failed."))

        self.background.stream = stream

    def settling_orchestrator(self) -> None:
        stage = str(self.stage)

        async def stream(_project_id, kind, _request, execution):
            if kind != "auto_research":
                yield _sse(AgentEvent(event="done"))
                return
            execution.checkpoint_stage(BACKEND_MACHINE_ID, stage)
            yield _sse(AgentEvent(event="session", session_id="orchestrator-session"))
            yield _sse(AgentEvent(event="done"))

        self.background.stream = stream


def test_a_work_chat_starts_pauses_resumes_steers_stops_and_extends_its_auto_research(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.provider_ready()
    member.pausable_orchestrator()
    act = member.turn("kickoff-turn")

    assert member.propose("kickoff-turn") is None
    card = member.land("kickoff-turn")
    tapped = member.start(card)
    assert tapped.status_code == 200, tapped.text
    episode_id = tapped.json()["result"]["episode_id"]
    episode = store.episode(episode_id)
    assert episode is not None and episode.mode == "auto_research"
    assert episode.authorized_by == member.human
    assert episode.invocation_ceiling == 3
    assert store.episode_started_from_chat(episode_id).chat_id == THREAD_CHAT  # type: ignore[union-attr]
    repeated_tap = member.start(card)
    assert repeated_tap.status_code == 409
    assert repeated_tap.json()["detail"]["code"] == "card_taken"
    assert [item.episode_id for item in store.episodes(member.project_id, limit=None)] == [
        episode_id
    ]

    root_id = episode.root_operation_id
    assert root_id is not None
    root = store.agent_task(root_id)
    assert root is not None and root.request["started_from_operation_id"] == "kickoff-turn"
    old_writer = {
        key: value for key, value in root.request.items() if key != "started_from_operation_id"
    }
    assert AutoResearchRunRequest.model_validate(old_writer).model_dump(mode="json") == old_writer
    wait_until(lambda: store.agent_task(root_id).status == "running")  # type: ignore[union-attr]
    paused = act("pause", {"action": "pause", "episode_id": episode_id})
    assert paused.status == "ok", paused.message
    wait_for_task(store, root_id, expect="paused")

    member.settling_orchestrator()
    resumed = act("resume", {"action": "resume", "episode_id": episode_id})
    assert resumed.status == "ok", resumed.message
    resumed_id = str(resumed.result["operation_id"])
    assert resumed_id != root_id
    wait_for_task(store, resumed_id, expect="succeeded")

    sent = act("steer", {"action": "message", "episode_id": episode_id, "body_file": "note.md"})
    assert sent.status == "ok", sent.message
    message = store.auto_research_message(str(sent.result["message_id"]))
    assert message is not None and message.authorized_by == member.human

    stopped = act("stop", {"action": "stop", "episode_id": episode_id})
    assert stopped.status == "ok", stopped.message
    wait_until(lambda: store.episode(episode_id).status == "stopped")  # type: ignore[union-attr]
    assert store.episode(episode_id).stop_initiated_by == "agent:kickoff-turn"  # type: ignore[union-attr]

    more = {
        "action": "add_turns",
        "episode_id": episode_id,
        "invocation_limit": 2,
        "body_file": "note.md",
    }
    extended = act("more", more)
    assert extended.status == "ok", extended.message
    continuation = store.episode(str(extended.result["episode_id"]))
    assert continuation is not None and continuation.continues_episode_id == episode_id
    notes = store.auto_research_messages(continuation.episode_id)
    assert [note.body for note in notes] == ["Try the smaller batch first."]
    assert continuation.graph_target == episode.graph_target
    assert continuation.code_worktree == episode.code_worktree
    assert continuation.invocation_ceiling == 2
    assert continuation.authorized_by == member.human
    again = act("more", more)
    assert (again.status, again.result["episode_id"]) == ("ok", continuation.episode_id)
    (member.workspace / "note.md").write_text("Use the larger batch instead.", encoding="utf-8")
    changed = act("more", more)
    assert changed.status == "invalid"
    (member.workspace / "note.md").write_text("Try the smaller batch first.", encoding="utf-8")
    restopped = act("stop-again", {"action": "stop", "episode_id": episode_id})
    assert restopped.status == "ok", restopped.message
    assert restopped.result["episode_id"] == continuation.episode_id


def test_another_chat_cannot_control_the_episode(manifest, tmp_path: Path, monkeypatch) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.settling_orchestrator()
    member.turn("kickoff-turn")
    assert member.propose("kickoff-turn") is None
    card = member.land("kickoff-turn")
    unready = member.start(card)
    assert unready.json()["detail"]["code"] == "provider_not_ready"
    assert store.approval_card(card.question_id)["state"] == "pending"
    member.provider_ready()
    started = member.start(card)
    assert started.status_code == 200, started.text
    episode_id = started.json()["result"]["episode_id"]
    other = member.turn("other-turn", OTHER_CHAT)

    for arguments in (
        {"action": "stop", "episode_id": episode_id},
        {"action": "pause", "episode_id": episode_id},
        {"action": "resume", "episode_id": episode_id},
        {"action": "add_turns", "episode_id": episode_id, "invocation_limit": 2},
        {"action": "message", "episode_id": episode_id, "body_file": "note.md"},
    ):
        refused = other(str(arguments["action"]), arguments)
        assert (refused.status, refused.result["code"]) == ("invalid", "episode_not_started_here")
    assert store.episode(episode_id).stop_requested_at is None  # type: ignore[union-attr]
    assert store.auto_research_messages(episode_id) == []


def test_a_refused_start_retries_with_edited_arguments(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.settling_orchestrator()
    kickoff = member.turn("kickoff-turn")
    assert member.propose("kickoff-turn") is None
    card = member.land("kickoff-turn")
    unready = member.start(card)
    assert unready.json()["detail"]["code"] == "provider_not_ready"
    member.provider_ready()
    started = member.start(card, invocation_ceiling=4, starting_instruction="Compare batch sizes.")
    assert started.status_code == 200, started.text
    episode_id = started.json()["result"]["episode_id"]
    episode = store.episode(episode_id)
    assert episode is not None and episode.invocation_ceiling == 4

    root_id = store.episode(episode_id).root_operation_id  # type: ignore[union-attr]
    wait_for_task(store, root_id, expect="succeeded")
    paused = kickoff("pause", {"action": "pause", "episode_id": episode_id})
    assert (paused.status, paused.result["code"]) == ("invalid", "episode_not_pausable")
    retried = kickoff("retry", {"action": "retry", "episode_id": episode_id})
    assert (retried.status, retried.result["code"]) == ("invalid", "episode_not_retryable")


def test_a_work_chat_retries_the_failed_turn_runs_offers(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    from rcp.runs.auto_research_recovery import reconcile_due_auto_research_recoveries
    from rcp.runs.episodes import reconcile as episode_reconcile
    from rcp.runs.operational_context import chat_child_episode_status

    member = _Member(manifest, tmp_path, monkeypatch)
    store = member.store
    member.provider_ready()
    member.failing_orchestrator()
    settlement_held = threading.Event()
    settle = episode_reconcile.reconcile_auto_research_task_settlement

    def held_settlement(*args):
        settlement_held.wait(TASK_SETTLE_TIMEOUT)
        return settle(*args)

    monkeypatch.setattr(
        episode_reconcile, "reconcile_auto_research_task_settlement", held_settlement
    )
    act = member.turn("kickoff-turn")
    assert member.propose("kickoff-turn") is None
    started = member.start(member.land("kickoff-turn"))
    assert started.status_code == 200, started.text
    episode_id = started.json()["result"]["episode_id"]
    root_id = store.episode(episode_id).root_operation_id  # type: ignore[union-attr]
    wait_for_task(store, root_id, expect="failed")
    [unsettled] = chat_child_episode_status(member.executions["kickoff-turn"])
    assert unsettled["task_control"] is None
    early = act("retry", {"action": "retry", "episode_id": episode_id})
    assert early.status == "invalid"
    settlement_held.set()
    scheduled = wait_until(
        lambda: store.auto_research_recovery(f"task:{root_id}"),
        timeout=TASK_SETTLE_TIMEOUT,
        detail="the failed turn's settlement scheduled no recovery",
    )
    reconcile_due_auto_research_recoveries(member.background, as_of=scheduled.next_attempt_at)
    blocked = wait_until(
        lambda: (
            recovery
            if (recovery := store.auto_research_recovery(f"task:{root_id}")) is not None
            and recovery.status == "blocked"
            else None
        ),
        timeout=TASK_SETTLE_TIMEOUT,
        detail="the repeated failure did not stop the automatic retries",
    )
    [child] = chat_child_episode_status(member.executions["kickoff-turn"])
    assert (child["status"], child["task_control"]) == ("running", "retry")

    paused = act("pause", {"action": "pause", "episode_id": episode_id})
    assert (paused.status, paused.result["code"]) == ("invalid", "episode_not_pausable")
    member.settling_orchestrator()
    monkeypatch.setattr(
        "rcp.runs.auto_research_admission._require_auto_research_retry_target_ready",
        lambda *_args, **_kwargs: None,
    )
    retried = act("retry", {"action": "retry", "episode_id": episode_id})
    assert retried.status == "ok", retried.message
    retry_id = str(retried.result["operation_id"])
    assert retry_id not in {root_id, blocked.operation_id}
    replayed = act("retry", {"action": "retry", "episode_id": episode_id})
    assert (replayed.status, replayed.result["operation_id"]) == ("ok", retry_id)
    wait_for_task(store, retry_id, expect="succeeded")


def test_an_auto_research_plan_file_waits_for_turn_success_and_a_human_start(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    member = _Member(manifest, tmp_path, monkeypatch)
    member.turn("plan-turn")
    assert member.propose("plan-turn") is None
    assert member.propose("plan-turn") is None
    assert member.store.episodes(member.project_id, limit=None) == []
    receipts = member.store.agent_task_receipts_by_category(
        "plan-turn", "work_auto_research_kickoff"
    )
    assert len(receipts) == 1
    assert receipts[0].payload["phase"] == "card_pending"


def test_auto_research_recovery_does_not_replace_a_newer_plan(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    from rcp.runs.work_experiment_commands import raise_pending_experiment_cards

    member = _Member(manifest, tmp_path, monkeypatch)
    member.turn("old-turn")
    assert member.propose("old-turn") is None
    older = member.land("old-turn")
    member.turn("lost-turn")
    assert member.propose("lost-turn", "lost") is None
    member.store.complete_agent_task("lost-turn", applied_revision=None, result={"messages": []})
    member.turn("newer-turn")
    (member.workspace / "goal.md").write_text("Find why warmup diverges at scale.")
    assert member.propose("newer-turn", "newer") is None
    member.store.complete_agent_task("newer-turn", applied_revision=None, result={"messages": []})
    member.background.experiment_card_raiser(member.executions["newer-turn"])
    raise_pending_experiment_cards(member.store, member.background.recorded_execution)
    (question,) = member.store.list_questions(project_id=member.project_id)
    card = member.store.approval_card(question.question_id)
    assert question.question_id == older.question_id
    assert (card["state"], card["revised_operation_id"]) == ("pending", "newer-turn")
    assert member.store.pending_experiment_card_tasks() == []


def test_auto_research_card_requires_an_authorized_work_turn_on_main(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    from rcp.core.transition_models import GraphTargetRef

    member = _Member(manifest, tmp_path, monkeypatch)
    member.turn("gated-turn")
    with monkeypatch.context() as patch:
        patch.setattr("rcp.runs.questions.work_ask_authorized", lambda _execution: False)
        assert member.propose("gated-turn") is not None
    source = member.store.agent_task("gated-turn")
    assert source is not None
    on_branch = source.model_copy(
        update={"graph_target": GraphTargetRef(kind="branch", branch_id=str(uuid.uuid4()))}
    )
    original = member.store.agent_task
    with monkeypatch.context() as patch:
        patch.setattr(
            member.store,
            "agent_task",
            lambda operation_id: (
                on_branch if operation_id == "gated-turn" else original(operation_id)
            ),
        )
        assert member.propose("gated-turn") is not None
    assert (
        member.store.agent_task_receipts_by_category("gated-turn", "work_auto_research_kickoff")
        == []
    )


def test_auto_research_goal_length_refusal_records_no_card(manifest, tmp_path, monkeypatch):
    from rcp.limits import EPISODE_TEXT_MAX_LENGTH

    member = _Member(manifest, tmp_path, monkeypatch)
    member.turn("long-goal")
    (member.workspace / "goal.md").write_text("x" * (EPISODE_TEXT_MAX_LENGTH + 1))
    assert member.propose("long-goal", "long") is not None
    assert (
        member.store.agent_task_receipts_by_category("long-goal", "work_auto_research_kickoff")
        == []
    )
    (member.workspace / "goal.md").write_text("x" * EPISODE_TEXT_MAX_LENGTH)
    assert member.propose("long-goal", "long") is None


def test_parent_escalates_then_answers_only_after_send_back(manifest, tmp_path, monkeypatch):
    from .test_episode_mailbox_relay import _orchestrator_question, _started

    member = _Member(manifest, tmp_path, monkeypatch)
    member.provider_ready()
    member.settling_orchestrator()
    episode_id = _started(member)
    root_id = member.store.episode(episode_id).root_operation_id
    wait_for_task(member.store, root_id, expect="succeeded")
    act = member.turn("decide-turn")
    question = _orchestrator_question(member, episode_id, root_id, "dataset")
    (member.workspace / "details.md").write_text("The approved plan uses the existing dataset.")
    escalated = act(
        "escalate",
        {
            "action": "escalate",
            "question_id": question.question_id,
            "question": "Use the existing dataset?",
            "details_file": "details.md",
        },
    )
    assert escalated.status == "ok", escalated.message
    held = member.store.get_question(question.question_id)
    assert (held.held_by, held.shown_question, held.shown_details) == (
        "human",
        "Use the existing dataset?",
        "The approved plan uses the existing dataset.",
    )
    answer = {"action": "answer", "question_id": question.question_id, "answer_file": "note.md"}
    refused = act("late-answer", answer)
    assert refused.result["code"] == "question_with_human"
    member.store.send_back_question(question.question_id)
    refused = act("second-escalation", {"action": "escalate", "question_id": question.question_id})
    assert refused.result["code"] == "question_sent_back"
    answered = act("answer", answer)
    assert answered.status == "ok", answered.message
    resolved = member.store.get_question(question.question_id)
    assert resolved.resolved_via == "parent"
    assert resolved.shown_question == "Use the existing dataset?"
    from rcp.runs.auto_research_questions import (
        auto_research_question_snapshot,
        question_answer_mail,
    )
    from rcp.runs.chat import question_answer_text
    from rcp.runs.question_snapshots import question_snapshot
    from rcp.runs.questions import _ask_result

    from .test_ask_protocol import ask_request

    expected = {"answered_by": "parent", "answered_question": "Use the existing dataset?"}
    result = _ask_result(member.store, ask_request(), resolved, False).model_dump()
    assert {key: result[key] for key in expected} == expected
    mail = question_answer_mail(
        resolved, episode_id=episode_id, recipient_task_id=root_id, created_at=member.store.now()
    )
    assert {key: json.loads(mail.body)[key] for key in expected} == expected
    snapshot = question_snapshot(
        member.store,
        project_id=member.project_id,
        owner_kind="episode",
        owner_ids=[episode_id],
        operation_id=root_id,
    )
    entry = next(
        item
        for item in json.loads(snapshot.text)["questions"]
        if item["question_id"] == resolved.question_id
    )
    assert {key: entry[key] for key in expected} == expected
    assert member.store.auto_research_message(mail.message_id) is not None
    with member.store.connection() as connection:
        connection.execute(
            "UPDATE auto_research_messages SET delivery_operation_id=? WHERE message_id=?",
            (root_id, mail.message_id),
        )
    text, _ = auto_research_question_snapshot(
        member.store, project_id=member.project_id, episode_id=episode_id, operation_id=root_id
    )
    entry = next(
        item
        for item in json.loads(text)["questions"]
        if item["question_id"] == resolved.question_id
    )
    assert {key: entry[key] for key in expected} == expected
    assert "Use the existing dataset?" in question_answer_text(resolved)


def test_branch_thread_keeps_its_child_question_parent(manifest, tmp_path, monkeypatch):
    from .test_episode_mailbox_relay import _orchestrator_question

    member = _Member(manifest, tmp_path, monkeypatch)
    member.provider_ready()
    member.settling_orchestrator()
    store = member.store
    source = next(
        thread
        for thread in store.ensure_agent_threads(
            member.human.user_id, [member.project_id], default_names=("Pip",)
        )
        if thread.project_id
    )
    from .test_api import _chat_task_execution

    source_execution = _chat_task_execution(
        member.app,
        RunRequest(
            chat_id=source.thread_id,
            chat_scope="project",
            mode="work",
            provider="codex",
            run_on=BACKEND_MACHINE_ID,
            message="Work",
        ),
        "source-turn",
    )
    source_execution.checkpoint_stage(BACKEND_MACHINE_ID, str(tmp_path / "source-stage"))
    store.checkpoint_agent_task("source-turn", native_session_id="source-session")
    store.complete_agent_task("source-turn", applied_revision=None, result={})
    response = member.client.post(
        f"/api/projects/{member.project_id}/chats/{source.thread_id}/branch",
        json={"operation_id": "source-turn", "request_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200, response.text
    branch_id = response.json()["chat_id"]
    member.turn("branch-kickoff", branch_id, run_on=BACKEND_MACHINE_ID)
    assert member.propose("branch-kickoff") is None
    tapped = member.start(member.land("branch-kickoff"))
    assert tapped.status_code == 200, tapped.text
    episode_id = tapped.json()["result"]["episode_id"]
    root_id = store.episode(episode_id).root_operation_id
    wait_for_task(store, root_id, expect="succeeded")
    question = _orchestrator_question(member, episode_id, root_id, "branch-question")
    assert question.held_by == "parent"
    assert store.episode_started_from_chat(episode_id).chat_id == branch_id
    mail = store.auto_research_message(f"episode:{episode_id}:question:{question.question_id}")
    assert mail is not None and mail.recipient_chat_id == branch_id
    assert store.pending_episode_mail("chat", source.thread_id) == []
    assert store.chat_child_episode_status(source.thread_id, member.project_id) == []
    [child] = store.chat_child_episode_status(branch_id, member.project_id)
    assert [item["question_id"] for item in child["open_questions"]] == [question.question_id]
