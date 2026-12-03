from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from rcp.agents.write_scope import ProjectWriteScope
from rcp.api.episodes import StartEpisodeBody
from rcp.background import BackgroundAgentTasks
from rcp.core.models import EpisodeIsolation, EpisodeWorktreeBinding
from rcp.core.transition_models import GraphHeadRef
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.auto_research import AutoResearchRunRequest, AutoResearchStartRequest
from rcp.runs.auto_research_admission import reserve_auto_research
from rcp.runs.episodes.isolation import validate_episode_admission, validate_episode_launch
from rcp.service import RunRequest
from rcp.storage import AppStore, ProjectRecord
from tests.helpers import signed_in_client

from . import test_conversation_worktree_git as worktree_fixture
from .helpers import create_named_app, fabricated_authorizer
from .test_auto_research_children_storage import (
    _experiment_route,
    _experiment_task,
    _setup_parent,
)
from .test_episode_storage import _episode

repository = worktree_fixture.repository
repository_template = worktree_fixture.repository_template


def test_run_defaults_and_auto_graph_lock() -> None:
    auto = AutoResearchStartRequest(invocation_ceiling=1)
    experiment = RunRequest()
    assert (auto.code_worktree, auto.graph_isolation) == (False, True)
    assert (experiment.code_worktree, experiment.graph_isolation) == (False, False)
    with pytest.raises(ValidationError) as error:
        StartEpisodeBody(mode="auto_research", invocation_ceiling=1, graph_isolation=False)
    assert error.value.errors()[0]["type"] == "literal_error"


def _store(manifest, tmp_path):
    store = AppStore(tmp_path / "data" / "rcp.sqlite3")
    store.upsert_project(
        ProjectRecord(
            project_id="project",
            locator=str(manifest.path),
            name="project",
            state_machine_id=BACKEND_MACHINE_ID,
            state_path=str(manifest.research_dir),
            added_at=store.now(),
        )
    )
    return store


def test_code_admission_requires_one_repository(manifest, tmp_path) -> None:
    store = _store(manifest, tmp_path)
    with pytest.raises(ValueError) as error:
        validate_episode_admission(
            store,
            "project",
            RunRequest(
                code_worktree=True,
                run_on="backend",
                run_truth_scope=["repo-a", "repo-b"],
            ),
        )
    assert error.value.args == ("episode_isolation_requires_one_repository",)
    assert store.episodes("project") == []


@pytest.mark.parametrize("ineligible", [None, "repositories", "git", "grant"])
def test_auto_code_default_is_resolved_and_persisted(manifest, tmp_path, monkeypatch, ineligible):
    """The default needs exactly one repository the project's agents can write."""
    if ineligible != "repositories":
        manifest.path.write_text(
            manifest.path.read_text().replace(
                'truth_scope = ["repo-a", "repo-b"]', 'truth_scope = ["repo-a"]'
            )
        )
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.catalog.store
    monkeypatch.setattr(
        app.state.background_tasks, "_spawn_record", lambda record, *a, **kw: record
    )
    monkeypatch.setattr(
        "rcp.conversation_worktrees.worktree_command",
        lambda *a, **kw: {
            "version": [2, 33, 0],
            "supported": ineligible != "git",
            "required": [2, 34, 0],
        },
    )
    if ineligible == "grant":
        card = store.space_machine_for("") or store.create_space_machine(
            name="local", host="", os_account=""
        )
        store.update_space_machine(card.machine_id, writable_paths=[str(tmp_path)])
    response = signed_in_client(app).post(
        f"/api/projects/{app.state.default_project_id}/episodes",
        json={"mode": "auto_research", "invocation_ceiling": 1},
    )
    assert response.status_code == 202, response.text
    episode = store.episode(response.json()["episode_id"])
    assert episode.code_worktree is (ineligible is None)
    assert store.agent_task(episode.root_operation_id).request["code_worktree"] is (
        ineligible is None
    )


def test_a_chosen_worktree_repository_narrows_the_run_to_it(manifest, tmp_path, monkeypatch):
    """Both repositories are writable, so only the human's pick can enable the worktree."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.catalog.store
    monkeypatch.setattr(
        app.state.background_tasks, "_spawn_record", lambda record, *a, **kw: record
    )
    monkeypatch.setattr(
        "rcp.conversation_worktrees.worktree_command",
        lambda *a, **kw: {"version": [2, 38, 0], "supported": True},
    )
    client = signed_in_client(app)
    url = f"/api/projects/{app.state.default_project_id}/episodes"
    body = {"mode": "auto_research", "invocation_ceiling": 1}

    response = client.post(url, json={**body, "worktree_repository": "repo-a"})
    assert response.status_code == 202, response.text
    episode = store.episode(response.json()["episode_id"])
    assert episode.code_worktree is True
    assert store.agent_task(episode.root_operation_id).request["run_truth_scope"] == ["repo-a"]
    refused = client.post(
        url, json={**body, "worktree_repository": "repo-a", "code_worktree": False}
    )
    assert refused.status_code == 422


@pytest.mark.parametrize("name", ["my-research", "", None, "Bad-name", "main"])
def test_auto_start_reserves_branch_name(manifest, tmp_path, monkeypatch, name):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.catalog.store
    monkeypatch.setattr(
        app.state.background_tasks, "_spawn_record", lambda record, *a, **kw: record
    )
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    response = client.post(
        f"/api/projects/{project_id}/episodes",
        json={
            "mode": "auto_research",
            "invocation_ceiling": 1,
            "code_worktree": False,
            "branch_name": name,
        },
    )
    if name in {"Bad-name", "main"}:
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "branch_name_invalid"
        assert store.episodes(project_id) == []
        return
    assert response.status_code == 202, response.text
    episode_id = response.json()["episode_id"]
    refs = client.get(f"/api/projects/{project_id}/graph-refs").json()
    branch_id = store.episode(episode_id).graph_target.branch_id
    assert branch_id == episode_id
    branch = next(ref for ref in refs if ref["branch_id"] == branch_id)
    if name:
        assert branch["name"] == name
        collision = client.post(
            f"/api/projects/{project_id}/episodes",
            json={
                "mode": "auto_research",
                "invocation_ceiling": 1,
                "code_worktree": False,
                "branch_name": name,
            },
        )
        assert collision.status_code == 409, collision.text
        assert collision.json()["detail"]["code"] == "branch_name_taken"
        assert len(store.episodes(project_id)) == 1
    else:
        assert branch["name"].startswith("research-")


def test_internal_code_defaults_skip_eligibility(manifest, tmp_path, monkeypatch):
    store = _store(manifest, tmp_path)

    def unexpected(*args, **kwargs):
        raise AssertionError("unexpected eligibility check")

    monkeypatch.setattr("rcp.runs.episodes.isolation.load_manifest", unexpected)
    monkeypatch.setattr("rcp.runs.episodes.isolation.worktree_command", unexpected)
    start = AutoResearchStartRequest(
        invocation_ceiling=1, provider="codex", run_truth_scope=["repo-a"]
    )
    for request in (
        start,
        AutoResearchRunRequest(episode_id="new", role="orchestrator"),
        RunRequest(),
    ):
        assert request.code_worktree is False
        validate_episode_admission(store, "project", request)
    episode, task, resolved = reserve_auto_research(
        BackgroundAgentTasks(store, None),
        "project",
        start,
        authorized_by=fabricated_authorizer("Researcher"),
        graph_base_head=GraphHeadRef(revision=0),
    )
    assert episode.code_worktree is resolved.code_worktree is task.request["code_worktree"] is False


def test_code_admission_resolves_the_profile_machine(manifest, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "rcp.conversation_worktrees.worktree_command",
        lambda *a, **kw: {"version": [2, 38, 0], "supported": True},
    )
    validate_episode_admission(
        _store(manifest, tmp_path),
        "project",
        RunRequest(code_worktree=True, run_truth_scope=["repo-a"]),
    )


def test_code_admission_refuses_old_execution_host_git(manifest, tmp_path, monkeypatch) -> None:
    store = _store(manifest, tmp_path)
    operations = []

    def probe(*args, **kwargs):
        operations.append(kwargs["operation"])
        return {"version": [2, 33, 9], "supported": False, "required": [2, 34, 0]}

    monkeypatch.setattr("rcp.conversation_worktrees.worktree_command", probe)
    with pytest.raises(ValueError) as error:
        validate_episode_admission(
            store,
            "project",
            RunRequest(code_worktree=True, run_on="backend", run_truth_scope=["repo-a"]),
        )
    assert error.value.code == "episode_isolation_git_version"
    assert "2.33.9" in str(error.value) and "2.34.0" in str(error.value)
    assert operations == ["git_version"]
    assert store.episodes("project") == []


def test_episode_choices_cannot_change_after_binding(manifest, tmp_path) -> None:
    store = _store(manifest, tmp_path)
    owner = _episode(store, "owner").model_copy(update={"isolation_owner_episode_id": "owner"})
    store.create_episode(owner)
    store.create_episode_isolation("project", EpisodeIsolation(owner_episode_id="owner"))
    with pytest.raises(ValueError) as error:
        validate_episode_admission(
            store,
            "project",
            RunRequest(
                control_episode_id="owner",
                code_worktree=True,
                patch_kind="experiment_loop",
            ),
        )
    assert error.value.args == ("episode_isolation_choices_changed",)
    assert store.episode("owner").code_worktree is False


@pytest.mark.parametrize("child", [True, False])
def test_child_and_human_branch_experiment_reuse_owner(tmp_path, child) -> None:
    store, owner, root = _setup_parent(tmp_path)
    store.create_episode_isolation(
        "project",
        EpisodeIsolation(
            owner_episode_id=owner.episode_id,
            graph_branch_id=owner.graph_target.branch_id,
        ),
    )
    task = _experiment_task(
        store,
        str(uuid.uuid4()),
        owner.authorized_by,
        node_id="exp/one",
        trigger="orchestrator" if child else "experiment_run",
    )
    route = _experiment_route(store, owner, root, task) if child else None
    stored = store.create_experiment_episode_with_invocation(task, auto_research_route=route)
    episode = store.episode(stored.episode_id)
    assert episode.isolation_owner_episode_id == owner.episode_id
    assert episode.graph_isolation is True
    assert store.episode_isolation("project", episode.episode_id) is None
    reopened = AppStore(store.path)
    assert reopened.episode(episode.episode_id).isolation_owner_episode_id == owner.episode_id
    assert (
        reopened.episode_isolation("project", owner.episode_id).owner_episode_id == owner.episode_id
    )


def test_branch_experiment_host_must_match_owner(manifest, tmp_path) -> None:
    store = _store(manifest, tmp_path)
    owner = _episode(store, "owner", mode="auto_research").model_copy(
        update={
            "code_worktree": True,
            "isolation_owner_episode_id": "owner",
        }
    )
    store.create_episode(owner)
    store.create_episode_isolation(
        "project",
        EpisodeIsolation(
            owner_episode_id="owner",
            graph_branch_id="owner",
            worktree=EpisodeWorktreeBinding(
                owner_episode_id="owner",
                repository_alias="repo-a",
                machine_id="another-machine",
                shared_path=manifest.repository_map["repo-a"].path,
                worktree_path=str(tmp_path / "worktree"),
                git_common_dir=str(tmp_path / "git"),
                branch="episode",
                starting_branch="main",
                starting_commit="a" * 40,
            ),
        ),
    )
    with pytest.raises(ValueError) as error:
        validate_episode_admission(
            store,
            "project",
            RunRequest(
                run_on="backend",
                run_truth_scope=["repo-a"],
                patch_kind="experiment_loop",
            ),
            graph_target=owner.graph_target,
        )
    assert error.value.args == ("episode_isolation_host_mismatch",)


def test_scratch_only_episode_launch_still_checks_missing_worktree(repository, tmp_path) -> None:
    """After a recorded removal, a scratch-only launch such as a report needs no worktree."""
    store = AppStore(tmp_path / "data" / "rcp.sqlite3")
    owner = _episode(store, "owner").model_copy(
        update={
            "code_worktree": True,
            "isolation_owner_episode_id": "owner",
        }
    )
    store.create_episode(owner)
    facts = worktree_fixture.run("plan", shared_path=str(repository), owner_episode_id="owner")
    binding = EpisodeWorktreeBinding(**facts, repository_alias="repo", machine_id="backend")
    store.create_episode_isolation(
        "project", EpisodeIsolation(owner_episode_id="owner", worktree=binding)
    )
    worktree_fixture.run("create", binding=binding.model_dump())
    store.set_episode_isolation_status(
        "project", "owner", expected_status="creating", status="ready"
    )
    scope = ProjectWriteScope.create(
        project_id="project",
        machine_id="backend",
        capability="work_auto",
        stage_root=str(tmp_path / "stage"),
        workspace_root=str(tmp_path / "stage" / "workspace"),
        repositories=[],
        protected_write_paths=[],
    )
    validate_episode_launch(store, "owner", scope)
    Path(binding.worktree_path).rename(tmp_path / "moved-worktree")
    with pytest.raises(ValueError) as error:
        validate_episode_launch(store, "owner", scope)
    assert error.value.args != ("episode_isolation_scope_mismatch",)
    assert scope.repository_roots == []
    assert store.episode_isolation_state("project", "owner").status == "ready"
    assert store.episode_isolation("project", "owner").worktree == binding
    for expected, status in (("ready", "removing"), ("removing", "removed")):
        store.set_episode_isolation_status(
            "project", "owner", expected_status=expected, status=status
        )
    validate_episode_launch(store, "owner", scope)


def _merge_owner(manifest, tmp_path):
    from rcp.core.models import EpisodeMergeAttempt

    store = _store(manifest, tmp_path)
    owner = _episode(store, "owner").model_copy(update={"isolation_owner_episode_id": "owner"})
    store.create_episode(owner)
    store.create_episode_isolation("project", EpisodeIsolation(owner_episode_id="owner"))
    store.set_episode_isolation_status(
        "project", "owner", expected_status="creating", status="ready"
    )
    attempt = EpisodeMergeAttempt(attempt_id="merge-one", authorized_by=owner.authorized_by)
    return store, owner, attempt


def test_merge_reservation_survives_restart_and_fences_graph_only_admission(manifest, tmp_path):
    store, owner, attempt = _merge_owner(manifest, tmp_path)
    store.reserve_episode_merge("project", "owner", attempt)
    reopened = AppStore(store.path)
    assert reopened.episode_isolation_state("project", "owner").merge_reservation == "merge-one"
    with pytest.raises(ValueError) as error:
        validate_episode_admission(reopened, "project", RunRequest(), episode_id=owner.episode_id)
    assert error.value.args == ("episode_merge_reserved",)
    with pytest.raises(ValueError) as error:
        reopened.create_episode(
            owner.model_copy(
                update={"episode_id": "continuation", "control_node_id": "continuation-node"}
            )
        )
    assert error.value.args == ("episode_merge_reserved",)


def test_merge_attempt_updates_preserve_binding_and_delivery(manifest, tmp_path):
    store, owner, attempt = _merge_owner(manifest, tmp_path)
    binding = store.episode_isolation("project", "owner")
    store.reserve_episode_merge("project", "owner", attempt)
    attempt = attempt.model_copy(update={"phase": "verified", "source_commit": "source"})
    store.update_episode_merge_attempt(
        "project",
        "owner",
        expected_attempt_id=attempt.attempt_id,
        attempt=attempt,
        delivered_source_commit="source",
    )
    state = store.finish_episode_merge(
        "project",
        "owner",
        expected_attempt_id=attempt.attempt_id,
        attempt=attempt.model_copy(update={"phase": "done"}),
    )
    assert (state.status, state.merge_reservation, state.delivered_source_commit) == (
        "ready",
        None,
        "source",
    )
    assert store.episode_isolation("project", "owner") == binding
    with pytest.raises(ValueError) as error:
        store.update_episode_merge_attempt(
            "project", "owner", expected_attempt_id="other", attempt=attempt
        )
    assert error.value.args == ("episode_merge_reservation_changed",)


@pytest.mark.parametrize(
    "status,pauses",
    [("running", True), ("exited", False)],
)
def test_merge_job_gate_uses_binding_owner(manifest, tmp_path, status, pauses):
    from rcp.compute_jobs.models import ComputeJobRecord

    store, owner, attempt = _merge_owner(manifest, tmp_path)
    with store.connection() as connection:
        store._insert_episode(
            connection,
            owner.model_copy(update={"episode_id": "child", "control_node_id": "child-node"}),
        )
    store.create_compute_job(
        ComputeJobRecord(
            job_id="job",
            project_id="project",
            origin_operation_id="origin",
            episode_id="child",
            machine_id="backend",
            backend_id="local",
            backend_handle="handle",
            job_root="/tmp/job",
            cwd="/tmp",
            argv=["true"],
            log_path="/tmp/job/log",
            exit_path="/tmp/job/exit",
            status=status,
            created_at=store.now(),
        )
    )
    _assert_job_gate(store, attempt, ("compute_job", "job") if pauses else None)


@pytest.mark.parametrize(
    "status,worktree,condition,pauses",
    [
        ("active", True, None, True),
        ("completed", True, None, False),
        ("stopped", True, None, True),
        ("active", False, None, False),
        ("active", True, "graph", False),
    ],
)
def test_merge_job_gate_sees_scheduler_watchers(
    manifest, tmp_path, status, worktree, condition, pauses
):
    """Stop ends observation without proving the job finished, graph-only bindings and
    graph-condition watchers run no job, and a scheduler job is observed only by its watcher.
    """
    store, owner, attempt = _merge_owner(manifest, tmp_path)
    with store.connection() as connection:
        if worktree:
            connection.execute(
                "UPDATE episode_isolations SET binding_json = "
                "json_set(binding_json, '$.worktree', json('{}')) WHERE owner_episode_id = 'owner'"
            )
        now = store.now()
        connection.execute(
            "INSERT INTO graph_runs (operation_id, project_id, episode_id, kind, status, "
            "request_json, created_at, updated_at, status_message) "
            "VALUES ('watch-origin', 'project', 'owner', 'node_chat', 'succeeded', '{}', ?, ?, '')",
            (now, now),
        )
        connection.execute(
            "INSERT INTO watchers (watcher_id, agent_id, project_id, purpose, origin_turn_id, "
            "created_at, cancelled_at, cancelled_by) "
            "VALUES ('w', 'chat', 'project', 'Job', 'watch-origin', ?, ?, ?)",
            (now, *((now, "rcp") if status == "stopped" else (None, None))),
        )
        graph = condition is not None
        connection.execute(
            "INSERT INTO watcher_checks (check_id, watcher_id, machine_id, definition, "
            "check_command, log_path, cwd, graph_condition_json, graph_target_json, "
            "created_at, completed_at) VALUES ('w', 'w', 'backend', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "graph" if graph else "external",
                *((None, None, None) if graph else ("squeue", "/tmp/log", "/tmp")),
                '{"node_id": "n", "status_in": ["done"]}' if graph else None,
                '{"kind":"main","branch_id":null}' if graph else None,
                now,
                now if status == "completed" else None,
            ),
        )
    _assert_job_gate(store, attempt, ("watcher", "w") if pauses else None)


def _assert_job_gate(store, attempt, paused_job):
    """Unfinished jobs pause Merge until confirmed, then ride on the attempt."""
    from rcp.storage.conversation_worktrees import UnfinishedEpisodeJobs

    if paused_job is None:
        state = store.reserve_episode_merge("project", "owner", attempt)
        assert state.merge_attempt.unfinished_jobs == []
        return
    with pytest.raises(UnfinishedEpisodeJobs) as error:
        store.reserve_episode_merge("project", "owner", attempt)
    assert [(job.kind, job.id) for job in error.value.jobs] == [paused_job]
    assert store.episode_isolation_state("project", "owner").merge_reservation is None
    state = store.reserve_episode_merge("project", "owner", attempt, confirm_unfinished_jobs=True)
    assert state.merge_reservation == attempt.attempt_id
    assert [(job.kind, job.id) for job in state.merge_attempt.unfinished_jobs] == [paused_job]


def test_reservation_fences_graph_mutations_without_task(manifest, tmp_path):
    from rcp.api.graph_changes import active_merge
    from rcp.core.transition_models import GraphTargetRef

    store = _store(manifest, tmp_path)
    owner = _episode(store, "owner", mode="auto_research")
    store.create_episode_isolation(
        "project", EpisodeIsolation(owner_episode_id="owner", graph_branch_id="owner")
    )
    store.set_episode_isolation_status(
        "project", "owner", expected_status="creating", status="ready"
    )
    from rcp.core.models import EpisodeMergeAttempt

    store.reserve_episode_merge(
        "project",
        "owner",
        EpisodeMergeAttempt(attempt_id="merge", authorized_by=owner.authorized_by),
    )
    assert active_merge(store, "project", GraphTargetRef(kind="branch", branch_id="owner"))
    assert store.episode_tasks("owner") == []


def test_merge_waits_for_live_binding_turn(manifest, tmp_path):
    from rcp.core.models import EpisodeMergeAttempt

    from .helpers import start_experiment_episode

    store = _store(manifest, tmp_path)
    owner_id = str(uuid.uuid4())
    turn = start_experiment_episode(store, "turn", owner_id)
    store.create_episode_isolation("project", EpisodeIsolation(owner_episode_id=owner_id))
    store.set_episode_isolation_status(
        "project", owner_id, expected_status="creating", status="ready"
    )
    attempt = EpisodeMergeAttempt(attempt_id="merge-one", authorized_by=turn.authorized_by)
    with pytest.raises(ValueError) as error:
        store.reserve_episode_merge("project", owner_id, attempt)
    assert error.value.args == ("episode_binding_live_turns",)
    assert store.episode_isolation_state("project", owner_id).merge_reservation is None


def test_existing_merge_task_blocks_owner_reservation(manifest, tmp_path, monkeypatch):
    from rcp.core.models import EpisodeMergeAttempt

    from .test_branch_merge_api import _admit_held_merge_task, _create_branch_harness

    harness = _create_branch_harness(manifest, tmp_path, change="evidence")
    _admit_held_merge_task(harness, monkeypatch)
    owner_id = harness.episode.episode_id
    harness.store.create_episode_isolation(
        harness.project_id, EpisodeIsolation(owner_episode_id=owner_id, graph_branch_id=owner_id)
    )
    harness.store.set_episode_isolation_status(
        harness.project_id, owner_id, expected_status="creating", status="ready"
    )
    with pytest.raises(ValueError) as error:
        harness.store.reserve_episode_merge(
            harness.project_id,
            owner_id,
            EpisodeMergeAttempt(attempt_id="new", authorized_by=harness.episode.authorized_by),
        )
    assert error.value.args == ("episode_merge_reserved",)


def test_only_reserved_merge_task_can_be_admitted(manifest, tmp_path, monkeypatch):
    from rcp.core.models import EpisodeMergeAttempt
    from rcp.runs.branch_merge_admission import start_branch_merge

    from .test_branch_merge_api import _create_branch_harness, _resolved_branch_merge_request

    harness = _create_branch_harness(manifest, tmp_path, change="evidence")
    owner_id = harness.episode.episode_id
    harness.store.create_episode_isolation(
        harness.project_id, EpisodeIsolation(owner_episode_id=owner_id, graph_branch_id=owner_id)
    )
    harness.store.set_episode_isolation_status(
        harness.project_id, owner_id, expected_status="creating", status="ready"
    )
    attempt_id = str(uuid.uuid4())
    harness.store.reserve_episode_merge(
        harness.project_id,
        owner_id,
        EpisodeMergeAttempt(attempt_id=attempt_id, authorized_by=harness.episode.authorized_by),
    )
    tasks = harness.app.state.background_tasks
    monkeypatch.setattr(tasks, "_spawn_record", lambda record, _request, **kwargs: record)
    request = _resolved_branch_merge_request(harness.service, owner_id)
    with pytest.raises(ValueError) as error:
        start_branch_merge(
            tasks,
            harness.project_id,
            request,
            authorized_by=harness.episode.authorized_by,
            operation_id=str(uuid.uuid4()),
        )
    assert error.value.args == ("episode_merge_reservation_changed",)
    record = start_branch_merge(
        tasks,
        harness.project_id,
        request,
        authorized_by=harness.episode.authorized_by,
        operation_id=attempt_id,
    )
    assert record.operation_id == attempt_id
    scope = ProjectWriteScope.create(
        project_id=harness.project_id,
        machine_id="backend",
        capability="orchestrate",
        stage_root=str(tmp_path / "merge-stage"),
        workspace_root=str(tmp_path / "merge-stage" / "workspace"),
        repositories=[],
        protected_write_paths=[],
    )
    validate_episode_launch(harness.store, owner_id, scope, operation_id=attempt_id)
    with pytest.raises(ValueError) as error:
        validate_episode_launch(harness.store, owner_id, scope, operation_id="other")
    assert error.value.args == ("episode_merge_reserved",)
    from .test_branch_merge_api import _current_receipt

    harness.store.fail_agent_task(attempt_id, "process interrupted", status="interrupted")
    receipt = _current_receipt(harness, task_id=attempt_id)
    harness.store.reconcile_agentless_merge_task(attempt_id, receipt)
    assert harness.store.agent_task(attempt_id).status == "succeeded"
    with pytest.raises(ValueError) as error:
        harness.store.reconcile_agentless_merge_task("other", receipt)
    assert error.value.args == ("episode_merge_receipt_mismatch",)
