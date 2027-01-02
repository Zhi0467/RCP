"""The provider registry.

Registering an agent CLI means adding one subpackage here, `rcp/providers/<id>/`,
and listing its profile in `PROVIDERS`. The subpackage holds everything RCP
knows about that CLI:

- `profile.py`: the `ProviderProfile` subclass that launches, contains, and
  decodes it;
- `auth.py`: how a member signs it in, verifies, and signs out, when RCP
  manages that; without one, the CLI's own login applies;
- `remote.py`: its session-file format and turn fence. This module runs on
  execution hosts, so it imports only the standard library.

Nothing about a provider belongs anywhere else: not a `("codex", "claude")`
tuple, not a display-name ternary, not an option list in a React component.
Two bugs on 2026-07-30 came from provider facts written from memory into the
frontend: a reasoning list that offered a value the models reject, and a correct
control hidden on a false premise about the launch command.

Where the CLI can enumerate its own models, the profile probes it and RCP offers
exactly what came back. Where it cannot, the profile declares the lists and
records the CLI version they were read from, so the staleness is visible to
whoever maintains them.
"""

from __future__ import annotations

import importlib.resources
from functools import cache
from typing import Annotated

from pydantic import AfterValidator

from rcp.providers.agy.profile import AgyProfile
from rcp.providers.base import (
    AgentCapability,
    ModelChoice,
    ProviderNativeUpdate,
    ProviderProfile,
    ProviderRuntime,
    ProviderRuntimeChoice,
    ProviderRuntimeStep,
    ProviderSkill,
    ProviderSkillProbe,
    ProviderSkillReference,
    ProviderSteeringState,
    ProviderSteerReceipt,
    ProviderStreamEvent,
    ProviderTurn,
    ProviderTurnRequest,
    ProviderUsage,
)
from rcp.providers.claude.profile import ClaudeProfile
from rcp.providers.codex.profile import CodexProfile
from rcp.providers.session_format import SESSION_FORMATS
from rcp.providers.turn_fence import TURN_FENCES

PROVIDERS: dict[str, ProviderProfile] = {
    profile.id: profile for profile in (CodexProfile(), ClaudeProfile(), AgyProfile())
}
#: Iteration order for every place that walks all providers.
PROVIDER_IDS: tuple[str, ...] = tuple(PROVIDERS)
DEFAULT_PROVIDER = CodexProfile.id
RETIRED_PROVIDERS: dict[str, str] = {"opencode": "OpenCode"}

for _profile in PROVIDERS.values():
    if _profile.session_format is not None:
        SESSION_FORMATS[_profile.id] = _profile.session_format
    TURN_FENCES.update(_profile.turn_fences)

#: Shipped ahead of every provider's `remote.py`, in this order.
_REMOTE_BASE_MODULES = (
    "rcp.providers.login_homes",
    "rcp.providers.session_format",
    "rcp.providers.turn_fence",
    "rcp.sources.record_parsing",
)


def remote_bundle_modules() -> tuple[str, ...]:
    """The modules `remote_bundle` ships, in order: the shared bases, then each
    module defining a registered session format or turn fence."""
    classes = {
        type(profile.session_format)
        for profile in PROVIDERS.values()
        if profile.session_format is not None
    } | {fence for profile in PROVIDERS.values() for fence in profile.turn_fences.values()}
    provider_modules = {cls.__module__ for cls in classes} - set(_REMOTE_BASE_MODULES)
    return (*_REMOTE_BASE_MODULES, *sorted(provider_modules))


@cache
def remote_bundle(driver: str) -> str:
    """One `python3 -c` program: the shared bases, every provider's remote code, then `driver`.

    Each module is compiled on its own so its `from __future__` import stays
    first. The registration lines are generated from the same profiles that
    register locally above, so a host and this process cannot disagree.
    """
    session_formats = {
        profile.id: type(profile.session_format)
        for profile in PROVIDERS.values()
        if profile.session_format is not None
    }
    fences = {
        runtime_id: fence
        for profile in PROVIDERS.values()
        for runtime_id, fence in profile.turn_fences.items()
    }
    names = [cls.__name__ for cls in {*session_formats.values(), *fences.values()}]
    if len(names) != len(set(names)):
        raise ValueError("Shipped provider classes must have distinct names.")
    from rcp.limits import AGY_SESSION_FORK_TIMEOUT_SECONDS

    parts = [
        f"AGY_SESSION_FORK_TIMEOUT_SECONDS = {AGY_SESSION_FORK_TIMEOUT_SECONDS!r}",
    ]
    parts.extend(
        [
            f"exec(compile({_module_source(module)!r}, {module!r}, 'exec'))"
            for module in remote_bundle_modules()
        ]
    )
    parts.append(
        "SESSION_FORMATS.update({"
        + ", ".join(f"{source!r}: {cls.__name__}()" for source, cls in session_formats.items())
        + "})"
    )
    parts.append(
        "TURN_FENCES.update({"
        + ", ".join(f"{runtime_id!r}: {cls.__name__}" for runtime_id, cls in fences.items())
        + "})"
    )
    return "\n".join((*parts, driver))


def _module_source(module: str) -> str:
    package, _, name = module.rpartition(".")
    return importlib.resources.files(package).joinpath(f"{name}.py").read_text(encoding="utf-8")


def classify_terminal_error(text: str) -> str:
    """Classify a persisted provider error without depending on a provider id."""
    folded = " ".join(text.casefold().split())
    if any(
        marker in folded
        for marker in (
            "session limit",
            "usage limit",
            "hit your limit",
            "quota exceeded",
            "individual quota reached",
            "out of credits",
            "weighted tokens left",
        )
    ):
        return "session_limit"
    # The provider still answers, but the native session RCP asked it to resume
    # is gone. Resuming again cannot work; a fresh session can. Observed from
    # Codex on 2026-09-12 as "collab spawn failed: no thread with id: <uuid>".
    # Only the missing-thread half is the evidence: a spawn that failed for some
    # other reason still has its session, and starting clean would throw away a
    # live checkpoint and repeat the work it holds.
    if any(
        marker in folded
        for marker in (
            "no thread with id",
            "no rollout found for thread id",
            "no conversation found with session id",
        )
    ):
        return "stale_session"
    return "provider_error"


def profile_for(provider: str) -> ProviderProfile:
    try:
        return PROVIDERS[provider]
    except KeyError:
        if provider in RETIRED_PROVIDERS:
            raise ValueError(retired_provider_text(provider)) from None
        raise ValueError(f"Unknown agent provider: {provider!r}") from None


def retired_provider_text(provider: str) -> str:
    return f"RCP no longer supports {RETIRED_PROVIDERS[provider]}. Choose another agent."


def provider_label(provider: str) -> str:
    """Display name of a supported or retired provider, for a record that names it."""

    return RETIRED_PROVIDERS.get(provider) or profile_for(provider).label


def legacy_runtime_id(provider: str) -> str:
    """Runtime assigned to records created before runtime identity was durable."""

    return profile_for(provider).legacy_runtime_id


def configured_runtime(provider: str, value: str | None) -> str:
    """Normalize one project-profile runtime without exposing provider internals."""

    return profile_for(provider).configured_runtime(value)


def configured_runtime_id(provider: str, value: str | None) -> str:
    """Resolve one normalized project-profile runtime to its durable identifier."""

    return profile_for(provider).configured_runtime_id(value)


def runtime_label(provider: str, runtime_id: str) -> str:
    """Display name for one durable runtime id, so no surface maps ids itself."""

    return profile_for(provider).runtime_label(runtime_id)


def runtime_compacts_first(provider: str, runtime_id: str) -> bool:
    """Whether a session this runtime holds can be compacted before a prompt.

    A row naming a provider or runtime this build no longer has cannot compact.
    """

    if provider not in PROVIDERS:
        return False
    try:
        return profile_for(provider).runtime(runtime_id).supports_compact_first
    except ValueError:
        return False


def require_runtime_id(provider: str, runtime_id: str) -> str:
    profile_for(provider).runtime(runtime_id)
    return runtime_id


def project_write_enforcement_mode(provider: str) -> str:
    return profile_for(provider).project_write_enforcement_mode()


def canonical_state_boundary(provider: str) -> str:
    return profile_for(provider).canonical_state_boundary()


def _supported_provider(value: str) -> str:
    profile_for(value)
    return value


def _recorded_provider(value: str) -> str:
    return value if value in RETIRED_PROVIDERS else _supported_provider(value)


#: A provider id a record may name: a registered or a retired one. Replaces the
#: `Literal["claude", "codex"]` that used to be repeated across the schema
#: layer, so adding a provider does not mean editing every model that names one.
ProviderId = Annotated[str, AfterValidator(_recorded_provider)]
SupportedProviderId = Annotated[str, AfterValidator(_supported_provider)]

__all__ = [
    "AgentCapability",
    "ClaudeProfile",
    "CodexProfile",
    "DEFAULT_PROVIDER",
    "ModelChoice",
    "PROVIDERS",
    "PROVIDER_IDS",
    "ProviderId",
    "RETIRED_PROVIDERS",
    "SupportedProviderId",
    "ProviderNativeUpdate",
    "ProviderProfile",
    "ProviderRuntime",
    "ProviderRuntimeChoice",
    "ProviderRuntimeStep",
    "ProviderSkill",
    "ProviderSkillProbe",
    "ProviderSkillReference",
    "ProviderSteerReceipt",
    "ProviderSteeringState",
    "ProviderStreamEvent",
    "ProviderTurn",
    "ProviderTurnRequest",
    "ProviderUsage",
    "canonical_state_boundary",
    "classify_terminal_error",
    "configured_runtime",
    "configured_runtime_id",
    "legacy_runtime_id",
    "profile_for",
    "provider_label",
    "remote_bundle",
    "retired_provider_text",
    "remote_bundle_modules",
    "project_write_enforcement_mode",
    "require_runtime_id",
    "runtime_label",
]
