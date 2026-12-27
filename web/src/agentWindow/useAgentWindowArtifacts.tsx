import { useEffect, useMemo, useRef, useState } from "react";
import { Download, ExternalLink, File } from "lucide-react";
import { ArtifactDownload } from "../artifacts/ArtifactDownload";
import { api } from "../core/api";
import { isDesktopRuntime } from "../core/desktopRuntime";
import type {
  AgentArtifactDescriptor,
  AgentTask,
  ProjectSnapshot,
  RunArtifactEntry,
} from "../core/types";
import { taskArtifacts, type TaskTranscriptLine } from "../agents/agentTasks";
import {
  InlineArtifact,
  InlineArtifactMissing,
  type InlineArtifactSelectionEvent,
} from "../artifacts/InlineArtifact";
import { inlineArtifactIds, isInlineViewable, turnArtifactFor } from "../artifacts/inlineArtifacts";
import {
  openArtifact as openArtifactPanel,
  openRepositoryFile as openRepositoryFilePanel,
} from "../artifacts/artifactViewerModel";
import {
  artifactReferenceId,
  isReferenceHrefCandidate,
  repositoryFileHrefTarget,
  resolveRepositoryFileHref,
  turnArtifactLocation,
  type RepositoryFileTarget,
} from "../core/repositoryFileLinks";
import { formatBytes } from "../chat/composerAttachments";
import type { AgentWindowEndpoints } from "./agentWindowEndpoints";
import type { CommentThread } from "../comments/types.ts";
import type { PickInlineThread } from "../artifacts/InlineArtifactPins";
import { ReferenceEmbed, resolveReference } from "./ReferenceEmbed";

export interface InlineComments {
  open(
    taskId: string,
    artifact: AgentArtifactDescriptor,
    event: InlineArtifactSelectionEvent,
  ): void;
  cancel(clear: () => void): void;
  versionChanged(artifact: AgentArtifactDescriptor): void;
  watch?(artifactId: string): () => void;
  threads?(artifactId: string): readonly CommentThread[];
  selectedThread?: string | null;
  pickThread?: PickInlineThread;
}

const INLINE_ARTIFACT_MAX_BYTES = 2 * 1024 * 1024;
const NO_REPOSITORIES: ProjectSnapshot["repositories"] = [];
const NO_CHAT_ARTIFACTS: readonly RunArtifactEntry[] = [];
export function useAgentWindowArtifacts({
  endpoints,
  chatId,
  relatedTasks,
  transcript,
  inlineComments = null,
  onRefreshTask,
  readOnly = false,
  allowArtifactComments = false,
  repositories = NO_REPOSITORIES,
  chatArtifacts = NO_CHAT_ARTIFACTS,
  openCode,
}: {
  endpoints: AgentWindowEndpoints;
  chatId: string;
  relatedTasks: AgentTask[];
  transcript: TaskTranscriptLine[];
  inlineComments?: InlineComments | null;
  onRefreshTask: (taskId: string) => Promise<AgentTask>;
  readOnly?: boolean;
  allowArtifactComments?: boolean;
  repositories?: ProjectSnapshot["repositories"];
  /** The chat's artifact list, whose names follow renames made anywhere. */
  chatArtifacts?: readonly RunArtifactEntry[];
  /** Opens a file of the project's code beside the chat; false leaves it to its preview. */
  openCode?: (projectId: string, target: RepositoryFileTarget) => Promise<boolean>;
}) {
  const names = useMemo(
    () => new Map(chatArtifacts.map((entry) => [entry.artifact_id, entry.name])),
    [chatArtifacts],
  );
  const shownName = (artifact: AgentArtifactDescriptor) =>
    names.get(artifact.artifact_id) ?? artifact.display_name ?? artifact.name;
  const taskById = useMemo(
    () => new Map(relatedTasks.map((task) => [task.operation_id, task])),
    [relatedTasks],
  );
  const ownerRef = useRef({ key: endpoints.scopeKey });
  if (ownerRef.current.key !== endpoints.scopeKey) ownerRef.current = { key: endpoints.scopeKey };
  const owner = ownerRef.current;
  const isCurrent = () => ownerRef.current === owner;
  useEffect(() => {
    ownerRef.current = owner;
    return () => {
      if (ownerRef.current === owner) ownerRef.current = { key: "" };
    };
  }, [owner]);

  const desktop = isDesktopRuntime() && endpoints.downloadArtifact !== null;
  // Embedded turns that aged out of the recent task list, fetched once on demand.
  // Kept here because a later bounded task-list refresh drops such tasks again.
  const [agedInlineArtifacts, setAgedInlineArtifacts] = useState<
    ReadonlyMap<string, AgentArtifactDescriptor[] | "loading">
  >(() => new Map());
  const [failedArtifactPreviews, setFailedArtifactPreviews] = useState<Set<string>>(
    () => new Set(),
  );
  const [artifactShellErrors, setArtifactShellErrors] = useState<Map<string, string>>(
    () => new Map(),
  );
  const [keepingArtifacts, setKeepingArtifacts] = useState<Set<string>>(() => new Set());
  const [repositoryFileErrors, setRepositoryFileErrors] = useState<Map<string, string>>(
    () => new Map(),
  );

  useEffect(() => {
    setAgedInlineArtifacts(new Map());
    setRepositoryFileErrors(new Map());
    setArtifactShellErrors(new Map());
    setFailedArtifactPreviews(new Set());
    setKeepingArtifacts(new Set());
  }, [endpoints.scopeKey]);
  const markArtifactPreviewFailed = (taskId: string, artifactId: string) => {
    setFailedArtifactPreviews((current) => {
      const next = new Set(current);
      next.add(`${taskId}:${artifactId}`);
      return next;
    });
  };

  const canOpenArtifact = (artifact: AgentArtifactDescriptor) =>
    artifact.available &&
    (artifact.can_open ||
      ((endpoints.projectId !== null || desktop) &&
        artifact.view === "pdf" &&
        artifact.can_download));
  const canEmbedArtifact = (artifact: AgentArtifactDescriptor) =>
    isInlineViewable(artifact) && (artifact.view !== "pdf" || endpoints.projectId !== null);

  const openArtifact = async (taskId: string, artifact: AgentArtifactDescriptor) => {
    if (!canOpenArtifact(artifact)) return;
    const key = `${taskId}:${artifact.artifact_id}`;
    setArtifactShellErrors((current) => withoutMapKey(current, key));
    try {
      await endpoints.openArtifact(taskId, artifact);
    } catch (error) {
      if (!isCurrent()) return;
      setArtifactShellErrors((current) =>
        withMapValue(
          current,
          key,
          `Open failed: ${error instanceof Error ? error.message : String(error)}`,
        ),
      );
    }
  };

  const desktopSave = (taskId: string, artifact: AgentArtifactDescriptor) => {
    const save = endpoints.downloadArtifact;
    return save ? () => save(taskId, artifact) : null;
  };

  const keepArtifact = async (taskId: string, artifact: AgentArtifactDescriptor) => {
    const key = `${taskId}:${artifact.artifact_id}`;
    if (!endpoints.canKeep || !artifact.can_keep || keepingArtifacts.has(key)) return;
    setKeepingArtifacts((current) => new Set(current).add(key));
    setArtifactShellErrors((current) => withoutMapKey(current, key));
    try {
      await api(endpoints.artifactUrl(taskId, artifact.artifact_id, "keep"), {
        method: "POST",
        body: JSON.stringify({}),
      });
      const task = await onRefreshTask(taskId);
      if (!isCurrent()) return;
      // An aged-out turn's embed reads its cached descriptors, which still offer Keep.
      setAgedInlineArtifacts((current) =>
        Array.isArray(current.get(taskId))
          ? new Map(current).set(taskId, taskArtifacts(task))
          : current,
      );
    } catch (error) {
      if (!isCurrent()) return;
      setArtifactShellErrors((current) =>
        withMapValue(current, key, error instanceof Error ? error.message : String(error)),
      );
    } finally {
      if (isCurrent())
        setKeepingArtifacts((current) => {
          const next = new Set(current);
          next.delete(key);
          return next;
        });
    }
  };

  // A repository file or saved artifact the reply references where it lives.
  const resolveOriginal = (href: string) => resolveReference(href, endpoints, repositories);
  const openFile = async (projectId: string, target: RepositoryFileTarget) => {
    if (openCode && (await openCode(projectId, target))) return;
    if (isCurrent())
      openRepositoryFilePanel({ projectId, path: target.path, line: target.line ?? undefined });
  };
  const openOriginal = async (messageId: string, href: string) => {
    const found = await resolveOriginal(href);
    if (!isCurrent()) return;
    if (found.kind === "unresolved") {
      setRepositoryFileErrors((current) => withMapValue(current, messageId, found.reason));
      return;
    }
    setRepositoryFileErrors((current) => withoutMapKey(current, messageId));
    if (found.kind === "artifact")
      openArtifactPanel({ projectId: found.projectId, artifactId: found.artifactId });
    else await openFile(found.projectId, found.target);
  };

  const openRepositoryFile = async (messageId: string, taskId: string, href: string) => {
    if (artifactReferenceId(href)) return openOriginal(messageId, href);
    const code = repositoryFileHrefTarget(href);
    if (openCode && endpoints.projectId && code && (await openCode(endpoints.projectId, code))) {
      if (isCurrent()) setRepositoryFileErrors((current) => withoutMapKey(current, messageId));
      return;
    }
    if (!isCurrent()) return;
    const resolution = resolveRepositoryFileHref(href, repositories);
    if (resolution.kind === "error") {
      // An answer may cite a file the turn itself wrote. That path is outside every
      // repository, so the artifact the task already registered owns the preview.
      // Only when no root claims the path. Several matching roots stay a visible
      // error, because the reader must not be handed a guess about which one won.
      const location = resolution.reason !== "ambiguous" ? turnArtifactLocation(href) : null;
      if (location) {
        // An older answer's task, or the turn it cites, has aged out of the recent
        // list, so fetch the exact task rather than refusing a citation the
        // transcript still displays.
        const loaded = new Map<string, AgentArtifactDescriptor[]>();
        const load = async (id: string) => {
          loaded.set(id, knownTaskArtifacts(id) ?? (await loadTaskArtifacts(id)));
        };
        await load(taskId);
        let found = turnArtifactFor(href, taskId, (id) => loaded.get(id));
        if (found?.loading) {
          await load(found.taskId);
          found = turnArtifactFor(href, taskId, (id) => loaded.get(id));
        }
        if (!isCurrent()) return;
        const artifact = found?.artifact;
        if (found && artifact) {
          const owner = found.taskId;
          setRepositoryFileErrors((current) => withoutMapKey(current, messageId));
          if (canOpenArtifact(artifact)) {
            await openArtifact(owner, artifact);
          } else {
            if (!taskById.has(owner))
              await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
            if (!isCurrent()) return;
            const card = document.getElementById(`artifact-${owner}-${artifact.artifact_id}`);
            card?.scrollIntoView({ block: "nearest" });
            card?.focus();
          }
          return;
        }
      }
      // A Space window's repositories are its member's projects', which its resolver reads.
      if (endpoints.referenceProject) return openOriginal(messageId, href);
      // A path no repository or turn folder owns, such as an API route, is an inert link.
      if (resolution.reason !== "no-match")
        setRepositoryFileErrors((current) => withMapValue(current, messageId, resolution.message));
      return;
    }

    setRepositoryFileErrors((current) => withoutMapKey(current, messageId));
    openRepositoryFilePanel({
      projectId: endpoints.projectId!,
      path: resolution.target.path,
      line: resolution.target.line ?? undefined,
    });
  };

  const artifactDownloadControl = (taskId: string, artifact: AgentArtifactDescriptor) =>
    artifact.can_download ? (
      <ArtifactDownload
        name={artifact.name}
        fileName={artifact.name}
        href={endpoints.artifactUrl(taskId, artifact.artifact_id, "download")}
        save={desktopSave(taskId, artifact)}
      >
        <Download size={12} />
        <span className="chat-inline-artifact-label">Download</span>
      </ArtifactDownload>
    ) : null;

  // A turn's own descriptors, or the ones an embed fetched after the turn aged out,
  // so a PDF the reply says is attached below keeps its card.
  const lineArtifacts = (line: TaskTranscriptLine) => {
    if (line.artifacts !== undefined || line.role !== "agent") return line.artifacts;
    const aged = agedInlineArtifacts.get(line.taskId);
    return Array.isArray(aged) ? aged : undefined;
  };

  // A task's descriptors from the recent list or the on-demand cache; undefined until loaded.
  const knownTaskArtifacts = (taskId: string) => {
    const task = taskById.get(taskId);
    if (task) return taskArtifacts(task);
    const aged = agedInlineArtifacts.get(taskId);
    return Array.isArray(aged) ? aged : undefined;
  };

  // The chat this transcript shows; an artifact is only ever shown in its origin chat.
  const transcriptChatId = chatId ?? relatedTasks.at(-1)?.request.chat_id ?? null;

  // A turn outside the recent list, fetched once and kept, since a later bounded
  // task-list refresh drops it again. A cited turn of another chat contributes nothing.
  const loadTaskArtifacts = (taskId: string): Promise<AgentArtifactDescriptor[]> => {
    setAgedInlineArtifacts((current) =>
      current.has(taskId) ? current : new Map(current).set(taskId, "loading"),
    );
    return onRefreshTask(taskId)
      .then((task) =>
        transcript.some((line) => line.taskId === taskId) ||
        task.request.chat_id === transcriptChatId
          ? taskArtifacts(task)
          : [],
      )
      .catch((): AgentArtifactDescriptor[] => [])
      .then((loaded) => {
        if (isCurrent()) setAgedInlineArtifacts((current) => new Map(current).set(taskId, loaded));
        return loaded;
      });
  };

  const renderInlineArtifact = (
    taskId: string,
    artifacts: AgentArtifactDescriptor[] | undefined,
    src: string,
    alt: string,
  ) => {
    const found = turnArtifactFor(src, taskId, (id) =>
      id === taskId && artifacts !== undefined ? artifacts : knownTaskArtifacts(id),
    );
    // Any other repository file or saved artifact shows from where it lives.
    if (!found)
      return isReferenceHrefCandidate(src) ? (
        <ReferenceEmbed
          key={src}
          href={src}
          title={alt}
          resolve={resolveOriginal}
          onExpandFile={(projectId, target) => void openFile(projectId, target)}
        />
      ) : null;
    const { artifact } = found;
    // An older reply's task, or the earlier turn it cites, has aged out of the recent
    // list, so fetch the exact task before deciding the artifact is missing.
    // Loading moves from the citing turn to the cited one; each loads on mount.
    if (found.loading)
      return renderArtifactPlayer(found.taskId, found.name, null, found.name, () => {
        if (!agedInlineArtifacts.has(found.taskId)) void loadTaskArtifacts(found.taskId);
      });
    if (artifact && !canEmbedArtifact(artifact))
      return (
        <InlineArtifactMissing
          name={found.name}
          attached={found.taskId === taskId ? "below" : "earlier"}
        />
      );
    if (!artifact || !canOpenArtifact(artifact)) return <InlineArtifactMissing name={found.name} />;
    return renderArtifactPlayer(
      found.taskId,
      found.name,
      artifact,
      names.get(artifact.artifact_id) ?? artifact.display_name ?? (alt.trim() || artifact.name),
    );
  };

  // Keyed by the cited name, so a loading embed becomes its artifact in the same
  // element: replacing the element let WebKit move the reader's scroll.
  const renderArtifactPlayer = (
    taskId: string,
    slot: string,
    artifact: AgentArtifactDescriptor | null,
    title: string,
    onLoadTask?: () => void,
  ) => {
    const key = `${taskId}:${artifact?.artifact_id}`;
    return (
      <InlineArtifact
        key={`${taskId}:${slot}`}
        projectId={endpoints.projectId}
        stateProfile={
          artifact && endpoints.artifactState ? endpoints.artifactState(artifact.artifact_id) : null
        }
        viewerUrl={
          artifact ? endpoints.artifactUrl(taskId, artifact.artifact_id, "viewer") : undefined
        }
        artifact={artifact}
        title={title}
        canComment={
          inlineComments !== null &&
          endpoints.canCommentArtifacts &&
          (!readOnly || allowArtifactComments)
        }
        keeping={keepingArtifacts.has(key)}
        actionError={artifactShellErrors.get(key)}
        onLoadTask={onLoadTask}
        onExpand={() => artifact && void openArtifact(taskId, artifact)}
        onKeep={
          endpoints.canKeep && artifact?.can_keep ? () => void keepArtifact(taskId, artifact) : null
        }
        download={artifact && artifactDownloadControl(taskId, artifact)}
        onSelection={(event) => artifact && inlineComments?.open(taskId, artifact, event)}
        onSelectionCancel={(clear) => inlineComments?.cancel(clear)}
        onVersionChange={() => artifact && inlineComments?.versionChanged(artifact)}
        watchThreads={inlineComments?.watch}
        threads={artifact ? inlineComments?.threads?.(artifact.artifact_id) : undefined}
        selectedThread={inlineComments?.selectedThread}
        onPickThread={inlineComments?.pickThread}
      />
    );
  };

  const renderArtifacts = (line: TaskTranscriptLine) => {
    const shown = lineArtifacts(line);
    if (!shown?.length) return null;
    return shown.map((artifact) => {
      // A reply that embeds an artifact shows it in place, with its actions.
      if (
        line.role === "agent" &&
        line.text &&
        canEmbedArtifact(artifact) &&
        canOpenArtifact(artifact) &&
        inlineArtifactIds(line.text, line.taskId, lineArtifacts(line) ?? []).has(
          artifact.artifact_id,
        )
      )
        return null;
      if (artifact.view === "video" && artifact.available && artifact.can_open)
        return renderArtifactPlayer(line.taskId, artifact.name, artifact, shownName(artifact));
      const taskUpdatedAt = taskById.get(line.taskId)?.updated_at ?? "";
      const previewFailed = failedArtifactPreviews.has(`${line.taskId}:${artifact.artifact_id}`);
      const unavailable = !artifact.available;
      const unavailableReason =
        (!artifact.available && artifact.unavailable_reason) ||
        (previewFailed ? "Preview unavailable" : null);
      const shellError = artifactShellErrors.get(`${line.taskId}:${artifact.artifact_id}`);
      return (
        <div
          className={`chat-artifact${unavailable ? " unavailable" : ""}`}
          key={artifact.artifact_id}
          id={`artifact-${line.taskId}-${artifact.artifact_id}`}
          tabIndex={-1}
        >
          {artifact.view === "image" &&
            artifact.size_bytes != null &&
            artifact.size_bytes <= INLINE_ARTIFACT_MAX_BYTES &&
            artifact.can_open &&
            !unavailable &&
            !previewFailed && (
              <button
                className="chat-artifact-inline"
                type="button"
                aria-label={`Open ${artifact.name}`}
                onClick={() => void openArtifact(line.taskId, artifact)}
              >
                <img
                  src={`${endpoints.artifactUrl(line.taskId, artifact.artifact_id, "content")}?task_updated_at=${encodeURIComponent(taskUpdatedAt)}`}
                  alt={artifact.name}
                  onError={() => markArtifactPreviewFailed(line.taskId, artifact.artifact_id)}
                />
              </button>
            )}
          <File size={14} />
          <span title={artifact.name}>
            {shownName(artifact)}
            {artifact.size_bytes != null && ` · ${formatBytes(artifact.size_bytes)}`}
            {(artifact.kept_at || artifact.kept_filename) && <em>Saved</em>}
          </span>
          {unavailableReason && <strong>{unavailableReason}</strong>}
          <div className="chat-artifact-actions">
            {canOpenArtifact(artifact) && (
              <button type="button" onClick={() => void openArtifact(line.taskId, artifact)}>
                <ExternalLink size={12} /> Open
              </button>
            )}
            {artifact.can_download && (
              <ArtifactDownload
                name={artifact.name}
                fileName={artifact.name}
                href={endpoints.artifactUrl(line.taskId, artifact.artifact_id, "download")}
                save={desktopSave(line.taskId, artifact)}
              >
                <Download size={12} /> Download
              </ArtifactDownload>
            )}
            {endpoints.canKeep && artifact.can_keep && (
              <button
                type="button"
                data-artifact-action="keep"
                disabled={keepingArtifacts.has(`${line.taskId}:${artifact.artifact_id}`)}
                onClick={() => void keepArtifact(line.taskId, artifact)}
              >
                Save to Artifacts
              </button>
            )}
          </div>
          {shellError && (
            <strong className="chat-artifact-shell-error" role="alert">
              {shellError}
            </strong>
          )}
        </div>
      );
    });
  };
  return { renderInlineArtifact, renderArtifacts, repositoryFileErrors, openRepositoryFile };
}
function withMapValue(map: Map<string, string>, key: string, value: string): Map<string, string> {
  const next = new Map(map);
  next.set(key, value);
  return next;
}

function withoutMapKey(map: Map<string, string>, key: string): Map<string, string> {
  if (!map.has(key)) return map;
  const next = new Map(map);
  next.delete(key);
  return next;
}
