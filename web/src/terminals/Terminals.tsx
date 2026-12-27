import { useEffect, useRef, useState } from "react";
import { GitBranch, Plus, RefreshCw, SquareTerminal, TriangleAlert, X } from "lucide-react";
import { SidePane } from "../chat/SidePane";
import type { SidePaneLayout } from "../chat/useSidePane";
import { useCodeRepositories } from "../code/codeRequests";
import { api } from "../core/api";
import { resourceKeyId } from "../core/resourceStore";
import { useRefreshRuntime } from "../core/useResource";
import { useProjectResource } from "../projects/projectResources";
import { terminalsProfile, type TerminalResources } from "./terminalResources";
import { TerminalPane } from "./TerminalPane";
import type { TerminalSession } from "../core/types";
import "./terminals.css";

/** The shell each project last showed, so moving between chats keeps it. */
const lastShown = new Map<string, string>();

export function Terminals({
  projectId,
  chatId,
  codeBase,
  revision,
  layout,
  beside,
  onClose,
}: {
  projectId: string;
  chatId: string;
  /** The chat's code address, which names its worktree. */
  codeBase: string;
  revision: string;
  layout: SidePaneLayout;
  beside: boolean;
  onClose: () => void;
}) {
  const base = `/api/projects/${encodeURIComponent(projectId)}/terminals`;
  const { store } = useRefreshRuntime();
  const profile = terminalsProfile(projectId);
  const resource = useProjectResource(profile);
  const resourceId = resourceKeyId(profile.key);
  const repositories = resource.value?.repositories ?? [];
  const sessions = resource.value?.sessions ?? [];
  const setSessions = (update: (current: TerminalSession[]) => TerminalSession[]) => {
    const current = store.view<TerminalResources>(resourceId).value;
    store.write(resourceId, {
      repositories: current?.repositories ?? [],
      sessions: update(current?.sessions ?? []),
    });
  };
  const activeSnapshot = useRef<TerminalSession | null>(null);
  const [selected, setSelectedState] = useState<string | null>(null);
  const setSelected = (id: string | null) => {
    if (id) lastShown.set(projectId, id);
    setSelectedState(id);
  };
  const [adding, setAdding] = useState(false);
  const [pending, setPending] = useState(false);
  const loading = resource.loading;
  const [error, setError] = useState<string | null>(null);
  const [endedReason, setEndedReason] = useState<string | null>(null);
  const loadError = resource.error ? String(resource.error) : null;
  useEffect(() => {
    const listed = resource.value?.sessions;
    if (!listed) return;
    setSelectedState(
      (id) =>
        id ??
        (
          listed.find((session) => session.worktree_chat === chatId) ??
          listed.find((session) => session.session_id === lastShown.get(projectId)) ??
          listed[0]
        )?.session_id ??
        null,
    );
  }, [resource.value, chatId, projectId]);
  const code = useCodeRepositories(codeBase, revision).value?.repositories ?? [];

  const open = async (repositoryId: string, worktreeChat: string | null) => {
    setPending(true);
    setError(null);
    setEndedReason(null);
    try {
      const session = await api<TerminalSession>(base, {
        method: "POST",
        body: JSON.stringify({ repository_id: repositoryId, worktree_chat: worktreeChat }),
      });
      setSessions((current) => [
        ...current.filter((item) => item.session_id !== session.session_id),
        session,
      ]);
      setSelected(session.session_id);
      setAdding(false);
      store.invalidate(resourceId);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setPending(false);
    }
  };
  const end = async (session: TerminalSession) => {
    setPending(true);
    setError(null);
    try {
      await api(`${base}/${encodeURIComponent(session.session_id)}`, { method: "DELETE" });
      if (activeSnapshot.current?.session_id === session.session_id) {
        activeSnapshot.current = null;
        setSelected(null);
      }
      setSessions((current) => current.filter((item) => item.session_id !== session.session_id));
      store.invalidate(resourceId);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setPending(false);
    }
  };
  const refreshProbes = async () => {
    setPending(true);
    setError(null);
    try {
      await api(`${base}/probe`, { method: "POST" });
      store.invalidate(resourceId);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setPending(false);
    }
  };
  const liveActive = sessions.find((session) => session.session_id === selected);
  if (liveActive) activeSnapshot.current = liveActive;
  const active =
    liveActive ?? (activeSnapshot.current?.session_id === selected ? activeSnapshot.current : null);
  const choices = repositories.flatMap((repository) => {
    const worktree = code.find((item) => item.worktree && item.alias === repository.repository_id);
    return [
      ...(worktree ? [{ repository, path: worktree.root, worktreeChat: chatId }] : []),
      { repository, path: repository.path, worktreeChat: null },
    ].filter(
      (choice) =>
        !sessions.some(
          (session) =>
            session.repository_id === repository.repository_id &&
            session.worktree_chat === choice.worktreeChat,
        ),
    );
  });
  const choosing = !active || adding;
  const problem = error ?? loadError;

  return (
    <SidePane id="terminal-side" label="Terminal" layout={layout} beside={beside}>
      <header className="paper-bar">
        <div className="terminal-tabs" role="group" aria-label="Open terminals">
          {sessions.map((session) => {
            const shown = !adding && active?.session_id === session.session_id;
            const work = session.running_work.map((turn) => turn.title).join("; ");
            return (
              <span className={`terminal-tab${shown ? " selected" : ""}`} key={session.session_id}>
                <button
                  type="button"
                  aria-pressed={shown}
                  title={work ? `${session.path}\nWork running: ${work}` : session.path}
                  onClick={() => {
                    setAdding(false);
                    setEndedReason(null);
                    setSelected(session.session_id);
                  }}
                >
                  {session.worktree_chat ? <GitBranch size={13} /> : <SquareTerminal size={13} />}
                  <span>{session.repository_id}</span>
                  {work && <i className="terminal-work-mark" />}
                </button>
                <button
                  type="button"
                  className="terminal-tab-end"
                  aria-label={`End ${session.repository_id} terminal`}
                  title="End terminal"
                  disabled={pending}
                  onClick={() => void end(session)}
                >
                  <X size={13} />
                </button>
              </span>
            );
          })}
        </div>
        {choosing ? (
          <button
            type="button"
            className="icon-button"
            aria-label="Refresh terminals"
            title="Refresh"
            disabled={(loading && !loadError) || pending}
            onClick={() => void refreshProbes()}
          >
            <RefreshCw size={15} className={loading && !loadError ? "spin" : undefined} />
          </button>
        ) : null}
        {active && choices.length > 0 && (
          <button
            type="button"
            className="icon-button"
            aria-label="New terminal"
            title="New terminal"
            aria-pressed={adding}
            onClick={() => setAdding((value) => !value)}
          >
            <Plus size={16} />
          </button>
        )}
        <button
          type="button"
          className="icon-button"
          aria-label="Close terminal pane"
          title="Close"
          onClick={onClose}
        >
          <X size={16} />
        </button>
      </header>
      {problem && (
        <p className="terminal-note failed" role="alert">
          {problem}
        </p>
      )}
      {endedReason && (
        <p className="terminal-note" role="status">
          {endedReason}
        </p>
      )}
      {choosing && (
        <div className="terminal-choices" aria-busy={loading || undefined}>
          {choices.map(({ repository, path, worktreeChat }) => (
            <button
              type="button"
              className="button secondary terminal-repository"
              key={`${repository.repository_id}:${worktreeChat ?? ""}`}
              disabled={!repository.eligible || pending}
              onClick={() => void open(repository.repository_id, worktreeChat)}
            >
              <span className="terminal-repository-name">
                {worktreeChat ? <GitBranch size={16} /> : <SquareTerminal size={16} />}
                {repository.repository_id}
              </span>
              <code>{path}</code>
              {!repository.eligible && (
                <span className="terminal-unavailable">
                  {repository.unavailable_reason || repository.reason}
                </span>
              )}
            </button>
          ))}
        </div>
      )}
      {active && (
        <div className="terminal-active" hidden={adding}>
          {active.containment === "cooperative" && (
            <div className="terminal-protection-warning" role="alert">
              <TriangleAlert size={16} aria-hidden="true" />
              <strong>{active.protection_notice}</strong>
            </div>
          )}
          {active.running_work.length > 0 && (
            <div className="terminal-work-strip" role="status">
              Work running: {active.running_work.map((turn) => turn.title).join(" · ")}
            </div>
          )}
          <TerminalPane
            key={active.session_id}
            socketPath={`${base}/${encodeURIComponent(active.session_id)}/ws`}
            sessionMissing={!liveActive}
            onEnded={(reason) => {
              activeSnapshot.current = null;
              setSelected(null);
              setEndedReason(reason || null);
              setSessions((current) =>
                current.filter((session) => session.session_id !== active.session_id),
              );
              store.invalidate(resourceId);
            }}
          />
        </div>
      )}
    </SidePane>
  );
}
