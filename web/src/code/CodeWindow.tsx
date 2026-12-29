import { useLayoutEffect, useMemo, useRef, useState, type HTMLAttributes } from "react";
import { Minus, X } from "lucide-react";
import { CodeView, TREE_BESIDE_WIDTH } from "./CodeView";
import { codeUrl, placeInCode, sharedCodeUrl, type CodeRepository } from "./codePlaces.ts";
import { useCodeRepositories } from "./codeRequests";
import { chatDockScope, useCommentDock } from "../comments/react/CommentDock";
import {
  collapseViewer,
  toggleViewerFullscreen,
  type ViewerPlacement,
} from "../artifacts/artifactViewerLayout";
import { closeArtifactViewer, type RepositoryFileInput } from "../artifacts/artifactViewerModel";

const REVISION = "";

/** The code view where no chat pane can hold it. A file in its chat's folders is the
 *  chat's to edit; any other opens read-only from the project's shared checkouts. */
export function CodeWindow({
  target,
  placement,
  onPlace,
}: {
  target: RepositoryFileInput;
  placement: ViewerPlacement;
  onPlace: (placement: ViewerPlacement) => void;
}) {
  const bar: HTMLAttributes<HTMLElement> & { "data-drag-handle": true } = {
    "data-drag-handle": true,
    tabIndex: 0,
    "aria-label": "Code title bar",
    "aria-keyshortcuts": "Enter Space",
    onKeyDown: (event) => {
      if (event.target !== event.currentTarget || !["Enter", " "].includes(event.key)) return;
      event.preventDefault();
      onPlace(toggleViewerFullscreen(placement));
    },
  };
  const controls = (
    <>
      <button
        type="button"
        className="icon-button"
        aria-label="Dock viewer"
        title="Dock viewer"
        onClick={() => onPlace(collapseViewer(placement, true))}
      >
        <Minus size={16} />
      </button>
      <button
        type="button"
        className="icon-button"
        aria-label="Close viewer"
        title="Close viewer"
        onClick={closeArtifactViewer}
      >
        <X size={16} />
      </button>
    </>
  );
  const { projectId, chat } = target;
  const host = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const element = host.current;
    if (!element) return;
    const measure = () => setWidth(element.offsetWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const own = useCodeRepositories(chat ? codeUrl(projectId, chat.id) : null, REVISION);
  const shared = useCodeRepositories(sharedCodeUrl(projectId), REVISION);
  const ownPlace = usePlace(target, own.value?.repositories);
  const sharedPlace = usePlace(target, shared.value?.repositories);
  const settled = !chat || Boolean(own.value || own.error);
  const inChat = chat && ownPlace ? { chat, place: ownPlace } : null;
  const place = inChat?.place ?? (settled ? sharedPlace : null);
  const dock = useCommentDock(chatDockScope(projectId, chat?.id ?? "")).dock;
  const error =
    place || !settled
      ? null
      : (shared.error ??
        (shared.value ? "This file isn't in one of the project's repositories." : null));
  return (
    <div className="code-window" ref={host}>
      {width > 0 && place ? (
        <CodeView
          key={inChat ? "chat" : "shared"}
          projectId={projectId}
          chatId={inChat?.chat.id ?? null}
          base={inChat ? codeUrl(projectId, inChat.chat.id) : sharedCodeUrl(projectId)}
          asked={place}
          revision={REVISION}
          beside={width >= TREE_BESIDE_WIDTH}
          room={width}
          narrow
          canSave={inChat !== null}
          dock={inChat?.chat.comments ? dock : null}
          canPost={inChat?.chat.comments ?? false}
          bar={bar}
          controls={controls}
          frame={(view) => (
            <div
              className={`code-pane${width < TREE_BESIDE_WIDTH ? " covers" : ""} ${view.className}`}
              role="region"
              aria-label="Code"
              onKeyDown={view.onKeyDown}
            >
              {view.children}
            </div>
          )}
        />
      ) : (
        <>
          <header className="paper-bar" {...bar}>
            <strong className="paper-path" title={target.path}>
              <bdi>{target.path.split("/").pop()}</bdi>
            </strong>
            <span className="paper-grow" />
            {controls}
          </header>
          {error && (
            <div className="code-refused" role="alert">
              <p>{error}</p>
              <button type="button" className="button compact" onClick={() => void shared.read()}>
                Retry
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function usePlace(
  target: RepositoryFileInput,
  repositories: readonly CodeRepository[] | undefined,
) {
  const key = JSON.stringify(repositories ?? null);
  return useMemo(() => {
    const listed = JSON.parse(key) as CodeRepository[] | null;
    return listed && placeInCode({ path: target.path, line: target.line ?? null }, listed);
  }, [target, key]);
}
