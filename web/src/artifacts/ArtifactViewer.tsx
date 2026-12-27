import { chatDockScope, dockInScope, undockSent } from "../comments/react/CommentDock";
import { researchViewsProfile } from "../graph/researchViewResources";
import { CopyReferenceButton } from "../core/CopyReferenceButton";
import { graphTargetFromHash, projectViewHash } from "../core/graphTarget";
import type { ArtifactViewerState, GraphTargetRef } from "../core/types";
import { branchName } from "../core/branchNames";
import { GraphPicker } from "../graph/GraphPicker";
import { refsProfile } from "../graph/graphResources";
import { pickerMergeRequestBody, type BranchMergeRequest } from "../graph/mergePanel";
import { taskStatusProfile } from "../agents/taskResources";
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Download, MessageCircle, Minus, Pin, RefreshCw, X } from "lucide-react";
import { api } from "../core/api";
import {
  closeArtifactViewer,
  artifactGraphTarget,
  openArtifact,
  openEpisodeReport,
  publishDockedArtifact,
  useArtifactViewerHidden,
  useArtifactViewerTarget,
} from "./artifactViewerModel";
import {
  acceptsArtifactEditMessage,
  artifactCommentDockMessage,
  artifactOpenChatMessage,
  artifactVersionChanged,
  collapseViewer,
  toggleViewerFullscreen,
  parseViewerPlacement,
  type ViewerPlacement,
} from "./artifactViewerLayout";
import { artifactPopupTarget, storedArtifactViewerUrl } from "./artifactViewerRequests";
import { parseProjectHash } from "../experiments/experimentBoardModel";
import { listenDesktopEvent } from "../core/desktopRuntime";
import { ArtifactDownload, storedArtifactSave } from "./ArtifactDownload";
import { errorMessage } from "../core/errors";
import { useResource, useRefreshRuntime } from "../core/useResource";
import { resourceKeyId } from "../core/resourceStore";
import { artifactStateProfile } from "./artifactResources";
import { ArtifactName } from "./ArtifactName";
import { DeleteArtifactButton } from "./DeleteArtifactButton";
import {
  takeCommentThreadRequest,
  useCommentThreadRequest,
} from "../comments/commentThreadRequest";
import { repositoryFilePreviewUrl } from "../core/repositoryFileLinks";
import { DraggableWindow } from "../ui/DraggableWindow";
import "../styles/artifact-viewer.css";

const CodeWindow = lazy(() =>
  import("../code/CodePane").then((module) => ({ default: module.CodeWindow })),
);
const placementKey = "rcp:artifact-viewer-placement";
function readPlacement() {
  try {
    return parseViewerPlacement(localStorage.getItem(placementKey));
  } catch {
    return parseViewerPlacement(null);
  }
}

function writePlacement(next: ViewerPlacement) {
  try {
    localStorage.setItem(placementKey, JSON.stringify(next));
  } catch {
    /* Optional preference. */
  }
}

export function ArtifactViewer({ onMerge }: { onMerge?: BranchMergeRequest }) {
  const target = useArtifactViewerTarget();
  const hidden = useArtifactViewerHidden();
  const [placement, setPlacement] = useState(readPlacement);
  const { store } = useRefreshRuntime();
  const profile =
    target?.kind === "artifact" ? artifactStateProfile(target.projectId, target.artifactId) : null;
  const resource = useResource("artifact-viewer", profile);
  const state = target?.kind === "artifact" ? resource.value : null;
  const threadRequest = useCommentThreadRequest();
  const [linkedThread, setLinkedThread] = useState<{ artifactId: string; threadId: string } | null>(
    null,
  );
  useEffect(() => {
    if (target?.kind !== "artifact" || threadRequest?.targetId !== target.artifactId) return;
    const threadId = takeCommentThreadRequest(target.projectId, "artifact", target.artifactId);
    if (threadId) setLinkedThread({ artifactId: target.artifactId, threadId });
  }, [threadRequest, target]);
  const refs = useResource(
    "artifact-pin-refs",
    target?.kind === "artifact" ? refsProfile(target.projectId) : null,
  );
  useResource(
    "artifact-merge-tasks",
    onMerge && target?.kind === "artifact" ? taskStatusProfile(target.projectId) : null,
  );
  const [selectedPinTarget, setSelectedPinTarget] = useState<GraphTargetRef | null>(null);
  const [error, setError] = useState("");
  const [pinFailed, setPinFailed] = useState(false);
  const [editing, setEditing] = useState(false);
  const [pinning, setPinning] = useState(false);
  const [viewedVersion, setViewedVersion] = useState<string | null>(null);
  const [keeping, setKeeping] = useState(false);
  const [keepFailure, setKeepFailure] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const iframe = useRef<HTMLIFrameElement>(null);
  const refresh = () => {
    if (profile) store.invalidate(resourceKeyId(profile.key));
  };
  const requestGeneration = useRef(0);
  const updatePlacement = (next: ViewerPlacement) => {
    setPlacement(next);
    writePlacement(next);
  };
  const restore = useCallback(() => {
    setPlacement((current) => {
      const next = collapseViewer(current, false);
      writePlacement(next);
      return next;
    });
  }, []);

  useEffect(() => {
    requestGeneration.current += 1;
    previousVersion.current = null;
    setError("");
    setEditing(false);
    setViewedVersion(null);
    setKeeping(false);
    setKeepFailure(null);
    setPinning(false);
    setPinFailed(false);
    setSelectedPinTarget(null);
    if (target) setPlacement((current) => collapseViewer(current, false));
  }, [target]);

  useEffect(() => {
    let disposed = false;
    const unlisten = listenDesktopEvent<string>("rcp://open-artifact", async (url) => {
      if (disposed) return;
      const popup = artifactPopupTarget(
        url,
        window.location.origin,
        parseProjectHash(window.location.hash).projectId,
      );
      if (!popup) {
        console.warn("[rcp] dropped unrecognised artifact popup", url);
        return;
      }
      try {
        if (popup.kind === "artifact") openArtifact(popup);
        else await openEpisodeReport(popup);
      } catch (failure) {
        setError(errorMessage(failure));
      }
    });
    return () => {
      disposed = true;
      void unlisten.then((stop) => stop());
    };
  }, []);

  const collapsed = placement.collapsed;
  const previousVersion = useRef<string | null>(null);
  useEffect(() => {
    if (state && artifactVersionChanged(previousVersion.current, state.current_version))
      setReload((value) => value + 1);
    previousVersion.current = state?.current_version ?? null;
    setEditing(Boolean(state?.editing_operation_id));
  }, [state]);
  useEffect(() => {
    if (!target || (target.kind !== "artifact" && target.kind !== "space-artifact")) return;
    const message = (event: MessageEvent) => {
      const comments = artifactCommentDockMessage(
        event,
        iframe.current?.contentWindow,
        window.location.origin,
      );
      if (comments) {
        const scope = chatDockScope(
          target.kind === "artifact" ? target.projectId : "space",
          comments.chatId,
        );
        if (comments.sent)
          undockSent(
            scope,
            comments.threads.map((thread) => thread.thread_id),
          );
        else dockInScope(scope, comments.threads);
        return;
      }
      if (target.kind !== "artifact") return;
      const chat = artifactOpenChatMessage(
        event,
        iframe.current?.contentWindow,
        window.location.origin,
      );
      if (chat) {
        window.location.hash = chat;
        return;
      }
      if (
        !acceptsArtifactEditMessage(
          event,
          iframe.current?.contentWindow,
          window.location.origin,
          target.artifactId,
        )
      )
        return;
      setEditing(true);
      store.invalidate(
        resourceKeyId(artifactStateProfile(target.projectId, target.artifactId).key),
      );
    };
    window.addEventListener("message", message);
    return () => window.removeEventListener("message", message);
  }, [target, store]);

  const title = !target
    ? null
    : target.kind === "repository"
      ? target.path.split("/").pop() || target.path
      : target.kind === "space-artifact"
        ? target.name
        : (state?.name ?? "Artifact");
  // A docked viewer is an item in the project's dock, which the workspace renders.
  useEffect(() => {
    publishDockedArtifact(collapsed && title ? { title, restore } : null);
  }, [collapsed, title, restore]);
  useEffect(() => () => publishDockedArtifact(null), []);

  if (!target || !title || collapsed || hidden) return null;
  const targetKey =
    target.kind === "repository"
      ? target.path
      : target.kind === "space-artifact"
        ? target.viewerUrl
        : target.artifactId;
  const source =
    target.kind === "repository"
      ? repositoryFilePreviewUrl(target.projectId, { path: target.path, line: target.line ?? null })
      : target.kind === "space-artifact"
        ? target.viewerUrl
        : state?.media_type === "application/pdf"
          ? storedArtifactViewerUrl(target.projectId, target.artifactId)
          : state?.viewer_url && versionViewerUrl(state, viewedVersion);
  const linked =
    target.kind === "artifact" && linkedThread?.artifactId === target.artifactId
      ? `#comment=${encodeURIComponent(linkedThread.threadId)}`
      : "";
  const keep = async () => {
    if (target.kind !== "artifact") return;
    const generation = requestGeneration.current;
    setKeeping(true);
    setKeepFailure(null);
    try {
      await api(
        `/api/projects/${encodeURIComponent(target.projectId)}/artifacts/${encodeURIComponent(target.artifactId)}/keep`,
        { method: "POST" },
      );
      if (generation !== requestGeneration.current) return;
      refresh();
    } catch (failure) {
      if (generation === requestGeneration.current) setKeepFailure(errorMessage(failure));
    } finally {
      if (generation === requestGeneration.current) setKeeping(false);
    }
  };
  const pinTarget: GraphTargetRef =
    selectedPinTarget ??
    (state?.pin_branch_id ? { kind: "branch", branch_id: state.pin_branch_id } : { kind: "main" });
  const pinBranchId = pinTarget.kind === "branch" ? pinTarget.branch_id : null;
  const pinned = state?.pinned_branch_ids.includes(pinBranchId ?? "") ?? false;
  const pinName = branchName(refs.value, pinTarget);
  const pinLabel = pinned ? `Open pin on ${pinName}` : `Pin in Artifacts on ${pinName}`;
  const pin = async () => {
    if (target.kind !== "artifact" || !state?.can_pin || pinning) return;
    if (pinned) {
      const pinHash = projectViewHash(target.projectId, pinTarget, "artifacts", {
        pinId: target.artifactId,
      });
      // Assigning the current hash fires no event, yet the pin may be unselected.
      if (window.location.hash === pinHash) window.dispatchEvent(new HashChangeEvent("hashchange"));
      else window.location.hash = pinHash;
      closeArtifactViewer();
      return;
    }
    const generation = requestGeneration.current;
    setPinning(true);
    try {
      await api(`/api/projects/${encodeURIComponent(target.projectId)}/research-views`, {
        method: "POST",
        body: JSON.stringify({ artifact_id: target.artifactId, branch_id: pinBranchId }),
      });
      store.invalidate(resourceKeyId(researchViewsProfile(target.projectId, pinBranchId).key));
      store.invalidate(
        resourceKeyId(artifactStateProfile(target.projectId, target.artifactId).key),
      );
      if (generation === requestGeneration.current) setPinFailed(false);
    } catch {
      if (generation === requestGeneration.current) setPinFailed(true);
    } finally {
      if (generation === requestGeneration.current) setPinning(false);
    }
  };
  if (target.kind === "repository" && target.code)
    return (
      <DraggableWindow
        className="artifact-viewer"
        kind="detail"
        viewer={{ placement, onChange: updatePlacement }}
        focusRequestToken={targetKey}
      >
        <Suspense fallback={null}>
          <CodeWindow
            key={target.projectId}
            target={target}
            placement={placement}
            onPlace={updatePlacement}
          />
        </Suspense>
      </DraggableWindow>
    );
  return (
    <DraggableWindow
      className="artifact-viewer"
      kind="detail"
      viewer={{ placement, onChange: updatePlacement }}
      focusRequestToken={targetKey}
    >
      <header
        style={
          error || resource.error ? { borderBottom: "2px solid var(--danger, #b42318)" } : undefined
        }
        className="artifact-viewer-header"
        data-drag-handle
        tabIndex={0}
        aria-label="Artifact title bar"
        aria-keyshortcuts="Enter Space"
        onKeyDown={(event) => {
          if (event.target !== event.currentTarget || !["Enter", " "].includes(event.key)) return;
          event.preventDefault();
          updatePlacement(toggleViewerFullscreen(placement));
        }}
      >
        {Boolean(error || resource.error) && (
          <button
            className="artifact-viewer-control"
            aria-label="Retry artifact"
            title={error || errorMessage(resource.error)}
            onClick={() => {
              setError("");
              refresh();
            }}
          >
            <RefreshCw size={16} />
          </button>
        )}
        <strong title={title}>
          {target.kind === "artifact" && state ? (
            <ArtifactName
              projectId={target.projectId}
              artifactId={target.artifactId}
              name={title}
              inHandle
            />
          ) : (
            title
          )}
        </strong>
        {state?.live && (
          <span className={`artifact-viewer-status ${state.live}`}>
            {state.live === "live" ? "Live" : "Finished"}
          </span>
        )}
        {state && (
          <ArtifactVersionPicker
            versions={state.versions}
            shown={viewedVersion ?? state.current_version}
            onShow={setViewedVersion}
          />
        )}
        {target.kind === "artifact" && state && !error && (
          <CopyReferenceButton
            projectId={target.projectId}
            graphTarget={
              state.thread_href != null
                ? artifactGraphTarget(state.thread_href)
                : graphTargetFromHash(window.location.hash)
            }
            reference={{ kind: "artifact", artifact_id: target.artifactId }}
            className="artifact-viewer-control"
          />
        )}
        {target.kind === "artifact" && state?.can_pin && (
          <>
            <button
              className="artifact-viewer-control pin-view-action"
              aria-label={pinLabel}
              title={pinLabel}
              aria-pressed={pinned}
              style={pinFailed && !pinned ? { borderColor: "var(--danger, #b42318)" } : undefined}
              disabled={pinning}
              onClick={() => void pin()}
            >
              <Pin size={16} />
            </button>
            <GraphPicker
              compact
              projectId={target.projectId}
              refs={refs.value ?? (refs.error ? null : undefined)}
              activeRef={pinTarget}
              unavailable={Boolean(refs.error) || pinning}
              onSelect={(next) => {
                setSelectedPinTarget(next);
                setPinFailed(false);
              }}
              onRefUpdated={() =>
                store.invalidate(resourceKeyId(refsProfile(target.projectId).key))
              }
              onMerge={
                onMerge
                  ? (source, requestId, confirmUnfinishedJobs) =>
                      onMerge(
                        source,
                        pickerMergeRequestBody(confirmUnfinishedJobs),
                        requestId,
                        target.projectId,
                      )
                  : undefined
              }
            />
          </>
        )}
        {editing && <span role="status">Editing</span>}
        {state?.can_keep && (
          <button
            disabled={keeping}
            className={`artifact-viewer-control${keepFailure ? " artifact-action-failed" : ""}`}
            title={keepFailure ?? undefined}
            onClick={() => void keep()}
          >
            Keep
          </button>
        )}
        {state?.thread_href && (
          <a
            className="artifact-viewer-control"
            href={state.thread_href}
            aria-label="Source agent"
            title="Source agent"
          >
            <MessageCircle size={16} />
          </a>
        )}
        {target.kind === "artifact" && state && (
          <ArtifactDownload
            key={`download:${state.artifact_id}`}
            save={storedArtifactSave(target.projectId, state.artifact_id, state.download_name)}
            name={state.name}
            fileName={state.download_name}
            className="artifact-viewer-control"
            href={state.download_url}
          >
            <Download size={16} />
          </ArtifactDownload>
        )}
        {target.kind === "artifact" && state?.can_delete && (
          <DeleteArtifactButton
            key={target.artifactId}
            projectId={target.projectId}
            artifactId={target.artifactId}
            label="Delete artifact"
            className="artifact-viewer-control"
            iconSize={16}
          />
        )}
        <button
          className="artifact-viewer-control"
          onClick={() => updatePlacement(collapseViewer(placement, true))}
          aria-label="Dock viewer"
          title="Dock viewer"
        >
          <Minus size={16} />
        </button>
        <button
          className="artifact-viewer-control"
          onClick={closeArtifactViewer}
          aria-label="Close viewer"
          title="Close viewer"
        >
          <X size={16} />
        </button>
      </header>
      {source ? (
        <iframe
          ref={iframe}
          key={`${targetKey}:${reload}`}
          src={source && source + linked}
          title={title}
        />
      ) : target.kind === "artifact" && state ? (
        <ArtifactDownload
          key={state.artifact_id}
          save={storedArtifactSave(target.projectId, state.artifact_id, state.download_name)}
          name={state.name}
          fileName={state.download_name}
          className="artifact-viewer-file"
          href={state.download_url}
        >
          Download {title}
        </ArtifactDownload>
      ) : (
        <div className="artifact-viewer-loading" role="status">
          Loading…
        </div>
      )}
    </DraggableWindow>
  );
}

function ArtifactVersionPicker({
  versions,
  shown,
  onShow,
}: {
  versions: ArtifactViewerState["versions"];
  shown: string;
  onShow: (versionId: string) => void;
}) {
  if (versions.length < 2) return <span>v{versions.length}</span>;
  return (
    <select
      className="artifact-version-picker"
      aria-label="Version"
      value={shown}
      onChange={(event) => onShow(event.target.value)}
    >
      {versions
        .map((version, index) => (
          <option key={version.version_id} value={version.version_id}>
            v{index + 1}
          </option>
        ))
        .reverse()}
    </select>
  );
}

function versionViewerUrl(
  state: Pick<ArtifactViewerState, "viewer_url" | "current_version">,
  versionId: string | null,
): string | null {
  if (!state.viewer_url || !versionId || versionId === state.current_version)
    return state.viewer_url;
  const url = new URL(state.viewer_url, window.location.origin);
  url.searchParams.set("version_id", versionId);
  return url.pathname + url.search;
}
