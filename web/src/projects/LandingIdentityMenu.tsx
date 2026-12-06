import {
  ChevronDown,
  ChevronRight,
  Link2,
  Pencil,
  Plus,
  Smartphone,
  UserRound,
  Users,
} from "lucide-react";
import { CopyButton, useCopy, type CopyControl } from "../core/CopyButton";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { loadSpaceUsers, loadTeamSessions } from "../core/api";
import { listDesktopTeamConnections, type TeamConnectionMetadata } from "../core/desktopRuntime";
import type { IdentityResponse } from "../core/types";
import { Avatar } from "../ui/Avatar";

export type ProfileSettingsSection = "members" | "devices";

interface Props {
  identity: IdentityResponse | null;
  identityError: string | null;
  onRequestName: () => Promise<boolean> | void;
  onAddTeamSpace?: () => void;
  onOpenSettings?: (section: ProfileSettingsSection) => void;
  /** Inside a project the trigger shows the initial alone. */
  compact?: boolean;
}

interface ProfileCardProps {
  identity: IdentityResponse;
  identityError: string | null;
  copy: CopyControl;
  onEdit: () => void;
  onOpen?: (section: ProfileSettingsSection) => void;
  onAddTeamSpace?: () => void;
  teamSpaces?: TeamConnectionMetadata[];
  counts?: { members: number; devices: number } | null;
}

export function ProfileCard({
  identity,
  identityError,
  copy,
  onEdit,
  onOpen,
  onAddTeamSpace,
  teamSpaces = [],
  counts = null,
}: ProfileCardProps) {
  const displayName = identity.user.display_name ?? "";
  const userId = identity.user.user_id;
  const spaceLabel =
    identity.space_kind === "personal" ? "Personal space" : identity.space_name || "Team space";
  const role = identity.user.identity_kind === "local_owner" ? "Owner" : "Member";
  return (
    <div className="profile-card" data-identity-record="profile-card">
      <div className="profile-card-person">
        <Avatar className="large" userId={userId} name={displayName} />
        <span>
          <strong>{displayName}</strong>
          <small>
            {spaceLabel} · {role}
          </small>
        </span>
      </div>
      {copy.state === "failed" && (
        <p className="profile-card-error" role="alert">
          Select the user ID to copy it manually.
        </p>
      )}
      {identityError && (
        <p className="profile-card-error" role="alert">
          {identityError}
        </p>
      )}
      <div className="profile-card-rows">
        {identity.space_kind === "team" && onOpen && (
          <ProfileRow
            icon={<Users size={15} />}
            label="Members"
            count={counts?.members}
            onClick={() => onOpen("members")}
          />
        )}
        {onOpen && (
          <ProfileRow
            icon={<Smartphone size={15} />}
            label="Devices"
            count={counts?.devices}
            onClick={() => onOpen("devices")}
          />
        )}
        {identity.space_kind === "personal" &&
          teamSpaces.map((connection) => (
            <div className="profile-card-row static" key={connection.connection_id}>
              <Link2 size={15} aria-hidden="true" />
              <span>{connection.display_name}</span>
            </div>
          ))}
        {identity.space_kind === "personal" && onAddTeamSpace && (
          <ProfileRow icon={<Plus size={15} />} label="Add team space" onClick={onAddTeamSpace} />
        )}
      </div>
      <div className="profile-card-rows">
        <button
          className="profile-card-row"
          type="button"
          data-identity-action="edit"
          onClick={onEdit}
        >
          <Pencil size={15} aria-hidden="true" />
          <span>Rename</span>
        </button>
        <CopyButton
          className="profile-card-row"
          data-identity-action="copy-id"
          label="Copy user ID"
          iconSize={15}
          text={userId}
          control={copy}
        >
          {(state) => (
            <>
              <span>User ID</span>
              <em title={userId}>{state === "copied" ? "Copied" : shortId(userId)}</em>
            </>
          )}
        </CopyButton>
      </div>
    </div>
  );
}

function ProfileRow({
  icon,
  label,
  count,
  onClick,
}: {
  icon: ReactNode;
  label: string;
  count?: number;
  onClick: () => void;
}) {
  return (
    <button className="profile-card-row" type="button" data-profile-row={label} onClick={onClick}>
      {icon}
      <span>{label}</span>
      {count !== undefined && <em>{count}</em>}
      <ChevronRight size={14} aria-hidden="true" />
    </button>
  );
}

function shortId(userId: string): string {
  return userId.length > 18 ? `${userId.slice(0, 8)}…${userId.slice(-7)}` : userId;
}

export function LandingIdentityMenu({
  identity,
  identityError,
  onRequestName,
  onAddTeamSpace,
  onOpenSettings,
  compact = false,
}: Props) {
  const [open, setOpen] = useState(false);
  const copy = useCopy();
  const resetCopy = copy.reset;
  const [teamSpaces, setTeamSpaces] = useState<TeamConnectionMetadata[]>([]);
  const [counts, setCounts] = useState<{ members: number; devices: number } | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const displayName = identity?.user.display_name?.trim() ?? "";
  const namedIdentity = identity && displayName ? identity : null;
  const spaceLabel = identity?.space_kind === "team" ? "Team space" : "Personal space";
  const spaceKind = identity?.space_kind;

  useEffect(() => {
    if (namedIdentity) return;
    setOpen(false);
    resetCopy();
  }, [namedIdentity, resetCopy]);

  useEffect(() => {
    if (!open) return;
    const closeOnPointerDown = (event: PointerEvent) => {
      if (event.target instanceof Node && rootRef.current?.contains(event.target)) return;
      setOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      triggerRef.current?.focus();
    };
    document.addEventListener("pointerdown", closeOnPointerDown);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnPointerDown);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    let stopped = false;
    if (spaceKind === "personal") {
      void listDesktopTeamConnections()
        .then((next) => {
          if (!stopped) setTeamSpaces(next);
        })
        .catch(() => {
          if (!stopped) setTeamSpaces([]);
        });
    } else if (spaceKind === "team") {
      void Promise.all([loadSpaceUsers(), loadTeamSessions()])
        .then(([members, sessions]) => {
          if (!stopped) setCounts({ members: members.length, devices: sessions.length });
        })
        .catch(() => {
          if (!stopped) setCounts(null);
        });
    }
    return () => {
      stopped = true;
    };
  }, [open, spaceKind]);

  const requestName = () => {
    setOpen(false);
    void onRequestName();
  };

  return (
    <div
      className={`landing-identity-menu${identityError ? " has-error" : ""}${compact ? " compact" : ""}`}
      ref={rootRef}
    >
      <button
        className="landing-identity-trigger"
        type="button"
        ref={triggerRef}
        aria-haspopup={namedIdentity ? "dialog" : undefined}
        aria-expanded={namedIdentity ? open : undefined}
        aria-controls={namedIdentity ? panelId : undefined}
        aria-label={compact ? (namedIdentity ? displayName : "Sign in") : undefined}
        onClick={() => {
          if (!namedIdentity) {
            requestName();
            return;
          }
          resetCopy();
          setOpen((current) => !current);
        }}
      >
        {namedIdentity ? (
          <Avatar userId={namedIdentity.user.user_id} name={displayName} />
        ) : (
          <span className="landing-identity-avatar" aria-hidden="true">
            <UserRound size={14} />
          </span>
        )}
        {!compact && (
          <span className="landing-identity-trigger-copy">
            <strong>{namedIdentity ? displayName : "Sign in"}</strong>
            {namedIdentity && <small>{spaceLabel}</small>}
          </span>
        )}
        {namedIdentity && !compact && <ChevronDown size={14} aria-hidden="true" />}
      </button>

      {identityError && (
        <span className="landing-identity-trigger-error" role="alert">
          {identityError}
        </span>
      )}

      {namedIdentity && (
        <section
          className="landing-identity-panel"
          id={panelId}
          role="dialog"
          aria-modal="false"
          aria-label="Your profile"
          hidden={!open}
        >
          <ProfileCard
            identity={namedIdentity}
            identityError={identityError}
            copy={copy}
            onEdit={requestName}
            onOpen={
              onOpenSettings &&
              ((section) => {
                setOpen(false);
                onOpenSettings(section);
              })
            }
            onAddTeamSpace={
              onAddTeamSpace &&
              (() => {
                setOpen(false);
                onAddTeamSpace();
              })
            }
            teamSpaces={teamSpaces}
            counts={counts}
          />
        </section>
      )}
    </div>
  );
}
