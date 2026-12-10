import {
  ExternalLink,
  Laptop,
  Link2,
  Plus,
  RefreshCw,
  Smartphone,
  UserPlus,
  Users,
  X,
} from "lucide-react";
import qrcode from "qrcode-generator";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { CopyButton, copiedOr, useCopy } from "../core/CopyButton";
import { Avatar } from "../ui/Avatar";
import {
  createTeamDevicePairing,
  createTeamInvitation,
  loadSpaceUsers,
  loadTeamDevicePairing,
  loadTeamInvitations,
  loadTeamSessions,
  revokeTeamInvitation,
  revokeTeamSession,
} from "../core/api";
import type {
  PhoneAccess,
  SpaceUserSummary,
  TeamDevicePairing,
  TeamDevicePairingState,
  TeamInvitation,
  TeamInvitationIssue,
  TeamSession,
} from "../core/types";
import { isDesktopRuntime } from "../core/desktopRuntime";
import {
  DeviceNotificationControl,
  errorText,
  notificationStatusLabel,
} from "../desktop/NotificationDevices";
import {
  createPhonePairing,
  loadNotificationDevices,
  removeNotificationDevice,
  type NotificationDevice,
  type PhonePairing,
} from "../desktop/notificationDevicesModel";
import {
  PHONE_ACCESS_POLL_MS,
  createPhoneAccessInvite,
  loadPhoneAccess,
  phoneAccessPolls,
  phoneAccessView,
  savePhoneAccessToken,
  startPhoneAccess,
} from "../desktop/phoneAccessModel";

export const TAILSCALE_DOWNLOAD_URL = "https://tailscale.com/download";

export function SettingsHeading({ icon, title }: { icon: ReactNode; title: string }) {
  return (
    <header>
      <span>{icon}</span>
      <h2>{title}</h2>
    </header>
  );
}

export function MembersSettings({
  spaceName,
  viewerUserId,
}: {
  spaceName: string;
  viewerUserId: string | null;
}) {
  const [invitations, setInvitations] = useState<TeamInvitation[]>([]);
  const [members, setMembers] = useState<SpaceUserSummary[] | null>(null);
  const [issued, setIssued] = useState<TeamInvitationIssue | null>(null);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const copy = useCopy();

  useEffect(() => {
    let stopped = false;
    setLoading(true);
    setError(null);
    void Promise.all([loadTeamInvitations(), loadSpaceUsers()])
      .then(([nextInvitations, nextMembers]) => {
        if (stopped) return;
        setInvitations(nextInvitations);
        setMembers(nextMembers);
      })
      .catch(() => {
        if (!stopped) setError("Members and invitations could not be refreshed.");
      })
      .finally(() => {
        if (!stopped) setLoading(false);
      });
    return () => {
      stopped = true;
    };
  }, [refreshVersion]);

  const createInvitation = async () => {
    if (creating) return;
    setCreating(true);
    setError(null);
    copy.reset();
    try {
      const next = await createTeamInvitation();
      setIssued(next);
      setInvitations((current) => [
        next.invitation,
        ...current.filter((item) => item.invitation_id !== next.invitation.invitation_id),
      ]);
    } catch {
      setError("An invitation could not be created. Try again.");
    } finally {
      setCreating(false);
    }
  };

  const revokeInvitation = async (invitationId: string) => {
    setError(null);
    try {
      const revoked = await revokeTeamInvitation(invitationId);
      setInvitations((current) =>
        current.map((item) => (item.invitation_id === revoked.invitation_id ? revoked : item)),
      );
      setIssued((current) => (current?.invitation.invitation_id === invitationId ? null : current));
    } catch {
      setError("That invitation could not be revoked. Refresh and try again.");
    }
  };

  return (
    <section className="settings-section provider-path-settings space-people" data-people="members">
      <SettingsHeading icon={<Users size={16} />} title="Members" />
      <div className="provider-machine-list">
        <article className="provider-machine machine-card people-card" aria-busy={loading}>
          <header>
            <strong>{spaceName || "Team space"}</strong>
            {members && <span>{members.length} members</span>}
            <button
              className="icon-button"
              type="button"
              aria-label="Refresh members"
              title="Refresh"
              disabled={loading}
              onClick={() => setRefreshVersion((current) => current + 1)}
            >
              <RefreshCw size={14} />
            </button>
          </header>
          {members && <TeamMemberRoster members={members} currentUserId={viewerUserId} />}
          <div className="fold people-well">
            <div className="people-line">
              <Link2 size={14} aria-hidden="true" />
              <span>Invitations</span>
              <button
                className="button secondary compact"
                type="button"
                data-people-action="invite"
                disabled={creating}
                onClick={() => void createInvitation()}
              >
                <UserPlus size={14} aria-hidden="true" />
                {creating ? "Creating" : "New invite"}
              </button>
            </div>
            {issued && (
              <div className="people-code" aria-live="polite">
                <code tabIndex={0} aria-label={`Invitation code ${issued.code}`}>
                  {issued.code}
                </code>
                <span>Expires {formatInvitationTime(issued.invitation.expires_at)}</span>
                <CopyButton
                  className="button secondary compact"
                  iconSize={12}
                  text={invitationCopyBlock(issued)}
                  control={copy}
                >
                  {copiedOr("Copy")}
                </CopyButton>
                {copy.state === "failed" && (
                  <p role="alert">Select the code to copy it manually.</p>
                )}
              </div>
            )}
            <TeamInvitationLedger invitations={invitations} onRevoke={revokeInvitation} />
          </div>
          {error && (
            <p className="settings-error" role="alert">
              {error}
            </p>
          )}
        </article>
      </div>
    </section>
  );
}

export function TeamMemberRoster({
  members,
  currentUserId,
}: {
  members: SpaceUserSummary[];
  currentUserId: string | null;
}) {
  return (
    <ul className="fold people-well people-roster">
      {members.map((member) => {
        const name = member.display_name || "Unnamed member";
        return (
          <li key={member.user_id}>
            <Avatar userId={member.user_id} name={name} />
            <span>{name}</span>
            {member.user_id === currentUserId && <small>you</small>}
          </li>
        );
      })}
    </ul>
  );
}

export function TeamInvitationLedger({
  invitations,
  onRevoke,
}: {
  invitations: TeamInvitation[];
  onRevoke?: (invitationId: string) => void | Promise<void>;
}) {
  if (invitations.length === 0) return null;
  return (
    <ul className="people-ledger">
      {invitations.map((invitation) => (
        <li key={invitation.invitation_id}>
          <span>{invitation.status_label}</span>
          <time dateTime={invitation.expires_at}>
            {formatInvitationTime(invitation.expires_at)}
          </time>
          {onRevoke && invitation.can_revoke && (
            <button
              className="icon-button"
              type="button"
              onClick={() => void onRevoke(invitation.invitation_id)}
              aria-label={`Revoke invitation expiring ${formatInvitationTime(invitation.expires_at)}`}
              title="Revoke"
            >
              <X size={14} />
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

const DEVICE_PAIRING_POLL_MS = 4000;
const DEVICE_PAIRING_ENDED: Record<
  Exclude<TeamDevicePairingState, "waiting" | "consumed">,
  string
> = {
  expired: "The device code expired before a device connected. Issue a new one.",
  revoked: "The device code was withdrawn. Issue a new one.",
  locked: "The device code was locked after too many wrong attempts. Issue a new one.",
};

export function TeamDevicesSettings() {
  const [sessions, setSessions] = useState<TeamSession[]>([]);
  const [devices, setDevices] = useState<NotificationDevice[]>([]);
  const [loading, setLoading] = useState(true);
  const [revoking, setRevoking] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [guideOpen, setGuideOpen] = useState(false);
  const [pairing, setPairing] = useState<TeamDevicePairing | null>(null);
  const [issuing, setIssuing] = useState(false);

  useEffect(() => {
    let stopped = false;
    setLoading(true);
    setError(null);
    void Promise.all([loadTeamSessions(), loadNotificationDevices().catch(() => [])])
      .then(([next, nextDevices]) => {
        if (stopped) return;
        setSessions(next);
        setDevices(nextDevices);
      })
      .catch(() => {
        if (!stopped) setError("Devices could not be refreshed. Try again.");
      })
      .finally(() => {
        if (!stopped) setLoading(false);
      });
    return () => {
      stopped = true;
    };
  }, [refreshVersion]);

  useEffect(() => {
    if (!pairing) return;
    let stopped = false;
    const timer = window.setInterval(() => {
      void loadTeamDevicePairing(pairing.pairing_id)
        .then((state) => {
          if (stopped || state.status === "waiting") return;
          setPairing(null);
          if (state.status === "consumed") {
            setGuideOpen(false);
            setRefreshVersion((current) => current + 1);
          } else {
            setError(DEVICE_PAIRING_ENDED[state.status]);
          }
        })
        .catch(() => {});
    }, DEVICE_PAIRING_POLL_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [pairing]);

  const revoke = async (sessionId: string) => {
    setRevoking(sessionId);
    setError(null);
    try {
      await revokeTeamSession(sessionId);
      setRefreshVersion((current) => current + 1);
    } catch {
      setError("That device could not be signed out. Refresh and try again.");
    } finally {
      setRevoking(null);
    }
  };

  const issueCode = async () => {
    if (issuing) return;
    setIssuing(true);
    setError(null);
    try {
      setPairing(await createTeamDevicePairing());
    } catch {
      setError("A device code could not be issued. Try again.");
    } finally {
      setIssuing(false);
    }
  };

  return (
    <section
      className="settings-section provider-path-settings space-people"
      data-devices="team"
      aria-busy={loading}
    >
      <SettingsHeading icon={<Smartphone size={16} />} title="Devices" />
      <TeamSessionList
        sessions={sessions}
        devices={devices}
        revoking={revoking}
        onRevoke={revoke}
        onNotificationsChange={() => setRefreshVersion((current) => current + 1)}
      />
      {error && (
        <p className="settings-error" role="alert">
          {error}
        </p>
      )}
      {guideOpen ? (
        <TeamDeviceGuide
          pairing={pairing}
          issuing={issuing}
          onIssue={() => void issueCode()}
          onClose={() => {
            setGuideOpen(false);
            setPairing(null);
          }}
        />
      ) : (
        <button
          className="button secondary compact people-add"
          type="button"
          data-people-action="connect-device"
          onClick={() => setGuideOpen(true)}
        >
          <Plus size={14} aria-hidden="true" /> Connect a device
        </button>
      )}
    </section>
  );
}

/** The three things a new phone or laptop needs, in the order it needs them. */
function issueCodeButton(issuing: boolean, onIssue: () => void) {
  return (
    <button
      className="button primary compact"
      type="button"
      data-people-action="issue-code"
      disabled={issuing}
      onClick={onIssue}
    >
      {issuing ? "Issuing" : "Show code"}
    </button>
  );
}

export function OperatorDeviceGuide({
  pairing,
  issuing,
  onIssue,
  onClose,
}: {
  pairing: TeamDevicePairing | null;
  issuing: boolean;
  onIssue: () => void;
  onClose: () => void;
}) {
  const address = pairing?.connect_url?.split("/#")[0] ?? null;
  const issueButton = issueCodeButton(issuing, onIssue);
  return (
    <article className="provider-machine machine-card people-guide" aria-live="polite">
      <header>
        <strong>Connect a device</strong>
        <button
          className="icon-button"
          type="button"
          aria-label="Close"
          title="Close"
          onClick={onClose}
        >
          <X size={14} />
        </button>
      </header>
      <ol className="people-steps">
        <li>
          <span>Install Tailscale on the new device and sign in.</span>
          <a
            className="button secondary compact"
            href={TAILSCALE_DOWNLOAD_URL}
            target="_blank"
            rel="noreferrer"
          >
            Get Tailscale <ExternalLink size={12} aria-hidden="true" />
          </a>
        </li>
        <li>
          <span>
            Ask the person who runs the team server to share it with that Tailscale account.
          </span>
          {address && <code>{address}</code>}
        </li>
        <li>
          {pairing ? (
            <PairingCode
              pairing={pairing}
              note={
                pairing.connect_url
                  ? "Scan with the device's camera, or open the address and enter:"
                  : "Open this team space on the device, choose Connect this device, and enter:"
              }
            />
          ) : (
            <>
              <span>Show a one-time code for the device to scan or type.</span>
              {issueButton}
            </>
          )}
        </li>
      </ol>
    </article>
  );
}

export function TeamDeviceGuide({
  pairing,
  issuing,
  onIssue,
  onClose,
}: {
  pairing: TeamDevicePairing | null;
  issuing: boolean;
  onIssue: () => void;
  onClose: () => void;
}) {
  const [access, setAccess] = useState<PhoneAccess | null>(null);
  const [accessError, setAccessError] = useState<string | null>(null);
  const [inviteUrl, setInviteUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [token, setToken] = useState("");
  const autoIssued = useRef(false);
  const view = phoneAccessView(access);
  const polls = phoneAccessPolls(access);
  const ready = view.kind === "ready";

  useEffect(() => {
    let stopped = false;
    void loadPhoneAccess()
      .then((next) => {
        if (!stopped) setAccess(next);
      })
      .catch((failure: unknown) => {
        if (stopped) return;
        setAccessError(errorText(failure));
        setAccess({ status: "operator", login_url: null, address: null });
      });
    return () => {
      stopped = true;
    };
  }, []);

  useEffect(() => {
    if (!polls) return;
    let stopped = false;
    const timer = window.setInterval(() => {
      void loadPhoneAccess()
        .then((next) => {
          if (stopped) return;
          setAccess(next);
          setAccessError(null);
        })
        .catch((failure: unknown) => {
          if (!stopped) setAccessError(errorText(failure));
        });
    }, PHONE_ACCESS_POLL_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [polls]);

  const [inviteAttempt, setInviteAttempt] = useState(0);
  const [inviteFailed, setInviteFailed] = useState(false);
  useEffect(() => {
    if (!ready) return;
    let stopped = false;
    setInviteUrl(null);
    setInviteFailed(false);
    void createPhoneAccessInvite()
      .then(({ invite_url }) => {
        if (!stopped) setInviteUrl(invite_url);
      })
      .catch((failure: unknown) => {
        if (stopped) return;
        setInviteFailed(true);
        setAccessError(errorText(failure));
      });
    return () => {
      stopped = true;
    };
  }, [ready, inviteAttempt]);

  useEffect(() => {
    if (!ready || pairing || autoIssued.current) return;
    autoIssued.current = true;
    onIssue();
  }, [ready, pairing, onIssue]);

  const change = async (action: () => Promise<PhoneAccess>) => {
    if (busy) return;
    setBusy(true);
    setAccessError(null);
    try {
      setAccess(await action());
    } catch (failure) {
      setAccessError(errorText(failure));
    } finally {
      setBusy(false);
    }
  };
  const start = () => void change(startPhoneAccess);
  const saveToken = () =>
    void change(async () => {
      const next = await savePhoneAccessToken(token.trim());
      setToken("");
      return next;
    });

  if (view.kind === "operator") {
    return (
      <OperatorDeviceGuide
        pairing={pairing}
        issuing={issuing}
        onIssue={onIssue}
        onClose={onClose}
      />
    );
  }
  const issueButton = issueCodeButton(issuing, onIssue);
  return (
    <article className="provider-machine machine-card people-guide" aria-live="polite">
      <header>
        <strong>{view.kind === "setup" ? "Turn on phone access" : "Connect a device"}</strong>
        <button
          className="icon-button"
          type="button"
          aria-label="Close"
          title="Close"
          onClick={onClose}
        >
          <X size={14} />
        </button>
      </header>
      {(view.kind === "off" || view.kind === "unreachable") && (
        <ol className="people-steps">
          <li>
            <div className="people-access-row">
              <span>
                {view.kind === "off"
                  ? "Phones can't reach this server yet."
                  : "Phones can't reach this server right now."}
              </span>
              <button
                className="button primary compact"
                type="button"
                data-people-action="start-phone-access"
                disabled={busy}
                onClick={start}
              >
                {view.kind === "off" ? "Turn on phone access" : "Turn back on"}
              </button>
            </div>
          </li>
        </ol>
      )}
      {view.kind === "setup" && (
        <ol className="people-steps">
          <li className={view.signedIn ? "people-step-done" : undefined}>
            <span>Sign this server into your Tailscale account.</span>
            {view.loginUrl && (
              <div className="people-pairing">
                <QrCodeImage value={view.loginUrl} label={`QR code for ${view.loginUrl}`} />
                <a
                  className="people-access-link"
                  href={view.loginUrl}
                  target="_blank"
                  rel="noreferrer"
                >
                  {view.loginUrl}
                </a>
              </div>
            )}
          </li>
          <li>
            <span title="Tailscale admin console, Settings, Keys, Generate API access token. RCP uses it only to invite devices to this server.">
              Paste a Tailscale API access token so RCP can invite phones.
            </span>
            <form
              className="people-access-row"
              onSubmit={(event) => {
                event.preventDefault();
                saveToken();
              }}
            >
              <input
                type="password"
                autoComplete="off"
                placeholder="tskey-api-…"
                aria-label="Tailscale API access token"
                value={token}
                onChange={(event) => setToken(event.target.value)}
              />
              <button
                className="button primary compact"
                type="submit"
                data-people-action="save-phone-access-token"
                disabled={busy || !token.trim()}
              >
                Save
              </button>
            </form>
          </li>
        </ol>
      )}
      {view.kind === "ready" && (
        <ol className="people-steps">
          <li>
            <span title="Opens the Tailscale invite for this server. The phone installs Tailscale if it has none.">
              Scan to join this server's network.
            </span>
            <div className="people-pairing">
              {inviteUrl ? (
                <a href={inviteUrl} target="_blank" rel="noreferrer">
                  <QrCodeImage value={inviteUrl} label={`QR code for ${inviteUrl}`} />
                </a>
              ) : inviteFailed ? (
                <button
                  className="button compact secondary"
                  type="button"
                  onClick={() => {
                    setAccessError(null);
                    setInviteAttempt((attempt) => attempt + 1);
                  }}
                >
                  Try again
                </button>
              ) : (
                <span className="landing-team-qr" aria-busy="true" />
              )}
            </div>
          </li>
          <li>
            <span>Then scan to sign the phone in.</span>
            {pairing ? <PairingCode pairing={pairing} note={null} /> : issueButton}
          </li>
        </ol>
      )}
      {accessError && (
        <p className="settings-error" role="alert">
          {accessError}
        </p>
      )}
    </article>
  );
}

function PairingCode({ pairing, note }: { pairing: TeamDevicePairing; note: string | null }) {
  return (
    <div className="people-pairing">
      {pairing.connect_url && (
        <QrCodeImage value={pairing.connect_url} label={`QR code for ${pairing.connect_url}`} />
      )}
      {note && <span>{note}</span>}
      <code tabIndex={0} aria-label={`Device code ${pairing.code}`}>
        {pairing.code}
      </code>
      <small>Expires {formatInvitationTime(pairing.expires_at)}</small>
    </div>
  );
}

export function TeamSessionList({
  sessions,
  devices = [],
  revoking,
  onRevoke,
  onNotificationsChange = () => {},
}: {
  sessions: TeamSession[];
  devices?: NotificationDevice[];
  revoking: string | null;
  onRevoke: (sessionId: string) => void | Promise<void>;
  onNotificationsChange?: () => void;
}) {
  return (
    <div className="provider-machine-list">
      {sessions.map((session) => {
        const device = devices.find((item) => item.session_id === session.session_id) ?? null;
        return (
          <DeviceCard
            key={session.session_id}
            name={session.label}
            phone={/phone|ipad|android/i.test(session.label)}
            meta={
              session.is_current ? (
                "this device"
              ) : (
                <time
                  dateTime={session.last_seen_at}
                  title={`Connected ${formatInvitationTime(session.created_at)}`}
                >
                  seen {formatInvitationTime(session.last_seen_at)}
                </time>
              )
            }
            action={
              session.can_revoke && (
                <button
                  className="icon-button"
                  type="button"
                  disabled={revoking !== null}
                  onClick={() => void onRevoke(session.session_id)}
                  aria-label={`Sign out ${session.label}`}
                  title="Sign out"
                >
                  <X size={14} />
                </button>
              )
            }
          >
            {session.is_current ? (
              <DeviceNotificationControl device={device} onChange={onNotificationsChange} />
            ) : (
              <span className="people-line" title="Turn notifications on from that device.">
                {notificationStatusLabel(device)}
              </span>
            )}
          </DeviceCard>
        );
      })}
    </div>
  );
}

export function DeviceCard({
  name,
  phone,
  meta,
  action,
  children,
}: {
  name: string;
  phone: boolean;
  meta?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <article className="provider-machine machine-card people-card">
      <header>
        <strong>
          {phone ? (
            <Smartphone size={15} aria-hidden="true" />
          ) : (
            <Laptop size={15} aria-hidden="true" />
          )}
          {name}
        </strong>
        {meta && <span>{meta}</span>}
        {action}
      </header>
      <div className="fold people-well">{children}</div>
    </article>
  );
}

const PHONE_PAIRING_POLL_MS = 3000;

/**
 * A personal space has no sign-in, so its devices are notification targets:
 * this Mac and any notify-only phones. Phones have Remove, never Sign out.
 */
export function PersonalDevicesSettings() {
  const [devices, setDevices] = useState<NotificationDevice[]>([]);
  const [guideOpen, setGuideOpen] = useState(false);
  const [pairing, setPairing] = useState<PhonePairing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(() => {
    void loadNotificationDevices()
      .then(setDevices)
      .catch(() => setError("Devices could not be refreshed. Try again."));
  }, []);

  useEffect(refresh, [refresh]);

  useEffect(() => {
    if (!pairing) return;
    const timer = window.setInterval(refresh, PHONE_PAIRING_POLL_MS);
    return () => window.clearInterval(timer);
  }, [pairing, refresh]);

  const phones = devices.filter((device) => device.kind === "web_push");
  const mac = devices.find((device) => device.kind === "desktop") ?? null;

  const issueCode = async () => {
    setBusy(true);
    setError(null);
    try {
      setPairing(await createPhonePairing());
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (deviceId: string) => {
    setError(null);
    try {
      await removeNotificationDevice(deviceId);
    } catch (failure) {
      setError(errorText(failure));
    }
    refresh();
  };

  return (
    <section
      className="settings-section provider-path-settings space-people"
      data-devices="personal"
    >
      <SettingsHeading icon={<Smartphone size={16} />} title="Devices" />
      <div className="provider-machine-list">
        {isDesktopRuntime() && (
          <DeviceCard name="This Mac" phone={false} meta="this device">
            <DeviceNotificationControl device={mac} onChange={refresh} />
          </DeviceCard>
        )}
        {phones.map((phone) => (
          <DeviceCard
            key={phone.device_id}
            name="Phone"
            phone
            meta={
              <time dateTime={phone.created_at}>
                paired {formatInvitationTime(phone.created_at)}
              </time>
            }
            action={
              <button
                className="icon-button"
                type="button"
                aria-label="Remove phone"
                title="Remove"
                onClick={() => void remove(phone.device_id)}
              >
                <X size={14} />
              </button>
            }
          >
            <span className="people-line">{notificationStatusLabel(phone)}</span>
          </DeviceCard>
        ))}
      </div>
      {error && (
        <p className="settings-error" role="alert">
          {error}
        </p>
      )}
      {guideOpen ? (
        <PhoneGuide
          pairing={pairing}
          issuing={busy}
          onIssue={() => void issueCode()}
          onClose={() => {
            setGuideOpen(false);
            setPairing(null);
          }}
        />
      ) : (
        <button
          className="button secondary compact people-add"
          type="button"
          data-people-action="connect-device"
          onClick={() => setGuideOpen(true)}
        >
          <Plus size={14} aria-hidden="true" /> Connect a phone
        </button>
      )}
    </section>
  );
}

export function PhoneGuide({
  pairing,
  issuing,
  onIssue,
  onClose,
}: {
  pairing: PhonePairing | null;
  issuing: boolean;
  onIssue: () => void;
  onClose: () => void;
}) {
  const copy = useCopy();
  const command = pairing ? `tailscale serve --bg ${pairing.listener_port}` : null;
  return (
    <article className="provider-machine machine-card people-guide" aria-live="polite">
      <header>
        <strong>Connect a phone</strong>
        <button
          className="icon-button"
          type="button"
          aria-label="Close"
          title="Close"
          onClick={onClose}
        >
          <X size={14} />
        </button>
      </header>
      <ol className="people-steps">
        <li>
          <span>
            Install Tailscale on this Mac and on the phone, signed in to the same account.
          </span>
          <a
            className="button secondary compact"
            href={TAILSCALE_DOWNLOAD_URL}
            target="_blank"
            rel="noreferrer"
          >
            Get Tailscale <ExternalLink size={12} aria-hidden="true" />
          </a>
        </li>
        {pairing && command ? (
          <>
            <li>
              <span>Run this in Terminal on this Mac to give the phone an address.</span>
              <code>{command}</code>
              <CopyButton
                className="button secondary compact"
                iconSize={12}
                text={command}
                control={copy}
              >
                {copiedOr("Copy")}
              </CopyButton>
            </li>
            <li>
              <span>
                On the phone, open that address in Safari, tap Share, then Add to Home Screen. Open
                RCP from the Home Screen and enter:
              </span>
              <code tabIndex={0} aria-label={`Phone code ${pairing.code}`}>
                {pairing.code}
              </code>
              <small>Expires {formatInvitationTime(pairing.expires_at)}</small>
            </li>
          </>
        ) : (
          <li>
            <span>Start pairing to get the Terminal command and a one-time code.</span>
            <button
              className="button primary compact"
              type="button"
              data-people-action="issue-code"
              disabled={issuing}
              onClick={onIssue}
            >
              {issuing ? "Issuing" : "Start"}
            </button>
          </li>
        )}
      </ol>
    </article>
  );
}

export function invitationCopyBlock(issue: TeamInvitationIssue): string {
  return `${issue.space_name}\n${issue.code}\nExpires ${formatInvitationTime(issue.invitation.expires_at)}`;
}

export function formatInvitationTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(
    date,
  );
}

/** A QR code drawn as one SVG path, so no third-party markup is injected. */
export function QrCodeImage({ value, label }: { value: string; label: string }) {
  const qr = qrcode(0, "M");
  qr.addData(value);
  qr.make();
  const count = qr.getModuleCount();
  const quietZoneModules = 4;
  const size = count + quietZoneModules * 2;
  let path = "";
  for (let row = 0; row < count; row += 1) {
    for (let column = 0; column < count; column += 1) {
      if (qr.isDark(row, column)) {
        path += `M${column + quietZoneModules} ${row + quietZoneModules}h1v1h-1z`;
      }
    }
  }
  return (
    <svg
      className="landing-team-qr"
      viewBox={`0 0 ${size} ${size}`}
      role="img"
      aria-label={label}
      shapeRendering="crispEdges"
    >
      <rect width={size} height={size} fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  );
}
