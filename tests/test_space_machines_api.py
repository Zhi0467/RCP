from __future__ import annotations

import json
import logging
import os
import pwd
import shlex
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from rcp.agents import ProviderReadiness
from rcp.browser import BrowserReadiness
from rcp.config import load_manifest
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.projects import fill_space_machines
from tests.helpers import create_named_app, signed_in_client
from tests.storage_helpers import downgrade_resource_watermarks
from tests.test_project_membership import _create_project, _team_app


@pytest.fixture(autouse=True)
def browser_probe(monkeypatch):
    monkeypatch.setattr("rcp.ssh_agent.confirm_key_evidence", lambda **kwargs: ())
    monkeypatch.setattr("rcp.ssh_agent.running_agent_socket", lambda: None)
    monkeypatch.setattr(
        "rcp.api.space_machines.readiness",
        lambda **kwargs: BrowserReadiness(status="not_installed"),
    )


@pytest.fixture
def app(manifest, tmp_path):
    return create_named_app(str(manifest.path), data_dir=tmp_path / "data")


def _store(app):
    return app.state.background_tasks.store


def _machine(client: TestClient, name: str) -> dict[str, object]:
    machines = client.get("/api/space/machines").json()["machines"]
    return next(machine for machine in machines if machine["name"] == name)


def _backend(client: TestClient) -> dict[str, object]:
    machines = client.get("/api/space/machines").json()["machines"]
    return next(machine for machine in machines if machine["machine_id"] == BACKEND_MACHINE_ID)


def test_listing_always_offers_the_backend_machine(app) -> None:
    client = signed_in_client(app)
    _store(app).delete_space_machine(BACKEND_MACHINE_ID)
    machines = client.get("/api/space/machines").json()["machines"]
    assert [machine["host"] for machine in machines].count("") == 1
    backend = next(machine for machine in machines if not machine["host"])
    declared = {entry["provider"]: entry["models"] for entry in backend["providers"]}
    assert declared["claude"]


def test_repository_machine_cannot_be_deleted(app, manifest) -> None:
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    laptop = _backend(client)
    assert laptop["host"] == "" and laptop["in_use"] is True
    assert laptop["projects"] == [{"project_id": project_id, "project_name": "test-paper"}]
    before = manifest.path.read_bytes()
    assert laptop["deletable"] is False
    assert client.delete(f"/api/space/machines/{laptop['machine_id']}").status_code == 409
    assert manifest.path.read_bytes() == before
    assert _backend(client) == laptop


def _attach_gpu(client: TestClient, app) -> dict[str, object]:
    machine = client.post(
        "/api/space/machines",
        json={"name": "GPU", "host": "worker@gpu.example", "os_account": "worker"},
    ).json()
    response = client.post(
        f"/api/projects/{app.state.default_project_id}/machines",
        json={"machine_id": machine["machine_id"]},
    )
    assert response.status_code == 200, response.text
    return machine


@pytest.mark.parametrize("fenced", [False, True])
def test_delete_detaches_a_listed_machine_without_repositories(
    app, manifest, monkeypatch, fenced
) -> None:
    client = signed_in_client(app)
    machine = _attach_gpu(client, app)
    listed = _machine(client, "GPU")
    assert listed["in_use"] is True and listed["deletable"] is True
    if fenced:

        def refuse(_project_id):
            raise ValueError("transfer in progress")

        monkeypatch.setattr(_store(app), "require_project_accepts_new_work", refuse)
        before = manifest.path.read_bytes()
        assert client.delete(f"/api/space/machines/{machine['machine_id']}").status_code == 409
        assert manifest.path.read_bytes() == before
        assert _store(app).space_machine(machine["machine_id"])
        return

    deleted = client.delete(f"/api/space/machines/{machine['machine_id']}")
    assert deleted.status_code == 200, deleted.text
    assert machine["machine_id"] not in load_manifest(manifest.path).machines
    assert all(card.machine_id != machine["machine_id"] for card in _store(app).space_machines())


@pytest.mark.parametrize("reachable", [True, False])
def test_delete_cleans_the_machine_logins_or_logs_what_it_left(
    app, monkeypatch, caplog, reachable
) -> None:
    from rcp.server_ops import provider_cleanup

    client = signed_in_client(app)
    machine = client.post(
        "/api/space/machines", json={"name": "GPU", "host": "worker@gpu.example"}
    ).json()
    store = _store(app)
    for _ in range(2):
        store.add_provider_login("codex", str(machine["machine_id"]), added_by="member")
    calls = []

    def ssh(arguments, **_kwargs):
        calls.append(arguments)
        return subprocess.CompletedProcess(arguments, 0 if reachable else 255)

    monkeypatch.setattr(provider_cleanup.subprocess, "run", ssh)
    with caplog.at_level(logging.WARNING, logger="rcp.api.space_machines"):
        response = client.delete(f"/api/space/machines/{machine['machine_id']}")

    assert response.json() == {"deleted": machine["machine_id"]}
    assert len(calls) == (2 if reachable else 1)
    leftovers = [
        record.args
        for record in caplog.records
        if record.name == "rcp.api.space_machines" and record.levelno == logging.WARNING
    ]
    assert leftovers == ([] if reachable else [(machine["machine_id"], 2)])


def test_delete_refuses_unreadable_projects_before_detaching(app, manifest, monkeypatch) -> None:
    client = signed_in_client(app)
    machine = _attach_gpu(client, app)
    store = _store(app)
    projects = store.projects()
    monkeypatch.setattr(
        store,
        "projects",
        lambda: [*projects, SimpleNamespace(locator=str(manifest.path.parent / "missing.toml"))],
    )
    before = manifest.path.read_bytes()
    assert _machine(client, "GPU")["deletable"] is False
    assert client.delete(f"/api/space/machines/{machine['machine_id']}").status_code == 409
    assert manifest.path.read_bytes() == before
    assert store.space_machine(machine["machine_id"])


def test_failed_detachment_keeps_card_and_surfaces_error(app, manifest, monkeypatch) -> None:
    from rcp.projects import ProjectDisplayCache

    client = signed_in_client(app)
    machine = _attach_gpu(client, app)

    def fail(self, project_id, machine_id):
        raise OSError("detachment failed")

    monkeypatch.setattr(ProjectDisplayCache, "remove_machine", fail)
    response = client.delete(f"/api/space/machines/{machine['machine_id']}")
    assert response.status_code == 422
    assert machine["machine_id"] in load_manifest(manifest.path).machines
    assert _store(app).space_machine(str(machine["machine_id"]))


def test_projects_naming_two_accounts_for_one_host_leave_its_card_with_none(app) -> None:
    store = _store(app)
    assert store.ensure_space_machines([("gpu.example", "alice", "gpu")]) == []
    assert store.ensure_space_machines([("gpu.example", "alice", "gpu")]) == []
    assert store.space_machine_for("gpu.example").os_account == "alice"
    assert store.ensure_space_machines([("gpu.example", "bob", "gpu")]) == ["gpu.example"]
    assert store.space_machine_for("gpu.example").os_account == ""
    assert store.ensure_space_machines([("gpu.example", "alice", "gpu")]) == []
    assert store.space_machine_for("gpu.example").os_account == ""


def test_a_new_machine_card_is_created_renamed_and_deleted(app) -> None:
    """The store holds one card per host even when a racing request skipped the check."""
    client = signed_in_client(app)
    body = {"name": "GPU", "host": "alice@gpu.example", "os_account": "alice"}
    created = client.post("/api/space/machines", json=body)
    assert created.status_code == 200, created.text
    machine = created.json()
    assert machine["in_use"] is False and machine["projects"] == []
    assert client.post("/api/space/machines", json=body).status_code == 409
    assert client.post("/api/space/machines", json={**body, "os_account": "bob"}).status_code == 409
    assert client.post("/api/space/machines", json={**body, "host": ""}).status_code == 409
    assert (
        client.post("/api/space/machines", json={**body, "host": "-oProxyCommand=sh"}).status_code
        == 422
    )
    with pytest.raises(ValueError):
        _store(app).create_space_machine(name="Other", host=body["host"], os_account="bob")

    path = f"/api/space/machines/{machine['machine_id']}"
    renamed = client.patch(path, json={"name": "Big GPU"})
    assert renamed.json()["name"] == "Big GPU"
    assert client.delete(path).status_code == 200
    assert client.delete(path).status_code == 404


def test_editing_a_card_route_checks_only_the_login(app, monkeypatch) -> None:
    from rcp.machine_login import MachineLoginFailure

    client = signed_in_client(app)
    store = _store(app)
    card = store.create_space_machine(name="GPU", host="gpu.example", os_account="alice")
    store.create_space_machine(name="Other", host="other.example", os_account="")
    path = f"/api/space/machines/{card.machine_id}"
    invalidated: list[str] = []
    monkeypatch.setattr(
        "rcp.api.space_machines.invalidate_machine",
        lambda _store, machine_id, **_kwargs: invalidated.append(machine_id),
    )

    def unknown_key(host):
        raise MachineLoginFailure("host_key_unknown", "SHA256:abc")

    monkeypatch.setattr("rcp.api.space_machines.login_account", unknown_key)
    refused = client.patch(path, json={"host": "new.example"})
    assert refused.status_code == 422
    assert refused.json()["detail"] == {
        "code": "host_key_unknown",
        "message": "host_key_unknown",
        "fingerprint": "SHA256:abc",
    }
    assert store.space_machine(card.machine_id).host == "gpu.example"
    assert client.patch(path, json={"name": "Big GPU"}).status_code == 200
    assert invalidated == []

    logins: list[str] = []
    monkeypatch.setattr(
        "rcp.api.space_machines.login_account", lambda host: logins.append(host) or "carol"
    )
    mismatched = client.patch(path, json={"host": "new.example", "os_account": "bob"})
    assert mismatched.status_code == 422
    assert mismatched.json()["detail"]["code"] == "account_mismatch"
    from rcp.api import space_machines

    terminals = app.state.services.terminals
    terminals._opening_machines[card.machine_id] += 1
    held = client.patch(path, json={"host": "new.example", "os_account": "carol"})
    assert held.status_code == 409
    assert held.json()["detail"]["code"] == "machine_has_terminals"
    kept = client.delete(path)
    assert kept.status_code == 409
    assert kept.json()["detail"]["code"] == "machine_has_terminals"
    del terminals._opening_machines[card.machine_id]
    space_machines._REACH[(str(store.path), card.machine_id)] = [{"from": "Old", "probe": {}}]
    moved = client.patch(path, json={"host": "new.example", "os_account": "carol"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["reach"] == []
    assert (moved.json()["host"], moved.json()["os_account"]) == ("new.example", "carol")
    assert logins == ["new.example"] * 3 and invalidated == [card.machine_id]
    assert client.patch(path, json={"host": "other.example"}).status_code == 409
    assert store.space_machine(card.machine_id).host == "new.example"
    assert client.patch(path, json={"host": ""}).status_code == 422

    backend = _backend(client)
    backend_path = f"/api/space/machines/{backend['machine_id']}"
    assert client.patch(backend_path, json={"host": "elsewhere.example"}).status_code == 422
    assert store.backend_space_machine().host == ""
    assert backend["deletable"] is False
    assert client.delete(backend_path).status_code != 200


def test_a_card_with_running_work_keeps_its_route_and_stays(app, monkeypatch) -> None:
    from rcp.storage import AgentTaskRecord
    from tests.test_auto_research_children_storage import _identity, _project

    client = signed_in_client(app)
    store = _store(app)
    card = store.create_space_machine(name="GPU", host="gpu.example", os_account="alice")
    path = f"/api/space/machines/{card.machine_id}"
    monkeypatch.setattr("rcp.api.space_machines.login_account", lambda _host: "alice")
    _project(store)
    task = store.create_agent_task(
        AgentTaskRecord(
            operation_id=str(uuid.uuid4()),
            project_id="project",
            kind="project_chat",
            status="queued",
            request={"chat_id": "chat", "message": "go", "run_on": card.machine_id},
            created_at=store.now(),
            updated_at=store.now(),
            status_message="",
            authorized_by=_identity(store),
        )
    )

    moved = client.patch(path, json={"host": "new.example"})
    assert moved.status_code == 409
    assert moved.json()["detail"]["code"] == "machine_has_work"
    assert client.delete(path).status_code == 409
    assert client.patch(path, json={"name": "Big GPU"}).status_code == 200
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status='succeeded' WHERE operation_id=?", (task.operation_id,)
        )
    assert client.patch(path, json={"host": "new.example"}).status_code == 200
    assert client.delete(path).status_code == 200


def test_a_card_a_pending_legacy_project_names_keeps_its_route(app, tmp_path, monkeypatch) -> None:
    from rcp.storage import ProjectRecord

    client = signed_in_client(app)
    store = _store(app)
    card = store.create_space_machine(name="GPU", host="gpu.example", os_account="alice")
    monkeypatch.setattr("rcp.api.space_machines.login_account", lambda _host: "alice")
    manifest = tmp_path / "legacy" / ".research" / "manifest.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        'name = "legacy"\n\n[[machines]]\nalias = "gpu"\nhost = "gpu.example"\n\n'
        '[[repositories]]\nalias = "code"\nmachine = "gpu"\npath = "/srv/code"\n\n'
        '[project]\ntruth_scope = ["code"]\n\n[state]\nrepository = "code"\n',
        encoding="utf-8",
    )
    store.upsert_project(
        ProjectRecord(
            project_id="legacy",
            locator=str(manifest),
            name="legacy",
            state_machine_id=card.machine_id,
            state_path="/srv/code/.research",
            added_at=store.now(),
        )
    )
    with store.connection() as connection:
        connection.execute("UPDATE projects SET machine_ids_pending = 1 WHERE project_id='legacy'")
    path = f"/api/space/machines/{card.machine_id}"

    refused = client.patch(path, json={"host": "new.example"})
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "machine_upgrade_pending"
    with store.connection() as connection:
        connection.execute("UPDATE projects SET machine_ids_pending = 0 WHERE project_id='legacy'")
    assert client.patch(path, json={"host": "new.example"}).status_code == 200


def test_machine_autocompact_round_trip_and_refusal(app) -> None:
    client = signed_in_client(app)
    machine = _backend(client)
    assert {option["provider"] for option in machine["autocompact_providers"]} == {
        "claude",
        "codex",
        "agy",
    }
    url = f"/api/space/machines/{machine['machine_id']}"
    saved = {"claude": "300000", "codex": "200000", "agy": "30000"}
    response = client.patch(
        url,
        json={"provider_autocompact": {"claude": " 300000 ", "codex": "200000", "agy": "030000"}},
    )
    assert response.json()["provider_autocompact"] == saved
    assert client.patch(url, json={"name": "Renamed"}).json()["provider_autocompact"] == saved
    for refused in (
        {"claude": "99999"},
        {"claude": "1e6"},
        {"codex": "auto"},
        {"codex": "0"},
        {"agy": "29999"},
        {"agy": "80%"},
        {"opencode": "100000"},
        {"unknown": "100000"},
    ):
        assert client.patch(url, json={"provider_autocompact": refused}).status_code == 422
    assert _store(app).space_machine(str(machine["machine_id"])).provider_autocompact == saved
    merged = client.patch(url, json={"provider_autocompact": {"claude": "AUTO"}})
    assert merged.json()["provider_autocompact"] == {**saved, "claude": "auto"}
    cleared = client.patch(url, json={"provider_autocompact": {"codex": ""}})
    assert cleared.json()["provider_autocompact"] == {"claude": "auto", "agy": "30000"}


def test_machine_shell_timeout_round_trip_and_refusal(app) -> None:
    client = signed_in_client(app)
    machine = _backend(client)
    assert {
        option["provider"]: option["default_minutes"]
        for option in machine["shell_timeout_providers"]
    } == {"claude": 2, "codex": 2, "opencode": 2}
    url = f"/api/space/machines/{machine['machine_id']}"
    saved = {"claude": "30", "codex": "120", "opencode": "2"}
    response = client.patch(
        url, json={"provider_shell_timeout": {"claude": " 030 ", "codex": "120", "opencode": "2"}}
    )
    assert response.status_code == 200, response.text
    assert response.json()["provider_shell_timeout"] == saved
    assert client.patch(url, json={"name": "Renamed"}).json()["provider_shell_timeout"] == saved
    for refused in (
        {"claude": "1"},
        {"codex": "121"},
        {"opencode": "2.5"},
        {"claude": "auto"},
        {"agy": "30"},
        {"unknown": "30"},
        {"unknown": ""},
    ):
        assert client.patch(url, json={"provider_shell_timeout": refused}).status_code == 422
    assert _store(app).space_machine(str(machine["machine_id"])).provider_shell_timeout == saved
    merged = client.patch(url, json={"provider_shell_timeout": {"claude": "60"}})
    assert merged.json()["provider_shell_timeout"] == {**saved, "claude": "60"}
    cleared = client.patch(url, json={"provider_shell_timeout": {"codex": ""}})
    assert cleared.json()["provider_shell_timeout"] == {"claude": "60", "opencode": "2"}


def test_local_writable_paths_must_be_folders_outside_rcp_storage(app, manifest, tmp_path) -> None:
    client = signed_in_client(app)
    shared = tmp_path / "shared"
    shared.mkdir()
    path = f"/api/space/machines/{_backend(client)['machine_id']}"

    saved = client.patch(path, json={"writable_paths": [f"{shared}/", str(shared), str(tmp_path)]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["writable_paths"] == sorted([str(shared), str(tmp_path)])

    inside_data = tmp_path / "data" / "inside"
    inside_data.mkdir()
    research = Path(load_manifest(manifest.path).repositories[0].path) / ".research"
    research.mkdir(exist_ok=True)
    (tmp_path / "cache:v1").mkdir()
    (tmp_path / "cache").symlink_to(tmp_path / "cache:v1")
    for refused in (
        tmp_path / "missing",
        inside_data,
        research,
        Path("relative"),
        tmp_path / "cache",
    ):
        assert client.patch(path, json={"writable_paths": [str(refused)]}).status_code == 422
    assert _backend(client)["writable_paths"] == sorted([str(shared), str(tmp_path)])

    stage = Path("/tmp") / f"rcp-run.test-{uuid.uuid4().hex[:8]}"
    stage.mkdir(mode=0o700)
    try:
        assert client.patch(path, json={"writable_paths": [str(stage)]}).status_code == 422
        listing = client.post(
            f"{path}/directories", json={"path": "/tmp", "filter": stage.name}
        ).json()
        locked = {entry["name"]: entry["protected"] for entry in listing["entries"]}
        assert locked[stage.name] is True
    finally:
        stage.rmdir()


def test_remote_writable_paths_are_checked_over_ssh_against_the_remote_home(
    app, monkeypatch
) -> None:
    client = signed_in_client(app)
    machine = client.post(
        "/api/space/machines",
        json={"name": "GPU", "host": "alice@gpu.example", "os_account": "alice"},
    ).json()
    requests: list[dict[str, object]] = []

    def runner(command, **_kwargs):
        request = json.loads(shlex.split(command[-1])[-1])
        requests.append(request)
        resolved = {path: path for path in request["paths"]}
        output = {"home": "/home/alice", "resolved": resolved}
        return subprocess.CompletedProcess(command, 0, json.dumps(output), "")

    monkeypatch.setattr("rcp.setup.subprocess.run", runner)
    path = f"/api/space/machines/{machine['machine_id']}"
    saved = client.patch(path, json={"writable_paths": ["/data/shared/huggingface"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["writable_paths"] == ["/data/shared/huggingface"]
    assert requests[0]["mode"] == "check"

    refused = client.patch(path, json={"writable_paths": ["/home/alice/.rcp/stages"]})
    assert refused.status_code == 422


def test_directories_filter_before_paging_and_lock_rcp_storage(app, tmp_path, monkeypatch) -> None:
    client = signed_in_client(app)
    browse = tmp_path / "browse"
    for name in ("alpha", "Beta", "gamma"):
        (browse / name).mkdir(parents=True)
    for index in range(5):
        (browse / f"alpha-file-{index}").write_text("", encoding="utf-8")
    monkeypatch.setattr("rcp.setup.MACHINE_DIRECTORY_PAGE_SIZE", 2)
    path = f"/api/space/machines/{_backend(client)['machine_id']}/directories"

    first = client.post(path, json={"path": str(browse)}).json()
    assert [entry["name"] for entry in first["entries"]] == ["alpha", "Beta"]
    assert (first["total"], first["next_offset"]) == (3, 2)
    second = client.post(path, json={"path": str(browse), "offset": 2}).json()
    assert [entry["name"] for entry in second["entries"]] == ["gamma"]
    assert second["next_offset"] is None
    filtered = client.post(path, json={"path": str(browse), "filter": "ALP"}).json()
    assert [entry["name"] for entry in filtered["entries"]] == ["alpha"]
    assert filtered["parent"] == str(tmp_path)

    monkeypatch.setattr("rcp.setup.MACHINE_DIRECTORY_PAGE_SIZE", 200)
    (tmp_path / "data-link").symlink_to(tmp_path / "data")
    (tmp_path / "browse-link").symlink_to(browse)
    top = client.post(path, json={"path": str(tmp_path)}).json()
    protected = {entry["name"]: entry["protected"] for entry in top["entries"]}
    assert protected["data"] is True and protected["browse"] is False
    assert protected["data-link"] is True and protected["browse-link"] is False
    assert client.post(path, json={"path": str(tmp_path / "missing")}).status_code == 422


def test_adding_a_space_machine_to_a_project_appends_it_to_the_manifest(app, manifest) -> None:
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    machine = client.post(
        "/api/space/machines",
        json={"name": "GPU", "host": "alice@gpu.example", "os_account": "alice"},
    ).json()
    path = f"/api/projects/{project_id}/machines"

    added = client.post(path, json={"machine_id": machine["machine_id"]})
    assert added.status_code == 200, added.text
    assert load_manifest(manifest.path).machines == [BACKEND_MACHINE_ID, machine["machine_id"]]
    assert {repository.machine for repository in load_manifest(manifest.path).repositories} == {
        BACKEND_MACHINE_ID
    }
    assert _machine(client, "GPU")["projects"] == [
        {"project_id": project_id, "project_name": "test-paper"}
    ]

    assert client.post(path, json={"machine_id": machine["machine_id"]}).status_code == 422
    assert client.post(path, json={"machine_id": BACKEND_MACHINE_ID}).status_code == 422
    assert client.post(path, json={"machine_id": "missing"}).status_code == 404


def test_team_machines_name_only_the_viewers_projects_and_fill_the_account(
    tmp_path, monkeypatch
) -> None:
    _app, client, _store, people, acting = _team_app(tmp_path)
    project_id = _create_project(client, tmp_path / "repo", seat_member=people[0].user_id)
    (machine,) = client.get("/api/space/machines").json()["machines"]
    assert [project["project_id"] for project in machine["projects"]] == [project_id]

    acting[0] = people[1].user_id
    (hidden,) = client.get("/api/space/machines").json()["machines"]
    assert hidden["projects"] == [] and hidden["in_use"] is True

    from rcp.machine_login import MachineLoginFailure

    def unknown_key(host):
        raise MachineLoginFailure("host_key_unknown", "SHA256:abc")

    monkeypatch.setattr("rcp.api.space_machines.login_account", unknown_key)
    body = {"name": "GPU", "host": "gpu.example"}
    refused = client.post("/api/space/machines", json=body)
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "host_key_unknown"
    assert refused.json()["detail"]["fingerprint"] == "SHA256:abc"
    monkeypatch.setattr("rcp.api.space_machines.login_account", lambda host: "bob")
    created = client.post("/api/space/machines", json=body)
    assert created.status_code == 200 and created.json()["os_account"] == "bob"
    monkeypatch.setattr("rcp.api.space_machines.login_account", lambda host: "carol")
    moved = client.patch(
        f"/api/space/machines/{created.json()['machine_id']}",
        json={"host": "gpu2.example", "os_account": ""},
    )
    assert moved.status_code == 200, moved.text
    assert (moved.json()["host"], moved.json()["os_account"]) == ("gpu2.example", "carol")
    monkeypatch.setattr("rcp.api.space_machines.login_account", lambda host: "bob")
    created = client.patch(
        f"/api/space/machines/{created.json()['machine_id']}", json={"host": "gpu.example"}
    )

    monkeypatch.setattr(
        "rcp.api.space_machines.readiness",
        lambda **kwargs: BrowserReadiness(
            status="system_libraries_missing", apt_command="apt-get install -y libnss3"
        ),
    )
    shown = client.get(f"/api/space/machines/{created.json()['machine_id']}/browser").json()
    service = pwd.getpwuid(os.getuid()).pw_name
    assert shlex.split(shown["apt_command"]) == [
        *("sudo", "-u", service, "-H", "ssh", "-t", "gpu.example"),
        "sudo apt-get install -y libnss3",
    ]


def test_a_project_machine_finds_its_card_by_host(app) -> None:
    store = _store(app)
    card = store.create_space_machine(name="GPU", host="gpu.example", os_account="alice")
    store.ensure_space_machines([("gpu.example", "", "gpu")])

    assert [machine.machine_id for machine in store.space_machines() if machine.host] == [
        card.machine_id
    ]
    assert store.space_machine_for("gpu.example") == card


def test_the_picker_locks_repository_state(app, manifest, tmp_path) -> None:
    client = signed_in_client(app)
    repository = Path(load_manifest(manifest.path).repositories[0].path)
    path = f"/api/space/machines/{_backend(client)['machine_id']}/directories"

    entries = client.post(path, json={"path": str(repository)}).json()["entries"]

    assert {entry["name"]: entry["protected"] for entry in entries}[".research"] is True

    research = repository / ".research"
    elsewhere = tmp_path / "state-home"
    elsewhere.mkdir()
    shutil.move(research, elsewhere / "state")
    research.symlink_to(elsewhere / "state")
    (elsewhere / "ordinary").mkdir()
    entries = client.post(path, json={"path": str(elsewhere)}).json()["entries"]
    locked = {entry["name"]: entry["protected"] for entry in entries}
    assert locked == {"state": True, "ordinary": False}


def test_browser_readiness_and_explicit_install(app, monkeypatch, tmp_path) -> None:
    calls = []

    def install(**kwargs):
        calls.append(kwargs)
        return BrowserReadiness(status="ready")

    monkeypatch.setattr("rcp.api.space_machines.install_browser", install)
    client = signed_in_client(app)
    machine = _backend(client)
    assert "browser" not in machine
    browser = client.get(f"/api/space/machines/{machine['machine_id']}/browser")
    assert browser.json()["status"] == "not_installed"
    assert calls == []
    response = client.post(f"/api/space/machines/{machine['machine_id']}/browser/install", json={})
    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert len(calls) == 1
    assert calls[0]["host"] == machine["host"]
    assert calls[0]["os_account"] == machine["os_account"]
    assert calls[0]["data_dir"] == tmp_path / "data"
    assert client.post("/api/space/machines/absent/browser/install", json={}).status_code == 404
    assert len(calls) == 1
    monkeypatch.setattr("rcp.api.space_machines.enable_linger", install)
    assert (
        client.post(f"/api/space/machines/{machine['machine_id']}/linger", json={}).status_code
        == 200
    )
    assert calls[1] == calls[0]


@pytest.fixture
def hidden_policy(monkeypatch):
    """Isolate the Settings contract while the policy slice is developed separately."""
    from pydantic import TypeAdapter

    from rcp.core.models import HiddenReadPath

    calls = []

    class Rejected(ValueError):
        code = "protected_overlap"

    def validate(folders, *, protected_roots):
        calls.append((folders, protected_roots))
        result = sorted(set(TypeAdapter(list[HiddenReadPath]).validate_python(folders)))
        for path in result:
            candidate = Path(path)
            for root in protected_roots:
                protected = Path(root)
                if candidate.is_relative_to(protected) or protected.is_relative_to(candidate):
                    raise Rejected("Folder overlaps a required path.")
        return result

    from rcp.agents.hidden_read import SYSTEM_RUNTIME_ROOTS

    module = ModuleType("rcp.agents.hidden_read")
    module.validate_machine_hidden_folders = validate
    module.SYSTEM_RUNTIME_ROOTS = SYSTEM_RUNTIME_ROOTS
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return calls


def test_machine_hidden_folders_round_trip_and_atomic_refusal(
    app, manifest, tmp_path, hidden_policy, monkeypatch
) -> None:
    from rcp.projects import ProjectCatalog

    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(
        ProjectCatalog,
        "provider_targets",
        lambda self: [("claude", BACKEND_MACHINE_ID, str(agents / "claude"))],
    )
    client = signed_in_client(app)
    machine = _backend(client)
    machine_id = machine["machine_id"]
    url = f"/api/space/machines/{machine_id}"
    secret = tmp_path / "private"
    secret.mkdir()
    saved = client.patch(url, json={"hidden_folders": [str(secret), str(secret)]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["hidden_folders"] == [str(secret.resolve())]
    assert _store(app).space_machine(machine_id).hidden_folders == [str(secret.resolve())]
    assert client.patch(url, json={"name": "Renamed"}).json()["hidden_folders"] == [
        str(secret.resolve())
    ]

    checkout = Path(load_manifest(manifest.path).repositories[0].path)
    for folder in (checkout, checkout / ".research", checkout.parent, agents):
        refused = client.patch(url, json={"name": "Not saved", "hidden_folders": [str(folder)]})
        assert refused.status_code == 422
        assert refused.json()["detail"]["code"] == "protected_overlap"
        assert _store(app).space_machine(machine_id).name == "Renamed"
        assert _store(app).space_machine(machine_id).hidden_folders == [str(secret.resolve())]
    assert client.patch(url, json={"hidden_folders": []}).json()["hidden_folders"] == []


@pytest.mark.parametrize("remote", [False, True])
def test_machine_hidden_folders_validate_host_resolved_symlinks(
    app, monkeypatch, hidden_policy, remote
) -> None:
    client = signed_in_client(app)
    if remote:
        machine = client.post(
            "/api/space/machines",
            json={
                "name": "GPU",
                "host": "worker@gpu.example",
                "os_account": "worker",
            },
        ).json()
    else:
        machine = _backend(client)
    calls = []

    def check(host, request, *, os_account):
        calls.append((host, os_account))
        if "protect" in request:
            return {"protected_targets": request["protect"]}
        return {
            "home": "/home/worker",
            "resolved": {
                path: ("/home/worker/.rcp/stages" if path == "/private-link" else path)
                for path in request["paths"]
            },
        }

    monkeypatch.setattr("rcp.api.space_machines.run_machine_directory_request", check)
    response = client.patch(
        f"/api/space/machines/{machine['machine_id']}", json={"hidden_folders": ["/private-link"]}
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "protected_overlap"
    assert calls and all(host == machine["host"] for host, _ in calls)
    assert _store(app).space_machine(machine["machine_id"]).hidden_folders == []


def test_team_member_can_edit_machine_hidden_folders(tmp_path, hidden_policy) -> None:
    _app, client, store, people, acting = _team_app(tmp_path)
    _create_project(client, tmp_path / "repo", seat_member=people[0].user_id)
    machine = client.get("/api/space/machines").json()["machines"][0]
    secret = tmp_path / "member-secret"
    secret.mkdir()
    acting[0] = people[1].user_id
    response = client.patch(
        f"/api/space/machines/{machine['machine_id']}", json={"hidden_folders": [str(secret)]}
    )
    assert response.status_code == 200, response.text
    assert store.space_machine(machine["machine_id"]).hidden_folders == [str(secret.resolve())]


def test_machine_card_column_upgrades_preserve_existing_card(app) -> None:
    from rcp.storage import AppStore

    store = _store(app)
    machine = store.space_machines()[0]
    store.update_space_machine(machine.machine_id, writable_paths=["/shared"])
    with store.connection() as connection:
        downgrade_resource_watermarks(connection)
        connection.execute("ALTER TABLE space_machines DROP COLUMN hidden_folders_json")
        connection.execute("ALTER TABLE space_machines DROP COLUMN provider_autocompact_json")
        connection.execute("ALTER TABLE space_machines DROP COLUMN provider_shell_timeout_json")
        for column in (
            "job_manager",
            "jobs_root",
            "access_hint",
            "provider_paths_json",
            "legacy_settings_pending",
        ):
            connection.execute(f"ALTER TABLE space_machines DROP COLUMN {column}")
        connection.execute(
            "DELETE FROM storage_schema_migrations WHERE migration_name IN (?, ?, ?, ?)",
            (
                "machine_hidden_folders_v1",
                "machine_provider_autocompact_v1",
                "machine_provider_shell_timeout_v1",
                "machine_settings_v1",
            ),
        )
    upgraded = AppStore(store.path)
    card = upgraded.space_machine(machine.machine_id)
    assert card.writable_paths == ["/shared"]
    assert card.hidden_folders == []
    assert card.provider_autocompact == {}
    assert card.provider_shell_timeout == {}
    assert card.job_manager is None
    assert card.legacy_settings_pending
    upgraded.update_space_machine(
        machine.machine_id,
        hidden_folders=["/private"],
        provider_autocompact={"claude": "auto"},
        provider_shell_timeout={"claude": "30"},
    )
    upgraded = AppStore(store.path)
    assert upgraded.space_machine(machine.machine_id).hidden_folders == ["/private"]
    assert upgraded.space_machine(machine.machine_id).provider_autocompact == {"claude": "auto"}
    assert upgraded.space_machine(machine.machine_id).provider_shell_timeout == {"claude": "30"}


@pytest.mark.parametrize("host", ["", "remote.example"])
@pytest.mark.parametrize("ready", [False, True])
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_settings_projects_defaults_and_only_local_readiness(
    app, monkeypatch, host, ready, platform
):
    from rcp.core.models import HiddenReadStatus

    monkeypatch.setattr("rcp.server_ops.doctor.sys.platform", platform)
    status = HiddenReadStatus(
        status="enforced" if ready else "unhidden",
        reasons=() if ready else ("wrapper_unavailable",),
    )
    calls = []

    def probe():
        calls.append(True)
        return status

    monkeypatch.setattr("rcp.api.space_machines.cached_hidden_read_readiness", probe)
    machine = next((card for card in _store(app).space_machines() if card.host == host), None)
    if machine is None:
        machine = _store(app).create_space_machine(
            name="Projection", host=host, os_account="worker"
        )
    _store(app).update_space_machine(machine.machine_id, hidden_folders=["/private-secret"])
    record = _machine(signed_in_client(app), machine.name)
    projection = record["hidden_read"]
    assert projection["user_folders"] == record["hidden_folders"] == ["/private-secret"]
    assert "~/.config/rcp/claude-setup-token" not in projection["default_paths"]
    assert "effective_scope" not in projection
    reasons = set(status.reasons)
    if platform == "darwin":
        reasons.add("browser_unwrapped_macos")
    expected = HiddenReadStatus(
        status="unhidden" if reasons else "enforced", reasons=tuple(sorted(reasons))
    )
    assert projection["readiness"] == (None if host else expected.model_dump(mode="json"))
    calls.clear()
    from rcp.api.space_machines import _hidden_read_projection

    _hidden_read_projection(machine, _store(app).path.parent)
    assert len(calls) == (0 if host else 1)


def test_local_wrapper_readiness_cache_expires(monkeypatch):
    from rcp.agents import hidden_read
    from rcp.limits import HIDDEN_READ_READINESS_TTL_SECONDS

    clock = [0.0]
    calls = []
    monkeypatch.setattr(hidden_read, "_readiness_cache", None)
    monkeypatch.setattr(hidden_read.time, "monotonic", lambda: clock[0])

    def probe():
        calls.append(True)
        return {"ready": len(calls) == 1, "reason": "wrapper_unavailable"}

    monkeypatch.setattr(hidden_read, "probe_hidden_read_wrapper", probe)
    assert hidden_read.cached_hidden_read_readiness().status == "enforced"
    assert hidden_read.cached_hidden_read_readiness().status == "enforced"
    assert len(calls) == 1
    clock[0] += HIDDEN_READ_READINESS_TTL_SECONDS
    assert hidden_read.cached_hidden_read_readiness().status == "unhidden"
    assert len(calls) == 2


def test_older_manifest_machine_settings_move_onto_the_card_once(tmp_path, monkeypatch, caplog):
    """A card settles only after every pending manifest naming it was read."""
    from types import SimpleNamespace

    import tomlkit

    from rcp.storage import AppStore

    store = AppStore(tmp_path / "cards.sqlite3")
    projects = []
    for name, settings in (
        ("a", {"access_hint": "Use /scratch", "provider_paths": {"codex": "/a/codex"}}),
        (
            "b",
            {
                "access_hint": "Other hint",
                "provider_paths": {"codex": "/b/codex", "claude": "/b/claude"},
                "compute": {"job_manager": "slurm", "jobs_root": "/jobs"},
            },
        ),
    ):
        document = tomlkit.document()
        document["machines"] = [{"alias": "gpu", "host": "gpu.example", **settings}]
        path = tmp_path / f"{name}.toml"
        path.write_text(tomlkit.dumps(document))
        projects.append(
            SimpleNamespace(project_id=name, locator=str(path), machine_ids_pending=True)
        )
    monkeypatch.setattr("rcp.projects.project_machine_upgrade_blocked", lambda *_: True)
    unreadable = SimpleNamespace(
        project_id="c", locator=str(tmp_path / "missing.toml"), machine_ids_pending=True
    )
    monkeypatch.setattr(store, "projects", lambda: [projects[0], unreadable])
    with caplog.at_level(logging.WARNING, logger="rcp.projects"):
        fill_space_machines(store, tmp_path)
    assert not caplog.records
    assert store.space_machine_for("gpu.example").legacy_settings_pending
    monkeypatch.setattr(store, "projects", lambda: projects)
    fill_space_machines(store, tmp_path)

    card = store.space_machine_for("gpu.example")
    assert card is not None and not card.legacy_settings_pending
    assert (card.job_manager, card.jobs_root, card.access_hint) == (
        "slurm",
        "/jobs",
        "Use /scratch",
    )
    assert card.provider_paths == {"codex": "/a/codex", "claude": "/b/claude"}
    store.update_space_machine(card.machine_id, access_hint="")
    fill_space_machines(store, tmp_path)
    assert store.space_machine_for("gpu.example").access_hint == ""


def test_card_provider_paths_merge_and_a_bad_edit_changes_nothing(app) -> None:
    client = signed_in_client(app)
    local = next(
        item for item in client.get("/api/space/machines").json()["machines"] if not item["host"]
    )
    path = f"/api/space/machines/{local['machine_id']}"
    with _store(app).connection() as connection:
        connection.execute("UPDATE space_machines SET legacy_settings_pending = 1")

    first = client.patch(path, json={"provider_paths": {"codex": "/opt/agents/codex"}})
    second = client.patch(path, json={"provider_paths": {"claude": "/opt/agents/claude"}})
    relative = client.patch(
        path, json={"provider_paths": {"codex": "relative/codex"}, "access_hint": "Use /a"}
    )
    credential = client.patch(path, json={"access_hint": "password=hunter2"})

    assert first.status_code == second.status_code == 200
    assert relative.status_code == credential.status_code == 422
    card = _store(app).space_machine(local["machine_id"])
    assert card.provider_paths == {"codex": "/opt/agents/codex", "claude": "/opt/agents/claude"}
    assert card.access_hint == ""
    assert not card.legacy_settings_pending


def test_provider_resolve_records_the_discovered_executable_on_the_card(app) -> None:
    client = signed_in_client(app)
    local = next(
        item for item in client.get("/api/space/machines").json()["machines"] if not item["host"]
    )
    calls: list[str | None] = []

    def readiness(login: LoginKey, *, binary=None, refresh=False):
        assert (login.provider, login.machine_id, refresh) == ("codex", BACKEND_MACHINE_ID, True)
        calls.append(binary)
        return ProviderReadiness(
            provider=login.provider,
            installed=True,
            authenticated=True,
            binary_path=binary or "/opt/new-agent/codex",
            path_state="resolved" if binary else "unconfigured",
        )

    app.state.catalog.launcher.readiness = readiness
    response = client.post(
        f"/api/space/machines/{local['machine_id']}/providers/codex/resolve", json={}
    )

    assert response.status_code == 200, response.text
    assert calls == [None, "/opt/new-agent/codex"]
    assert response.json()["provider_paths"] == {"codex": "/opt/new-agent/codex"}
    assert _store(app).provider_binary("codex", BACKEND_MACHINE_ID) == "/opt/new-agent/codex"


def test_machine_omits_unsupported_shell_timeout(app, monkeypatch):
    from rcp.providers import profile_for

    monkeypatch.setattr(type(profile_for("opencode")), "shell_timeout_default_seconds", None)
    machine = _backend(signed_in_client(app))
    assert "opencode" not in {item["provider"] for item in machine["shell_timeout_providers"]}


def test_cards_offer_a_newer_cli_on_listing_and_after_a_save(app, monkeypatch) -> None:
    from datetime import UTC, datetime

    from rcp.provider_latest import LatestVersion

    client = signed_in_client(app)
    home = pwd.getpwuid(os.geteuid()).pw_dir
    launcher = app.state.catalog.launcher
    monkeypatch.setattr(
        launcher,
        "cached_readiness",
        lambda login, *, binary=None: ProviderReadiness(
            provider=login.provider,
            installed=True,
            authenticated=True,
            version=f"{login.provider} 1.0.0",
            binary_path=f"{home}/.local/bin/{login.provider}",
        ),
    )
    monkeypatch.setattr(
        app.state.services.provider_latest,
        "snapshot",
        lambda: {"codex": LatestVersion("1.1.0", datetime.now(UTC))},
    )

    def offers(machine: dict) -> dict[str, object]:
        readiness = machine["provider_readiness"]
        return {provider: readiness[provider]["update_available"] for provider in readiness}

    listed = _backend(client)
    assert offers(listed)["codex"] == "1.1.0"
    assert offers(listed)["claude"] is None
    saved = client.patch(f"/api/space/machines/{BACKEND_MACHINE_ID}", json={"name": "Laptop"})
    assert saved.status_code == 200, saved.text
    assert offers(saved.json())["codex"] == "1.1.0"


def test_startup_warm_up_covers_a_card_no_project_uses(app) -> None:
    store = _store(app)
    spare = store.create_space_machine(name="spare", host="lab@spare", os_account="lab")
    machines = {machine_id for _provider, machine_id, _path in app.state.catalog.provider_targets()}
    assert spare.machine_id in machines
