from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from pydantic import ValidationError

from rcp.agents import AgentEvent, AgentProcessControl
from rcp.agents.continuation_prompt import SECTIONS
from rcp.agents.prompts import _invoked_package_section
from rcp.agents.write_scope import registered_repository_roots
from rcp.api.episodes import serialize_episode
from rcp.api.experiment_controls import _experiment_control_response
from rcp.background import AgentTaskExecution
from rcp.core.models import Experiment, GraphState
from rcp.core.transition_models import GraphTargetRef
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.runs.episodes.isolation import ensure_episode_isolation
from rcp.runs.episodes.reconcile import EpisodeReconciler
from rcp.runs.tasks.episode_report import EpisodeReportRunRequest, stream_episode_report_run
from rcp.service import ProjectService, RunRequest
from rcp.skill_registry import SkillDefaults, official_registry
from rcp.storage import (
    AgentTaskRecord,
    AppStore,
    EpisodeWrapupRecord,
    ExperimentLoopRuntime,
    ProjectRecord,
)
from rcp.storage.episodes import compact_episode_receipt
from rcp.storage.models import MACHINE_LOGIN_ID

from .helpers import fabricated_authorizer, start_experiment_episode

EPISODE = "3f9a7c2e-5d1b-4a6e-8f0c-9b2d4e6a8c1f"
NEWER_EPISODE = "6c1e8b3a-2f4d-4b9e-a7c5-1d3f5b7e9a2c"


class _ReportLauncher:
    def __init__(self, outcomes: list[str]) -> None:
        self.outcomes = outcomes
        self.calls = 0
        self.kwargs: list[dict[str, object]] = []
        self.prompts: list[str] = []

    async def stream(self, _provider, prompt, *, browser_grant=None, **kwargs):
        outcome = self.outcomes[self.calls]
        self.calls += 1
        self.kwargs.append(kwargs)
        self.prompts.append(prompt)
        workspace = Path(kwargs["cwd"])
        if outcome in {"valid", "pending"}:
            workspace.joinpath("episode-report.html").write_text(
                "<html><body><article class='report'><figure>Evidence map</figure></article></body></html>",
                encoding="utf-8",
            )
        elif outcome == "invalid":
            workspace.joinpath("episode-report.html").write_text("\x00", encoding="utf-8")
        elif outcome == "unsafe_output":
            workspace.joinpath("episode-report.html").mkdir()

        if outcome == "raise":
            raise OSError("provider launch failed")
        if outcome == "auth":
            yield AgentEvent(event="error", text="refresh_token_reused")
            return
        if outcome == "refused":
            yield AgentEvent(event="error", text="invalid_encrypted_content")
            return
        if outcome == "limited":
            yield AgentEvent(event="session", session_id="native-session")
            yield AgentEvent(event="rate_limit", rate_limit=LIMITED_SNAPSHOT)
            yield AgentEvent(event="error", text="provider temporarily failed")
            return
        if outcome == "error":
            yield AgentEvent(event="session", session_id="native-session")
            yield AgentEvent(event="error", text="provider temporarily failed")
            return
        if outcome == "mismatch":
            yield AgentEvent(event="session", session_id="different-session")
            yield AgentEvent(event="done")
            return
        if outcome == "paused":
            yield AgentEvent(event="paused", text="provider interrupted")
            return
        yield AgentEvent(
            event="session",
            session_id="native-session" if kwargs.get("session_id") else "fresh-session",
        )
        if outcome == "pending":
            yield AgentEvent(event="remote_result_pending")
            return
        yield AgentEvent(event="answer", text="Report written.")
        yield AgentEvent(event="done")


@pytest.mark.parametrize(
    "wrapup_state",
    ["ready", "failed", "skipped", "legacy_unavailable"],
)
def test_auto_research_reconciliation_keeps_terminal_wrapup_immutable(
    monkeypatch,
    wrapup_state,
) -> None:
    episode = SimpleNamespace(
        mode="auto_research",
        project_id="project",
        graph_target=GraphTargetRef(),
        stop_requested_at=None,
        wrapup_state=wrapup_state,
    )
    store = SimpleNamespace(
        episode=lambda _episode_id: episode,
        unsettled_graph_target_tasks=lambda *_args: [],
        auto_research_child_experiments=lambda _episode_id: [],
        branches_owned_by=lambda *_args: [],
    )
    background = SimpleNamespace()
    monkeypatch.setattr(
        "rcp.runs.episodes.reconcile.start_episode_report",
        lambda *_args: pytest.fail("terminal report restarted"),
    )
    monkeypatch.setattr(
        "rcp.runs.episodes.reconcile.auto_research_wrapup_spec",
        lambda *_args, **_kwargs: pytest.fail("terminal receipt rebuilt"),
    )

    EpisodeReconciler(store, background, logger=SimpleNamespace()).reconcile_auto_research_episode(
        "episode",
        source="watcher poll",
    )


@pytest.mark.parametrize("wrapup_state", ["pending", "running"])
def test_auto_research_reconciliation_restarts_persisted_wrapup_without_rebuilding(
    monkeypatch,
    wrapup_state,
) -> None:
    episode = SimpleNamespace(
        mode="auto_research",
        project_id="project",
        graph_target=GraphTargetRef(),
        stop_requested_at=None,
        wrapup_state=wrapup_state,
    )
    store = SimpleNamespace(
        episode=lambda _episode_id: episode,
        unsettled_graph_target_tasks=lambda *_args: [],
        auto_research_child_experiments=lambda _episode_id: [],
        branches_owned_by=lambda *_args: [],
    )
    started: list[str] = []
    background = SimpleNamespace()
    monkeypatch.setattr(
        "rcp.runs.episodes.reconcile.start_episode_report",
        lambda _tasks, episode_id: started.append(episode_id),
    )
    monkeypatch.setattr(
        "rcp.runs.episodes.reconcile.auto_research_wrapup_spec",
        lambda *_args, **_kwargs: pytest.fail("persisted receipt rebuilt"),
    )

    EpisodeReconciler(store, background, logger=SimpleNamespace()).reconcile_auto_research_episode(
        "episode",
        source="watcher poll",
    )

    assert started == ["episode"]


def test_auto_research_reconciliation_degrades_persisted_wrapup_restart_failure(
    monkeypatch,
) -> None:
    episode = SimpleNamespace(
        mode="auto_research",
        project_id="project",
        graph_target=GraphTargetRef(),
        stop_requested_at=None,
        wrapup_state="pending",
    )
    receipts: list[tuple[object, ...]] = []
    store = SimpleNamespace(
        episode=lambda _episode_id: episode,
        unsettled_graph_target_tasks=lambda *_args: [],
        auto_research_child_experiments=lambda _episode_id: [],
        branches_owned_by=lambda *_args: [],
        record_agent_task_receipt=lambda *args, **kwargs: receipts.append((*args, kwargs)),
        agent_task_receipts=lambda operation_id: [
            SimpleNamespace(category=category, payload=payload)
            for recorded_operation, category, payload, _kwargs in receipts
            if recorded_operation == operation_id
        ],
    )

    def fail_restart(_tasks: object, _episode_id: str) -> None:
        raise ValueError("allocation is unavailable")

    warnings: list[tuple[object, ...]] = []
    background = SimpleNamespace()
    monkeypatch.setattr("rcp.runs.episodes.reconcile.start_episode_report", fail_restart)
    logger = SimpleNamespace(warning=lambda *args: warnings.append(args))

    reconciler = EpisodeReconciler(store, background, logger=logger)
    for _ in range(2):
        reconciler.reconcile_auto_research_episode(
            "episode",
            source="startup",
            operation_id="operation",
        )

    assert len(warnings) == 1
    assert warnings[0][1:3] == ("episode", "startup")
    assert len(receipts) == 2
    assert str(warnings[0][3]) == "allocation is unavailable"
    assert receipts[0][0:2] == ("operation", "episode_report_reconciliation_failed")
    assert receipts[0][2]["detail"] == "allocation is unavailable"


def _setup_report(
    manifest,
    tmp_path: Path,
    *,
    ending: str = "completed",
    store: AppStore | None = None,
    episode_id: str = EPISODE,
    project_id: str = "project",
    allocation_operation_id: str = "report-allocation",
) -> tuple[SimpleNamespace, AppStore, EpisodeReportRunRequest, AgentTaskExecution, Path]:
    """An Experiment episode whose first turn is admitted and isolated as a real launch, then wraps
    up into its hidden report allocation.
    """
    store = store or AppStore(tmp_path / "app.sqlite3")
    store.upsert_project(
        ProjectRecord(
            project_id=project_id,
            locator=str(manifest.path),
            name=manifest.name,
            state_machine_id=BACKEND_MACHINE_ID,
            state_path=str(manifest.path.parent),
            added_at=store.now(),
        )
    )
    now = store.now()
    operational = start_experiment_episode(
        store,
        f"{episode_id}-operation",
        episode_id,
        project_id=project_id,
        authorized_by=fabricated_authorizer("Episode owner"),
    )

    stage = tmp_path / f"{episode_id}-stage"
    stage.mkdir()
    request = EpisodeReportRunRequest(
        episode_id=episode_id,
        provider="codex",
        model="",
        reasoning="medium",
        run_on="backend",
        session_id="native-session",
    )
    receipt_json, receipt_sha256 = compact_episode_receipt(
        {
            "ending": ending,
            "episode_id": episode_id,
            "mode": "experiment_loop",
            "observations": ["one compact observation"],
        }
    )
    skill = official_registry().package("skill", "episode-report").reference()
    wrapup = EpisodeWrapupRecord(
        episode_id=episode_id,
        ending=ending,
        partial=ending != "completed",
        concluding_operation_id=operational.operation_id,
        allocation_operation_id=allocation_operation_id,
        provider=request.provider,
        machine_id=request.run_on,
        native_session_id=request.session_id,
        stage_machine_id="backend",
        stage_root=str(stage),
        skill_id=skill.id,
        skill_version=skill.version,
        output_name="episode-report.html",
        output_path=str(stage / "episode-report.html"),
        receipt_json=receipt_json,
        receipt_sha256=receipt_sha256,
        state="pending",
        created_at=now,
        updated_at=now,
    )
    hidden = AgentTaskRecord(
        operation_id=wrapup.allocation_operation_id,
        project_id=project_id,
        episode_id=episode_id,
        kind="episode_report",
        status="queued",
        request=request.model_dump(mode="json"),
        created_at=now,
        updated_at=now,
        status_message="Wrapping up visualization and report",
        parent_operation_id=operational.operation_id,
        native_session_id=request.session_id,
        stage_machine_id="backend",
        stage_root=str(stage),
        visible=False,
        authorized_by=store.episode(episode_id).authorized_by,
    )
    service = SimpleNamespace(
        manifest=manifest,
        launcher=SimpleNamespace(provider_binary=store.provider_binary),
        repository_ownership_inventory=lambda *, project_id: registered_repository_roots(
            manifest,
            project_id=project_id,
        ),
    )
    service.resolve_skill_selection = lambda request, **kwargs: (
        ProjectService.resolve_skill_selection(cast(ProjectService, service), request, **kwargs)
    )
    ensure_episode_isolation(
        cast(ProjectService, service),
        store,
        episode_id,
        RunRequest.model_validate(operational.request),
    )
    store.begin_episode_wrapup(episode_id, wrapup, hidden)
    execution = AgentTaskExecution(
        operation_id=hidden.operation_id,
        store=store,
        control=AgentProcessControl(),
        stage_machine_id="backend",
        stage_root=str(stage),
    )
    return (
        service,
        store,
        request,
        execution,
        stage,
    )


async def _events(stream) -> list[AgentEvent]:
    return [
        AgentEvent.model_validate_json(frame.removeprefix("data: ").strip())
        async for frame in stream
    ]


def test_episode_report_request_is_strict() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        EpisodeReportRunRequest.model_validate(
            {
                "episode_id": EPISODE,
                "provider": "codex",
                "model": "",
                "reasoning": "medium",
                "run_on": "backend",
                "session_id": "native-session",
                "graph_path": "/forbidden/graph.json",
            }
        )


def test_pending_episode_report_stage_is_protected_from_age_cleanup(manifest, tmp_path) -> None:
    _service, store, _request, _execution, stage = _setup_report(manifest, tmp_path)

    assert store.protected_run_stage_roots("backend") == (str(stage),)


@pytest.mark.asyncio
async def test_report_runner_stages_only_minimal_resume_inputs(manifest, tmp_path) -> None:
    service, store, request, execution, stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher(["valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["message", "done"]
    assert launcher.calls == 1
    assert not (stage / "workspace" / "bulletin.md").exists()
    assert launcher.kwargs[0]["session_id"] == "native-session"
    assert launcher.kwargs[0]["read_dirs"] == [stage / "inputs"]
    assert launcher.kwargs[0]["write_dirs"] == []
    assert launcher.kwargs[0]["write_scope"].writable_roots == [str(stage)]
    assert launcher.kwargs[0]["write_scope"].repository_roots == []
    assert launcher.kwargs[0]["capability"] == "work_auto"
    assert not any(
        item.name in {"graph.json", "research.md", "transcript.json", "repositories.json"}
        for item in stage.joinpath("inputs").rglob("*")
    )
    wrapup = store.episode_wrapup(EPISODE)
    assert wrapup is not None
    receipt_path = next(stage.joinpath("inputs").glob("episode-report-receipt-*.json"))
    receipt = receipt_path.read_text(encoding="utf-8")
    assert receipt == wrapup.receipt_json
    assert hashlib.sha256(receipt.encode()).hexdigest() == wrapup.receipt_sha256
    report = store.episode_report(EPISODE)
    assert report is not None
    assert store.read_artifact_bytes(report.artifact_id, report.artifact_version_id).startswith(
        b"<html>"
    )
    assert [attempt.status for attempt in store.episode_report_attempts(EPISODE)] == ["succeeded"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "optional_ids, optional_workflow_ids",
    [([], []), (["ml-result-rigor"], ["research-graph-audit"])],
)
async def test_report_keeps_settings_catalogue_and_only_invokes_required_method(
    manifest, tmp_path, optional_ids, optional_workflow_ids
):
    service, store, request, execution, stage = _setup_report(manifest, tmp_path)
    service.manifest.agent.skill_defaults = SkillDefaults(
        workflow_ids=optional_workflow_ids, skill_ids=optional_ids
    )
    parent_id = store.agent_task(execution.operation_id).parent_operation_id
    parent = store.agent_task(parent_id)
    parent_request = {**parent.request, "invoked_skill_ids": ["ml-result-rigor"]}
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=? WHERE operation_id=?",
            (json.dumps(parent_request), parent_id),
        )
    launcher = _ReportLauncher(["missing", "valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["message", "done"]
    receipts = store.agent_task_receipts_by_category(execution.operation_id, "agent_launch")
    expected = official_registry().resolve(
        workflow_ids=optional_workflow_ids, skill_ids=[*optional_ids, "episode-report"]
    )
    for number, receipt in enumerate(receipts, start=1):
        assert receipt.payload["workflow_ids"] == expected.workflow_ids
        assert receipt.payload["skill_ids"] == expected.skill_ids
        assert receipt.payload["resolved_skill_packages"] == [
            item.model_dump(mode="json") for item in expected.resolved_skill_packages
        ]
        contract = next(stage.glob(f"inputs/*-episode-report-contract-{number}.md")).read_text()
        for reference in expected.resolved_skill_packages:
            package = official_registry().package(reference.kind, reference.id)
            assert " ".join(package.description.split()) in " ".join(contract.split())
        required_path = next(stage.glob("inputs/rcp-skills-*/skill/episode-report"))
        assert str(required_path / "SKILL.md") in contract
        invocation = _invoked_package_section(
            [
                {
                    "kind": "skill",
                    "id": "episode-report",
                    "label": "Episode report",
                    "version": store.episode_wrapup(EPISODE).skill_version,
                    "path": str(required_path),
                }
            ]
        ).strip()
        assert invocation in launcher.prompts[number - 1]
        assert "`ml-result-rigor`" not in launcher.prompts[number - 1]


@pytest.mark.asyncio
async def test_report_refuses_changed_required_skill_before_resolving_settings(manifest, tmp_path):
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    with store.connection() as connection:
        connection.execute(
            "UPDATE episode_wrapups SET skill_version='0.0.0' WHERE episode_id=?", (EPISODE,)
        )
    service.resolve_skill_selection = lambda *_args, **_kwargs: pytest.fail(
        "resolved optional settings before checking frozen report skill"
    )
    launcher = _ReportLauncher([])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["error"]
    assert "does not pin the current official episode-report skill" in events[0].text
    assert launcher.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_pointer", ["missing", "version"])
async def test_report_staging_requires_its_exact_mandatory_package(
    manifest, tmp_path, monkeypatch, invalid_pointer
):
    import rcp.runs.tasks.episode_report as report

    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    service.manifest.agent.skill_defaults = SkillDefaults(skill_ids=["ml-result-rigor"])
    stage_skills = report.stage_skill_selection

    def invalid_staging(*args, **kwargs):
        pointers = stage_skills(*args, **kwargs)
        return [
            {**pointer, "version": "0.0.0"} if pointer["id"] == "episode-report" else pointer
            for pointer in pointers
            if invalid_pointer != "missing" or pointer["id"] != "episode-report"
        ]

    monkeypatch.setattr(report, "stage_skill_selection", invalid_staging)
    launcher = _ReportLauncher([])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["error"]
    assert "required official skill" in events[0].text
    assert launcher.calls == 0
    assert store.episode_report_attempts(EPISODE) == []


@pytest.mark.asyncio
async def test_report_runner_never_inherits_orchestrator_capability(
    manifest, tmp_path, monkeypatch
) -> None:
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    monkeypatch.setattr(store, "agent_task_profile", lambda _operation_id: "orchestrator")
    launcher = _ReportLauncher(["valid"])

    await _events(stream_episode_report_run(service, launcher, request, execution))

    assert launcher.kwargs[0]["capability"] == "work_auto"


@pytest.mark.asyncio
async def test_experiment_control_response_owns_wrapup_and_ready_report_state(
    manifest,
    tmp_path,
) -> None:
    """A deleted report keeps its lineage row, so the allocation never runs again."""
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    state = GraphState(
        nodes={
            "experiment-node": Experiment(
                id="experiment-node",
                type="experiment",
                title="Report projection",
                objective="Render one bounded report.",
                invocation_ceiling=1,
                status="running",
            )
        }
    )

    def projected() -> dict[str, object]:
        episode = store.episode(EPISODE)
        assert episode is not None
        response = _experiment_control_response(
            state,
            "experiment-node",
            ExperimentLoopRuntime(
                episode_id=EPISODE,
                invocations_used=1,
                invocation_ceiling=1,
            ),
            serialize_episode(store, "project", episode),
        )
        return response.model_dump(mode="json")

    wrapping = projected()
    assert {
        field: wrapping[field]
        for field in ("health", "recommendation", "run_section", "can_open_report")
    } == {
        "health": "wrapping_up",
        "recommendation": "wait",
        "run_section": "running",
        "can_open_report": False,
    }

    assert wrapping["report_is_current"] is False

    events = await _events(
        stream_episode_report_run(
            service,
            _ReportLauncher(["valid"]),
            request,
            execution,
        )
    )

    assert [event.event for event in events] == ["message", "done"]
    ready = projected()
    assert {
        field: ready[field]
        for field in ("health", "recommendation", "run_section", "can_open_report")
    } == {
        "health": "completed",
        "recommendation": "open_report",
        "run_section": "completed",
        "can_open_report": True,
    }
    assert ready["report_episode_id"] == EPISODE
    assert ready["report_is_current"] is True

    report = store.episode_report(EPISODE)
    assert report is not None
    store.delete_artifact("project", report.artifact_id)
    launcher = _ReportLauncher([])
    events = await _events(stream_episode_report_run(service, launcher, request, execution))
    assert [event.event for event in events] == ["message", "done"]
    assert launcher.calls == 0
    assert len(store.episode_report_attempts(EPISODE)) == 1
    deleted = projected()
    assert deleted["recommendation"] != "open_report" and not deleted["can_open_report"]


@pytest.mark.asyncio
async def test_experiment_control_keeps_the_latest_report_when_a_newer_episode_is_stopped(
    manifest,
    tmp_path,
) -> None:
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    events = await _events(
        stream_episode_report_run(
            service,
            _ReportLauncher(["valid"]),
            request,
            execution,
        )
    )
    assert [event.event for event in events] == ["message", "done"]

    accidental_episode_id = "00000000-0000-4000-8000-000000000002"
    start_experiment_episode(
        store,
        "accidental-operation",
        accidental_episode_id,
        authorized_by=fabricated_authorizer("Episode owner"),
    )
    store.mark_agent_task_running("accidental-operation")
    store.complete_agent_task("accidental-operation", applied_revision=None, result={})
    store.request_episode_stop(accidental_episode_id)
    stopped = store.mark_episode_stop_skipped(accidental_episode_id)
    assert stopped.ending == "stopped"

    read_model = store.experiment_control_projection_snapshots(
        "project",
        ["experiment-node"],
        graph_target=GraphTargetRef(),
    )["experiment-node"]
    assert read_model.episode is not None
    assert read_model.episode.episode.episode_id == accidental_episode_id
    assert read_model.episode.report is None
    assert read_model.latest_report_episode_id == EPISODE

    state = GraphState(
        nodes={
            "experiment-node": Experiment(
                id="experiment-node",
                type="experiment",
                title="Report projection",
                objective="Render one bounded report.",
                invocation_ceiling=1,
                status="completed",
            )
        }
    )
    response = _experiment_control_response(
        state,
        "experiment-node",
        read_model.runtime,
        serialize_episode(
            store,
            "project",
            read_model.episode.episode,
            projection_snapshot=read_model.episode,
        ),
        latest_report_episode_id=read_model.latest_report_episode_id,
    )

    assert response.episode is not None
    assert response.episode.episode_id == accidental_episode_id
    assert response.health == "completed"
    assert response.recommendation == "none"
    assert response.can_open_report is True
    assert response.report_episode_id == EPISODE
    assert response.report_is_current is False


@pytest.mark.asyncio
async def test_missing_then_invalid_then_valid_uses_three_hidden_attempts(
    manifest,
    tmp_path,
) -> None:
    """Each attempt points to its staged report contract, revokes the operational instructions
    inline, and names no master; only corrections carry a diagnostic.
    """
    service, store, request, execution, stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher(["missing", "invalid", "valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["message", "done"]
    assert launcher.calls == 3
    assert [attempt.status for attempt in store.episode_report_attempts(EPISODE)] == [
        "failed",
        "failed",
        "succeeded",
    ]
    episode = store.episode(EPISODE)
    assert episode is not None
    assert episode.invocations_used == 1
    assert episode.report_attempts_used == 3
    assert episode.wrapup_state == "ready"
    for number, prompt in enumerate(launcher.prompts, start=1):
        assert (
            store.agent_task_contract(execution.operation_id, f"episode_report_attempt_{number}")
            == prompt
        )
        contract = next(stage.glob(f"inputs/*-episode-report-contract-{number}.md"))
        assert str(contract) in prompt
        assert len(prompt) < 1000
        assert SECTIONS["report_revocation"] in prompt
        for master_section in ("master_pointer", "master_bootstrap", "master_rebootstrap"):
            assert SECTIONS[master_section].split("{path}")[0] not in prompt
        assert ("- exact report correction diagnostic: `" in contract.read_text()) == (number > 1)


@pytest.mark.parametrize(
    ("failure", "expected_error"),
    [("error", "provider temporarily failed"), ("raise", "provider launch failed")],
)
@pytest.mark.asyncio
async def test_intermediate_provider_error_is_suppressed_and_retried(
    manifest,
    tmp_path,
    failure,
    expected_error,
) -> None:
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher([failure, "valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["message", "done"]
    assert launcher.calls == 2
    attempts = store.episode_report_attempts(EPISODE)
    assert [attempt.status for attempt in attempts] == ["failed", "succeeded"]
    assert attempts[0].error == expected_error


LIMITED_SNAPSHOT: dict[str, object] = {"status": "rejected", "resetsAt": 1_900_000_000}


@pytest.mark.asyncio
async def test_report_attempt_forwards_its_usage_limit_snapshot(manifest, tmp_path) -> None:
    service, _store, request, execution, _stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher(["limited", "valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.rate_limit for event in events if event.event == "rate_limit"] == [
        LIMITED_SNAPSHOT
    ]


@pytest.mark.asyncio
async def test_changed_provider_session_fails_the_wrapup_without_another_call(
    manifest,
    tmp_path,
) -> None:
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher(["mismatch", "valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["error"]
    assert "changed the frozen native provider session" in events[0].text
    assert launcher.calls == 1
    episode = store.episode(EPISODE)
    assert episode is not None
    assert episode.wrapup_state == "failed"
    assert episode.report_attempts_used == 1
    assert store.episode_report(EPISODE) is None


@pytest.mark.asyncio
async def test_durable_binding_mismatch_is_unlaunchable_and_terminal(manifest, tmp_path) -> None:
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher(["valid"])
    changed = request.model_copy(update={"session_id": "other-session"})

    events = await _events(stream_episode_report_run(service, launcher, changed, execution))

    assert [event.event for event in events] == ["error"]
    assert "differs from its durable hidden task" in events[0].text
    assert launcher.calls == 0
    episode = store.episode(EPISODE)
    assert episode is not None
    assert episode.wrapup_state == "failed"
    assert episode.report_attempts_used == 0
    assert store.episode_report_attempts(EPISODE) == []


@pytest.mark.asyncio
async def test_lost_exact_stage_fails_without_fabricating_provider_attempt(
    manifest,
    tmp_path,
) -> None:
    service, store, request, execution, stage = _setup_report(manifest, tmp_path)
    stage.rmdir()
    launcher = _ReportLauncher(["valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["error"]
    assert "saved local stage is unavailable" in events[0].text
    assert launcher.calls == 0
    episode = store.episode(EPISODE)
    assert episode is not None
    assert episode.wrapup_state == "failed"
    assert episode.report_attempts_used == 0
    assert store.episode_report_attempts(EPISODE) == []


@pytest.mark.asyncio
async def test_restart_with_queued_attempt_and_lost_stage_terminalizes(
    manifest,
    tmp_path,
) -> None:
    service, store, request, execution, stage = _setup_report(manifest, tmp_path)
    queued = store.allocate_episode_report_attempt(EPISODE)
    stage.rmdir()
    launcher = _ReportLauncher(["valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["error"]
    assert "saved local stage is unavailable" in events[0].text
    assert launcher.calls == 0
    episode = store.episode(EPISODE)
    assert episode is not None
    assert episode.wrapup_state == "failed"
    assert episode.report_attempts_used == 1
    attempt = store.episode_report_attempt(queued.attempt_id)
    assert attempt is not None
    assert attempt.status == "failed"
    assert store.episode_report(EPISODE) is None


@pytest.mark.asyncio
async def test_setup_loss_between_calls_fails_without_allocating_the_next_attempt(
    manifest,
    tmp_path,
) -> None:
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher(["unsafe_output", "valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["error"]
    assert "unsafe directory" in events[0].text
    assert launcher.calls == 1
    attempts = store.episode_report_attempts(EPISODE)
    assert [attempt.status for attempt in attempts] == ["failed"]
    episode = store.episode(EPISODE)
    assert episode is not None
    assert episode.wrapup_state == "failed"
    assert episode.report_attempts_used == 1


@pytest.mark.asyncio
async def test_three_errors_end_nonblocking_without_retry_controls(manifest, tmp_path) -> None:
    service, store, request, execution, _stage = _setup_report(
        manifest,
        tmp_path,
        ending="completed",
    )
    launcher = _ReportLauncher(["missing", "missing", "missing"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["error"]
    episode = store.episode(EPISODE)
    assert episode is not None
    assert episode.status == "completed"
    assert episode.wrapup_state == "failed"
    assert episode.report_attempts_used == 3
    hidden = store.agent_task("report-allocation")
    assert hidden is not None
    assert hidden.visible is False
    assert hidden.can_resume is False
    assert hidden.can_retry is False
    assert store.episode_report(EPISODE) is None


@pytest.mark.asyncio
async def test_provider_pause_without_shutdown_is_suppressed_and_retried(
    manifest,
    tmp_path,
) -> None:
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher(["paused", "valid"])

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["message", "done"]
    attempts = store.episode_report_attempts(EPISODE)
    assert [attempt.status for attempt in attempts] == ["failed", "succeeded"]
    episode = store.episode(EPISODE)
    assert episode is not None
    assert episode.wrapup_state == "ready"
    assert episode.report_attempts_used == 2


@pytest.mark.asyncio
async def test_shutdown_pause_retries_on_a_new_hidden_task_and_resumes_automatically(
    manifest,
    tmp_path,
) -> None:
    service, store, request, execution, stage = _setup_report(manifest, tmp_path)
    execution.control.request_pause()

    paused_events = await _events(
        stream_episode_report_run(service, _ReportLauncher(["paused"]), request, execution)
    )

    assert [event.event for event in paused_events] == ["paused"]
    store.pause_agent_task(
        execution.operation_id,
        detail="Paused for RCP shutdown or reload.",
    )
    retried = store.retry_episode_report_allocation(EPISODE)
    assert retried.operation_id != execution.operation_id
    assert retried.status == "queued"
    assert retried.visible is False
    resumed_execution = AgentTaskExecution(
        operation_id=retried.operation_id,
        store=store,
        control=AgentProcessControl(),
        stage_machine_id="backend",
        stage_root=str(stage),
    )

    resumed_events = await _events(
        stream_episode_report_run(
            service,
            _ReportLauncher(["valid"]),
            request,
            resumed_execution,
        )
    )

    assert [event.event for event in resumed_events] == ["message", "done"]
    assert [attempt.status for attempt in store.episode_report_attempts(EPISODE)] == [
        "failed",
        "succeeded",
    ]
    assert store.episode_report(EPISODE).allocation_operation_id == retried.operation_id
    assert store.agent_task(execution.operation_id).status == "paused"


@pytest.mark.asyncio
async def test_restart_reconciles_valid_output_from_running_attempt_without_relaunch(
    manifest,
    tmp_path,
) -> None:
    service, store, request, execution, stage = _setup_report(manifest, tmp_path)
    attempt = store.allocate_episode_report_attempt(EPISODE)
    store.mark_episode_report_attempt_running(attempt.attempt_id)
    stage.joinpath("episode-report.html").write_text(
        "<html><body><article class='report'><figure>Recovered report</figure></article></body></html>",
        encoding="utf-8",
    )
    launcher = _ReportLauncher([])
    service.resolve_skill_selection = lambda *_args, **_kwargs: pytest.fail(
        "resolved optional settings for a consumed result"
    )

    events = await _events(stream_episode_report_run(service, launcher, request, execution))

    assert [event.event for event in events] == ["message", "done"]
    assert launcher.calls == 0
    assert store.episode_report(EPISODE) is not None


@pytest.mark.asyncio
async def test_report_login_failure_marks_account_and_parks_without_retry(manifest, tmp_path):
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    store.mark_provider_login_verified(
        LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        member_id="member",
        detail="verified",
    )

    class LoginFailureLauncher:
        calls = 0

        async def stream(self, _provider, _prompt, *, browser_grant=None, **_kwargs):
            self.calls += 1
            yield AgentEvent(event="error", text="refresh_token_reused")

    launcher = LoginFailureLauncher()
    events = await _events(stream_episode_report_run(service, launcher, request, execution))
    assert launcher.calls == 1
    assert [event.event for event in events] == ["error"]
    state = store.provider_login_state(LoginKey(request.provider, request.run_on, MACHINE_LOGIN_ID))
    assert state.state == "signed_out"
    assert state.source == "report"
    assert state.generation == execution.login_generation == 1
    hidden = store.agent_task("report-allocation")
    assert hidden.status == "failed"
    assert hidden.failure_kind == "provider_auth"
    episode = store.episode(request.episode_id)
    assert episode.wrapup_state == "pending"
    assert episode.report_attempts_used == 1


def test_signed_out_report_allocation_stays_queued_and_pending(manifest, tmp_path):
    from rcp.background import BackgroundAgentTasks
    from rcp.runs.episodes.report import start_episode_report

    _service, store, request, _execution, _stage = _setup_report(manifest, tmp_path)
    store.mark_provider_login_failed(
        LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        generation=0,
        detail="expired",
        source="report",
    )
    tasks = BackgroundAgentTasks(store, None)
    before = store.episode(request.episode_id)
    with store.connection() as connection:
        count = connection.execute("SELECT COUNT(*) FROM graph_runs").fetchone()[0]
    assert start_episode_report(tasks, request.episode_id) is None
    after = store.episode(request.episode_id)
    assert after.wrapup_state == "pending"
    assert after.invocations_used == before.invocations_used
    assert after.report_attempts_used == before.report_attempts_used
    assert store.agent_task("report-allocation").status == "queued"
    with store.connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM graph_runs").fetchone()[0] == count


def test_third_report_auth_failure_is_counted_and_parked(manifest, tmp_path):
    _service, store, request, _execution, _stage = _setup_report(manifest, tmp_path)
    for _ in range(2):
        attempt = store.allocate_episode_report_attempt(request.episode_id)
        store.mark_episode_report_attempt_running(attempt.attempt_id)
        store.record_episode_report_attempt_error(attempt.attempt_id, "invalid report")
    attempt = store.allocate_episode_report_attempt(request.episode_id)
    store.mark_episode_report_attempt_running(attempt.attempt_id)
    episode, failed = store.record_episode_report_attempt_error(
        attempt.attempt_id, "refresh_token_reused", provider_auth=True
    )
    assert failed.status == "failed"
    assert episode.report_attempts_used == 3
    assert episode.wrapup_state == "pending"
    assert episode.status == "wrapping_up"


def test_parked_report_retries_on_a_new_task_after_verify(manifest, tmp_path):
    from rcp.background import BackgroundAgentTasks
    from rcp.runs.episodes.report import start_episode_report

    from .helpers import wait_for_task, wait_until

    service, store, request, _execution, _stage = _setup_report(manifest, tmp_path)
    launcher = _ReportLauncher(["auth", "valid"])

    async def stream(_project_id, _kind, request, execution):
        async for frame in stream_episode_report_run(service, launcher, request, execution):
            yield frame

    tasks = BackgroundAgentTasks(store, stream)
    first = start_episode_report(tasks, request.episode_id)
    assert first is not None
    wait_for_task(store, first.operation_id, expect="failed")
    wait_until(lambda: first.operation_id not in tasks._workers)
    assert store.episode(request.episode_id).wrapup_state == "pending"
    assert store.agent_task(first.operation_id).failure_kind == "provider_auth"
    assert start_episode_report(tasks, request.episode_id) is None
    assert launcher.calls == 1
    with store.connection() as connection:
        task_count = connection.execute("SELECT COUNT(*) FROM graph_runs").fetchone()[0]
    store.mark_provider_login_verified(
        LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        member_id="member",
        detail="verified",
    )
    restarted = start_episode_report(tasks, request.episode_id)
    assert restarted.parent_operation_id == first.operation_id
    wait_for_task(store, restarted.operation_id, expect="succeeded")
    assert launcher.calls == 2
    assert store.episode(request.episode_id).wrapup_state == "ready"
    assert store.episode(request.episode_id).report_attempts_used == 2
    assert store.agent_task(first.operation_id).failure_kind == "provider_auth"
    with store.connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM graph_runs").fetchone()[0] == task_count + 1
    assert start_episode_report(tasks, request.episode_id) is None


def test_verified_third_auth_failure_settles_at_existing_attempt_limit(manifest, tmp_path):
    from rcp.background import BackgroundAgentTasks
    from rcp.runs.episodes.report import start_episode_report

    _service, store, request, _execution, _stage = _setup_report(manifest, tmp_path)
    for number in range(3):
        attempt = store.allocate_episode_report_attempt(request.episode_id)
        store.mark_episode_report_attempt_running(attempt.attempt_id)
        store.record_episode_report_attempt_error(
            attempt.attempt_id,
            "refresh_token_reused" if number == 2 else "invalid report",
            provider_auth=number == 2,
        )
    store.mark_provider_login_failed(
        LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        generation=0,
        detail="refresh_token_reused",
        source="report",
    )
    tasks = BackgroundAgentTasks(store, None)
    assert start_episode_report(tasks, request.episode_id) is None
    assert store.episode(request.episode_id).wrapup_state == "pending"
    store.mark_provider_login_verified(
        LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        member_id="member",
        detail="verified",
    )
    assert start_episode_report(tasks, request.episode_id) is None
    episode = store.episode(request.episode_id)
    assert episode.wrapup_state == "failed"
    assert episode.status == "completed"
    assert episode.report_attempts_used == 3


def test_a_retried_report_runs_under_its_concluding_turns_agent_profile(manifest, tmp_path):
    from rcp.api.task_requests import resolved_agent_surface

    _service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    store.interrupt_active_agent_tasks()
    retried = store.retry_episode_report_allocation(request.episode_id)

    surfaces = {
        operation_id: resolved_agent_surface(
            store,
            "episode_report",
            request,
            parent_operation_id=store.agent_task(operation_id).parent_operation_id,
        )
        for operation_id in (execution.operation_id, retried.operation_id)
    }
    assert set(surfaces.values()) == {"node_chat"}


@pytest.mark.asyncio
async def test_login_block_after_report_dispatch_spends_no_attempt_and_is_recoverable(
    manifest, tmp_path
):
    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    store.mark_provider_login_failed(
        LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        generation=0,
        detail="expired",
        source="turn",
    )
    launcher = _ReportLauncher([])
    events = await _events(stream_episode_report_run(service, launcher, request, execution))
    assert [event.event for event in events] == ["error"]
    assert launcher.calls == 0
    episode = store.episode(request.episode_id)
    assert episode.report_attempts_used == 0 and episode.wrapup_state == "pending"
    task = store.agent_task(execution.operation_id)
    assert task.failure_kind == "provider_auth"
    store.mark_provider_login_verified(
        LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        member_id="member",
        detail="verified",
    )
    queued = store.retry_episode_report_allocation(request.episode_id)
    assert queued.operation_id != execution.operation_id and queued.status == "queued"
    assert store.agent_task(execution.operation_id).status == "failed"
    assert store.episode(request.episode_id).report_attempts_used == 0


def test_report_delete_waits_for_publication(manifest, tmp_path) -> None:
    """A view that cached the hold refetches and offers Delete."""
    from .episode_report_helpers import stored_report
    from .helpers import create_named_app, signed_in_client

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    _setup_report(manifest, tmp_path, store=store, project_id=project_id)
    attempt = store.allocate_episode_report_attempt(EPISODE)
    store.mark_episode_report_attempt_running(attempt.attempt_id)
    html = "<h1>Report</h1>"
    report = stored_report(
        store,
        html=html,
        report_id="report",
        episode_id=EPISODE,
        attempt_id=attempt.attempt_id,
        allocation_operation_id="report-allocation",
        ending="completed",
        sha256=hashlib.sha256(html.encode()).hexdigest(),
        created_at=store.now(),
    )
    client = signed_in_client(app)
    url = f"/api/projects/{project_id}/artifacts/{report.artifact_id}"
    assert client.get(f"{url}/state").json()["can_delete"] is False
    assert client.delete(url).status_code == 409

    def artifacts_generation() -> int:
        with store.connection() as connection:
            return connection.execute(
                "SELECT COALESCE(SUM(generation), 0) FROM resource_versions "
                "WHERE scope = ? AND resource = 'artifacts'",
                (project_id,),
            ).fetchone()[0]

    held = artifacts_generation()
    store.finish_episode_report_ready(attempt.attempt_id, report)
    assert artifacts_generation() > held
    assert client.delete(url).status_code == 204


def test_report_offer_falls_back_after_delete(manifest, tmp_path) -> None:
    from .episode_report_helpers import stored_report

    store = AppStore(tmp_path / "app.sqlite3")
    reports = []
    for episode_id in (EPISODE, NEWER_EPISODE):
        _setup_report(
            manifest,
            tmp_path,
            store=store,
            episode_id=episode_id,
            allocation_operation_id=f"{episode_id}-report-allocation",
        )
        store.complete_agent_task(f"{episode_id}-operation", applied_revision=None, result={})
        attempt = store.allocate_episode_report_attempt(episode_id)
        html = "<h1>Report</h1>"
        report = stored_report(
            store,
            html=html,
            report_id=f"{episode_id}-report",
            episode_id=episode_id,
            attempt_id=attempt.attempt_id,
            allocation_operation_id=attempt.allocation_operation_id,
            ending="completed",
            sha256=hashlib.sha256(html.encode()).hexdigest(),
            created_at=store.now(),
        )
        store.finish_episode_report_ready(attempt.attempt_id, report)
        reports.append(report)
    older, newer = reports
    state = GraphState(
        nodes={
            "experiment-node": Experiment(
                id="experiment-node",
                type="experiment",
                title="Report",
                objective="Report",
                invocation_ceiling=1,
                status="completed",
            )
        }
    )

    def projected():
        snapshot = store.experiment_control_projection_snapshots(
            "project", ["experiment-node"], graph_target=GraphTargetRef()
        )["experiment-node"]
        assert snapshot.episode is not None
        return _experiment_control_response(
            state,
            "experiment-node",
            snapshot.runtime,
            serialize_episode(
                store, "project", snapshot.episode.episode, projection_snapshot=snapshot.episode
            ),
            latest_report_episode_id=snapshot.latest_report_episode_id,
        )

    assert projected().report_episode_id == NEWER_EPISODE
    store.delete_artifact("project", newer.artifact_id)
    response = projected()
    assert response.report_episode_id == EPISODE and not response.report_is_current
    assert response.episode.report is None and response.episode.recommendation == "none"
    store.delete_artifact("project", older.artifact_id)
    assert projected().can_open_report is False


@pytest.mark.asyncio
async def test_a_report_call_that_outlives_its_link_settles_from_its_stage(
    manifest, tmp_path
) -> None:
    """A dropped link leaves the attempt running; the recorded pass then finishes it.

    Reconciliation settles only a pass whose start was recorded. A failed call publishes nothing and
    its retry launches; host drops before the retry or during the report read are waited out, the
    failure counts once, and late usage is still accounted.
    """

    from rcp.runs.remote_finalization import recorded_finalizer
    from rcp.runs.tasks.episode_report import finalize_recorded_episode_report_result

    from .test_work_agent_io import _recorded_pass

    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)

    class LinkLost(_ReportLauncher):
        async def stream(self, _provider, prompt, *, browser_grant=None, **kwargs):
            self.calls += 1
            Path(kwargs["cwd"]).joinpath("episode-report.html").write_text(
                "<html><body><article class='report'><figure>Written offline</figure></article></body></html>",
                encoding="utf-8",
            )
            yield AgentEvent(event="session", session_id="native-session")
            yield AgentEvent(event="remote_result_pending")

    launcher = LinkLost([])
    live = await _events(stream_episode_report_run(service, launcher, request, execution))
    assert [event.event for event in live if event.event != "raw"] == ["remote_result_pending"]
    assert store.episode_report(EPISODE) is None

    assert (
        recorded_finalizer(store, execution.operation_id) is finalize_recorded_episode_report_result
    )
    recorded = _recorded_pass("", "Report written.", thread_id="native-session")
    store.begin_remote_provider_pass(
        execution.operation_id, "report-host", "/stage", recorded.pid_file, supervised=True
    )
    failed = dataclasses.replace(
        recorded,
        events=recorded.events.replace(
            '{"type": "turn.completed"', '{"type": "turn.failed", "error": {"message": "x"}'
        ),
    )
    import rcp.runs.tasks.episode_report as report_module
    from rcp.transport import StateUnavailable

    def unreachable(*_args, **_kwargs):
        raise StateUnavailable("ssh exited 255")

    with pytest.MonkeyPatch.context() as outage:
        outage.setattr(report_module, "_stage_and_verify_receipt", unreachable)
        with pytest.raises(StateUnavailable):
            await _events(
                finalize_recorded_episode_report_result(
                    service, launcher, request, tmp_path / "unused", execution, failed
                )
            )
    assert launcher.calls == 1
    assert store.unresolved_remote_provider_passes("report-host", "/stage") != []
    await _events(
        finalize_recorded_episode_report_result(
            service, launcher, request, tmp_path / "unused", execution, failed
        )
    )
    assert store.episode_report(EPISODE) is None
    assert launcher.calls == 2
    assert store.current_episode_report_attempt(EPISODE).attempt_number == 2
    assert store.unresolved_remote_provider_passes("report-host", "/stage") == []

    with pytest.MonkeyPatch.context() as outage:
        outage.setattr(report_module, "_read_valid_report", unreachable)
        with pytest.raises(StateUnavailable):
            await _events(
                finalize_recorded_episode_report_result(
                    service, launcher, request, tmp_path / "unused", execution, recorded
                )
            )
    assert store.episode_report(EPISODE) is None

    settled = await _events(
        finalize_recorded_episode_report_result(
            service, launcher, request, tmp_path / "unused", execution, recorded
        )
    )

    assert [event.event for event in settled if event.event != "raw"] == ["message", "done"]
    assert any(event.usage for event in settled)
    assert store.episode_report(EPISODE) is not None
    assert launcher.calls == 2


@pytest.mark.asyncio
async def test_a_recorded_report_call_that_lost_its_sign_in_waits_for_verify(
    manifest, tmp_path
) -> None:
    """A recorded sign-in failure parks the report as a live one does; nothing retries."""

    from rcp.runs.tasks.episode_report import finalize_recorded_episode_report_result

    from .test_work_agent_io import _recorded_pass

    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)

    class LinkLost(_ReportLauncher):
        async def stream(self, _provider, prompt, *, browser_grant=None, **kwargs):
            self.calls += 1
            yield AgentEvent(event="session", session_id="native-session")
            yield AgentEvent(event="remote_result_pending")

    launcher = LinkLost([])
    await _events(stream_episode_report_run(service, launcher, request, execution))
    recorded = _recorded_pass("", "unused", thread_id="native-session")
    signed_out = dataclasses.replace(
        recorded,
        events=recorded.events.replace(
            '{"type": "turn.completed"',
            '{"type": "turn.failed", "error": {"message": "refresh_token_reused"}',
        ),
    )
    await _events(
        finalize_recorded_episode_report_result(
            service, launcher, request, tmp_path / "unused", execution, signed_out
        )
    )

    assert launcher.calls == 1
    assert store.agent_task(execution.operation_id).failure_kind == "provider_auth"


async def assert_report_refusal_fallback(
    manifest, tmp_path, monkeypatch, *, fails=False, recorded=False
):
    from rcp.runs.codex_resume import REFUSAL, RETRY

    service, store, request, execution, stage = _setup_report(manifest, tmp_path)
    transcript = tmp_path / "old-transcript.jsonl"
    transcript.write_text('{"type":"session_meta"}\n')
    monkeypatch.setattr(
        "rcp.runs.codex_resume.locate_codex_transcript", lambda _session: str(transcript)
    )
    launcher = _ReportLauncher(
        ["refused", "refused" if fails else "pending" if recorded else "valid"]
    )
    before = store.episode(EPISODE)
    graph_target = store.agent_task(execution.operation_id).graph_target
    events = await _events(stream_episode_report_run(service, launcher, request, execution))
    if recorded:
        from rcp.runs.tasks.episode_report import finalize_recorded_episode_report_result

        from .test_work_agent_io import _recorded_pass

        assert [event.event for event in events] == ["remote_result_pending"]
        provider_pass = _recorded_pass("", "Report written.", thread_id="fresh-session")
        store.begin_remote_provider_pass(
            execution.operation_id, "report-host", "/stage", provider_pass.pid_file, supervised=True
        )
        events = await _events(
            finalize_recorded_episode_report_result(
                service, launcher, request, tmp_path / "unused", execution, provider_pass
            )
        )
        events = [event for event in events if event.event != "raw"]
    assert [call["session_id"] for call in launcher.kwargs] == ["native-session", None]
    assert all(Path(call["cwd"]) == stage for call in launcher.kwargs)
    required_path = next(stage.glob("inputs/rcp-skills-*/skill/episode-report"))
    invocation = _invoked_package_section(
        [
            {
                "kind": "skill",
                "id": "episode-report",
                "label": "Episode report",
                "version": store.episode_wrapup(EPISODE).skill_version,
                "path": str(required_path),
            }
        ]
    ).strip()
    assert all(invocation in prompt for prompt in launcher.prompts)
    assert str(transcript) in launcher.prompts[1]
    after = store.episode(EPISODE)
    assert after.invocations_used == before.invocations_used
    assert after.report_attempts_used == 2
    assert after.wrapup_state == ("failed" if fails else "ready")
    assert [event.event for event in events] == (["error"] if fails else ["message", "done"])
    receipts = store.agent_task_receipts(execution.operation_id)
    for category in (REFUSAL, RETRY, "codex_history_context"):
        assert len([receipt for receipt in receipts if receipt.category == category]) == 1
    assert store.agent_task(execution.operation_id).graph_target == graph_target
    return store, execution


@pytest.mark.asyncio
@pytest.mark.parametrize("fails, recorded", [(False, False), (True, False), (False, True)])
async def test_report_refusal_uses_one_fresh_attempt(
    manifest, tmp_path, monkeypatch, fails, recorded
):
    await assert_report_refusal_fallback(
        manifest, tmp_path, monkeypatch, fails=fails, recorded=recorded
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery", ["queued", "provider_auth"])
async def test_fresh_report_retry_recovers_queued_or_login_blocked_call(
    manifest, tmp_path, monkeypatch, recovery
):
    import asyncio

    from rcp.runs.codex_resume import RETRY

    service, store, request, execution, _stage = _setup_report(manifest, tmp_path)
    transcript = tmp_path / "old-transcript.jsonl"
    transcript.write_text('{"type":"session_meta"}\n')
    monkeypatch.setattr(
        "rcp.runs.codex_resume.locate_codex_transcript", lambda _session: str(transcript)
    )
    launcher = _ReportLauncher(
        ["refused", "auth", "valid"] if recovery == "provider_auth" else ["refused", "valid"]
    )
    before = store.episode(request.episode_id)
    operation_id = execution.operation_id
    if recovery == "queued":
        mark_running = store.mark_episode_report_attempt_running

        def interrupt_before_fresh_launch(attempt_id):
            if store.episode_report_attempt(attempt_id).attempt_number == 2:
                raise asyncio.CancelledError
            return mark_running(attempt_id)

        with monkeypatch.context() as patch:
            patch.setattr(
                store, "mark_episode_report_attempt_running", interrupt_before_fresh_launch
            )
            with pytest.raises(asyncio.CancelledError):
                await _events(stream_episode_report_run(service, launcher, request, execution))
        queued = store.current_episode_report_attempt(request.episode_id)
        assert queued.status == "queued"
        retry = next(
            r for r in store.agent_task_receipts(execution.operation_id) if r.category == RETRY
        )
        assert retry.payload["attempt_id"] == queued.attempt_id
    else:
        events = await _events(stream_episode_report_run(service, launcher, request, execution))
        assert [event.event for event in events] == ["error"]
        assert store.agent_task(execution.operation_id).failure_kind == "provider_auth"
        store.mark_provider_login_verified(
            LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
            member_id="member",
            detail="verified",
        )
        operation_id = store.retry_episode_report_allocation(request.episode_id).operation_id
        assert operation_id != execution.operation_id

    restarted = AgentTaskExecution(operation_id, store, AgentProcessControl())
    restarted.stage_machine_id = execution.stage_machine_id
    restarted.stage_root = execution.stage_root
    events = await _events(stream_episode_report_run(service, launcher, request, restarted))
    assert [event.event for event in events] == ["message", "done"]
    assert [call["session_id"] for call in launcher.kwargs] == (
        ["native-session", None, None] if recovery == "provider_auth" else ["native-session", None]
    )
    assert store.episode(request.episode_id).wrapup_state == "ready"
    assert store.episode(request.episode_id).report_attempts_used == (
        3 if recovery == "provider_auth" else 2
    )
    assert store.episode(request.episode_id).invocations_used == before.invocations_used
    assert len([r for r in store.agent_task_receipts(operation_id) if r.category == RETRY]) == 1


def _continue_chain(store: AppStore, earlier: str, later: str) -> None:
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET continues_episode_id = ? WHERE episode_id = ?", (earlier, later)
        )


@pytest.mark.asyncio
async def test_a_continuation_report_versions_the_chain_report(manifest, tmp_path) -> None:
    store = AppStore(tmp_path / "app.sqlite3")
    runs = {}
    for episode_id in (EPISODE, NEWER_EPISODE):
        runs[episode_id] = _setup_report(
            manifest,
            tmp_path,
            store=store,
            episode_id=episode_id,
            allocation_operation_id=f"{episode_id}-report-allocation",
        )
        if episode_id == NEWER_EPISODE:
            _continue_chain(store, EPISODE, NEWER_EPISODE)
        service, _store, request, execution, _stage = runs[episode_id]
        store.complete_agent_task(f"{episode_id}-operation", applied_revision=None, result={})
        await _events(
            stream_episode_report_run(service, _ReportLauncher(["valid"]), request, execution)
        )

    first, second = store.episode_report(EPISODE), store.episode_report(NEWER_EPISODE)
    assert first is not None and second is not None
    assert first.artifact_id == second.artifact_id
    versions = [v.version_id for v in store.artifact_versions(first.artifact_id)]
    assert versions == [first.artifact_version_id, second.artifact_version_id]
    assert store.artifact(first.artifact_id).current_version == second.artifact_version_id
    assert [item.episode_id for item in store.project_episode_report_summaries("project")] == [
        NEWER_EPISODE
    ]
    stage = runs[NEWER_EPISODE][4]
    previous = next(stage.joinpath("inputs").glob("episode-report-previous-*.html"))
    assert previous.read_bytes() == store.read_artifact_bytes(
        first.artifact_id, first.artifact_version_id
    )
    contract = store.agent_task_contract(
        f"{NEWER_EPISODE}-report-allocation", "episode_report_contract_1"
    )
    assert contract is not None and str(previous) in contract
    first_stage = runs[EPISODE][4]
    assert not list(first_stage.joinpath("inputs").glob("episode-report-previous-*"))


def test_old_chain_report_artifacts_fold_into_one(manifest, tmp_path) -> None:
    from rcp.storage.report_chains import fold_chain_report_artifacts

    from .episode_report_helpers import stored_report
    from .helpers import create_named_app, signed_in_client

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    reports = []
    for episode_id in (EPISODE, NEWER_EPISODE):
        _setup_report(
            manifest,
            tmp_path,
            store=store,
            project_id=project_id,
            episode_id=episode_id,
            allocation_operation_id=f"{episode_id}-report-allocation",
        )
        store.complete_agent_task(f"{episode_id}-operation", applied_revision=None, result={})
        attempt = store.allocate_episode_report_attempt(episode_id)
        html = f"<title>Report {episode_id}</title><h1>Report {episode_id}</h1>"
        report = stored_report(
            store,
            html=html,
            report_id=f"{episode_id}-report",
            episode_id=episode_id,
            attempt_id=attempt.attempt_id,
            allocation_operation_id=attempt.allocation_operation_id,
            ending="completed",
            sha256=hashlib.sha256(html.encode()).hexdigest(),
            created_at=store.now(),
        )
        store.finish_episode_report_ready(attempt.attempt_id, report)
        reports.append(report)
    _continue_chain(store, EPISODE, NEWER_EPISODE)
    older, newer = reports
    store.keep_artifact(newer.artifact_id)
    newer_title = store.artifact(newer.artifact_id).display_title
    assert newer_title != store.artifact(older.artifact_id).display_title

    def snapshot() -> list[list[tuple]]:
        with store.connection() as connection:
            return [
                [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]
                for table in ("artifacts", "artifact_versions", "artifact_aliases")
            ]

    root = store.path.parent
    with store.connection() as connection:
        fold_chain_report_artifacts(connection, root)
    folded = snapshot()
    with store.connection() as connection:
        fold_chain_report_artifacts(connection, root)
    assert snapshot() == folded

    assert store.artifact(newer.artifact_id) is None
    merged = store.artifact(older.artifact_id)
    assert merged is not None and merged.kept_at is not None
    assert merged.display_title == newer_title
    assert merged.current_version == newer.artifact_version_id
    assert [v.version_id for v in store.artifact_versions(older.artifact_id)] == [
        older.artifact_version_id,
        newer.artifact_version_id,
    ]
    assert store.read_artifact_bytes(older.artifact_id, older.artifact_version_id) == (
        f"<title>Report {EPISODE}</title><h1>Report {EPISODE}</h1>".encode()
    )
    assert store.episode_report(NEWER_EPISODE).artifact_id == older.artifact_id
    assert store.readable_artifact(project_id, newer.artifact_id).artifact_id == older.artifact_id

    client = signed_in_client(app)
    base = f"/api/projects/{project_id}"
    download = client.get(f"{base}/artifacts/{newer.artifact_id}/download")
    assert download.status_code == 200
    assert download.url.path.endswith(f"/artifacts/{older.artifact_id}/download")
    saved = [e for e in client.get(f"{base}/artifacts").json() if e["kind"] == "report"]
    assert [entry["artifact_id"] for entry in saved] == [older.artifact_id]
    for episode_id in (EPISODE, NEWER_EPISODE):
        listed = client.get(f"{base}/episodes/{episode_id}/artifacts").json()
        assert listed[0]["artifact_id"] == older.artifact_id


def test_a_publishing_continuation_holds_its_chain_report_from_delete(manifest, tmp_path) -> None:
    from .episode_report_helpers import stored_report

    store = AppStore(tmp_path / "app.sqlite3")
    _setup_report(
        manifest,
        tmp_path,
        store=store,
        episode_id=EPISODE,
        allocation_operation_id=f"{EPISODE}-report-allocation",
    )
    store.complete_agent_task(f"{EPISODE}-operation", applied_revision=None, result={})
    attempt = store.allocate_episode_report_attempt(EPISODE)
    html = "<h1>Report</h1>"
    report = stored_report(
        store,
        html=html,
        report_id=f"{EPISODE}-report",
        episode_id=EPISODE,
        attempt_id=attempt.attempt_id,
        allocation_operation_id=attempt.allocation_operation_id,
        ending="completed",
        sha256=hashlib.sha256(html.encode()).hexdigest(),
        created_at=store.now(),
    )
    store.finish_episode_report_ready(attempt.attempt_id, report)
    artifact = store.artifact(report.artifact_id)
    assert store.artifact_delete_refusal(artifact, store.artifact_deletion_holds()) is None

    _setup_report(
        manifest,
        tmp_path,
        store=store,
        episode_id=NEWER_EPISODE,
        allocation_operation_id=f"{NEWER_EPISODE}-report-allocation",
    )
    _continue_chain(store, EPISODE, NEWER_EPISODE)
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET wrapup_state = 'running' WHERE episode_id = ?", (NEWER_EPISODE,)
        )

    assert store.artifact_delete_refusal(artifact, store.artifact_deletion_holds()) is not None


def test_later_versions_keep_every_episode_bound_report_version(manifest, tmp_path) -> None:
    from .episode_report_helpers import stored_report

    store = AppStore(tmp_path / "app.sqlite3")
    _setup_report(
        manifest,
        tmp_path,
        store=store,
        episode_id=EPISODE,
        allocation_operation_id=f"{EPISODE}-report-allocation",
    )
    store.complete_agent_task(f"{EPISODE}-operation", applied_revision=None, result={})
    attempt = store.allocate_episode_report_attempt(EPISODE)
    html = "<h1>Report</h1>"
    report = stored_report(
        store,
        html=html,
        report_id=f"{EPISODE}-report",
        episode_id=EPISODE,
        attempt_id=attempt.attempt_id,
        allocation_operation_id=attempt.allocation_operation_id,
        ending="completed",
        sha256=hashlib.sha256(html.encode()).hexdigest(),
        created_at=store.now(),
    )
    store.finish_episode_report_ready(attempt.attempt_id, report)
    artifact_id = report.artifact_id
    base = report.artifact_version_id
    bound = None
    for index in range(8):
        base = store.publish_artifact_version(
            artifact_id, base_version=base, operation_id=f"edit-{index}", data=f"v{index}".encode()
        ).version_id
        if index == 0:
            bound = base
            with store.connection() as connection:
                connection.execute(
                    "UPDATE episode_reports SET artifact_version_id = ? WHERE episode_id = ?",
                    (bound, EPISODE),
                )

    assert bound in {v.version_id for v in store.artifact_versions(artifact_id)}
    assert store.read_artifact_bytes(artifact_id, bound) == b"v0"
