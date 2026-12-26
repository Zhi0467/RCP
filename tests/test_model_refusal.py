from __future__ import annotations

import sys
from pathlib import Path

import pytest

from rcp.agents.launcher import AgentLauncher
from rcp.background import BackgroundAgentTasks
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.providers import profile_for
from rcp.providers.agy.auth import TOKEN_PATH
from rcp.providers.base import model_refused_text
from rcp.service import RunRequest
from rcp.storage.models import MACHINE_LOGIN_ID
from tests.lifecycles.agent_task import seeded_store, sse

from .helpers import fabricated_authorizer, wait_for_task

FIXTURES = Path(__file__).parent / "fixtures" / "agy"
LOGIN = LoginKey("agy", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID)


def _fake_agy(tmp_path: Path) -> Path:
    binary = tmp_path / "agy"
    lineup = tmp_path / "models.txt"
    lineup.write_text("bogus-model\tBogus model\n")
    binary.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "if args == ['--version']:\n"
        "    print('1.5.8')\n"
        "elif args == ['models']:\n"
        f"    print(pathlib.Path({str(lineup)!r}).read_text(), end='')\n"
        "elif '--model' in args:\n"
        f"    print(pathlib.Path({str(FIXTURES / 'bad_model.err')!r}).read_text(), file=sys.stderr)\n"
        f"    print(pathlib.Path({str(FIXTURES / 'bad_model.jsonl')!r}).read_text(), flush=True)\n"
        "    sys.exit(1)\n"
    )
    binary.chmod(0o755)
    return binary


@pytest.mark.parametrize("refused", [True, False])
def test_a_refused_model_makes_the_next_read_probe_the_current_lineup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    token = tmp_path / TOKEN_PATH
    token.parent.mkdir(parents=True)
    token.write_text("{}")
    binary = str(_fake_agy(tmp_path))
    store = seeded_store(tmp_path)
    launcher = AgentLauncher(readiness_snapshots=store)
    other_login = LoginKey("agy", BACKEND_MACHINE_ID, "other-login")
    saved = launcher.readiness(LOGIN, binary=binary)
    assert [model.id for model in saved.models] == ["bogus-model"]
    snapshot = store.provider_readiness_snapshot(LOGIN, binary)
    assert snapshot is not None
    store.save_provider_readiness_snapshot(other_login, snapshot)
    (tmp_path / "models.txt").write_text((FIXTURES / "models.txt").read_text())

    async def stream(_project_id, _kind, request, _execution):
        if not refused:
            raise RuntimeError("Antigravity turn failed")
        async for event in launcher.stream(
            request.provider,
            "Run",
            binary=binary,
            cwd=tmp_path,
            machine_id=BACKEND_MACHINE_ID,
            host="",
            capability="discuss",
            model=request.model,
        ):
            yield sse(event)

    tasks = BackgroundAgentTasks(store, stream, launcher=launcher)
    task = tasks.start(
        "project",
        "project_chat",
        RunRequest(
            provider="agy",
            model="bogus-model",
            run_on=BACKEND_MACHINE_ID,
            message="Go",
            chat_id="chat",
            chat_scope="project",
        ),
        authorized_by=fabricated_authorizer("Researcher"),
    )
    failed = wait_for_task(store, task.operation_id, expect="failed")

    assert failed.request["model"] == "bogus-model"
    current = [model.id for model in launcher.readiness(LOGIN, binary=binary).models]
    offered = [
        m.id for m in profile_for("agy").parse_catalog((FIXTURES / "models.txt").read_text())
    ]
    assert current == (offered if refused else ["bogus-model"])
    assert (store.provider_readiness_snapshot(other_login, binary) is None) is refused
    receipt = store.agent_task_receipts_by_category(task.operation_id, "operation_exception")[-1]
    if refused:
        assert failed.error == model_refused_text("Antigravity", "bogus-model")
        assert receipt.payload["provider_error"].count("bogus-model is not recognized") == 1
    else:
        assert failed.error == "Antigravity turn failed"
        assert "provider_error" not in receipt.payload
