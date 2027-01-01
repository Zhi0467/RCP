"""S1 owns this dependency; this slice supplies only a test double."""

from __future__ import annotations

import importlib
import json
import uuid
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Annotated, get_args

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from rcp.api import dependencies
from rcp.storage import AppStore


class SyncDouble:
    def __init__(self):
        self.demands = []

    def note_demand(self, client_id: str, open_project_ids: set[str], activated: str | None):
        self.demands.append((client_id, open_project_ids, activated))

    def sync_health(self, project_id: str) -> dict:
        return {"last_completed_at": None, "status": "local", "error": None}


def _sync(request: Request) -> SyncDouble:
    return request.app.state.coordinator


if not hasattr(dependencies, "SyncCoordinatorDependency"):
    dependencies.SyncCoordinatorDependency = Annotated[SyncDouble, Depends(_sync)]
watermarks = importlib.import_module("rcp.api.resource_watermarks")


class ContentDouble:
    def __init__(self):
        self.calls = []
        self.generation = "published-1"
        self.projects: dict[str, str] = {}

    def content_generations(self, project_id: str, families: Iterable[str]) -> dict[str, str]:
        names = set(families)
        self.calls.append((project_id, names))
        return dict.fromkeys(names, self.projects.get(project_id, self.generation))

    def open(self, *args, **kwargs):
        pytest.fail("watermark opened a service")


@pytest.fixture(params=["personal", "team"])
def endpoint(tmp_path, monkeypatch, request):
    store = AppStore(tmp_path / "rcp.sqlite3", space_kind=request.param)
    owner = store.local_owner if request.param == "personal" else None
    member = owner.user_id if owner else str(uuid.uuid4())
    other_member = str(uuid.uuid4())
    project = str(uuid.uuid4())
    forbidden = str(uuid.uuid4())
    now = datetime.now(UTC)
    with store.connection() as connection:
        for user_id in (member, other_member):
            if owner is not None and user_id == owner.user_id:
                continue
            connection.execute(
                "INSERT INTO space_users(user_id, identity_kind, created_at, updated_at) VALUES(?, 'team_member', ?, ?)",
                (user_id, now.isoformat(), now.isoformat()),
            )
        for project_id in (project, forbidden):
            connection.execute(
                "INSERT INTO projects(project_id, locator, name, state_machine_id, state_path, added_at) VALUES(?, ?, 'test', 'backend', 'local', ?)",
                (project_id, project_id, now.isoformat()),
            )
        connection.execute(
            "INSERT INTO project_members(project_id, user_id, seated_at) VALUES(?, ?, ?)",
            (project, member, now.isoformat()),
        )
        connection.execute(
            "INSERT INTO project_aliases(alias_id, canonical_project_id) VALUES('alias', ?)",
            (project,),
        )
    catalog = ContentDouble()
    coordinator = SyncDouble()
    app = FastAPI()
    app.state.coordinator = coordinator
    app.dependency_overrides[get_args(dependencies.SyncCoordinatorDependency)[1].dependency] = _sync
    app.include_router(watermarks.router)
    app.dependency_overrides[dependencies.get_store] = lambda: store
    app.dependency_overrides[dependencies.get_catalog] = lambda: catalog
    app.dependency_overrides[dependencies.get_identity_access] = lambda: SimpleNamespace(
        acting_user=lambda request: SimpleNamespace(user_id=member)
    )
    monkeypatch.setattr(store, "now", lambda: now.isoformat())
    with TestClient(app) as client:
        yield SimpleNamespace(
            store=store,
            member=member,
            other_member=other_member,
            project=project,
            forbidden=forbidden,
            catalog=catalog,
            coordinator=coordinator,
            client=client,
            now=now,
        )
    store.close()


def beat(endpoint, resources=None, project=None):
    project = project or endpoint.project
    response = endpoint.client.post(
        "/api/resource-watermarks",
        json={
            "client_id": "test",
            "open": [
                {
                    "project_id": project,
                    "current_ref": "main",
                    "resources": resources or [{"name": "tasks.status"}],
                }
            ],
            "due": [project],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_authorization_aliases_revocation_and_demand(endpoint):
    ids = ["alias", endpoint.forbidden, "unknown"]
    response = endpoint.client.post(
        "/api/resource-watermarks",
        json={
            "client_id": "test",
            "open": [{"project_id": value, "resources": []} for value in ids],
            "due": ids,
            "activated": "alias",
        },
    ).json()
    assert [(item["requested_id"], item["project_id"]) for item in response["projects"]] == [
        ("alias", endpoint.project)
    ]
    assert response["unavailable"] == [endpoint.forbidden, "unknown"]
    assert endpoint.coordinator.demands[-1] == ("test", {endpoint.project}, endpoint.project)
    assert (
        beat(endpoint, project="alias")["projects"][0]["resources"]
        == beat(endpoint)["projects"][0]["resources"]
    )
    with endpoint.store.connection() as connection:
        connection.execute(
            "UPDATE space_users SET removal_started_at = ? WHERE user_id = ?",
            (endpoint.now.isoformat(), endpoint.member),
        )
    assert beat(endpoint)["unavailable"] == [endpoint.project]
    assert endpoint.coordinator.demands[-1] == ("test", set(), None)
    empty = endpoint.client.post(
        "/api/resource-watermarks", json={"client_id": "test", "open": [], "due": []}
    )
    assert empty.status_code == 200
    assert empty.json()["projects"] == []
    assert empty.json()["unavailable"] == []


def test_entity_and_member_counters_do_not_cross_scopes(endpoint):
    keys = [{"name": "task", "entity": "same-id"}, {"name": "chats"}]
    before = beat(endpoint, keys)["projects"]
    with endpoint.store.connection() as connection:
        connection.executemany(
            "INSERT INTO resource_versions(scope,resource,entity,generation) VALUES(?,?,?,1)",
            [
                (endpoint.forbidden, "task", "same-id"),
                (endpoint.project, "chats", f"member:{endpoint.other_member}"),
            ],
        )
    assert beat(endpoint, keys)["projects"] == before
    with endpoint.store.connection() as connection:
        connection.execute(
            "INSERT INTO resource_versions(scope,resource,entity,generation) VALUES(?, 'chats', ?, 1)",
            (endpoint.project, f"member:{endpoint.member}"),
        )
    after = beat(endpoint, keys)["projects"][0]["resources"]
    assert after[0] == before[0]["resources"][0]
    assert after[1]["version"] != before[0]["resources"][1]["version"]


def test_deadline_crossing_and_epoch_fence(endpoint, monkeypatch):
    families = [
        "tasks.status",
        "tasks.progress",
        "questions",
        "artifacts",
        "consolidation",
        "settings",
    ]
    deadline = endpoint.now + timedelta(seconds=2)
    with endpoint.store.connection() as connection:
        connection.executemany(
            "INSERT INTO resource_deadlines(scope,resource,entity,owner,deadline) VALUES(?, ?, '', 'test', ?)",
            [
                ("" if family == "settings" else endpoint.project, family, deadline.timestamp())
                for family in families
            ],
        )
    keys = [{"name": family} for family in families]
    before = beat(endpoint, keys)
    assert all(
        item["valid_until"] == deadline.isoformat() for item in before["projects"][0]["resources"]
    )
    monkeypatch.setattr(endpoint.store, "now", lambda: deadline.isoformat())
    after = beat(endpoint, keys)
    for previous, current in zip(
        before["projects"][0]["resources"], after["projects"][0]["resources"], strict=True
    ):
        assert previous["version"] != current["version"]
        assert current["valid_until"] is None
    with endpoint.store.connection() as connection:
        connection.execute("UPDATE resource_watermark_epoch SET epoch = ?", (uuid.uuid4().hex,))
    assert beat(endpoint)["epoch"] != after["epoch"]


def test_batched_heartbeat_is_four_reads_without_payload_work(endpoint, monkeypatch):
    queries = []
    connection_owner = endpoint.store.connection

    @contextmanager
    def traced():
        with connection_owner() as connection:
            connection.set_trace_callback(queries.append)
            yield connection

    monkeypatch.setattr(endpoint.store, "connection", traced)
    keys = [{"name": "task", "entity": f"task-{index}"} for index in range(250)]
    keys += [
        {"name": "graph", "ref": "main"},
        {"name": "graph", "ref": "branch:b"},
        {"name": "chat", "entity": "c"},
    ]
    beat(endpoint, keys)
    reads = [query for query in queries if query.lstrip().upper().startswith(("SELECT", "WITH"))]
    assert len(reads) == 4
    assert endpoint.catalog.calls == [
        (endpoint.project, {"graph:main", "graph:branch:b", "chat:c"})
    ]
    assert "resource_deadlines" in reads[2]
    with endpoint.store.connection() as connection:
        connection.executemany(
            "INSERT INTO resource_versions(scope,resource,entity,generation) VALUES(?, 'task', ?, 1)",
            [(endpoint.project, f"history-{index}") for index in range(1000)],
        )
        connection.executemany(
            "INSERT INTO resource_deadlines(scope,resource,entity,owner,deadline) VALUES(?, 'tasks.status', '', ?, ?)",
            [
                (endpoint.project, f"history-{index}", endpoint.now.timestamp() - index)
                for index in range(1000)
            ],
        )
    queries.clear()
    beat(endpoint, keys)
    assert (
        len([query for query in queries if query.lstrip().upper().startswith(("SELECT", "WITH"))])
        == 4
    )


def test_registered_route_uses_identity_and_published_content(manifest, tmp_path, monkeypatch):
    from tests.helpers import create_named_app, signed_in_client

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    coordinator = SyncDouble()
    app.dependency_overrides[get_args(dependencies.SyncCoordinatorDependency)[1].dependency] = (
        lambda: coordinator
    )
    content = ContentDouble()
    monkeypatch.setattr(
        app.state.services.catalog,
        "content_generations",
        content.content_generations,
        raising=False,
    )
    client = signed_in_client(app)
    project = app.state.default_project_id
    body = {
        "client_id": "test",
        "open": [
            {
                "project_id": project,
                "resources": [
                    {"name": "graph", "ref": "main"},
                    {"name": "terminals"},
                    {"name": "episodes"},
                ],
            }
        ],
        "due": [project],
    }
    response = client.post("/api/resource-watermarks", json=body)
    assert response.status_code == 200, response.text
    before = response.json()["projects"][0]["resources"]
    content.generation = "published-2"
    after = client.post("/api/resource-watermarks", json=body).json()["projects"][0]["resources"]
    assert all(old["version"] != new["version"] for old, new in zip(before, after, strict=True))
    assert coordinator.demands[-1] == ("test", {project}, None)
    assert TestClient(app).post("/api/resource-watermarks", json=body).status_code == 401


def test_artifact_expiry_invalidates_task_consumers(endpoint, monkeypatch):
    deadline = endpoint.now + timedelta(seconds=2)
    keys = [{"name": name} for name in ("artifacts", "tasks.status", "tasks.progress")]
    keys += [{"name": "task", "entity": "origin"}]
    with endpoint.store.connection() as connection:
        connection.execute(
            "INSERT INTO artifacts VALUES('artifact', ?, ?)",
            (
                endpoint.project,
                json.dumps({"origin_operation_id": "origin", "expires_at": deadline.isoformat()}),
            ),
        )
    before = beat(endpoint, keys)["projects"][0]["resources"]
    assert all(item["valid_until"] is not None for item in before)
    monkeypatch.setattr(
        endpoint.store, "now", lambda: (deadline + timedelta(seconds=1)).isoformat()
    )
    after = beat(endpoint, keys)["projects"][0]["resources"]
    assert all(old["version"] != new["version"] for old, new in zip(before, after, strict=True))
    with endpoint.store.connection() as connection:
        connection.execute(
            "UPDATE artifacts SET metadata=json_set(metadata, '$.kept_at', ?)",
            (endpoint.store.now(),),
        )
        assert not connection.execute(
            "SELECT 1 FROM resource_deadlines WHERE owner='artifacts:artifact'"
        ).fetchall()


def test_running_task_progress_moves_with_the_clock(endpoint, monkeypatch):
    from rcp.limits import TASK_PROGRESS_REFRESH_SECONDS

    keys = [{"name": "tasks.status"}, {"name": "tasks.progress"}]
    later = endpoint.now + timedelta(seconds=TASK_PROGRESS_REFRESH_SECONDS)

    def versions(at):
        monkeypatch.setattr(endpoint.store, "now", lambda: at.isoformat())
        return [item["version"] for item in beat(endpoint, keys)["projects"][0]["resources"]]

    assert versions(later) == versions(endpoint.now)
    with endpoint.store.connection() as connection:
        _insert_running_task(connection, endpoint.project, endpoint.now)
    running, running_later = versions(endpoint.now), versions(later)
    assert running_later[0] == running[0]
    assert running_later[1] != running[1]


def _insert_running_task(connection, project_id, at):
    connection.execute(
        "INSERT INTO graph_runs(operation_id, project_id, kind, status, request_json, "
        "created_at, updated_at, status_message) VALUES(?, ?, 'node_chat', 'running', '{}', ?, ?, '')",
        (str(uuid.uuid4()), project_id, at.isoformat(), at.isoformat()),
    )


def test_graph_token_moves_with_canonical_reachability(endpoint, monkeypatch):
    keys = [{"name": "graph", "ref": "main"}, {"name": "paper"}]
    healthy = beat(endpoint, keys)["projects"][0]["resources"]
    with monkeypatch.context() as patch:
        patch.setattr(
            endpoint.coordinator,
            "sync_health",
            lambda project_id: {"last_completed_at": None, "status": "error", "error": "offline"},
        )
        offline = beat(endpoint, keys)["projects"][0]["resources"]
    assert offline[0]["version"] != healthy[0]["version"]
    assert offline[1]["version"] == healthy[1]["version"]
    assert beat(endpoint, keys)["projects"][0]["resources"] == healthy


def test_agent_threads_watermark_accepts_web_body(endpoint, monkeypatch):
    body = {"client_id": "agent-threads", "open": [], "due": []}
    response = endpoint.client.post("/api/resource-watermarks", json=body)
    assert response.status_code == 200
    assert response.json()["agent_threads"] is None
    body["agent_threads"] = True
    response = endpoint.client.post("/api/resource-watermarks", json=body)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first["projects"] == [] and first["unavailable"] == []
    assert isinstance(first["agent_threads"]["version"], str)
    assert endpoint.client.post("/api/resource-watermarks", json=body).json() == first
    endpoint.store.ensure_agent_threads(endpoint.other_member, [], default_names=("Pip",))
    assert endpoint.client.post("/api/resource-watermarks", json=body).json() == first
    thread = endpoint.store.ensure_agent_threads(endpoint.member, [], default_names=("Pip",))[0]
    changed = endpoint.client.post("/api/resource-watermarks", json=body).json()
    assert changed["agent_threads"] != first["agent_threads"]
    endpoint.store.mark_chat_read(
        endpoint.store.space_id, thread.thread_id, endpoint.member, datetime.now(UTC)
    )
    read = endpoint.client.post("/api/resource-watermarks", json=body).json()["agent_threads"]
    assert read["version"] == changed["agent_threads"]["version"]
    assert read["reads"] != changed["agent_threads"]["reads"]
    changed["agent_threads"] = read
    monkeypatch.setattr(watermarks, "_PROCESS_EPOCH", "restarted")
    assert (
        endpoint.client.post("/api/resource-watermarks", json=body).json()["agent_threads"]
        != changed["agent_threads"]
    )


def test_agent_cards_follow_main_graphs_of_open_project_threads(endpoint, monkeypatch):
    body = {"client_id": "agent-cards", "open": [], "due": []}

    def heartbeat():
        response = endpoint.client.post("/api/resource-watermarks", json=body)
        assert response.status_code == 200, response.text
        return response.json()

    assert heartbeat()["agent_cards"] is None
    body["agent_cards"] = True
    body["agent_threads"] = True
    threadless = heartbeat()
    assert isinstance(threadless["agent_cards"]["version"], str)
    assert endpoint.catalog.calls == []

    store = endpoint.store
    opened = next(
        row
        for row in store.ensure_agent_threads(
            endpoint.member, [endpoint.project], default_names=("Pip",)
        )
        if row.kind == "project"
    )
    body["agent_cards"] = False
    heartbeat()
    assert endpoint.catalog.calls == []
    body["agent_cards"] = True
    first = heartbeat()
    assert first["agent_cards"] != threadless["agent_cards"]
    assert heartbeat() == first

    endpoint.catalog.projects[endpoint.project] = "published-2"
    committed = heartbeat()
    assert committed["agent_cards"] != first["agent_cards"]
    assert committed["agent_threads"] == first["agent_threads"]

    idle = str(uuid.uuid4())
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO projects(project_id, locator, name, state_machine_id, state_path, added_at) VALUES(?, ?, 'idle', 'backend', 'local', ?)",
            (idle, idle, endpoint.now.isoformat()),
        )
        connection.execute(
            "INSERT INTO project_members(project_id, user_id, seated_at) VALUES(?, ?, ?)",
            (idle, endpoint.member, endpoint.now.isoformat()),
        )
    store.ensure_agent_threads(endpoint.member, [endpoint.forbidden], default_names=("Pip",))
    store.ensure_agent_threads(endpoint.other_member, [idle], default_names=("Pip",))
    seated = heartbeat()
    endpoint.catalog.projects[idle] = "idle-moved"
    endpoint.catalog.projects[endpoint.forbidden] = "forbidden-moved"
    assert heartbeat()["agent_cards"] == seated["agent_cards"]

    from tests.helpers import as_branch_thread

    as_branch_thread(store, opened.thread_id)
    store.set_chat_archived(endpoint.project, opened.thread_id, endpoint.member, archived=True)
    archived = heartbeat()
    assert archived["agent_cards"] != seated["agent_cards"]
    endpoint.catalog.projects[endpoint.project] = "published-3"
    assert heartbeat()["agent_cards"] == archived["agent_cards"]
    store.set_chat_archived(endpoint.project, opened.thread_id, endpoint.member, archived=False)
    shown = heartbeat()
    endpoint.catalog.projects[endpoint.project] = "published-2"
    assert heartbeat()["agent_cards"] != shown["agent_cards"]
    shown = heartbeat()

    with store.connection() as connection:
        connection.execute(
            "UPDATE projects SET retired_at=? WHERE project_id=?",
            (endpoint.now.isoformat(), endpoint.project),
        )
    retired = heartbeat()
    assert retired["agent_cards"] != shown["agent_cards"]
    with store.connection() as connection:
        connection.execute(
            "UPDATE projects SET retired_at=NULL WHERE project_id=?", (endpoint.project,)
        )
    assert heartbeat()["agent_cards"] == shown["agent_cards"]

    store.close_agent_thread(opened.thread_id, reason="test")
    closed = heartbeat()
    assert closed["agent_cards"] != shown["agent_cards"]
    endpoint.catalog.projects[endpoint.project] = "published-4"
    assert heartbeat()["agent_cards"] == closed["agent_cards"]
    store.ensure_agent_threads(endpoint.member, [endpoint.project], default_names=("Pip",))
    reopened = heartbeat()
    endpoint.catalog.projects[endpoint.project] = "published-5"
    assert heartbeat()["agent_cards"] != reopened["agent_cards"]

    current = heartbeat()
    monkeypatch.setattr(watermarks, "_PROCESS_EPOCH", "restarted")
    assert heartbeat()["agent_cards"] != current["agent_cards"]


def test_agent_cards_follow_the_members_questions_and_watchers_not_private_work(endpoint):
    from tests.test_agent_threads_storage import _insert_watcher
    from tests.test_api_questions import _question
    from tests.test_storage import _task_record

    store = endpoint.store
    body = {"client_id": "agent-cards", "open": [], "due": [], "agent_cards": True}

    def version() -> str:
        response = endpoint.client.post("/api/resource-watermarks", json=body)
        assert response.status_code == 200, response.text
        return response.json()["agent_cards"]["version"]

    start = version()
    shared = _question(store, endpoint.project, owner_id="shared", key="shared")
    asked = version()
    assert asked != start
    _question(store, endpoint.forbidden, owner_id="shared", key="elsewhere")
    assert version() == asked
    store.set_chat_archived(endpoint.project, "shared", endpoint.member, archived=True)
    assert version() != asked
    store.set_chat_archived(endpoint.project, "shared", endpoint.member, archived=False)
    assert version() == asked

    with store.connection() as connection:
        connection.execute(
            "INSERT INTO project_members(project_id, user_id, seated_at) VALUES(?, ?, ?)",
            (endpoint.project, endpoint.other_member, endpoint.now.isoformat()),
        )
    other = next(
        thread
        for thread in store.ensure_agent_threads(
            endpoint.other_member, [endpoint.project], default_names=("Pip",)
        )
        if thread.kind == "project"
    )
    seated = version()
    _question(store, endpoint.project, owner_id=other.thread_id, key="private")
    store.create_agent_task(
        _task_record(
            store.now(),
            operation_id="private-turn",
            project_id=endpoint.project,
            kind="project_chat",
            request={"chat_id": other.thread_id},
        )
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status='succeeded', finished_at=? WHERE operation_id=?",
            (store.now(), "private-turn"),
        )
    assert version() == seated

    _insert_watcher(store, "watch", project_id=endpoint.project, chat_id="shared")
    watched = version()
    assert watched != seated
    with store.connection() as connection:
        connection.execute(
            "UPDATE questions SET state='dismissed' WHERE question_id=?", (shared.question_id,)
        )
    assert version() != watched


def test_local_main_commit_moves_agent_cards_not_agent_threads(manifest, tmp_path):
    from tests.helpers import append_fixture_patch, create_named_app, seed_patch, signed_in_client

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    project = app.state.default_project_id
    assert client.get(f"/api/projects/{project}").status_code == 200
    store = app.state.background_tasks.store
    store.ensure_agent_threads(store.local_owner.user_id, [project], default_names=("Pip",))
    body = {
        "client_id": "agent-cards",
        "open": [],
        "due": [],
        "agent_cards": True,
        "agent_threads": True,
    }
    before = client.post("/api/resource-watermarks", json=body).json()
    append_fixture_patch(app.state.service, seed_patch())
    after = client.post("/api/resource-watermarks", json=body).json()
    assert after["agent_cards"] != before["agent_cards"]
    assert after["agent_threads"] == before["agent_threads"]


def test_a_graph_read_after_its_token_moved_carries_that_commit(manifest, tmp_path):
    from tests.helpers import append_fixture_patch, create_named_app, seed_patch, signed_in_client

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    project = app.state.default_project_id
    body = {
        "client_id": "graph",
        "open": [{"project_id": project, "resources": [{"name": "graph", "ref": "main"}]}],
        "due": [project],
    }

    def token() -> str:
        answer = client.post("/api/resource-watermarks", json=body).json()
        return answer["projects"][0]["resources"][0]["version"]

    before = client.get(f"/api/projects/{project}").json()
    opened = token()
    append_fixture_patch(app.state.service, seed_patch())
    moved = token()
    assert moved != opened

    read = client.get(f"/api/projects/{project}").json()

    assert read["revision"] > before["revision"]
    assert read["graph"]["nodes"].keys() > before["graph"]["nodes"].keys()
    assert app.state.services.project_display_cache.rebuild_cached_snapshot(project)
    assert token() == moved


def test_a_commit_during_a_cache_rebuild_is_not_hidden_by_it(manifest, tmp_path, monkeypatch):
    from tests.helpers import append_fixture_patch, create_named_app, seed_patch, signed_in_client

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    project = app.state.default_project_id
    before = client.get(f"/api/projects/{project}").json()
    cache = app.state.services.project_display_cache
    reconcile = cache.reconcile_snapshot

    def commit_after_build(project_id: str):
        built = reconcile(project_id)
        append_fixture_patch(app.state.service, seed_patch())
        return built

    monkeypatch.setattr(cache, "reconcile_snapshot", commit_after_build)
    assert cache.rebuild_cached_snapshot(project)

    read = client.get(f"/api/projects/{project}").json()

    assert read["graph"]["nodes"].keys() > before["graph"]["nodes"].keys()


@pytest.mark.parametrize("kind", ["space", "project"])
@pytest.mark.parametrize("owner", ["member", "other_member", None])
@pytest.mark.parametrize(
    "table,change",
    [
        ("agent_threads", "closed_at='later'"),
        ("graph_runs", "status='succeeded',finished_at='later'"),
        ("chat_reads", "read_through='later'"),
        ("chat_display", "title='Renamed'"),
        ("chat_browser_preferences", "browser_requested=0"),
        ("agent_schedules", "state='cancelled'"),
        ("questions", "state='answered',answer='Yes'"),
        ("approval_cards", "running_since='later'"),
        ("agent_handoffs", "target_operation_id='delivered'"),
        ("agent_thread_queue", "operation_id='started'"),
        ("project_members", "seated_by='admin'"),
    ],
)
def test_agent_thread_versions_follow_only_the_owner(endpoint, kind, owner, table, change):
    store = endpoint.store
    members = [endpoint.member, endpoint.other_member]
    threads = {
        user: next(
            row
            for row in store.ensure_agent_threads(user, [endpoint.project], default_names=("Pip",))
            if row.kind == kind
        )
        for user in members
    }
    user = getattr(endpoint, owner) if owner else "unrelated"
    thread_id = threads[user].thread_id if owner else "ordinary-chat"
    scope = endpoint.project if kind == "project" else store.space_id
    now = store.now()
    rows = {
        "agent_threads": dict(
            thread_id="new-thread",
            user_id=user,
            kind=kind,
            project_id="new-project" if kind == "project" else None,
            created_at=now,
        ),
        "graph_runs": dict(
            operation_id="turn",
            project_id=scope,
            kind=f"{kind}_chat",
            status="running",
            request_json=json.dumps({"chat_id": thread_id}),
            created_at=now,
            updated_at=now,
            status_message="Running",
        ),
        "chat_reads": dict(project_id=scope, chat_id=thread_id, user_id=user, read_through=now),
        "chat_display": dict(project_id=scope, chat_id=thread_id, title="Pip"),
        "chat_browser_preferences": dict(project_id=scope, chat_id=thread_id, browser_requested=1),
        "agent_schedules": dict(
            schedule_id="schedule",
            thread_id=thread_id,
            created_operation_id="turn",
            idempotency_key="key",
            cron="0 9 * * *",
            timezone="UTC",
            note="Check",
            state="active",
            created_at=now,
        ),
        "questions": dict(
            question_id="question",
            project_id=scope,
            owner_kind="chat",
            owner_id=thread_id,
            key="key",
            origin_json="{}",
            argument_hash="hash",
            question="Proceed?",
            choices_json="[]",
            multiple=0,
            state="pending",
            created_at=now,
        ),
        "approval_cards": dict(
            question_id="question",
            action_json="{}",
            pinned_json="{}",
            pinned_sha256="hash",
            expires_at=now,
            request_id="request",
        ),
        "agent_handoffs": dict(
            handoff_id="handoff",
            source_thread_id="source",
            source_operation_id="turn",
            idempotency_key="key",
            target_thread_id=thread_id,
            message="Check",
            created_at=now,
        ),
        "agent_thread_queue": dict(
            queue_id="queued",
            thread_id=thread_id,
            user_id=user,
            idempotency_key="key",
            message="Next",
            request_sha256="sha",
            created_at=now,
        ),
        "project_members": dict(project_id="new-project", user_id=user, seated_at=now),
    }

    def insert(connection, name):
        row = rows[name]
        connection.execute(
            f"INSERT INTO {name} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
            tuple(row.values()),
        )

    def versions(resource="agent_thread_reads" if table == "chat_reads" else "agent_threads"):
        with store.connection() as connection:
            return dict(
                connection.execute(
                    "SELECT entity,generation FROM resource_versions WHERE scope='' AND resource=?",
                    (resource,),
                )
            )

    with store.connection() as connection:
        if table == "approval_cards":
            insert(connection, "questions")
        if table == "agent_threads" and kind == "space":
            connection.execute(
                "DELETE FROM agent_threads WHERE user_id=? AND kind='space'", (user,)
            )
        if table in {"chat_display", "chat_browser_preferences"}:
            connection.execute(f"DELETE FROM {table} WHERE chat_id=?", (thread_id,))
    row = rows[table]
    key = "chat_id" if "chat_id" in row else next(iter(row))
    threads_before = versions("agent_threads")
    for action in ("insert", "update", "noop", "delete"):
        before = versions()
        with store.connection() as connection:
            if action == "insert":
                insert(connection, table)
            elif action == "delete":
                connection.execute(f"DELETE FROM {table} WHERE {key}=?", (row[key],))
            else:
                connection.execute(f"UPDATE {table} SET {change} WHERE {key}=?", (row[key],))
        after = versions()
        for member in members:
            entity = f"member:{member}"
            assert (after.get(entity, 0) > before.get(entity, 0)) == (
                member == user and action != "noop"
            )
        assert "" not in after
        if owner is None and table not in {
            "agent_threads",
            "project_members",
            "agent_thread_queue",
        }:
            assert after == before
    if table == "chat_reads":
        assert versions("agent_threads") == threads_before
    if table == "chat_reads" and owner is not None:
        before = versions()
        rows[table]["user_id"] = next(member for member in members if member != user)
        with store.connection() as connection:
            insert(connection, table)
        assert versions() == before


@pytest.mark.parametrize("change", ["rename", "delete", "task_status"])
def test_space_chat_changes_only_invalidate_reads_with_space_names(endpoint, change):
    store = endpoint.store
    thread = store.ensure_agent_threads(endpoint.other_member, [], default_names=("Pip",))[0]
    keys = [
        {"name": "chats"},
        {"name": "graph", "ref": "main"},
        {"name": "refs"},
        {"name": "episodes"},
        {"name": "artifacts"},
        {"name": "bulletin"},
        {"name": "digest"},
        {"name": "tasks.status"},
        {"name": "task", "entity": "turn"},
    ]

    def versions():
        return {
            row["name"]: row["version"] for row in beat(endpoint, keys)["projects"][0]["resources"]
        }

    if change == "task_status":
        with store.connection() as connection:
            connection.execute(
                "INSERT INTO graph_runs(operation_id, project_id, kind, status, request_json, "
                "created_at, updated_at, status_message) VALUES('space-turn', ?, 'space_chat', 'running', ?, ?, ?, '')",
                (
                    store.space_id,
                    json.dumps({"chat_id": thread.thread_id}),
                    store.now(),
                    store.now(),
                ),
            )
    before = versions()
    if change == "rename":
        store.set_chat_title(store.space_id, thread.thread_id, endpoint.other_member, "Renamed")
    elif change == "delete":
        with store.connection() as connection:
            connection.execute(
                "DELETE FROM chat_display WHERE project_id=? AND chat_id=?",
                (store.space_id, thread.thread_id),
            )
    else:
        with store.connection() as connection:
            connection.execute(
                "UPDATE graph_runs SET status='succeeded' WHERE operation_id='space-turn'",
            )
    after = versions()
    assert {name for name in before if before[name] != after[name]} == {
        "bulletin",
        "digest",
        "tasks.status",
        "task",
    }


def test_old_read_triggers_stop_moving_the_thread_version(tmp_path):
    from rcp.storage.resource_versions import install_agent_thread_version

    path = tmp_path / "rcp.sqlite3"
    store = AppStore(path)
    user = store.local_owner.user_id
    thread = store.ensure_agent_threads(user, [], default_names=("Pip",))[0]
    with store.connection() as connection:
        for event in ("insert", "update", "delete"):
            connection.execute(f"DROP TRIGGER resource_chat_reads_agent_thread_reads_{event}")
        install_agent_thread_version(
            connection,
            "chat_reads",
            "SELECT t.user_id FROM agent_threads t WHERE t.thread_id=ROW.chat_id "
            "AND t.user_id=ROW.user_id",
        )
        connection.execute("DELETE FROM storage_schema_migrations WHERE migration_version = 113")
    store = AppStore(path)

    def generation(resource):
        with store.connection() as connection:
            row = connection.execute(
                "SELECT generation FROM resource_versions WHERE scope='' AND resource=? "
                "AND entity=?",
                (resource, f"member:{user}"),
            ).fetchone()
        return row[0] if row else 0

    threads, reads = generation("agent_threads"), generation("agent_thread_reads")
    store.mark_chat_read(store.space_id, thread.thread_id, user, datetime.now(UTC))
    assert (generation("agent_threads"), generation("agent_thread_reads")) == (threads, reads + 1)
