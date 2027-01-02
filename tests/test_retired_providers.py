"""Records written while RCP still supported a provider it has since removed."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from rcp.agents.provider_accounts import LoginRefusal, ProviderAccounts
from rcp.config import load_manifest
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.project_snapshot_compat import migrate_display_snapshot_settings
from rcp.providers import DEFAULT_PROVIDER, PROVIDER_IDS, RETIRED_PROVIDERS, profile_for
from rcp.service import AgentProfileSettings, RunRequest
from rcp.storage import AgentTaskRecord
from tests.helpers import authorized_human, create_named_app, signed_in_client

RETIRED = "opencode"
REFUSAL = "RCP no longer supports OpenCode. Choose another agent."


def _retire_defaults(manifest) -> str:
    text = manifest.path.read_text() + (
        f'\n[agent.project_chat]\nprovider = "{RETIRED}"\nruntime = "run-json"\n'
        f'model = "opencode/big-pickle"\nreasoning = ""\n'
        f'\n[agent.node_chat]\nprovider = "claude"\n'
    )
    manifest.path.write_text(text)
    return text


def _task(store, project_id: str, status: str, *, chat_id: str | None = None) -> str:
    now = store.now()
    operation_id = str(uuid.uuid4())
    request = RunRequest(
        provider=RETIRED,
        model="opencode/big-pickle",
        reasoning="",
        run_on=BACKEND_MACHINE_ID,
        chat_id=chat_id or str(uuid.uuid4()),
        chat_scope="project",
        mode="work",
        message="an old question",
        run_truth_scope=["repo-a"],
    )
    finished = status in {"succeeded", "failed"}
    store.create_agent_task(
        AgentTaskRecord(
            operation_id=operation_id,
            project_id=project_id,
            kind="project_chat",
            status="succeeded",
            request=request.model_dump(mode="json"),
            created_at=now,
            updated_at=now,
            started_at=now,
            finished_at=now if finished else None,
            status_message=status,
            authorized_by=authorized_human(store),
            result={"messages": ["an old answer"]},
        )
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status=? WHERE operation_id=?", (status, operation_id)
        )
    return operation_id


def test_a_retired_provider_is_recognised_but_never_offered():
    assert not set(RETIRED_PROVIDERS) & set(PROVIDER_IDS)
    with pytest.raises(ValueError, match="no longer supports OpenCode"):
        profile_for(RETIRED)
    with pytest.raises(ValidationError, match="no longer supports OpenCode"):
        AgentProfileSettings(provider=RETIRED, model="", reasoning="")


def test_a_manifest_default_falls_back_without_rewriting_the_file(manifest):
    text = _retire_defaults(manifest)
    loaded = load_manifest(manifest.path)
    assert loaded.agent_profile("project_chat").provider == DEFAULT_PROVIDER
    assert loaded.agent_profile("project_chat").model != "opencode/big-pickle"
    assert loaded.agent_profile("node_chat").provider == "claude"
    assert manifest.path.read_text() == text


def test_a_cached_snapshot_stops_offering_it():
    snapshot: dict[str, object] = {
        "providers": {RETIRED: {}, "codex": {}},
        "provider_readiness": {"backend": {RETIRED: {}, "claude": {}}},
    }
    migrate_display_snapshot_settings(snapshot)
    assert snapshot["providers"] == {"codex": {}}
    assert snapshot["provider_readiness"] == {"backend": {"claude": {}}}


def test_old_work_opens_after_an_upgrade_and_only_running_it_is_refused(manifest, tmp_path):
    data_dir = tmp_path / "data"
    app = create_named_app(str(manifest.path), data_dir=data_dir)
    with signed_in_client(app):
        store = app.state.catalog.store
        project_id = app.state.default_project_id
        member = authorized_human(store)
        store.mark_provider_login_verified(
            LoginKey(RETIRED, BACKEND_MACHINE_ID, ""), member_id=member.user_id, detail="ok"
        )
        store.update_space_machine(BACKEND_MACHINE_ID, provider_paths={RETIRED: "/opt/opencode"})
        (thread, *_rest) = store.ensure_agent_threads(
            member.user_id, list(store.member_project_ids(member.user_id)), default_names=("Pip",)
        )
        store.set_agent_thread_pick(
            thread.thread_id,
            provider=RETIRED,
            model="opencode/big-pickle",
            reasoning=None,
            run_on=BACKEND_MACHINE_ID,
        )
        chat_id = str(uuid.uuid4())
        answered = _task(store, project_id, "succeeded", chat_id=chat_id)
        failed = _task(store, project_id, "failed")
    for status in ("running", "queued", "paused"):
        _task(store, project_id, status)
    _retire_defaults(manifest)

    app = create_named_app(str(manifest.path), data_dir=data_dir)
    with signed_in_client(app) as client:
        store = app.state.catalog.store
        project = f"/api/projects/{project_id}"
        _task(store, project_id, "paused")
        snapshot = app.state.catalog.reconcile_snapshot(project_id)[1]
        assert RETIRED not in snapshot["providers"]
        for url in (project, f"{project}/tasks", f"{project}/chats", "/api/space/machines"):
            assert client.get(url).status_code == 200, url
        logins = client.get("/api/providers/logins")
        assert logins.status_code == 200
        assert RETIRED not in logins.text

        old = client.get(f"{project}/tasks/{answered}").json()
        assert (old["status"], old["provider_label"]) == ("succeeded", "OpenCode")
        chat = client.get(f"{project}/chats/{chat_id}")
        assert chat.status_code == 200
        assert "an old question" in chat.text
        retried = client.post(f"{project}/tasks/{failed}/retry", json={})
        assert retried.status_code == 409
        assert REFUSAL in retried.text
        sent = client.post(
            f"{project}/tasks/project_chat",
            json={"chat_id": chat_id, "message": "go on", "mode": "work", "provider": RETIRED},
        )
        assert sent.status_code == 422
        assert REFUSAL in sent.text

        kept = store.agent_thread(thread.thread_id)
        assert kept is not None
        assert (kept.agent_provider, kept.agent) == (RETIRED, None)
        assert store.provider_binary(RETIRED, BACKEND_MACHINE_ID) == "/opt/opencode"
        assert ProviderAccounts.for_store(store).resolve_login(
            RETIRED, BACKEND_MACHINE_ID, authorized_human(store).user_id
        ) == (LoginRefusal("shared", REFUSAL), None)
        with store.connection() as connection:
            assert connection.execute(
                "SELECT 1 FROM provider_login_states WHERE provider=?", (RETIRED,)
            ).fetchone()
            live = connection.execute(
                "SELECT COUNT(*) FROM graph_runs WHERE status IN ('running', 'queued')"
            ).fetchone()[0]
        assert live == 0
