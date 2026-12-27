"""Membership-gated transport for service-account member terminals."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rcp.api.dependencies import (
    _api_services,
    get_project_service,
    get_project_writer,
    require_project_membership,
    require_project_write_admission,
)
from rcp.api.identity import mutation_origin_matches
from rcp.api.terminal_projection import running_repository_work, terminal_session_payload
from rcp.chat_code import bound_worktree
from rcp.config import Manifest
from rcp.git_identity import GitIdentity
from rcp.limits import (
    TERMINAL_IO_CHUNK_BYTES,
    TERMINAL_MAX_DIMENSION,
    TERMINAL_OUTPUT_ADMISSION_INTERVAL_SECONDS,
    TERMINAL_SWEEP_INTERVAL_SECONDS,
)
from rcp.machine_cards import card
from rcp.provisioning_repositories import is_server_only, team_repository_sources
from rcp.server_ops.layout import remote_project_deploy_key_relative_path
from rcp.storage.models import SpaceMachineRecord
from rcp.terminals.git_access import terminal_git_access
from rcp.terminals.models import (
    DETACHED,
    TerminalAlreadyOpen,
    TerminalWorktree,
    terminal_slot,
)

router = APIRouter()
# 403 and 503 collide under any modulo of the status, so name them.
_SOCKET_CLOSE_CODES = {401: 4401, 403: 4403, 404: 4404, 409: 4409, 503: 4503}
# Taken as a value, not a bare dependency: it returns the canonical project id,
# and a legacy URL alias must never reach membership checks or credential paths.
_member = Depends(require_project_membership)


class OpenTerminalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repository_id: str = Field(min_length=1)
    # A caller about to type into the shell it gets (the voice agent) needs one no
    # one else has used; it gets 409 rather than someone's half-typed line.
    require_new: bool = False
    worktree_chat: str | None = Field(default=None, min_length=1)


class TerminalInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["input"]
    data: str = Field(max_length=TERMINAL_IO_CHUNK_BYTES)


class TerminalResize(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["resize"]
    cols: int = Field(ge=1, le=TERMINAL_MAX_DIMENSION)
    rows: int = Field(ge=1, le=TERMINAL_MAX_DIMENSION)


@router.get("/api/projects/{project_id}/terminals/repositories")
async def repositories(request: Request, project_id: str = _member) -> list[dict[str, object]]:
    services = _api_services(request)
    manifest = (await asyncio.to_thread(get_project_service, services.catalog, project_id)).manifest
    work, machines = await asyncio.to_thread(_repository_inputs, request, project_id, manifest)
    capabilities = {}
    for machine_id, machine in machines.items():
        probe = services.terminals.probes.get(machine) if machine.host else None
        capabilities[machine_id] = await services.terminals.capability(machine, probe)
    result = []
    for repository in manifest.repositories:
        if not repository.machine:
            continue
        capability = capabilities[repository.machine]
        backend = capability.backend
        result.append(
            {
                "repository_id": repository.alias,
                "machine_id": repository.machine,
                "path": repository.path,
                "eligible": backend is not None,
                "probe_state": capability.probe_state
                if machines[repository.machine].host
                else None,
                "os_name": capability.os_name,
                "backend_id": backend.id if backend else None,
                "backend_name": backend.display_name if backend else None,
                "containment": capability.containment,
                "reason": capability.reason,
                "unavailable_reason": capability.reason if backend is None else None,
                "running_work": work[repository.alias],
            }
        )
    return result


def _repository_inputs(
    request: Request, project_id: str, manifest: Manifest
) -> tuple[dict[str, list[dict[str, str]]], dict[str, SpaceMachineRecord]]:
    services = _api_services(request)
    work = running_repository_work(
        services.store, project_id, manifest, services.identity_access.acting_user(request).user_id
    )
    return work, {machine_id: card(services.store, machine_id) for machine_id in manifest.machines}


def _viewer_work(
    request: Request, project_id: str, manifest: Manifest
) -> dict[str, list[dict[str, str]]]:
    services = _api_services(request)
    return running_repository_work(
        services.store, project_id, manifest, services.identity_access.acting_user(request).user_id
    )


def _probed_machines(request: Request, project_id: str) -> list[SpaceMachineRecord]:
    services = _api_services(request)
    manifest = get_project_writer(services.catalog, project_id).manifest
    return [card(services.store, machine_id) for machine_id in manifest.machines]


@router.post("/api/projects/{project_id}/terminals/probe")
async def refresh_probes(request: Request, project_id: str = _member) -> list[dict[str, object]]:
    services = _api_services(request)
    for machine in await asyncio.to_thread(_probed_machines, request, project_id):
        if machine.host:
            services.terminals.probes.invalidate(machine)
    # Refresh is the one place a member asks for a fresh answer, so the
    # local capability is re-read here too rather than on every poll.
    services.terminals.invalidate_local_capability()
    return await repositories(request, project_id)


@router.get("/api/projects/{project_id}/terminals")
async def sessions(request: Request, project_id: str = _member) -> list[dict[str, object]]:
    services = _api_services(request)
    manifest = (await asyncio.to_thread(get_project_service, services.catalog, project_id)).manifest
    # This is the polling projection every member watches, so it is where a
    # repointed or unregistered alias is noticed. A session it kept listing
    # would also keep hiding the control that replaces it.
    await services.terminals.reconcile_registrations(project_id, manifest)
    work = await asyncio.to_thread(_viewer_work, request, project_id, manifest)
    hidden = await asyncio.to_thread(
        services.store.private_chat_ids_except,
        services.identity_access.acting_user(request).user_id,
    )
    return [
        terminal_session_payload(session, work)
        for session in services.terminals.list(project_id)
        if session.worktree_chat not in hidden
    ]


def _chat_hidden(request: Request, chat_id: str) -> bool:
    """Whether this is another member's private chat, whose worktree shells stay theirs."""
    services = _api_services(request)
    owner = services.store.private_chat_owner(chat_id) if chat_id else None
    return owner not in {None, services.identity_access.acting_user(request).user_id}


def _worktree(
    request: Request, project_id: str, body: OpenTerminalRequest
) -> TerminalWorktree | None:
    if body.worktree_chat is None:
        return None
    if _chat_hidden(request, body.worktree_chat):
        raise HTTPException(404, "Chat not found")
    binding = bound_worktree(_api_services(request).store, project_id, body.worktree_chat)
    if binding is None or binding.repository_alias != body.repository_id:
        raise HTTPException(409, "This chat has no worktree of this repository.")
    return TerminalWorktree(body.worktree_chat, binding)


@router.post(
    "/api/projects/{project_id}/terminals",
    dependencies=[Depends(require_project_membership), Depends(require_project_write_admission)],
)
async def open_session(
    body: OpenTerminalRequest, request: Request, project_id: str = _member
) -> dict[str, object]:
    services = _api_services(request)
    manifest = (await asyncio.to_thread(get_project_writer, services.catalog, project_id)).manifest
    member = services.identity_access.acting_user(request)
    worktree = await asyncio.to_thread(_worktree, request, project_id, body)
    worktree_chat = worktree.chat_id if worktree else ""
    # Before the 404 and before every launch prerequisite: all of them belong
    # to what the alias names now, and any of them answering first would leave
    # a shell listed and attachable on the checkout it has stopped naming.
    # Only this alias: the answer is about it, and the polling list settles
    # the rest without making this request wait on their machines. A stop that
    # fails retains the session for retry, which is an operational failure and
    # not a fault in this request.
    try:
        await services.terminals.retire_repointed(
            project_id, manifest, body.repository_id, worktree_chat
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(503, str(exc)) from exc
    if body.repository_id not in manifest.repository_map:
        raise HTTPException(404, "Repository not found")
    work = await asyncio.to_thread(_viewer_work, request, project_id, manifest)
    for session in services.terminals.list(project_id):
        if session.slot == terminal_slot(body.repository_id, worktree_chat):
            # Registrations were just settled, so a session still listed here
            # is one its alias still names. Open-or-return-existing: it must
            # not be withheld because a later probe refresh or inventory read
            # failed. Those gate a launch, not handing back what is running.
            if body.require_new:
                raise HTTPException(409, "A terminal is already open for this repository.")
            return terminal_session_payload(session, work)
    repository = manifest.repository_map[body.repository_id]
    if not repository.machine:
        raise HTTPException(409, "Assign a machine to this repository first.")
    machine = await asyncio.to_thread(card, services.store, repository.machine)
    probe = await services.terminals.probes.ensure(machine) if machine.host else None
    capability = await services.terminals.capability(machine, probe)
    if capability.backend is None:
        raise HTTPException(409, capability.reason)
    try:
        try:
            inventory = await asyncio.to_thread(services.catalog.repository_ownership_inventory)
        except (OSError, ValueError) as exc:
            raise HTTPException(
                503, "Cannot establish repository ownership; a registered project is unavailable."
            ) from exc
        github = services.store.space_kind == "team" and not is_server_only(
            team_repository_sources(services.store, project_id), body.repository_id
        )
        key = (
            request.app.state.server_layout.project_deploy_key_path(project_id, body.repository_id)
            if github
            else None
        )
        paths, environment = ((), {}) if machine.host else terminal_git_access(key)
        # A remote team checkout authenticates with its provisioned deploy key,
        # which lives under the far account's home. Only that side knows the
        # home, so send the path relative to it.
        remote_key_relative = (
            str(remote_project_deploy_key_relative_path(project_id, body.repository_id))
            if machine.host and github
            else None
        )
        session = await services.terminals.open(
            project_id=project_id,
            member_id=member.user_id,
            git_identity=GitIdentity(member.user_id, member.display_name),
            git_key=key if not machine.host else None,
            manifest=manifest,
            repository_alias=body.repository_id,
            repository_inventory=inventory,
            git_read_paths=paths,
            git_environment=environment,
            remote_git_key_relative=remote_key_relative,
            machine_writable_paths=list(machine.writable_paths),
            require_new=body.require_new,
            worktree=worktree,
        )
    except TerminalAlreadyOpen as exc:
        raise HTTPException(409, str(exc)) from exc
    except PermissionError as exc:
        # PermissionError is an OSError; catching it second would report a
        # lost membership as a server fault instead of an unknown project.
        raise HTTPException(404, "Project not found") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(503, str(exc)) from exc
    return terminal_session_payload(
        session, await asyncio.to_thread(_viewer_work, request, project_id, manifest)
    )


@router.delete("/api/projects/{project_id}/terminals/{session_id}")
async def end_session(
    session_id: str, request: Request, project_id: str = _member
) -> dict[str, bool]:
    terminals = _api_services(request).terminals
    try:
        if _chat_hidden(request, terminals.get(project_id, session_id).worktree_chat):
            raise KeyError(session_id)
        await terminals.end(project_id, session_id)
    except KeyError as exc:
        raise HTTPException(404, "Terminal not found") from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"ended": True}


def _socket_request(websocket: WebSocket) -> Request:
    # IdentityAccess uses cookies, headers and state; HTTP middleware never runs
    # for an upgraded connection. Fresh state prevents caching a revoked member.
    return Request(
        {
            **websocket.scope,
            "type": "http",
            "method": "GET",
            "scheme": "https" if websocket.url.scheme == "wss" else "http",
            "state": {},
        }
    )


def _admit_socket(websocket: WebSocket, project_id: str) -> str:
    request = _socket_request(websocket)
    origin = request.headers.get("origin")
    if origin is None or not mutation_origin_matches(request, origin):
        raise HTTPException(403, "Terminal origin does not match this server.")
    canonical = require_project_membership(project_id, request)
    if request.app.state.runtime_admission_gate.closed:
        raise HTTPException(503, "Server maintenance is in progress.")
    return canonical


@router.websocket("/api/projects/{project_id}/terminals/{session_id}/ws")
async def terminal_socket(websocket: WebSocket, project_id: str, session_id: str) -> None:
    manager = websocket.app.state.services.terminals
    try:
        project_id = await asyncio.to_thread(_admit_socket, websocket, project_id)
        # A socket is reached by id, not through the listing, so it settles
        # registrations itself rather than trusting that a poll already has.
        manifest = (
            await asyncio.to_thread(
                get_project_service, websocket.app.state.services.catalog, project_id
            )
        ).manifest
        await manager.reconcile_registrations(project_id, manifest)
        session = manager.get(project_id, session_id)
        if await asyncio.to_thread(_chat_hidden, _socket_request(websocket), session.worktree_chat):
            raise KeyError(session_id)
    except HTTPException as exc:
        await websocket.close(code=_SOCKET_CLOSE_CODES.get(exc.status_code, 4400))
        return
    except KeyError:
        await websocket.close(code=4404)
        return
    await websocket.accept()
    try:
        queue = manager.attach(project_id, session_id)
    except KeyError:
        await websocket.close(code=4404)
        return

    async def receive_input() -> None:
        while True:
            payload = await websocket.receive_json()
            await asyncio.to_thread(_admit_socket, websocket, project_id)
            if isinstance(payload, dict) and payload.get("type") == "input":
                message = TerminalInput.model_validate(payload)
                await manager.write(project_id, session_id, message.data.encode("utf-8"))
            else:
                dimensions = TerminalResize.model_validate(payload)
                manager.resize(project_id, session_id, dimensions.cols, dimensions.rows)

    async def send_output() -> None:
        checked = 0.0
        while True:
            data = await queue.get()
            # Admission is a store read, so rechecking it per chunk costs
            # hundreds of reads a second at full PTY throughput. Rechecking on
            # a short interval bounds what a revoked viewer can still receive
            # without paying that per chunk.
            now = asyncio.get_running_loop().time()
            if now - checked >= TERMINAL_OUTPUT_ADMISSION_INTERVAL_SECONDS:
                await asyncio.to_thread(_admit_socket, websocket, project_id)
                checked = now
            if data is DETACHED:
                await websocket.send_json(
                    {
                        "type": "detached",
                        "reason": "Output fell behind; reconnect to keep watching.",
                    }
                )
                return
            if data is None:
                # Only an unexpected end carries a reason; an ordinary one
                # speaks for itself when the session leaves the rail.
                await websocket.send_json(
                    {
                        "type": "ended",
                        "reason": (
                            "SSH link dropped; terminal session ended."
                            if session.termination_reason == "link_dropped"
                            else None
                        ),
                    }
                )
                return
            await websocket.send_bytes(data)

    async def watch_admission() -> None:
        while True:
            await asyncio.sleep(TERMINAL_SWEEP_INTERVAL_SECONDS)
            await asyncio.to_thread(_admit_socket, websocket, project_id)

    tasks = [
        asyncio.create_task(action()) for action in (receive_input, send_output, watch_admission)
    ]
    close_code = 1000
    try:
        completed, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in completed:
            task.result()
    except HTTPException as exc:
        close_code = _SOCKET_CLOSE_CODES.get(exc.status_code, 4400)
    except (ValueError, ValidationError, KeyError, OSError):
        close_code = 1008
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        manager.detach(project_id, session_id, queue)
        for task in tasks:
            task.cancel()
        with anyio.CancelScope(shield=True):
            await asyncio.gather(*tasks, return_exceptions=True)
            with suppress(RuntimeError, WebSocketDisconnect):
                await websocket.close(code=close_code)
