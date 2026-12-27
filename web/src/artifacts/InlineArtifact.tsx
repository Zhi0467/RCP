import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  CloudOff,
  FileX,
  Maximize2,
  MessageSquarePlus,
  RefreshCw,
  TriangleAlert,
} from "lucide-react";
import { useResource, useRefreshRuntime } from "../core/useResource";
import type { ResourceProfile } from "../core/resourceStore";
import { resourceKeyId } from "../core/resourceStore";
import { artifactStateProfile, type InlineArtifactState } from "./artifactResources";
import { errorMessage } from "../core/errors";
import type { AgentArtifactDescriptor } from "../core/types";
import { INLINE_ARTIFACT_HEIGHT, inlineViewerUrl, type InlineSelection } from "./inlineArtifacts";
import { useInlineShell } from "./useInlineShell";
import type { CommentThread } from "../comments/types.ts";
import { useInlineArtifactPins, type PickInlineThread } from "./InlineArtifactPins";

const NO_THREADS: readonly CommentThread[] = [];

function useSpaceArtifactWatermark(
  projectId: string | null,
  profile: ResourceProfile<InlineArtifactState> | null,
) {
  const { store, scheduler } = useRefreshRuntime();
  const { project, name, ref, entity } = profile?.key ?? {};
  useEffect(() => {
    if (projectId !== null || project === undefined || name === undefined) return;
    return scheduler.watchAgentThreads((version, observation) =>
      store.observe(project, [{ name, ref, entity, version: version ?? "" }], observation),
    );
  }, [projectId, project, name, ref, entity, scheduler, store]);
}

export interface InlineArtifactSelectionEvent {
  selection: InlineSelection | null;
  initialText?: string;
  description: string;
  /** Where the comment window anchors, in the chat window's coordinates. */
  anchor: { left: number; right: number; top: number };
  /** The viewer says the origin cannot resume, so the edit needs a new session. */
  freshSession: boolean;
  /** The version the reader selected on, so a newer one refuses the edit. */
  version: string | null;
  clear: () => void;
}

interface InlineArtifactProps {
  projectId: string | null;
  /** Transient artifacts can use an owner-checked viewer directly, without project state. */
  viewerUrl?: string;
  stateProfile?: ResourceProfile<InlineArtifactState> | null;
  /** Null while the turn that owns it loads; the same element then shows it. */
  artifact: AgentArtifactDescriptor | null;
  title: string;
  /** Fetches the owning turn once, when an embed mounts without its artifact. */
  onLoadTask?: () => void;
  /** Whether this reader may stage comments; false in a read-only transcript. */
  canComment: boolean;
  keeping: boolean;
  /** Why the last Keep or Download of this artifact failed, shown in its caption. */
  actionError?: string;
  onExpand: () => void;
  onKeep: (() => void) | null;
  download: ReactNode;
  onSelection: (event: InlineArtifactSelectionEvent) => void;
  /** A selection is gone: cancelled in the frame (Escape, a click, a new drag) or comment
   * mode ended. `clear` is the one the selection was reported with. */
  onSelectionCancel: (clear: () => void) => void;
  /** A new version replaced the frame, so selections drawn on the old one are stale. */
  onVersionChange: () => void;
  watchThreads?: (artifactId: string) => () => void;
  threads?: readonly CommentThread[];
  selectedThread?: string | null;
  onPickThread?: PickInlineThread;
}

/** One artifact shown in place inside a reply: the viewer shell in a fixed-height frame.
 *
 * The frame has its final height before it loads, so loading, a refresh, or a new
 * version never moves the reply around it; taller content scrolls inside. */
export function InlineArtifact({
  projectId,
  stateProfile,
  viewerUrl,
  artifact,
  title,
  onLoadTask,
  canComment,
  keeping,
  actionError,
  onExpand,
  onKeep,
  download,
  onSelection,
  onSelectionCancel,
  onVersionChange,
  watchThreads,
  threads = NO_THREADS,
  selectedThread = null,
  onPickThread,
}: InlineArtifactProps) {
  const host = useRef<HTMLSpanElement>(null);
  const frame = useRef<HTMLIFrameElement>(null);
  const [near, setNear] = useState(false);
  const { store } = useRefreshRuntime();
  const owner = useId();
  const profile =
    stateProfile !== undefined
      ? stateProfile
      : projectId && artifact
        ? artifactStateProfile(projectId, artifact.artifact_id)
        : null;
  const activeProfile = near && artifact ? profile : null;
  const resource = useResource(`${projectId}:inline:${owner}`, activeProfile);
  useSpaceArtifactWatermark(projectId, activeProfile);
  const state = resource.value;
  const error = resource.error ? errorMessage(resource.error) : "";
  const [pageError, setPageError] = useState<{ message: string; count: number } | null>(null);
  // null until the reader presses the toggle; comment mode starts on.
  const [commentChoice, setCommentChoice] = useState(false);
  const onVersionChangeRef = useRef(onVersionChange);
  onVersionChangeRef.current = onVersionChange;
  const freshSessionRef = useRef(false);
  freshSessionRef.current = Boolean(state?.fresh_session_required);

  const loadTask = useRef(onLoadTask);
  loadTask.current = onLoadTask;
  useEffect(() => {
    loadTask.current?.();
  }, []);

  // A long chat mounts only the frames a reader is about to reach.
  useEffect(() => {
    const element = host.current;
    if (!element || near) return;
    if (typeof IntersectionObserver === "undefined") {
      setNear(true);
      return;
    }
    // The margin reaches past the chat's own scroll box only when that box is the root.
    let root = element.parentElement;
    while (root && !/auto|scroll/.test(getComputedStyle(root).overflowY)) root = root.parentElement;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setNear(true);
      },
      { root, rootMargin: "800px 0px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [near]);

  // A new version replaces the frame, so a comment staged on the old one has no
  // region left to point at.
  const shownVersion = useRef<string | null>(null);
  const currentVersion = state?.current_version ?? null;
  useEffect(() => {
    if (currentVersion === null) return;
    if (shownVersion.current !== null && shownVersion.current !== currentVersion)
      onVersionChangeRef.current();
    shownVersion.current = currentVersion;
    setPageError(null);
  }, [currentVersion]);

  const selectable =
    canComment &&
    (profile === null || Boolean(state?.can_comment)) &&
    (artifact?.view === "html" || artifact?.view === "image");
  // Derived, so a refresh that withdraws commenting (another edit reserving the
  // artifact) also ends comment mode, with no Done left to press.
  const commentMode = selectable && commentChoice;
  const pins = useInlineArtifactPins(frame, threads);
  const watch = useRef(watchThreads);
  watch.current = watchThreads;
  const watchedId = artifact?.artifact_id;
  useEffect(() => (watchedId ? watch.current?.(watchedId) : undefined), [watchedId]);
  const shell = useInlineShell(frame, commentMode, {
    onPageError: setPageError,
    onCancel: onSelectionCancel,
    onSelection: (event) =>
      onSelection({
        ...event,
        freshSession: freshSessionRef.current,
        version: shownVersion.current,
      }),
  });

  if (!artifact)
    return (
      <span ref={host} className="chat-inline-artifact">
        <span
          className="chat-inline-artifact-placeholder"
          style={{ height: INLINE_ARTIFACT_HEIGHT }}
          role="status"
          aria-label={`Loading ${title}`}
        />
        <span className="chat-inline-artifact-bar">
          <span className="chat-inline-artifact-name">{title}</span>
        </span>
      </span>
    );
  const resolvedViewer = profile === null ? (near ? viewerUrl : null) : state?.viewer_url;
  const source = resolvedViewer ? inlineViewerUrl(resolvedViewer) : null;
  const retryState = () => profile && store.invalidate(resourceKeyId(profile.key));
  const pageErrorText = pageError ? `This page hit an error: ${pageError.message}` : "";
  return (
    <span
      ref={host}
      className={`chat-inline-artifact ${artifact.view}${commentMode ? " commenting" : ""}`}
      data-artifact-id={artifact.artifact_id}
    >
      {/* One box from mount on: the frame goes inside it rather than replacing it,
          since WebKit moved the scroll when a box left the page and another took its place. */}
      <span
        className={source ? "chat-inline-artifact-box" : "chat-inline-artifact-placeholder"}
        style={{ height: INLINE_ARTIFACT_HEIGHT }}
        role={source ? undefined : error ? "alert" : "status"}
      >
        {source ? (
          <iframe
            ref={frame}
            key={`${state?.current_version}:${source}`}
            className="chat-inline-artifact-frame"
            src={source}
            title={title}
            onLoad={() => {
              shell.onLoad();
              pins.onLoad();
            }}
          />
        ) : (
          error && (
            <button aria-label="Retry artifact" title={error} onClick={retryState}>
              <RefreshCw size={14} />
            </button>
          )
        )}
      </span>
      <span className="chat-inline-artifact-bar">
        <span className="chat-inline-artifact-name" title={artifact.name}>
          {state?.name ?? title}
          {state && state.version_number > 1 && <em>v{state.version_number}</em>}
          {state?.live && (
            <em className={`chat-inline-artifact-live ${state.live}`}>
              {state.live === "live" ? "Live" : "Finished"}
            </em>
          )}
          {state?.editing_operation_id && <em>Editing…</em>}
        </span>
        {selectable && (
          <button
            type="button"
            className="chat-inline-artifact-comment"
            aria-pressed={commentMode}
            title={
              commentMode
                ? "Stop commenting and use the artifact"
                : "Select a part of this artifact to comment on it"
            }
            aria-label={commentMode ? "Done commenting" : "Comment on a part"}
            onClick={() => setCommentChoice(!commentMode)}
          >
            <MessageSquarePlus size={12} />
            <span className="chat-inline-artifact-label">{commentMode ? "Done" : "Comment"}</span>
          </button>
        )}
        <button type="button" onClick={onExpand} title="Open in the viewer" aria-label="Expand">
          <Maximize2 size={12} />
          <span className="chat-inline-artifact-label">Expand</span>
        </button>
        {onKeep && state?.can_keep !== false && (
          <button type="button" data-artifact-action="keep" disabled={keeping} onClick={onKeep}>
            Save to Artifacts
          </button>
        )}
        {download}
        {source && resource.stale && (
          <button
            type="button"
            className="chat-inline-artifact-refresh-trouble"
            aria-label="Couldn't refresh this artifact. Retry"
            title={`Couldn't refresh this artifact: ${error}`}
            onClick={retryState}
          >
            <CloudOff size={12} />
          </button>
        )}
        {pageError &&
          (selectable ? (
            <button
              type="button"
              className="chat-inline-artifact-page-error"
              data-artifact-action="fix"
              data-error-count={pageError.count}
              title={pageErrorText}
              aria-label="Ask to fix"
              onClick={(event) => {
                if (projectId !== null) {
                  onExpand();
                  return;
                }
                const rect = event.currentTarget.getBoundingClientRect();
                onSelection({
                  selection: null,
                  description: artifact.name,
                  initialText: pageErrorText,
                  anchor: { left: rect.left, right: rect.right, top: rect.top },
                  freshSession: freshSessionRef.current,
                  version: shownVersion.current,
                  clear: () => {},
                });
              }}
            >
              <TriangleAlert size={12} />
            </button>
          ) : (
            <span
              className="chat-inline-artifact-page-error"
              role="status"
              data-error-count={pageError.count}
              title={pageErrorText}
              aria-label={pageErrorText}
            >
              <TriangleAlert size={12} />
            </span>
          ))}
        {actionError && (
          <strong className="chat-inline-artifact-error" role="alert">
            {actionError}
          </strong>
        )}
      </span>
      {onPickThread && pins.pins(selectedThread, onPickThread)}
    </span>
  );
}

/** `attached` says where a PDF or download-only embed's card is: this reply or an earlier one. */
export function InlineArtifactMissing({
  name,
  attached,
}: {
  name: string;
  attached?: "below" | "earlier";
}) {
  return (
    <span className="chat-inline-artifact missing" role="status">
      <FileX size={12} aria-hidden="true" />{" "}
      {attached === "below"
        ? `${name} is attached below.`
        : attached === "earlier"
          ? `${name} is attached to an earlier reply.`
          : `${name} is not available.`}
    </span>
  );
}
