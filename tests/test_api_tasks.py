from __future__ import annotations

import asyncio
import threading
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from rcp.agents import AgentEvent
from rcp.api.tasks import AgentArtifactResponse
from rcp.storage import ACTIVE_AGENT_TASK_STATUSES
from tests.helpers import sign_in_async_client, signed_in_client

from .helpers import (
    TASK_SETTLE_TIMEOUT,
    append_fixture_patch,
    create_named_app,
    seed_patch,
    wait_until,
)


def _event_frame(event: AgentEvent) -> str:
    return f"data: {event.model_dump_json()}\n\n"


def _wait_for_run(
    client: TestClient,
    project_id: str,
    operation_id: str,
) -> dict[str, object]:
    def settled_run() -> dict[str, object] | None:
        response = client.get(f"/api/projects/{project_id}/tasks/{operation_id}")
        assert response.status_code == 200
        record = response.json()
        if record["status"] not in ACTIVE_AGENT_TASK_STATUSES:
            return record
        return None

    return wait_until(settled_run, timeout=2, detail="background run did not finish")


@pytest.mark.parametrize("action", ["content", "download"])
def test_remote_artifact_read_does_not_stall_health(
    manifest, tmp_path, monkeypatch, action
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    descriptor = AgentArtifactResponse(
        artifact_id="a" * 24,
        name="plot.png",
        display_name="plot.png",
        media_type="image/png",
        view="image",
        available=True,
        unavailable_reason=None,
        can_open=True,
        can_download=True,
        can_keep=True,
        can_discuss=False,
    )
    data = b"\x89PNG\r\n\x1a\npreview"
    entered = threading.Event()
    release = threading.Event()

    def blocked_load(*_args):
        entered.set()
        assert release.wait(timeout=TASK_SETTLE_TIMEOUT)
        return descriptor, data

    monkeypatch.setattr("rcp.api.tasks._load_agent_artifact", blocked_load)
    project_id = app.state.default_project_id
    url = f"/api/projects/{project_id}/tasks/operation/artifacts/{descriptor.artifact_id}/{action}"

    async def drive_concurrently():
        """The promise is ordering, not latency: health answers while the artifact read is parked,
        and a real stall still fails because the loader holds until this block exits.
        """
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await sign_in_async_client(client, app)
            artifact = asyncio.create_task(client.get(url))
            try:
                assert await asyncio.to_thread(entered.wait, TASK_SETTLE_TIMEOUT)
                health = await asyncio.wait_for(
                    client.get("/api/health"), timeout=TASK_SETTLE_TIMEOUT
                )
                assert not artifact.done()
            finally:
                release.set()
            return health, await artifact

    health, artifact = asyncio.run(drive_concurrently())

    assert health.status_code == 200
    assert artifact.status_code == 200


def test_task_list_and_detail_cover_every_agent_kind(manifest, tmp_path) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    append_fixture_patch(service, seed_patch())
    project_id = app.state.default_project_id

    async def stream(_project_id, kind, _request, _execution):
        yield _event_frame(AgentEvent(event="message", text=f"{kind} answer"))
        yield _event_frame(AgentEvent(event="message", text='{"applied_revision": 7}'))
        yield _event_frame(AgentEvent(event="done"))

    app.state.background_tasks.stream = stream
    client = signed_in_client(app)
    requests = {
        "node_chat": {
            "node_id": "hyp/replanning-restores-plasticity",
            "chat_id": str(uuid.uuid4()),
            "message": "Explain this node.",
        },
        "project_chat": {
            "chat_id": str(uuid.uuid4()),
            "message": "Explain this project.",
        },
    }
    operation_ids: dict[str, str] = {}
    for kind, body in requests.items():
        response = client.post(
            f"/api/projects/{project_id}/tasks/{kind}",
            json=body,
        )
        assert response.status_code == 202
        operation_id = response.json()["operation_id"]
        operation_ids[kind] = operation_id
        assert _wait_for_run(client, project_id, operation_id)["status"] == "succeeded"

    listed = client.get(f"/api/projects/{project_id}/tasks")
    assert listed.status_code == 200
    assert {task["kind"] for task in listed.json()} == set(requests)
    for kind, operation_id in operation_ids.items():
        detail = client.get(f"/api/projects/{project_id}/tasks/{operation_id}")
        assert detail.status_code == 200
        payload = detail.json()
        assert payload["kind"] == kind
        assert payload["result"] == {"messages": [f"{kind} answer"]}
        assert payload["events"]
        assert payload["debug_receipts"]


def test_running_work_turn_reports_its_staged_decision_until_the_file_is_unreadable(
    manifest, tmp_path
) -> None:
    import json

    from rcp.machine_cards import BACKEND_MACHINE_ID
    from rcp.service import RunRequest
    from tests.test_api import _chat_task_execution

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    execution = _chat_task_execution(
        app,
        RunRequest(chat_id=str(uuid.uuid4()), chat_scope="project", mode="work"),
        "pending-turn",
    )
    stage = tmp_path / "stage"
    stage.mkdir()
    execution.checkpoint_stage(BACKEND_MACHINE_ID, str(stage))
    patch = stage / "patch.json"
    patch.write_text(
        json.dumps(
            {
                "summary": "Record the member's choice.",
                "ops": [
                    {
                        "op": "create_proposals",
                        "proposals": [
                            {
                                "id": "prop/pick-adam",
                                "title": "Use Adam",
                                "card": {},
                                "ops": [
                                    {
                                        "op": "update_nodes",
                                        "intent": "status_change",
                                        "nodes": [
                                            {
                                                "id": "dec/optimizer",
                                                "changes": {
                                                    "selected_option": "adam",
                                                    "status": "decided",
                                                },
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
    )
    client = signed_in_client(app)
    url = f"/api/projects/{project_id}/tasks/pending-turn"

    pending = client.get(url).json()["pending_change"]
    assert pending["decisions"] == 1
    assert pending["proposals"] == 0
    assert [(node["type"], node["action"]) for node in pending["nodes"]] == [("decision", "change")]
    assert pending["nodes"][0]["title"] == "Use Adam"

    patch.write_text(patch.read_text()[:40])
    assert client.get(url).json()["pending_change"] is None
    patch.write_text(json.dumps({"summary": "", "ops": [{"op": "unknown"}]}))
    assert client.get(url).json()["pending_change"] is None
