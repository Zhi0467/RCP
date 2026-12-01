from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from rcp.providers import ProviderTurnRequest, profile_for
from rcp.providers.codex.app_server import CodexAppServerRuntime
from rcp.providers.live_status import fold_agent_status


def _request(tmp_path: Path, *, fast: bool = False) -> ProviderTurnRequest:
    return ProviderTurnRequest(
        prompt="Hello",
        binary="agent",
        cwd=tmp_path,
        model=None,
        reasoning=None,
        fast=fast,
        session_id=None,
        read_dirs=[],
        write_dirs=[],
        write_scope=None,
        capability="discuss",
        provider_version="2.1.333",
    )


@pytest.mark.parametrize("fast", [False, True])
def test_codex_exec_fast_tier_is_explicit(tmp_path: Path, fast: bool) -> None:
    profile = profile_for("codex")
    turn = profile.runtime(profile.legacy_runtime_id).turn(_request(tmp_path, fast=fast))
    tier = "priority" if fast else "default"
    assert f'service_tier="{tier}"' in turn.command
    assert turn.receive_line('{"type":"turn.completed"}').events[0].status is None


@pytest.mark.parametrize("fast", [False, True])
@pytest.mark.parametrize("continuation", ["start", "resume", "fork"])
@pytest.mark.parametrize("echoed_tier", ["priority", "default", None])
def test_codex_app_server_fast_request_and_outcome(
    tmp_path: Path, fast: bool, continuation: str, echoed_tier: str | None
) -> None:
    request = _request(tmp_path, fast=fast)
    if continuation == "resume":
        request = replace(request, session_id="source")
    elif continuation == "fork":
        request = replace(request, fork_session_id="source")
    turn = CodexAppServerRuntime().turn(request)
    turn.receive_line(json.dumps({"id": 1, "result": {}}))
    step = turn.receive_line(json.dumps({"id": 2, "result": {"config": {}}}))
    outgoing = json.loads(step.outgoing[0])
    assert outgoing["method"] == f"thread/{continuation}"
    assert outgoing["params"]["serviceTier"] == ("priority" if fast else "default")
    step = turn.receive_line(
        json.dumps(
            {
                "id": 3,
                "result": {
                    "thread": {"id": "source" if continuation == "resume" else "new"},
                    "approvalPolicy": "never",
                    "sandbox": {"type": "dangerFullAccess"},
                    "serviceTier": echoed_tier,
                },
            }
        )
    )
    statuses = [event.status for event in step.events if event.status is not None]
    assert len(statuses) == 1
    assert statuses[0].fast_mode_state == ("on" if echoed_tier == "priority" else "off")


@pytest.mark.parametrize("fast", [False, True])
def test_claude_fast_merges_settings_with_shell_timeout(tmp_path: Path, fast: bool) -> None:
    profile = profile_for("claude")
    turn = profile.runtime(profile.legacy_runtime_id).turn(
        replace(_request(tmp_path, fast=fast), shell_timeout_seconds=42)
    )
    assert turn.command.count("--settings") == 1
    settings = json.loads(turn.command[turn.command.index("--settings") + 1])
    assert settings["env"]["BASH_DEFAULT_TIMEOUT_MS"] == "42000"
    assert settings.get("fastMode", False) is fast
    if not fast:
        assert "fastMode" not in settings


@pytest.mark.parametrize("provider", ["opencode", "agy"])
def test_unsupported_provider_refuses_fast(tmp_path: Path, provider: str) -> None:
    profile = profile_for(provider)
    with pytest.raises(ValueError, match="[Ff]ast"):
        profile.runtime(profile.legacy_runtime_id).turn(_request(tmp_path, fast=True))
    assert profile.runtime(profile.legacy_runtime_id).turn(_request(tmp_path)).command


def test_fast_support_comes_from_provider_catalog() -> None:
    codex = profile_for("codex").parse_catalog(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "supported",
                        "visibility": "list",
                        "service_tiers": [{"id": "priority"}],
                    },
                    {
                        "slug": "standard",
                        "visibility": "list",
                        "service_tiers": [{"id": "default"}],
                    },
                    {"slug": "old", "visibility": "list"},
                ]
            }
        )
    )
    assert [model.fast for model in codex] == [True, False, False]
    claude = profile_for("claude").parse_catalog("--effort <level> Effort (low, medium, high)")
    assert claude and all(model.fast for model in claude)


def test_claude_last_fast_outcome_wins_and_unrelated_status_preserves_it() -> None:
    profile = profile_for("claude")
    status = None
    for value in (
        {"type": "system", "subtype": "init", "fast_mode_state": "on"},
        {
            "type": "result",
            "fast_mode_state": "off",
            "fast_mode_disabled_reason": "extra_usage_disabled",
        },
        {"type": "assistant", "message": {"usage": {"input_tokens": 17}}},
    ):
        event = profile.decode_event(value, json.dumps(value))
        assert event.status is not None
        status = fold_agent_status(status, event.status)
    assert status is not None
    assert status.fast_mode_state == "off"
    assert status.fast_mode_disabled_reason == "extra_usage_disabled"
    assert status.context_tokens == 17


def test_latest_fast_state_clears_an_obsolete_reason() -> None:
    profile = profile_for("claude")
    status = None
    for value in (
        {
            "type": "system",
            "subtype": "init",
            "fast_mode_state": "off",
            "fast_mode_disabled_reason": "temporarily_unavailable",
        },
        {"type": "result", "fast_mode_state": "on"},
    ):
        event = profile.decode_event(value, json.dumps(value))
        assert event.status is not None
        status = fold_agent_status(status, event.status)
    assert status is not None
    assert status.fast_mode_state == "on"
    assert status.fast_mode_disabled_reason is None


def test_claude_runtime_preserves_fast_outcome_with_context_window(tmp_path: Path) -> None:
    profile = profile_for("claude")
    turn = profile.runtime(profile.legacy_runtime_id).turn(_request(tmp_path, fast=True))
    turn.receive_line(
        json.dumps(
            {
                "type": "system",
                "subtype": "init",
                "model": "claude-opus-4-6",
                "fast_mode_state": "on",
            }
        )
    )
    step = turn.receive_line(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "result": "Done",
                "fast_mode_state": "off",
                "fast_mode_disabled_reason": "extra_usage_disabled",
                "modelUsage": {"claude-opus-4-6": {"contextWindow": 200000}},
            }
        )
    )
    statuses = [event.status for event in step.events if event.status is not None]
    assert len(statuses) == 1
    assert statuses[0].context_window == 200000
    assert statuses[0].fast_mode_state == "off"
    assert statuses[0].fast_mode_disabled_reason == "extra_usage_disabled"
