from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from rcp.api.dependencies import get_identity_access, get_store
from rcp.api.identity import TEAM_SESSION_COOKIE, IdentityAccess
from rcp.api.team_shell_protocol import acknowledge_team_shell_protocol
from rcp.core.models import DISPLAY_NAME_MAX_LENGTH, normalize_display_name
from rcp.limits import (
    PHONE_ACCESS_TOKEN_MAX_LENGTH,
    TEAM_DEVICE_PAIRING_CODE_MAX_LENGTH,
    TEAM_ENROLLMENT_CODE_MAX_LENGTH,
    TEAM_MEMBER_TOKEN_MAX_LENGTH,
    TEAM_SESSION_LABEL_MAX_LENGTH,
)
from rcp.phone_access import (
    PhoneAccess,
    PhoneAccessRefused,
    PhoneAccessState,
    PhoneAccessStatus,
    PhoneAccessUnavailable,
    node_hostname,
)
from rcp.storage import SPACE_NAME_MAX_LENGTH, AppStore, normalize_space_name
from rcp.storage.models import TeamDevicePairingRecord, TeamInvitationRecord
from rcp.team_access import operator_access_url, team_access_url

router = APIRouter()

StoreDependency = Annotated[AppStore, Depends(get_store)]
IdentityDependency = Annotated[IdentityAccess, Depends(get_identity_access)]


class SpaceIdentityUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(max_length=DISPLAY_NAME_MAX_LENGTH)

    @field_validator("display_name", mode="before")
    @classmethod
    def normalize_display_name(cls, value: str) -> str:
        return normalize_display_name(value)


class TeamEnrollmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: str = Field(min_length=1, max_length=TEAM_ENROLLMENT_CODE_MAX_LENGTH)
    display_name: str = Field(max_length=DISPLAY_NAME_MAX_LENGTH)

    @field_validator("display_name", mode="before")
    @classmethod
    def normalize_display_name(cls, value: str) -> str:
        return normalize_display_name(value)


class TeamSessionExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    token: str = Field(min_length=1, max_length=TEAM_MEMBER_TOKEN_MAX_LENGTH)
    label: str = Field(default="Unnamed device", max_length=TEAM_SESSION_LABEL_MAX_LENGTH)


class TeamDevicePairingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: str = Field(min_length=1, max_length=TEAM_DEVICE_PAIRING_CODE_MAX_LENGTH)
    label: str = Field(min_length=1, max_length=TEAM_SESSION_LABEL_MAX_LENGTH)

    @field_validator("label")
    @classmethod
    def label_names_the_device(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A device name is required.")
        return value


class PhoneAccessResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: PhoneAccessStatus
    login_url: str | None
    address: str | None


class PhoneAccessTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    token: str = Field(min_length=1, max_length=PHONE_ACCESS_TOKEN_MAX_LENGTH)


class PhoneAccessInviteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    invite_url: str


class TeamDevicePairingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    pairing_id: str
    code: str
    expires_at: str
    # The address a phone opens with this code filled in, when the team has an
    # access address; the Devices card renders it as a QR code.
    connect_url: str | None


TeamDevicePairingStatus = Literal["waiting", "consumed", "expired", "revoked", "locked"]


class TeamDevicePairingStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    pairing_id: str
    expires_at: str
    status: TeamDevicePairingStatus


def _team_device_pairing_status(
    pairing: TeamDevicePairingRecord, *, now: str
) -> TeamDevicePairingStatusResponse:
    if pairing.consumed_at is not None:
        status: TeamDevicePairingStatus = "consumed"
    elif pairing.revoked_at is not None:
        status = "revoked"
    elif pairing.locked_at is not None:
        status = "locked"
    elif pairing.expires_at <= now:
        status = "expired"
    else:
        status = "waiting"
    return TeamDevicePairingStatusResponse(
        pairing_id=pairing.pairing_id, expires_at=pairing.expires_at, status=status
    )


class TeamSessionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    session_id: str
    label: str
    created_at: str
    last_seen_at: str
    expires_at: str
    is_current: bool
    can_revoke: bool


class TeamSpaceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(max_length=SPACE_NAME_MAX_LENGTH)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return normalize_space_name(value)


class TeamSpaceResponse(BaseModel):
    """The team's name and, when the operator configured one, the https origin
    members open on their own devices. Both are read-only here; the address is
    set in the server configuration."""

    model_config = ConfigDict(extra="forbid", strict=True)

    space_name: str | None
    access_url: str | None


TeamInvitationStatus = Literal["waiting", "joined", "revoked", "locked", "expired"]


class TeamInvitationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    invitation_id: str
    created_by: str
    created_at: str
    expires_at: str
    consumed_at: str | None
    consumed_by: str | None
    failed_attempts: int
    locked_at: str | None
    revoked_at: str | None
    status: TeamInvitationStatus
    status_label: str
    can_revoke: bool


def _team_invitation_response(
    invitation: TeamInvitationRecord,
    *,
    member_names: dict[str, str | None],
    now: str,
) -> TeamInvitationResponse:
    if invitation.consumed_at is not None:
        status: TeamInvitationStatus = "joined"
        name = member_names.get(invitation.consumed_by or "")
        status_label = f"{name or 'A member'} joined"
    elif invitation.revoked_at is not None:
        status = "revoked"
        status_label = "Revoked"
    elif invitation.locked_at is not None:
        status = "locked"
        status_label = "Locked after failed attempts"
    elif invitation.expires_at <= now:
        status = "expired"
        status_label = "Expired"
    else:
        status = "waiting"
        status_label = "Waiting for someone to join"
    # Deliberately narrower than the store, which also accepts revoking expired,
    # unconsumed invitations; this frontend decision only offers live ones.
    can_revoke = (
        invitation.consumed_at is None
        and invitation.revoked_at is None
        and invitation.expires_at > now
    )
    return TeamInvitationResponse(
        **invitation.model_dump(),
        status=status,
        status_label=status_label,
        can_revoke=can_revoke,
    )


def _team_invitation_payload(
    store: AppStore,
    invitation: TeamInvitationRecord,
) -> dict[str, object]:
    member_names = {user.user_id: user.display_name for user in store.space_users()}
    return _team_invitation_response(
        invitation,
        member_names=member_names,
        now=store.now(),
    ).model_dump(mode="json")


@router.get("/api/identity")
def get_identity(
    request: Request,
    *,
    identity_access: IdentityDependency,
) -> dict[str, object]:
    return identity_access.identity_payload(identity_access.acting_user(request))


@router.patch("/api/identity")
def update_identity(
    request: Request,
    body: SpaceIdentityUpdateRequest,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, object]:
    current = identity_access.acting_user(request)
    try:
        renamed = store.rename_space_user(current.user_id, body.display_name)
    except KeyError as exc:  # pragma: no cover - resolved and renamed in one local store
        raise HTTPException(status_code=403, detail="Acting identity is no longer valid.") from exc
    return identity_access.identity_payload(renamed)


@router.post("/api/team/enroll")
def enroll_team_member(
    request: Request,
    response: Response,
    body: TeamEnrollmentRequest,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, object]:
    acknowledge_team_shell_protocol(request, response, required_on_installed_server=True)
    identity_access.require_team_space()
    member, token = store.enroll_team_member(body.code, body.display_name)
    return {"identity": identity_access.identity_payload(member), "token": token}


@router.post("/api/team/session/exchange")
def exchange_team_session(
    request: Request,
    body: TeamSessionExchangeRequest,
    response: Response,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, object]:
    acknowledge_team_shell_protocol(request, response, required_on_installed_server=True)
    identity_access.require_team_space()
    session, member = store.create_team_session(body.token, label=body.label)
    identity_access.set_team_session_cookie(response, session)
    return identity_access.identity_payload(member)


@router.post("/api/team/session/logout")
def logout_team_session(
    request: Request,
    response: Response,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, bool]:
    identity_access.require_team_space()
    identity_access.acting_user(request)
    store.delete_team_session(request.cookies.get(TEAM_SESSION_COOKIE))
    identity_access.clear_team_session_cookie(response)
    return {"ok": True}


@router.post("/api/team/devices/pairings")
def create_team_device_pairing(
    request: Request,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> TeamDevicePairingResponse:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    pairing, code = store.create_team_device_pairing(
        member.user_id, issuing_session=identity_access.authenticating_team_session(request)
    )
    access_url = team_access_url(request.app.state.phone_access)
    return TeamDevicePairingResponse(
        pairing_id=pairing.pairing_id,
        code=code,
        expires_at=pairing.expires_at,
        connect_url=f"{access_url}/#pair={code}" if access_url else None,
    )


@router.get("/api/team/devices/pairings/{pairing_id}")
def team_device_pairing_status(
    request: Request,
    pairing_id: str,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> TeamDevicePairingStatusResponse:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    try:
        pairing = store.team_device_pairing(pairing_id, member.user_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That device code was not found.") from exc
    return _team_device_pairing_status(pairing, now=store.now())


@router.post("/api/team/devices/pair")
def pair_team_device(
    body: TeamDevicePairingRequest,
    response: Response,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, object]:
    """Public like exchange: the device presents a code, never the member token."""

    identity_access.require_team_space()
    session, member = store.pair_team_device(body.code, body.label)
    identity_access.set_team_session_cookie(response, session)
    return identity_access.identity_payload(member)


@router.get("/api/team/sessions")
def team_sessions(
    request: Request,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> list[TeamSessionResponse]:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    sessions = store.team_sessions(
        member.user_id,
        authenticating_session=identity_access.authenticating_team_session(request),
    )
    return [
        TeamSessionResponse(**session.model_dump(), can_revoke=not session.is_current)
        for session in sessions
    ]


@router.post("/api/team/sessions/{session_id}/revoke")
def revoke_team_session(
    request: Request,
    session_id: str,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, bool]:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    try:
        store.revoke_team_session(
            session_id,
            member.user_id,
            authenticating_session=identity_access.authenticating_team_session(request),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That session was not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True}


@router.get("/api/team/invitations")
def team_invitations(
    request: Request,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> list[dict[str, object]]:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    invitations = store.team_invitations(member.user_id)
    member_names = {user.user_id: user.display_name for user in store.space_users()}
    now = store.now()
    return [
        _team_invitation_response(
            invitation,
            member_names=member_names,
            now=now,
        ).model_dump(mode="json")
        for invitation in invitations
    ]


@router.post("/api/team/invitations")
def create_team_invitation(
    request: Request,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, object]:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    invitation, code = store.create_team_invitation(member.user_id)
    space_name = store.space_name
    if space_name is None:  # pragma: no cover - named team initialization is required
        raise HTTPException(status_code=500, detail="Team space name is missing.")
    return {
        "invitation": _team_invitation_payload(store, invitation),
        "code": code,
        "space_name": space_name,
    }


@router.post("/api/team/invitations/{invitation_id}/revoke")
def revoke_team_invitation(
    request: Request,
    invitation_id: str,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, object]:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    try:
        invitation = store.revoke_team_invitation(invitation_id, member.user_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That invitation was not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _team_invitation_payload(store, invitation)


@router.post("/api/team/credential/rotate")
def rotate_team_credential(
    request: Request,
    response: Response,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, str]:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    token = store.rotate_team_token(
        member.user_id,
        authenticating_session=identity_access.authenticating_team_session(request),
    )
    identity_access.clear_team_session_cookie(response)
    return {"token": token}


@router.post("/api/team/credential/revoke")
def revoke_team_credential(
    request: Request,
    response: Response,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, bool]:
    identity_access.require_team_space()
    member = identity_access.acting_user(request)
    try:
        store.revoke_team_token(
            member.user_id,
            authenticating_session=identity_access.authenticating_team_session(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    identity_access.clear_team_session_cookie(response)
    return {"ok": True}


@router.get("/api/team/space")
def team_space(
    request: Request,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> TeamSpaceResponse:
    identity_access.require_team_space()
    identity_access.acting_user(request)
    return TeamSpaceResponse(
        space_name=store.space_name, access_url=team_access_url(request.app.state.phone_access)
    )


@router.patch("/api/team/space")
def update_team_space(
    request: Request,
    body: TeamSpaceUpdateRequest,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> TeamSpaceResponse:
    identity_access.require_team_space()
    identity_access.acting_user(request)
    return TeamSpaceResponse(
        space_name=store.rename_space(body.name),
        access_url=team_access_url(request.app.state.phone_access),
    )


def _member_phone_access(request: Request, identity_access: IdentityAccess) -> PhoneAccess:
    identity_access.require_team_space()
    identity_access.acting_user(request)
    return request.app.state.phone_access


def _phone_access_response(state: PhoneAccessState) -> PhoneAccessResponse:
    return PhoneAccessResponse(
        status=state.status, login_url=state.login_url, address=state.address
    )


_OPERATOR_ADDRESS = PhoneAccessResponse(status="operator", login_url=None, address=None)


def _operator_tailscale_host() -> str | None:
    url = operator_access_url()
    host = urlsplit(url).hostname if url is not None else None
    return host if host is not None and host.endswith(".ts.net") else None


@router.get("/api/team/phone-access")
def phone_access_status(
    request: Request, *, identity_access: IdentityDependency
) -> PhoneAccessResponse:
    phone_access = _member_phone_access(request, identity_access)
    if operator_access_url() is not None:
        host = _operator_tailscale_host()
        if host is None:
            return _OPERATOR_ADDRESS
        return _phone_access_response(phone_access.operator_state(host))
    return _phone_access_response(phone_access.state(request.app.state.instance_metadata.port))


@router.post("/api/team/phone-access/start")
def start_phone_access(
    request: Request, *, identity_access: IdentityDependency, store: StoreDependency
) -> PhoneAccessResponse:
    phone_access = _member_phone_access(request, identity_access)
    if operator_access_url() is not None:
        raise HTTPException(status_code=409, detail="This team already has the operator's address.")
    try:
        state = phone_access.start(
            request.app.state.instance_metadata.port, node_hostname(store.space_name or "")
        )
    except PhoneAccessUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return _phone_access_response(state)


@router.put("/api/team/phone-access/token")
def set_phone_access_token(
    request: Request, body: PhoneAccessTokenRequest, *, identity_access: IdentityDependency
) -> PhoneAccessResponse:
    phone_access = _member_phone_access(request, identity_access)
    try:
        state = phone_access.set_token(
            body.token, request.app.state.instance_metadata.port, _operator_tailscale_host()
        )
    except PhoneAccessRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _phone_access_response(state)


@router.post("/api/team/phone-access/invites")
def create_phone_access_invite(
    request: Request, *, identity_access: IdentityDependency
) -> PhoneAccessInviteResponse:
    phone_access = _member_phone_access(request, identity_access)
    try:
        return PhoneAccessInviteResponse(
            invite_url=phone_access.create_invite(_operator_tailscale_host())
        )
    except PhoneAccessRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


__all__ = [
    "SpaceIdentityUpdateRequest",
    "TeamEnrollmentRequest",
    "TeamInvitationResponse",
    "TeamSessionExchangeRequest",
    "TeamSessionResponse",
    "TeamSpaceResponse",
    "TeamSpaceUpdateRequest",
    "create_team_invitation",
    "enroll_team_member",
    "exchange_team_session",
    "create_phone_access_invite",
    "get_identity",
    "logout_team_session",
    "phone_access_status",
    "revoke_team_credential",
    "revoke_team_session",
    "rotate_team_credential",
    "router",
    "set_phone_access_token",
    "start_phone_access",
    "team_invitations",
    "team_sessions",
    "update_identity",
    "update_team_space",
]
