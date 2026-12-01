from __future__ import annotations

import hashlib
import threading
import uuid
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from functools import partial
from pathlib import Path

import pytest

from rcp.agents import AgentEvent, ProviderReadiness
from rcp.agents.command_protocol import (
    EpisodeCommandRequest,
    EpisodeControlArguments,
    ExperimentKickoffArguments,
    StatusArguments,
    WorkEpisodeControlArguments,
)
from rcp.api.episodes import serialize_episode
from rcp.background import AgentTaskExecution, BackgroundAgentTasks
from rcp.config import Manifest, write_agent_settings
from rcp.core.models import Experiment, Patch
from rcp.core.transition_models import GraphHeadRef
from rcp.history import HistoryManager
from rcp.loop_status import other_branch_loops
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.paper import PaperService
from rcp.providers import ModelChoice
from rcp.runs.auto_research import (
    AutoResearchCommandContext,
    AutoResearchCommandDispatcher,
    AutoResearchCommandEffectResult,
    AutoResearchRunRequest,
    AutoResearchStartRequest,
    request_auto_research_stop,
)
from rcp.runs.auto_research_admission import (
    AutoResearchChildProfileInvalid,
    start_auto_research,
    start_auto_research_child_experiment,
)
from rcp.runs.auto_research_child_reconcile import reconcile_pending_auto_research_child_admissions
from rcp.runs.auto_research_effects import auto_research_command_effects
from rcp.runs.auto_research_experiments import (
    AutoResearchExperimentCoordinator,
    AutoResearchExperimentLimitInvalid,
)
from rcp.runs.experiment_admission import experiment_start_message, fresh_experiment_run_request
from rcp.service import ProjectService, RunRequest
from rcp.storage import (
    AppStore,
    AutoResearchChildAdmissionRecord,
    AutoResearchChildExperimentRecord,
    AutoResearchCommandFileRecord,
    AutoResearchExperimentAllowanceReached,
    ProjectRecord,
)
from tests.helpers import unchecked_write_authority

from .helpers import (
    CommandFileMailbox,
    async_wait_until,
    fabricated_authorizer,
    record_launched_experiment_turn,
    store_test_claude_token,
    wait_for_task,
)

EXPERIMENT_ID = "exp/orchestrated-loop"
PROJECT_ID = "project"
CHILD_EXPLICIT = "00000000-0000-4000-8000-000000000401"
CHILD_FALLBACK = "00000000-0000-4000-8000-000000000402"
CHILD_OVER_LIMIT = "00000000-0000-4000-8000-000000000403"
CHILD_REPLAY = "00000000-0000-4000-8000-000000000404"
HUMAN_PREDECESSOR = "00000000-0000-4000-8000-000000000405"
EXECUTION_PROFILES = (
    "node_chat",
    "project_chat",
    "paper_coach",
    "orchestrator",
)


def _sse(event: AgentEvent) -> str:
    return f"data: {event.model_dump_json()}\n\n"


def _experiment_patch() -> Patch:
    return Patch(
        kind="seed",
        author="agent",
        summary="Added the orchestrated Experiment fixture.",
        run_truth_scope=["repo-a"],
        repositories_read=["repo-a"],
        ops=[
            {
                "op": "create_nodes",
                "nodes": [
                    {
                        "id": EXPERIMENT_ID,
                        "type": "experiment",
                        "title": "Orchestrated loop",
                        "objective": "Exercise child Experiment admission.",
                        "completion_criteria": ["The bounded comparison finishes."],
                        "invocation_ceiling": 4,
                    }
                ],
            }
        ],
    )


def _blocking_patch() -> Patch:
    return Patch(
        kind="refresh",
        author="agent",
        summary="Recorded a new Experiment blocker.",
        run_truth_scope=["repo-a"],
        repositories_read=["repo-a"],
        ops=[
            {
                "op": "create_nodes",
                "nodes": [
                    {
                        "id": "blk/new-readiness-failure",
                        "type": "blocker",
                        "title": "New readiness failure",
                        "description": "The replacement cannot start until this is resolved.",
                        "status": "open",
                    }
                ],
            },
            {
                "op": "create_edges",
                "edges": [
                    {
                        "source": EXPERIMENT_ID,
                        "target": "blk/new-readiness-failure",
                        "relation": "blocked_by",
                    }
                ],
            },
        ],
    )


def _service(manifest: Manifest, tmp_path: Path) -> ProjectService:
    history = HistoryManager(manifest, write_authority=unchecked_write_authority())
    history.append(_experiment_patch())
    paper_store = AppStore(tmp_path / "paper.sqlite3")
    return ProjectService(
        manifest,
        history,
        PaperService(manifest, paper_store, history.workspace, project_id=PROJECT_ID),
        data_dir=tmp_path / "service-data",
        project_id=PROJECT_ID,
    )


def _auto_start(*, ceiling: int) -> AutoResearchStartRequest:
    return AutoResearchStartRequest(
        code_worktree=False,
        invocation_ceiling=ceiling,
        provider="codex",
        model="",
        reasoning="medium",
        run_on="backend",
        run_truth_scope=["repo-a"],
    )


def _admit(
    store: AppStore,
    *,
    parent_episode_id: str,
    child_episode_id: str,
    admission_id: str,
) -> None:
    parent = store.episode(parent_episode_id)
    assert parent is not None
    now = store.now()
    store.record_auto_research_child_admission(
        AutoResearchChildAdmissionRecord(
            admission_id=admission_id,
            episode_id=parent_episode_id,
            project_id=parent.project_id,
            child_kind="experiment",
            child_id=child_episode_id,
            state="accepted",
            created_at=now,
            updated_at=now,
        )
    )


def _spend_child_experiment_allowance(
    store: AppStore,
    background: BackgroundAgentTasks,
    *,
    parent_episode_id: str,
    parent_operation_id: str,
    child_episode_id: str,
    node_id: str,
) -> None:
    now = store.now()
    route = AutoResearchChildExperimentRecord(
        child_episode_id=child_episode_id,
        auto_research_episode_id=parent_episode_id,
        project_id=PROJECT_ID,
        control_node_id=node_id,
        state="running",
        request={"goal": None, "invocation_limit": None},
        parent_operation_id=parent_operation_id,
        created_at=now,
        updated_at=now,
    )
    request = RunRequest(
        provider="codex",
        model="",
        reasoning="medium",
        run_on="backend",
        run_truth_scope=["repo-a"],
        chat_id=child_episode_id,
        chat_scope="node",
        node_id=node_id,
        message=experiment_start_message(None, node_id),
        mode="work",
        trigger="orchestrator",
        patch_kind="experiment_loop",
        control_node_id=node_id,
        control_revision=1,
        control_episode_id=child_episode_id,
        control_invocation=1,
        control_invocation_ceiling=1,
        control_decision_bundle=[],
        control_completion_criteria=["The bounded allowance probe is analyzed."],
    )
    spent = start_auto_research_child_experiment(background, route, request)
    wait_for_task(store, spent.operation_id, expect="succeeded")


def _setup(
    manifest: Manifest,
    tmp_path: Path,
    *,
    ceiling: int = 2,
    child_stream=None,
) -> tuple[
    ProjectService,
    AppStore,
    BackgroundAgentTasks,
    AutoResearchExperimentCoordinator,
    str,
    str,
]:
    service = _service(manifest, tmp_path)
    store = AppStore(tmp_path / "app.sqlite3")
    store.upsert_project(
        ProjectRecord(
            project_id=PROJECT_ID,
            locator=str(manifest.path),
            name="Project",
            state_machine_id=BACKEND_MACHINE_ID,
            state_path=str(manifest.research_dir),
            added_at=store.now(),
        )
    )

    async def stream(
        project_id: str,
        kind: str,
        request: object,
        execution: AgentTaskExecution,
    ) -> AsyncIterator[str]:
        if kind == "auto_research":
            yield _sse(AgentEvent(event="done"))
            return
        if child_stream is None:
            yield _sse(AgentEvent(event="done"))
            return
        async for frame in child_stream(project_id, kind, request, execution):
            yield frame

    background = BackgroundAgentTasks(store, stream)
    parent, root = start_auto_research(
        background,
        PROJECT_ID,
        _auto_start(ceiling=ceiling),
        authorized_by=fabricated_authorizer("Researcher"),
        graph_base_head=GraphHeadRef(revision=0),
        ensure_graph_target=lambda _episode: None,
        episode_id=str(uuid.uuid4()),
        operation_id=f"root-{tmp_path.name}",
    )
    wait_for_task(store, root.operation_id, expect="succeeded")
    assert parent.graph_target.kind == "branch"
    assert parent.graph_target.branch_id is not None
    assert store.branch_owner(PROJECT_ID, parent.graph_target.branch_id) == parent.episode_id
    assert parent.graph_base_head == GraphHeadRef(revision=0)
    assert root.graph_target == parent.graph_target
    coordinator = AutoResearchExperimentCoordinator(
        store,
        background,
        project_service=lambda project_id, _episode_id: (
            service if project_id == PROJECT_ID else None
        ),  # type: ignore[return-value]
        operation_lock=lambda _project_id: nullcontext(),
    )
    return service, store, background, coordinator, parent.episode_id, root.operation_id


@pytest.mark.parametrize(
    ("goal", "invocation_limit", "expected_message", "expected_ceiling"),
    [
        (
            "Measure whether the repaired runtime survives a concise probe.",
            6,
            "Measure whether the repaired runtime survives a concise probe.",
            6,
        ),
        (None, None, f"Begin a bounded Experiment-loop episode for {EXPERIMENT_ID}.", 4),
    ],
)
def test_kickoff_preserves_optional_goal_and_uses_current_node_work_profile(
    manifest: Manifest,
    tmp_path: Path,
    goal: str | None,
    invocation_limit: int | None,
    expected_message: str,
    expected_ceiling: int,
) -> None:
    profiles = {
        name: manifest.agent_profile(name).model_copy(deep=True) for name in EXECUTION_PROFILES
    }
    profiles["node_chat"] = profiles["node_chat"].model_copy(
        update={
            "provider": "claude",
            "runtime": "stream-json",
            "model": "current-node-work",
            "reasoning": "low",
        }
    )
    profiles["orchestrator"] = profiles["orchestrator"].model_copy(
        update={"provider": "codex", "model": "orchestrator-only", "reasoning": "high"}
    )
    manifest = write_agent_settings(
        manifest,
        list(manifest.agent.default_run_truth_scope),
        profiles,
    )
    _, store, _, coordinator, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        ceiling=2,
    )
    store_test_claude_token(store, "backend")
    child_id = CHILD_EXPLICIT if goal is not None else CHILD_FALLBACK
    admission_id = f"admission-{child_id}"
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=child_id,
        admission_id=admission_id,
    )

    action = coordinator.kick_off(
        auto_research_episode_id=parent_id,
        parent_operation_id=root_id,
        child_episode_id=child_id,
        node_id=EXPERIMENT_ID,
        goal=goal,
        goal_sha256=hashlib.sha256(goal.encode()).hexdigest() if goal is not None else None,
        invocation_limit=invocation_limit,
        admission_id=admission_id,
    )

    assert action.disposition == "created"
    task = store.agent_task(action.operation_id or "")
    assert task is not None
    child = store.episode(child_id)
    assert child is not None
    assert child.graph_target == task.graph_target
    assert child.graph_target.kind == "branch"
    parent = store.episode(parent_id)
    assert parent is not None
    assert child.graph_target == parent.graph_target
    assert child.graph_base_head == GraphHeadRef(revision=0)
    assert task.request["message"] == expected_message
    assert task.request["control_invocation_ceiling"] == expected_ceiling
    assert (task.request["provider"], task.request["model"], task.request["reasoning"]) == (
        "claude",
        "current-node-work",
        "low",
    )
    assert task.request["model"] != "orchestrator-only"
    assert task.request["trigger"] == "orchestrator"
    assert action.allowance.model_dump() == {"total": 10, "used": 1, "remaining": 9}


def test_explicit_invocation_limit_over_total_allowance_is_pre_admission(
    manifest: Manifest,
    tmp_path: Path,
) -> None:
    _, store, _, coordinator, parent_id, root_id = _setup(manifest, tmp_path, ceiling=1)
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_OVER_LIMIT,
        admission_id="admission-over-limit",
    )

    with pytest.raises(AutoResearchExperimentLimitInvalid) as caught:
        coordinator.kick_off(
            auto_research_episode_id=parent_id,
            parent_operation_id=root_id,
            child_episode_id=CHILD_OVER_LIMIT,
            node_id=EXPERIMENT_ID,
            goal=None,
            goal_sha256=None,
            invocation_limit=6,
            admission_id="admission-over-limit",
        )

    assert caught.value.allowance.model_dump() == {"total": 5, "used": 0, "remaining": 5}
    assert store.auto_research_child_experiment(CHILD_OVER_LIMIT) is None
    admission = store.auto_research_child_admission("admission-over-limit")
    assert admission is not None and admission.state == "accepted"


def _ready_except_claude(login: LoginKey, *, binary=None, refresh=False):
    return ProviderReadiness(
        provider=login.provider,
        installed=True,
        authenticated=login.provider != "claude",
        models=[ModelChoice(id="reviewer", label="Reviewer", reasoning=["medium", "xhigh"])],
    )


def test_kickoff_pick_is_pinned_and_part_of_the_replay_identity(
    manifest: Manifest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, store, _, coordinator, parent_id, root_id = _setup(manifest, tmp_path)
    monkeypatch.setattr(service.launcher, "readiness", _ready_except_claude)
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_EXPLICIT,
        admission_id="admission-pick",
    )
    kick_off = partial(
        coordinator.kick_off,
        auto_research_episode_id=parent_id,
        parent_operation_id=root_id,
        child_episode_id=CHILD_EXPLICIT,
        node_id=EXPERIMENT_ID,
        goal=None,
        goal_sha256=None,
        invocation_limit=None,
        admission_id="admission-pick",
        provider="codex",
    )

    action = kick_off(model="reviewer", reasoning="xhigh")

    task = store.agent_task(action.operation_id or "")
    assert task is not None
    assert (task.request["provider"], task.request["model"], task.request["reasoning"]) == (
        "codex",
        "reviewer",
        "xhigh",
    )
    assert kick_off(model="reviewer", reasoning="xhigh").disposition == "existing"
    with pytest.raises(ValueError, match="another durable intent"):
        kick_off(model="reviewer", reasoning="medium")


@pytest.mark.parametrize(
    ("pick", "reason"),
    [
        ({"provider": "claude"}, "provider_unready"),
        ({"provider": "codex", "model": "unlisted"}, "model_unknown"),
        ({"provider": "codex", "model": "reviewer", "reasoning": "low"}, "effort_unknown"),
    ],
)
def test_kickoff_refuses_an_unrunnable_pick_before_starting_a_child(
    manifest: Manifest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pick: dict[str, str],
    reason: str,
) -> None:
    service, store, _, coordinator, parent_id, root_id = _setup(manifest, tmp_path)
    monkeypatch.setattr(service.launcher, "readiness", _ready_except_claude)
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_EXPLICIT,
        admission_id="admission-refused",
    )

    with pytest.raises(AutoResearchChildProfileInvalid) as caught:
        coordinator.kick_off(
            auto_research_episode_id=parent_id,
            parent_operation_id=root_id,
            child_episode_id=CHILD_EXPLICIT,
            node_id=EXPERIMENT_ID,
            goal=None,
            goal_sha256=None,
            invocation_limit=None,
            admission_id="admission-refused",
            **pick,
        )

    assert caught.value.reason == reason
    assert store.auto_research_child_experiment(CHILD_EXPLICIT) is None
    assert store.episode(CHILD_EXPLICIT) is None
    admission = store.auto_research_child_admission("admission-refused")
    assert admission is not None and admission.state == "cancelled"
    assert store.auto_research_experiment_allowance(parent_id).used == 0


def test_exhausted_allowance_does_not_reserve_or_stop_an_active_predecessor(
    manifest: Manifest,
    tmp_path: Path,
) -> None:
    predecessor_started = threading.Event()
    release_predecessor = threading.Event()

    async def child_stream(_project_id, _kind, request, _execution):
        if request.control_episode_id == HUMAN_PREDECESSOR:
            predecessor_started.set()
            await async_wait_until(release_predecessor.is_set)
        yield _sse(AgentEvent(event="done"))

    service, store, background, coordinator, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        ceiling=1,
        child_stream=child_stream,
    )
    parent = store.episode(parent_id)
    assert parent is not None and parent.authorized_by is not None

    for index in range(5):
        _spend_child_experiment_allowance(
            store,
            background,
            parent_episode_id=parent_id,
            parent_operation_id=root_id,
            child_episode_id=f"00000000-0000-4000-8000-00000000042{index}",
            node_id=f"exp/allowance-{index}",
        )

    exhausted = store.auto_research_experiment_allowance(parent_id)
    assert exhausted.model_dump() == {"total": 5, "used": 5, "remaining": 0}
    predecessor = background.start(
        PROJECT_ID,
        "node_chat",
        _human_experiment_request(service, HUMAN_PREDECESSOR),
        authorized_by=parent.authorized_by,
    )
    assert predecessor_started.wait(timeout=2)
    child_id = "00000000-0000-4000-8000-000000000429"
    admission_id = "admission-exhausted-with-predecessor"
    try:
        with pytest.raises(AutoResearchExperimentAllowanceReached) as caught:
            _admit(
                store,
                parent_episode_id=parent_id,
                child_episode_id=child_id,
                admission_id=admission_id,
            )
        assert caught.value.allowance == exhausted
        assert store.auto_research_child_experiment(child_id) is None
        assert store.auto_research_child_admission(admission_id) is None
        predecessor_episode = store.episode(HUMAN_PREDECESSOR)
        assert predecessor_episode is not None
        assert predecessor_episode.stop_requested_at is None
    finally:
        release_predecessor.set()
        wait_for_task(store, predecessor.operation_id, expect="succeeded")


def test_pending_admission_keeps_allowance_while_waiting_for_experiment_operation_lock(
    manifest: Manifest,
    tmp_path: Path,
) -> None:
    predecessor_started = threading.Event()
    release_predecessor = threading.Event()

    async def child_stream(_project_id, _kind, request, _execution):
        if request.control_episode_id == HUMAN_PREDECESSOR:
            predecessor_started.set()
            await async_wait_until(release_predecessor.is_set)
        yield _sse(AgentEvent(event="done"))

    service, store, background, _, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        ceiling=1,
        child_stream=child_stream,
    )
    parent = store.episode(parent_id)
    assert parent is not None and parent.authorized_by is not None
    for index in range(4):
        _spend_child_experiment_allowance(
            store,
            background,
            parent_episode_id=parent_id,
            parent_operation_id=root_id,
            child_episode_id=f"00000000-0000-4000-8000-00000000043{index}",
            node_id=f"exp/race-allowance-{index}",
        )
    assert store.auto_research_experiment_allowance(parent_id).remaining == 1

    predecessor = background.start(
        PROJECT_ID,
        "node_chat",
        _human_experiment_request(service, HUMAN_PREDECESSOR),
        authorized_by=parent.authorized_by,
    )
    assert predecessor_started.wait(timeout=2)
    replacement_id = "00000000-0000-4000-8000-000000000435"
    admission_id = "admission-exhausted-while-waiting"
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=replacement_id,
        admission_id=admission_id,
    )

    operation_gate = threading.Lock()
    operation_gate.acquire()
    waiting_for_lock = threading.Event()

    @contextmanager
    def locked_operation():
        waiting_for_lock.set()
        with operation_gate:
            yield

    coordinator = AutoResearchExperimentCoordinator(
        store,
        background,
        project_service=lambda project_id, _episode_id: (
            service if project_id == PROJECT_ID else None
        ),  # type: ignore[return-value]
        operation_lock=lambda _project_id: locked_operation(),
    )
    arguments = {
        "auto_research_episode_id": parent_id,
        "parent_operation_id": root_id,
        "child_episode_id": replacement_id,
        "node_id": EXPERIMENT_ID,
        "goal": None,
        "goal_sha256": None,
        "invocation_limit": None,
        "admission_id": admission_id,
    }

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(coordinator.kick_off, **arguments)
            try:
                assert waiting_for_lock.wait(timeout=2)
                with pytest.raises(AutoResearchExperimentAllowanceReached):
                    _spend_child_experiment_allowance(
                        store,
                        background,
                        parent_episode_id=parent_id,
                        parent_operation_id=root_id,
                        child_episode_id="00000000-0000-4000-8000-000000000434",
                        node_id="exp/race-allowance-final",
                    )
            finally:
                operation_gate.release()
            result = future.result(timeout=2)

        assert result.disposition == "created"
        assert result.allowance.model_dump() == {"total": 5, "used": 5, "remaining": 0}
        assert store.auto_research_child_experiment(replacement_id) is not None
        predecessor_episode = store.episode(HUMAN_PREDECESSOR)
        assert predecessor_episode is not None
        assert predecessor_episode.stop_requested_at is None
    finally:
        if operation_gate.locked():
            operation_gate.release()
        release_predecessor.set()
        wait_for_task(store, predecessor.operation_id, expect="succeeded")


def test_kickoff_replay_is_deterministic_and_exact_resume_does_not_respend_e(
    manifest: Manifest,
    tmp_path: Path,
) -> None:
    """A same-key retry returns the committed recovery row without another attempt or E unit. A
    crash after the Stop intent commits but before the exit is recorded is settled by reissuing
    Stop.
    """
    stage = tmp_path / "experiment-stage"
    stage.mkdir()
    resumed_requests: list[RunRequest] = []

    async def child_stream(_project_id, _kind, request, execution):
        assert isinstance(request, RunRequest)
        if execution.continuation == "fresh":
            record_launched_experiment_turn(execution.store, execution.operation_id)
            execution.checkpoint_stage("backend", str(stage))
            yield _sse(AgentEvent(event="session", session_id="child-experiment-session"))
            yield _sse(AgentEvent(event="error", text="Transient network failure."))
            return
        resumed_requests.append(request)
        yield _sse(AgentEvent(event="done"))

    _, store, _, coordinator, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        child_stream=child_stream,
    )
    goal = "Verify the bounded runtime repair."
    digest = hashlib.sha256(goal.encode()).hexdigest()
    child_id = CHILD_REPLAY
    admission_id = "admission-replay"
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=child_id,
        admission_id=admission_id,
    )
    parameters = {
        "auto_research_episode_id": parent_id,
        "parent_operation_id": root_id,
        "child_episode_id": child_id,
        "node_id": EXPERIMENT_ID,
        "goal": goal,
        "goal_sha256": digest,
        "invocation_limit": None,
        "admission_id": admission_id,
    }

    created = coordinator.kick_off(**parameters)
    assert created.operation_id is not None
    failed = wait_for_task(store, created.operation_id, expect="failed")
    replayed = coordinator.kick_off(**parameters)

    assert replayed.disposition == "existing"
    assert replayed.operation_id == created.operation_id
    assert store.auto_research_experiment_allowance(parent_id).used == 1

    resume_operation_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"rcp:auto_research:{parent_id}:episode:resume-child-replay",
        )
    )
    resumed = coordinator.resume(
        parent_id,
        child_id,
        operation_id=resume_operation_id,
    )
    assert resumed.disposition == "resumed"
    assert resumed.operation_id is not None
    recovered = wait_for_task(store, resumed.operation_id, expect="succeeded")
    assert recovered.parent_operation_id == failed.operation_id
    assert recovered.native_session_id == "child-experiment-session"
    assert resumed_requests[0].session_id == "child-experiment-session"
    assert store.auto_research_experiment_allowance(parent_id).used == 1

    replayed_resume = coordinator.resume(
        parent_id,
        child_id,
        operation_id=resume_operation_id,
    )
    assert replayed_resume.operation_id == resume_operation_id
    assert len(resumed_requests) == 1
    assert store.auto_research_experiment_allowance(parent_id).used == 1
    assert [
        task.operation_id
        for task in store.episode_tasks(child_id)
        if task.parent_operation_id == failed.operation_id
    ] == [resume_operation_id]

    store.request_episode_stop(child_id)
    stopped = coordinator.stop(parent_id, child_id)
    replayed_stop = coordinator.stop(parent_id, child_id)
    assert stopped.disposition in {"stopping", "stopped"}
    assert replayed_stop.disposition in {"stopping", "stopped"}
    child_episode = store.episode(child_id)
    assert child_episode is not None and child_episode.stop_requested_at is not None


def test_experiment_resume_recovers_a_row_committed_before_process_spawn(
    manifest: Manifest,
    tmp_path: Path,
    monkeypatch,
) -> None:
    stage = tmp_path / "experiment-stage"
    stage.mkdir()
    resume_executions = 0

    async def child_stream(_project_id, _kind, _request, execution):
        nonlocal resume_executions
        if execution.continuation == "fresh":
            record_launched_experiment_turn(execution.store, execution.operation_id)
            execution.checkpoint_stage("backend", str(stage))
            yield _sse(AgentEvent(event="session", session_id="child-experiment-session"))
            yield _sse(AgentEvent(event="error", text="Transient network failure."))
            return
        resume_executions += 1
        yield _sse(AgentEvent(event="done"))

    _, store, background, coordinator, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        child_stream=child_stream,
    )
    child_id = CHILD_REPLAY
    admission_id = "admission-resume-crash"
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=child_id,
        admission_id=admission_id,
    )
    created = coordinator.kick_off(
        auto_research_episode_id=parent_id,
        parent_operation_id=root_id,
        child_episode_id=child_id,
        node_id=EXPERIMENT_ID,
        goal=None,
        goal_sha256=None,
        invocation_limit=None,
        admission_id=admission_id,
    )
    assert created.operation_id is not None
    failed = wait_for_task(store, created.operation_id, expect="failed")
    resume_operation_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"rcp:auto_research:{parent_id}:episode:resume-before-spawn",
        )
    )
    real_spawn_record = background._spawn_record

    def crash_before_spawn(*_args, **_kwargs):
        raise RuntimeError("simulated crash after Experiment recovery commit")

    monkeypatch.setattr(background, "_spawn_record", crash_before_spawn)
    with pytest.raises(RuntimeError, match="after Experiment recovery commit"):
        coordinator.resume(
            parent_id,
            child_id,
            operation_id=resume_operation_id,
        )

    committed = store.agent_task(resume_operation_id)
    assert committed is not None and committed.status == "queued"
    assert committed.parent_operation_id == failed.operation_id
    assert store.agent_task_continuation_cause(resume_operation_id) == "resume"
    assert store.auto_research_experiment_allowance(parent_id).used == 1
    monkeypatch.setattr(background, "_spawn_record", real_spawn_record)

    replayed = coordinator.resume(
        parent_id,
        child_id,
        operation_id=resume_operation_id,
    )
    assert replayed.operation_id == resume_operation_id
    wait_for_task(store, resume_operation_id, expect="succeeded")
    replayed_again = coordinator.resume(
        parent_id,
        child_id,
        operation_id=resume_operation_id,
    )
    assert replayed_again.operation_id == resume_operation_id
    assert resume_executions == 1
    assert store.auto_research_experiment_allowance(parent_id).used == 1
    assert [
        task.operation_id
        for task in store.episode_tasks(child_id)
        if task.parent_operation_id == failed.operation_id
    ] == [resume_operation_id]


def test_experiment_kickoff_replay_dispatches_invocation_one_committed_before_launch(
    manifest: Manifest,
    tmp_path: Path,
    monkeypatch,
) -> None:
    fresh_executions = 0

    async def child_stream(_project_id, _kind, _request, execution):
        nonlocal fresh_executions
        assert execution.continuation == "fresh"
        fresh_executions += 1
        yield _sse(AgentEvent(event="done"))

    _, store, background, coordinator, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        child_stream=child_stream,
    )
    child_id = "00000000-0000-4000-8000-000000000415"
    admission_id = "admission-fresh-experiment-crash"
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=child_id,
        admission_id=admission_id,
    )
    parameters = {
        "auto_research_episode_id": parent_id,
        "parent_operation_id": root_id,
        "child_episode_id": child_id,
        "node_id": EXPERIMENT_ID,
        "goal": None,
        "goal_sha256": None,
        "invocation_limit": None,
        "admission_id": admission_id,
    }
    real_spawn_record = background._spawn_record

    def crash_before_spawn(*_args, **_kwargs):
        raise RuntimeError("simulated crash after fresh Experiment commit")

    monkeypatch.setattr(background, "_spawn_record", crash_before_spawn)
    with pytest.raises(RuntimeError, match="after fresh Experiment commit"):
        coordinator.kick_off(**parameters)

    child = store.episode(child_id)
    assert child is not None and child.root_operation_id is not None
    committed = store.agent_task(child.root_operation_id)
    assert committed is not None and committed.status == "queued"
    assert fresh_executions == 0
    monkeypatch.setattr(background, "_spawn_record", real_spawn_record)

    replayed = coordinator.kick_off(**parameters)
    assert replayed.disposition == "existing"
    assert replayed.operation_id == committed.operation_id
    wait_for_task(store, committed.operation_id, expect="succeeded")
    replayed_again = coordinator.kick_off(**parameters)
    assert replayed_again.operation_id == committed.operation_id
    assert fresh_executions == 1
    assert store.auto_research_experiment_allowance(parent_id).used == 1


def test_transient_experiment_kickoff_failure_keeps_admission_for_exact_recovery(
    manifest: Manifest,
    tmp_path: Path,
    monkeypatch,
) -> None:
    fresh_executions = 0

    async def child_stream(_project_id, _kind, _request, execution):
        nonlocal fresh_executions
        assert execution.continuation == "fresh"
        fresh_executions += 1
        yield _sse(AgentEvent(event="done"))

    _, store, background, coordinator, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        child_stream=child_stream,
    )
    child_id = "00000000-0000-4000-8000-000000000417"
    admission_id = "admission-transient-experiment-kickoff"
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=child_id,
        admission_id=admission_id,
    )
    parameters = {
        "auto_research_episode_id": parent_id,
        "parent_operation_id": root_id,
        "child_episode_id": child_id,
        "node_id": EXPERIMENT_ID,
        "goal": "Run the exact bounded goal after infrastructure recovers.",
        "goal_sha256": hashlib.sha256(
            b"Run the exact bounded goal after infrastructure recovers."
        ).hexdigest(),
        "invocation_limit": None,
        "admission_id": admission_id,
    }
    real_start = start_auto_research_child_experiment

    def unavailable(*_args, **_kwargs):
        raise OSError("canonical state is temporarily unavailable")

    before = store.auto_research_experiment_allowance(parent_id)
    monkeypatch.setattr(
        "rcp.runs.auto_research_experiments.start_auto_research_child_experiment", unavailable
    )
    with pytest.raises(OSError, match="temporarily unavailable"):
        coordinator.kick_off(**parameters)

    admission = store.auto_research_child_admission(admission_id)
    assert admission is not None and admission.state == "accepted"
    assert store.auto_research_child_experiment(child_id) is None
    assert store.auto_research_experiment_allowance(parent_id) == before

    monkeypatch.setattr(
        "rcp.runs.auto_research_experiments.start_auto_research_child_experiment", real_start
    )
    recovered = coordinator.kick_off(**parameters)

    assert recovered.disposition == "created"
    assert recovered.operation_id is not None
    wait_for_task(store, recovered.operation_id, expect="succeeded")
    admission = store.auto_research_child_admission(admission_id)
    assert admission is not None and admission.state == "reflected"
    assert store.auto_research_experiment_allowance(parent_id).used == before.used + 1
    assert fresh_executions == 1


def test_terminal_experiment_kickoff_replay_returns_existing_without_redispatch(
    manifest: Manifest,
    tmp_path: Path,
) -> None:
    fresh_executions = 0

    async def child_stream(_project_id, _kind, _request, execution):
        nonlocal fresh_executions
        assert execution.continuation == "fresh"
        fresh_executions += 1
        yield _sse(AgentEvent(event="done"))

    _, store, _, coordinator, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        child_stream=child_stream,
    )
    child_id = "00000000-0000-4000-8000-000000000416"
    admission_id = "admission-terminal-experiment-replay"
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=child_id,
        admission_id=admission_id,
    )
    parameters = {
        "auto_research_episode_id": parent_id,
        "parent_operation_id": root_id,
        "child_episode_id": child_id,
        "node_id": EXPERIMENT_ID,
        "goal": None,
        "goal_sha256": None,
        "invocation_limit": None,
        "admission_id": admission_id,
    }
    created = coordinator.kick_off(**parameters)
    assert created.operation_id is not None
    wait_for_task(store, created.operation_id, expect="succeeded")
    terminal = store.terminalize_auto_research_child_experiment(
        child_id,
        diagnostic="The bounded child Experiment completed.",
    )
    assert terminal.state == "terminal"

    replayed = coordinator.kick_off(**parameters)

    assert replayed.disposition == "existing"
    assert replayed.operation_id == created.operation_id
    assert replayed.status == "terminal"
    assert fresh_executions == 1
    assert store.auto_research_experiment_allowance(parent_id).used == 1


def _human_experiment_request(service: ProjectService, episode_id: str) -> RunRequest:
    state = service.history.state()
    node = state.nodes[EXPERIMENT_ID]
    assert isinstance(node, Experiment)
    from rcp.control import derive_experiment_control_state

    return fresh_experiment_run_request(
        service,
        RunRequest(
            chat_scope="node",
            chat_id=episode_id,
            node_id=EXPERIMENT_ID,
            message="Run the predecessor Experiment.",
            mode="work",
            trigger="experiment_run",
            patch_kind="experiment_loop",
        ),
        node=node,
        state_revision=state.revision,
        control=derive_experiment_control_state(state, EXPERIMENT_ID),
        episode_id=episode_id,
        trigger="experiment_run",
    )


@pytest.mark.parametrize("main_first", [True, False])
def test_kickoff_coexists_with_main_and_stop_is_owned(
    manifest: Manifest,
    tmp_path: Path,
    main_first: bool,
) -> None:
    release = threading.Event()

    async def child_stream(_project_id, _kind, _request, _execution):
        await async_wait_until(release.is_set)
        yield _sse(AgentEvent(event="done"))

    service, store, background, coordinator, parent_id, root_id = _setup(
        manifest,
        tmp_path,
        child_stream=child_stream,
    )
    parent = store.episode(parent_id)
    assert parent is not None and parent.authorized_by is not None
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_EXPLICIT,
        admission_id="coexisting-child",
    )

    def start_main():
        return background.start(
            PROJECT_ID,
            "node_chat",
            _human_experiment_request(service, HUMAN_PREDECESSOR),
            authorized_by=parent.authorized_by,
        )

    def start_child():
        return coordinator.kick_off(
            auto_research_episode_id=parent_id,
            parent_operation_id=root_id,
            child_episode_id=CHILD_EXPLICIT,
            node_id=EXPERIMENT_ID,
            goal=None,
            goal_sha256=None,
            invocation_limit=None,
            admission_id="coexisting-child",
        )

    try:
        if main_first:
            main = start_main()
            child = start_child()
        else:
            child = start_child()
            main = start_main()
        assert child.disposition == "created"
        assert [row.episode_id for row in child.live_elsewhere.rows] == (
            [HUMAN_PREDECESSOR] if main_first else []
        )
        assert child.operation_id is not None
        main_episode = store.episode(HUMAN_PREDECESSOR)
        child_episode = store.episode(CHILD_EXPLICIT)
        assert main_episode is not None and child_episode is not None
        assert main_episode.graph_target != child_episode.graph_target
        assert main_episode.stop_requested_at is None
        assert child_episode.stop_requested_at is None
        [child_row] = other_branch_loops(
            store, PROJECT_ID, graph_target=main_episode.graph_target, node_id=EXPERIMENT_ID
        ).rows
        assert child_row.episode_id == CHILD_EXPLICIT
        assert child_row.started_by.kind == "auto_research"
        assert child_row.started_by.id == parent_id
        child_response = serialize_episode(
            store, PROJECT_ID, child_episode, include_graph_branch=False
        )
        assert child_response.started_by.auto_research_episode_id == child_row.started_by.id
        assert child_response.authorized_by == parent.authorized_by
        [human_row] = other_branch_loops(
            store, PROJECT_ID, graph_target=child_episode.graph_target, node_id=EXPERIMENT_ID
        ).rows
        assert human_row.episode_id == HUMAN_PREDECESSOR
        assert human_row.started_by.kind == "human"
        assert parent.authorized_by is not None
        assert human_row.started_by.id == parent.authorized_by.user_id
        with pytest.raises(ValueError, match="outside"):
            coordinator.stop(parent_id, HUMAN_PREDECESSOR, operation_id=root_id)
        coordinator.stop(parent_id, CHILD_EXPLICIT, operation_id=root_id)
        stopped_child = store.episode(CHILD_EXPLICIT)
        untouched_main = store.episode(HUMAN_PREDECESSOR)
        assert stopped_child is not None and untouched_main is not None
        assert untouched_main.stop_requested_at is None
        assert stopped_child.stop_requested_at is not None
        assert not any(
            notice.source_kind == "experiment_replacement"
            for notice in store.auto_research_lifecycle_notices(parent_id)
        )
    finally:
        release.set()
    wait_for_task(store, main.operation_id, expect="succeeded")
    wait_for_task(store, child.operation_id, expect="succeeded")


def test_same_target_kickoff_refuses_without_stopping_existing_child(
    manifest: Manifest,
    tmp_path: Path,
) -> None:
    _service, store, _background, coordinator, parent_id, root_id = _setup(manifest, tmp_path)

    def kickoff(child_id: str):
        _admit(store, parent_episode_id=parent_id, child_episode_id=child_id, admission_id=child_id)
        return coordinator.kick_off(
            auto_research_episode_id=parent_id,
            parent_operation_id=root_id,
            child_episode_id=child_id,
            node_id=EXPERIMENT_ID,
            goal=None,
            goal_sha256=None,
            invocation_limit=None,
            admission_id=child_id,
        )

    first = kickoff(CHILD_EXPLICIT)
    assert first.operation_id is not None
    wait_for_task(store, first.operation_id, expect="succeeded")
    with pytest.raises(ValueError):
        kickoff(CHILD_FALLBACK)
    admitted = store.episode(CHILD_EXPLICIT)
    assert admitted is not None and admitted.stop_requested_at is None
    assert store.episode(CHILD_FALLBACK) is None
    assert store.auto_research_child_experiment(CHILD_FALLBACK) is None
    assert store.auto_research_experiment_allowance(parent_id).used == 1


def _command_effects(service, store, background, coordinator, parent_id, root_id):
    parent = store.episode(parent_id)
    root = store.agent_task(root_id)
    assert parent is not None and root is not None
    context = AutoResearchCommandContext(
        episode=parent,
        task=root,
        request=AutoResearchRunRequest.model_validate(root.request),
    )
    effects = auto_research_command_effects(
        store=store,
        background=background,
        validate=lambda *_args: AutoResearchCommandEffectResult(),
        worker_request_factory=lambda *_args: RunRequest(),
        graph_state=service.history.state,
        experiment_coordinator=coordinator,
    )
    return context, effects


@pytest.mark.parametrize("recovered", [False, True])
def test_kickoff_command_reports_live_elsewhere_after_admission(
    manifest: Manifest, tmp_path: Path, recovered: bool
) -> None:
    from .test_auto_research_child_reconcile import _admit_command

    setup = _setup(manifest, tmp_path)
    service, store, background, coordinator, parent_id, _root_id = setup
    context, effects = _command_effects(*setup)
    main = background.start(
        PROJECT_ID,
        "node_chat",
        _human_experiment_request(service, HUMAN_PREDECESSOR),
        authorized_by=context.episode.authorized_by,
    )
    wait_for_task(store, main.operation_id, expect="succeeded")
    key = "coexisting-kickoff"
    child_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:auto_research:{parent_id}:episode:{key}"))
    arguments = ExperimentKickoffArguments(action="kick_off_experiment", node_id=EXPERIMENT_ID)
    request = EpisodeCommandRequest(
        mailbox_id="a" * 32,
        request_id="c" * 32,
        credential="b" * 64,
        verb="episode",
        idempotency_key=key,
        arguments=arguments,
    )
    dispatcher = AutoResearchCommandDispatcher(store, effects)
    if recovered:
        _admit_command(
            store,
            context.episode,
            context.task,
            command_id="coexisting-command",
            key=key,
            child_id=child_id,
            child_kind="experiment",
            arguments=arguments.model_dump(mode="json"),
            file_kind=None,
            filename=None,
            content=None,
        )
        reconciliation = reconcile_pending_auto_research_child_admissions(
            store,
            background,
            coordinator,
            worker_request_factory=lambda *_args: RunRequest(),
            seat_node_type=lambda *_args: "experiment",
        )
        assert reconciliation.reflected == 1 and reconciliation.cancelled == 0
        command = store.agent_command("coexisting-command")
        assert command is not None and command.status == "ok"
        assert command.exit_payload is not None
        result = command.exit_payload["result"]
    else:
        result = dispatcher.dispatch(context.task.operation_id, request).result
    expected = other_branch_loops(
        store, PROJECT_ID, graph_target=context.episode.graph_target, node_id=EXPERIMENT_ID
    ).model_dump(mode="json", exclude_none=True)
    assert isinstance(result, dict)
    assert result["live_elsewhere"] == expected
    assert [row["episode_id"] for row in expected["rows"]] == [HUMAN_PREDECESSOR]
    main_episode = store.episode(HUMAN_PREDECESSOR)
    assert main_episode is not None and main_episode.stop_requested_at is None
    assert store.auto_research_experiment_allowance(parent_id).used == 1
    child = store.episode(child_id)
    assert child is not None and child.root_operation_id is not None
    wait_for_task(store, child.root_operation_id, expect="succeeded")
    store.request_experiment_loop_stop(PROJECT_ID, EXPERIMENT_ID, episode_id=HUMAN_PREDECESSOR)
    replay = dispatcher.dispatch(
        context.task.operation_id, request.model_copy(update={"request_id": "d" * 32})
    )
    assert replay.result == result
    assert store.auto_research_experiment_allowance(parent_id).used == 1


def test_status_lists_other_branch_loops_without_granting_control(
    manifest: Manifest, tmp_path: Path
) -> None:
    setup = _setup(manifest, tmp_path)
    service, store, background, _coordinator, _parent_id, _root_id = setup
    context, effects = _command_effects(*setup)
    main = background.start(
        PROJECT_ID,
        "node_chat",
        _human_experiment_request(service, HUMAN_PREDECESSOR),
        authorized_by=context.episode.authorized_by,
    )
    wait_for_task(store, main.operation_id, expect="succeeded")
    result = effects.status(context, StatusArguments()).result
    assert result["other_branch_loops"] == other_branch_loops(
        store, PROJECT_ID, graph_target=context.episode.graph_target
    ).model_dump(mode="json", exclude_none=True)
    overlap = result["other_branch_loops"]
    assert isinstance(overlap, dict)
    rows = overlap["rows"]
    assert isinstance(rows, list)
    assert [row["episode_id"] for row in rows] == [HUMAN_PREDECESSOR]
    assert result["other_auto_research"] == {"rows": [], "omitted": 0}
    with pytest.raises(ValueError):
        effects.episode(
            context,
            EpisodeControlArguments(action="stop", episode_id=HUMAN_PREDECESSOR),
            "stop-other",
        )
    store.request_experiment_loop_stop(PROJECT_ID, EXPERIMENT_ID, episode_id=HUMAN_PREDECESSOR)
    assert effects.status(context, StatusArguments()).result["other_branch_loops"] == {
        "rows": [],
        "omitted": 0,
    }


@pytest.mark.parametrize("resume_first", [False, True])
def test_unusable_child_stop_settles_without_resume_and_allows_fresh_kickoff(
    manifest: Manifest, tmp_path: Path, resume_first: bool
) -> None:
    async def failed_stream(_project_id, _kind, _request, _execution):
        record_launched_experiment_turn(_execution.store, _execution.operation_id)
        yield _sse(AgentEvent(event="error", text="No retained session."))

    setup = _setup(manifest, tmp_path, child_stream=failed_stream)
    _service, store, _background, _coordinator, parent_id, _root_id = setup
    context, effects = _command_effects(*setup)
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_EXPLICIT,
        admission_id=CHILD_EXPLICIT,
    )
    arguments = ExperimentKickoffArguments(action="kick_off_experiment", node_id=EXPERIMENT_ID)
    started = effects.episode(context, arguments, CHILD_EXPLICIT)
    operation_id = started.result["operation_id"]
    assert isinstance(operation_id, str)
    wait_for_task(store, operation_id, expect="failed")
    if resume_first:
        resumed = effects.episode(
            context,
            EpisodeControlArguments(action="resume", episode_id=CHILD_EXPLICIT),
            "resume-unusable",
        )
        assert resumed.status == "invalid"
        assert resumed.result["disposition"] == "resume_unavailable"
        assert "recovery_steps" not in resumed.result
    episode = store.experiment_episode(CHILD_EXPLICIT)
    assert episode is not None and episode.session_diagnostic is None
    assert store.auto_research_experiment_allowance(parent_id).used == 1
    stopped = effects.episode(
        context, EpisodeControlArguments(action="stop", episode_id=CHILD_EXPLICIT), "stop-unusable"
    )
    assert stopped.result["disposition"] == "stopped"
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_FALLBACK,
        admission_id=CHILD_FALLBACK,
    )
    fresh = effects.episode(context, arguments, CHILD_FALLBACK)
    assert fresh.result["disposition"] == "created"
    operation_id = fresh.result["operation_id"]
    assert isinstance(operation_id, str)
    wait_for_task(store, operation_id, expect="failed")
    assert store.auto_research_experiment_allowance(parent_id).used == 2


@pytest.mark.parametrize("catalog", [[], [ModelChoice(id="head", label="Head", reasoning=["max"])]])
def test_a_provider_switch_never_inherits_the_settings_effort(
    manifest: Manifest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    catalog: list[ModelChoice],
) -> None:
    """The Settings effort belongs to another provider, so the switch starts from none and resolves
    to the head's or the CLI's default.
    """
    from rcp.runs.auto_research_admission import require_auto_research_child_profile_pick

    service = _setup(manifest, tmp_path)[0]
    other = next(
        p for p in ("claude", "codex") if p != manifest.agent_profile("node_chat").provider
    )

    def ready(login: LoginKey, **_):
        return ProviderReadiness(
            provider=login.provider, installed=True, authenticated=True, models=catalog
        )

    monkeypatch.setattr(service.launcher, "readiness", ready)
    monkeypatch.setattr(service.launcher, "cached_readiness", ready)
    pick = require_auto_research_child_profile_pick
    assert pick(service, provider=other, model=None, reasoning=None) == ""
    with pytest.raises(AutoResearchChildProfileInvalid):
        pick(service, provider=other, model=None, reasoning="unlisted")


def test_a_model_that_takes_no_effort_drops_the_settings_effort(
    manifest: Manifest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rcp.runs.auto_research_admission import require_auto_research_child_profile_pick

    service = _setup(manifest, tmp_path)[0]
    provider = manifest.agent_profile("node_chat").provider
    catalog = [
        ModelChoice(id="head", label="Head", reasoning=["max"]),
        ModelChoice(id="plain", label="Plain", reasoning=[]),
    ]

    def ready(login: LoginKey, **_):
        return ProviderReadiness(
            provider=login.provider, installed=True, authenticated=True, models=catalog
        )

    monkeypatch.setattr(service.launcher, "readiness", ready)
    monkeypatch.setattr(service.launcher, "cached_readiness", ready)
    pick = require_auto_research_child_profile_pick
    assert pick(service, provider=provider, model="plain", reasoning=None) == ""
    with pytest.raises(AutoResearchChildProfileInvalid):
        pick(service, provider=provider, model="plain", reasoning="max")


def test_fork_experiment_uses_target_readiness_and_replays_its_persisted_target(manifest, tmp_path):
    """Only the parent advances to blocked, so readiness must come from the saved target; routes
    written before target deduplication still replay from the episode.
    """
    from rcp.runs.graph_forks import create_graph_fork

    service, store, background, coordinator, parent_id, root_id = _setup(manifest, tmp_path)
    assert isinstance(service.history, HistoryManager)
    parent = store.episode(parent_id)
    assert parent is not None and parent.authorized_by is not None
    source = service.history.head_ref()
    branch = create_graph_fork(
        service.history,
        store,
        project_id=PROJECT_ID,
        branch_id=str(uuid.uuid4()),
        owner_episode_id=parent_id,
        parent_head=source,
        authorized_by=parent.authorized_by,
        created_by=f"orchestrator:{root_id}",
    )
    service.history.append(_blocking_patch())
    coordinator.project_service = lambda _project, _episode: service.for_graph_target(
        branch.graph_target
    )
    child_id = str(uuid.uuid4())
    _admit(store, parent_episode_id=parent_id, child_episode_id=child_id, admission_id="fork-child")
    kickoff = partial(
        coordinator.kick_off,
        auto_research_episode_id=parent_id,
        parent_operation_id=root_id,
        child_episode_id=child_id,
        node_id=EXPERIMENT_ID,
        goal=None,
        goal_sha256=None,
        invocation_limit=1,
        admission_id="fork-child",
        graph_target=branch.graph_target,
    )
    action = kickoff()
    assert action.operation_id is not None
    child = store.episode(child_id)
    task = store.agent_task(action.operation_id)
    assert child is not None and task is not None
    assert child.graph_target == task.graph_target == branch.graph_target
    route = store.auto_research_child_experiment(child_id)
    assert route is not None
    with pytest.raises(ValueError):
        kickoff(graph_target=parent.graph_target)
    with store.connection() as connection:
        connection.execute(
            "UPDATE auto_research_child_experiments SET request_json="
            "json_set(request_json, '$.resolved_graph_target', json(?)) WHERE child_episode_id=?",
            (branch.graph_target.model_dump_json(), child_id),
        )
    store.set_branch_archived(PROJECT_ID, branch.branch_id, archived=True)
    replay = kickoff()
    assert replay.operation_id == action.operation_id
    assert replay.allowance.used == 1
    wait_for_task(store, task.operation_id, expect="succeeded")
    background.shutdown()


@pytest.mark.parametrize("different", [False, True])
def test_child_seat_catalog_matches_pick_enforcement_and_prompt_data(
    manifest, tmp_path, monkeypatch, different
):
    from rcp.agents.auto_research_prompt import _child_seat_profile_choices
    from rcp.config import AgentExecutionProfile, AgentSurfaceConfig
    from rcp.runs.auto_research_admission import (
        auto_research_child_seat_profile_choices,
        require_auto_research_child_profile_pick,
    )

    profiles: dict[AgentExecutionProfile, AgentSurfaceConfig] = {
        "node_chat": manifest.agent_profile("node_chat"),
        "project_chat": manifest.agent_profile("project_chat"),
    }
    for kind in profiles:
        provider = "claude" if kind == "project_chat" and different else "codex"
        profiles[kind] = profiles[kind].model_copy(
            update={
                "provider": provider,
                "runtime": "exec" if provider == "codex" else "stream-json",
                "model": f"{provider}-model",
                "reasoning": "",
            }
        )
    manifest = write_agent_settings(
        manifest, list(manifest.agent.default_run_truth_scope), profiles
    )
    service = _service(manifest, tmp_path)

    def ready(login: LoginKey, **_):
        model = f"{login.provider}-model"
        return ProviderReadiness(
            provider=login.provider,
            installed=login.provider in {"codex", "claude"},
            authenticated=True,
            models=[ModelChoice(id=model, label=model, reasoning=[])],
        )

    monkeypatch.setattr(service.launcher, "readiness", ready)
    monkeypatch.setattr(service.launcher, "cached_readiness", ready)
    choices = auto_research_child_seat_profile_choices(service)
    catalog = {provider: {f"{provider}-model": []} for provider in ("codex", "claude")}
    assert choices == {"node": catalog, "project": catalog}
    rendered = _child_seat_profile_choices(choices)
    assert rendered.count("codex-model") == rendered.count("claude-model") == 1
    for kind in ("node_chat", "project_chat"):
        model = manifest.agent_profile(kind).model
        assert (
            require_auto_research_child_profile_pick(
                service, provider=None, model=model, reasoning=None, kind=kind
            )
            == ""
        )
    if different:
        with pytest.raises(AutoResearchChildProfileInvalid) as refused:
            require_auto_research_child_profile_pick(
                service, provider=None, model="codex-model", reasoning=None, kind="project_chat"
            )
        assert refused.value.reason == "model_unknown"


def test_child_profile_pick_and_catalog_use_authorizer_added_login(manifest, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from rcp.agents import AgentLauncher
    from rcp.agents.provider_accounts import ProviderAccounts
    from rcp.api.app import _auto_research_worker_request
    from rcp.core.transition_models import GraphTargetRef
    from rcp.runs.auto_research import SpawnArguments
    from rcp.runs.auto_research_admission import auto_research_child_seat_profile_choices

    from .test_provider_login_resolver import _login

    service, store, *_ = _setup(manifest, tmp_path)
    human = fabricated_authorizer()
    accounts = ProviderAccounts.for_store(store)
    own = _login(accounts, "codex", own=True, member=human.user_id)
    store.set_provider_login_setting(human.user_id, "codex", "backend", "own")
    service.launcher = AgentLauncher(accounts=accounts)
    seen = []

    def ready(login: LoginKey, **kwargs):
        seen.append((login.provider, login.login_id))
        return ProviderReadiness(
            provider=login.provider,
            installed=True,
            authenticated=login.provider == "codex" and login.login_id == own.login_id,
            models=[ModelChoice(id="added-model", label="Added", reasoning=["high"])],
        )

    monkeypatch.setattr(service.launcher, "readiness", ready)
    context = SimpleNamespace(
        child_graph_target=None,
        episode=SimpleNamespace(graph_target=GraphTargetRef(), authorized_by=human),
        request=SimpleNamespace(run_truth_scope=[], fast=False),
    )
    request = _auto_research_worker_request(
        service,
        context,
        SpawnArguments(
            instruction_file="instruction.txt",
            project=True,
            provider="codex",
            model="added-model",
            reasoning="high",
        ),
        "Inspect the result",
        CHILD_EXPLICIT,
    )
    assert request.model == "added-model"
    catalogs = auto_research_child_seat_profile_choices(service, member_id=human.user_id)
    assert catalogs == {seat: {"codex": {"added-model": ["high"]}} for seat in ("node", "project")}
    assert ("codex", "") not in seen


def test_orchestrator_messages_only_its_own_running_child_experiment(
    manifest: Manifest, tmp_path: Path
) -> None:
    from .test_auto_research_commands import _worker

    release = threading.Event()

    async def child_stream(_project_id, _kind, _request, _execution):
        await async_wait_until(release.is_set)
        yield _sse(AgentEvent(event="done"))

    setup = _setup(manifest, tmp_path, child_stream=child_stream)
    service, store, background, _coordinator, parent_id, root_id = setup
    context, effects = _command_effects(*setup)
    files = {"note.md": "Try the smaller batch first.\n"}

    def read(name: str, _max_bytes: int | None) -> str:
        if name not in files:
            raise FileNotFoundError(name)
        return files[name]

    dispatcher = AutoResearchCommandDispatcher(store, effects, mailbox=CommandFileMailbox(read))
    worker = _worker(store, context.episode, context.task, "orchestrated-worker")

    def send(target: str, key: str, request_id: str):
        return dispatcher.dispatch(
            root_id,
            EpisodeCommandRequest(
                mailbox_id="a" * 32,
                request_id=request_id,
                credential="b" * 64,
                verb="episode",
                idempotency_key=key,
                arguments=WorkEpisodeControlArguments(
                    action="message", episode_id=target, body_file="note.md"
                ),
            ),
        )

    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_EXPLICIT,
        admission_id=CHILD_EXPLICIT,
    )
    child = effects.episode(
        context,
        ExperimentKickoffArguments(action="kick_off_experiment", node_id=EXPERIMENT_ID),
        CHILD_EXPLICIT,
    )
    main = background.start(
        PROJECT_ID,
        "node_chat",
        _human_experiment_request(service, HUMAN_PREDECESSOR),
        authorized_by=context.episode.authorized_by,
    )
    try:
        sent = send(CHILD_EXPLICIT, "steer", "1" * 32)
        assert sent.status == "ok", sent.message
        assert sent.result["read_at"] == "next_turn"
        [mail] = store.pending_episode_mail("episode", CHILD_EXPLICIT)
        assert mail.message_id == sent.result["message_id"]
        assert (mail.sender_role, mail.sender_task_id, mail.body) == (
            "orchestrator",
            root_id,
            "Try the smaller batch first.",
        )
        assert send(CHILD_EXPLICIT, "steer", "2" * 32).result == sent.result
        files["note.md"] = "Use the larger batch.\n"
        conflict = send(CHILD_EXPLICIT, "steer", "3" * 32)
        assert (conflict.status, conflict.result["code"]) == ("invalid", "message_key_conflict")
        for index, target in enumerate((HUMAN_PREDECESSOR, worker.operation_id)):
            refused = send(target, f"outside-{index}", f"{index + 4}" * 32)
            assert (refused.status, refused.result["code"]) == (
                "invalid",
                "episode_not_owned_child",
            )
        assert store.pending_episode_mail("episode", HUMAN_PREDECESSOR) == []
        effects.episode(
            context, EpisodeControlArguments(action="stop", episode_id=CHILD_EXPLICIT), "stop"
        )
        ended = send(CHILD_EXPLICIT, "after-stop", "6" * 32)
        assert (ended.status, ended.result["code"]) == ("invalid", "child_experiment_ended")
        assert len(store.pending_episode_mail("episode", CHILD_EXPLICIT)) == 1
    finally:
        release.set()
    wait_for_task(store, main.operation_id, expect="succeeded")
    operation_id = child.result["operation_id"]
    assert isinstance(operation_id, str)
    wait_for_task(store, operation_id, expect="succeeded")


def _child_message_request(key: str, request_id: str) -> EpisodeCommandRequest:
    return EpisodeCommandRequest(
        mailbox_id="a" * 32,
        request_id=request_id,
        credential="b" * 64,
        verb="episode",
        idempotency_key=key,
        arguments=WorkEpisodeControlArguments(
            action="message", episode_id=CHILD_EXPLICIT, body_file="note.md"
        ),
    )


def test_child_message_committed_before_a_crash_replays_after_the_parent_stops(
    manifest: Manifest, tmp_path: Path
) -> None:
    release = threading.Event()

    async def child_stream(_project_id, _kind, _request, _execution):
        await async_wait_until(release.is_set)
        yield _sse(AgentEvent(event="done"))

    setup = _setup(manifest, tmp_path, child_stream=child_stream)
    _service, store, _background, coordinator, parent_id, root_id = setup
    context, effects = _command_effects(*setup)
    body = "Try the smaller batch first.\n"
    dispatcher = AutoResearchCommandDispatcher(
        store, effects, mailbox=CommandFileMailbox(lambda _name, _max: body)
    )
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_EXPLICIT,
        admission_id=CHILD_EXPLICIT,
    )
    child = effects.episode(
        context,
        ExperimentKickoffArguments(action="kick_off_experiment", node_id=EXPERIMENT_ID),
        CHILD_EXPLICIT,
    )
    try:
        key = "crash-steer"
        message_id = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:auto_research:{parent_id}:episode:{key}")
        )
        digest = hashlib.sha256(body.encode()).hexdigest()
        store.start_agent_command(
            operation_id=root_id,
            command_id="crashed-message",
            episode_id=parent_id,
            verb="episode",
            idempotency_key=key,
            payload={
                "request_id": "crashed-message",
                "arguments": _child_message_request(key, "1" * 32).arguments.model_dump(
                    mode="json"
                ),
                "planned_episode_effect_id": message_id,
                "command_file": {
                    "filename": "note.md",
                    "byte_length": len(body.encode()),
                    "sha256": digest,
                },
            },
            file_snapshot=AutoResearchCommandFileRecord(
                command_id="crashed-message",
                episode_id=parent_id,
                operation_id=root_id,
                kind="instruction",
                filename="note.md",
                sha256=digest,
                content=body,
                created_at=store.now(),
            ),
        )
        coordinator.message(
            parent_id, CHILD_EXPLICIT, message_id=message_id, sender_task_id=root_id, body=body
        )
        request_auto_research_stop(store, parent_id)

        replay = dispatcher.dispatch(root_id, _child_message_request(key, "2" * 32))

        assert replay.status == "ok", replay.message
        assert replay.result["message_id"] == message_id
        assert [
            item.message_id for item in store.pending_episode_mail("episode", CHILD_EXPLICIT)
        ] == [message_id]
    finally:
        release.set()
    operation_id = child.result["operation_id"]
    assert isinstance(operation_id, str)
    wait_for_task(store, operation_id, expect="succeeded")


def test_child_message_on_the_final_turn_waits_for_added_turns(
    manifest: Manifest, tmp_path: Path
) -> None:
    release = threading.Event()

    async def child_stream(_project_id, _kind, _request, _execution):
        await async_wait_until(release.is_set)
        yield _sse(AgentEvent(event="done"))

    setup = _setup(manifest, tmp_path, child_stream=child_stream)
    _service, store, _background, _coordinator, parent_id, root_id = setup
    context, effects = _command_effects(*setup)
    dispatcher = AutoResearchCommandDispatcher(
        store, effects, mailbox=CommandFileMailbox(lambda _name, _max: "Check the seed.\n")
    )
    _admit(
        store,
        parent_episode_id=parent_id,
        child_episode_id=CHILD_EXPLICIT,
        admission_id=CHILD_EXPLICIT,
    )
    child = effects.episode(
        context,
        ExperimentKickoffArguments(
            action="kick_off_experiment", node_id=EXPERIMENT_ID, invocation_limit=1
        ),
        CHILD_EXPLICIT,
    )
    try:
        started = store.episode(CHILD_EXPLICIT)
        assert started is not None
        assert started.invocations_used == started.invocation_ceiling == 1
        sent = dispatcher.dispatch(root_id, _child_message_request("final-turn", "1" * 32))
        assert sent.status == "ok", sent.message
        assert sent.result["read_at"] == "after_added_turns"
    finally:
        release.set()
    operation_id = child.result["operation_id"]
    assert isinstance(operation_id, str)
    wait_for_task(store, operation_id, expect="succeeded")
