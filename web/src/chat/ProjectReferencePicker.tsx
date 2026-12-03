import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { createPortal } from "react-dom";
import { api } from "../core/api";
import { ArrowLeft, Check, ChevronRight, Folder, RotateCw, Search, X } from "lucide-react";
import { referenceKey, type DraftReference } from "../core/projectReferences";
import { ReferenceIcon } from "../core/ReferenceChip";
import { BranchGroupList, branchGroups } from "../artifacts/BranchGroups";
import { SavedArtifactEmbed } from "../agentWindow/ReferenceEmbed";
import { useNarrowViewport } from "../ui/useNarrowViewport";
import type { GraphNode, GraphTargetRef, PaperTree, ProjectArtifact } from "../core/types";

type FolderId = "reports" | "artifacts" | "nodes" | "paper";
const FOLDER_LABEL: Record<FolderId, string> = {
  reports: "Reports",
  artifacts: "Artifacts",
  nodes: "Nodes",
  paper: "Paper",
};
const PREVIEW_DELAY_MS = 150;
const LONG_PRESS_MS = 500;
const SWIPE_CLOSE_PX = 60;
interface Entry {
  folder: FolderId | null;
  reference: DraftReference;
  /** Set for a report or artifact, which an open folder groups by branch. */
  artifact?: ProjectArtifact;
}

/** RCP's records as a small file browser: folders first, then items; search spans all.
 *
 * Looking at a report or artifact previews it. Only a click, Enter, or the sheet's
 * Pick adds it, and the same on an added row removes it. */
export function ProjectReferencePicker({
  projectId,
  target,
  nodes,
  selectedKeys,
  artifactsOnly = false,
  onPick,
  onUnpick,
  onClose,
}: {
  projectId: string;
  target: GraphTargetRef;
  nodes: Readonly<Record<string, GraphNode>>;
  artifactsOnly?: boolean;
  selectedKeys: ReadonlySet<string>;
  onPick: (reference: DraftReference) => void;
  onUnpick?: (reference: DraftReference) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [folder, setFolder] = useState<FolderId | null>(null);
  const [artifacts, setArtifacts] = useState<ProjectArtifact[]>([]);
  const [paper, setPaper] = useState<PaperTree | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [retry, setRetry] = useState(0);
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const [previewKey, setPreviewKey] = useState<string | null>(null);
  const [sheetKey, setSheetKey] = useState<string | null>(null);
  const phone = useNarrowViewport();
  const list = useRef<HTMLDivElement>(null);
  const press = useRef<{ timer: number | undefined; opened: boolean }>({
    timer: undefined,
    opened: false,
  });
  const swipeStart = useRef<number | null>(null);
  const previewing = folder === "reports" || folder === "artifacts";
  const previewColumn = previewing && !phone;
  useEffect(() => {
    if (!previewColumn) return;
    const timer = window.setTimeout(() => setPreviewKey(focusedKey), PREVIEW_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [focusedKey, previewColumn]);
  useEffect(() => () => window.clearTimeout(press.current.timer), []);
  useEffect(() => {
    const controller = new AbortController();
    const base = `/api/projects/${encodeURIComponent(projectId)}`;
    void Promise.all([
      api<ProjectArtifact[]>(`${base}/artifacts`, { signal: controller.signal }).then(setArtifacts),
      ...(!artifactsOnly
        ? [api<PaperTree>(`${base}/paper/tree`, { signal: controller.signal }).then(setPaper)]
        : []),
    ])
      .catch((failure) => {
        if (!controller.signal.aborted)
          setError(failure instanceof Error ? failure.message : String(failure));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [projectId, artifactsOnly, retry]);
  const entries: Entry[] = [
    ...artifacts
      .filter((item) => item.available && item.artifact_id)
      .map((item): Entry => ({
        folder: item.kind === "report" ? "reports" : "artifacts",
        artifact: item,
        reference: {
          selector: { kind: "artifact", artifact_id: item.artifact_id! },
          label: item.name,
          target,
        },
      })),
    ...Object.values(artifactsOnly ? {} : nodes).map((node): Entry => ({
      folder: "nodes",
      reference: {
        selector: {
          kind: "node",
          node_id: node.id,
          branch_id: target.kind === "branch" ? target.branch_id : null,
        },
        label: node.title,
        target,
      },
    })),
    ...(!artifactsOnly && paper?.files.length
      ? [
          {
            folder: "paper" as const,
            reference: {
              selector: { kind: "paper" as const },
              label: "Whole paper",
              target,
            },
          },
          ...paper.files.map((file): Entry => ({
            folder: "paper",
            reference: {
              selector: { kind: "paper", file_id: file.file_id },
              label: file.path,
              target,
            },
          })),
        ]
      : []),
  ];
  const terms = query.toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const searching = terms.length > 0;
  // Search spans everything at the top level and stays inside an open folder.
  const shown = entries.filter((entry) =>
    searching
      ? (folder === null || entry.folder === folder) &&
        terms.every((term) => entry.reference.label.toLocaleLowerCase().includes(term))
      : entry.folder === folder,
  );
  const folders = (Object.keys(FOLDER_LABEL) as FolderId[])
    .filter((id) => !artifactsOnly || (id !== "nodes" && id !== "paper"))
    .map((id) => ({
      id,
      count: entries.filter((entry) => entry.folder === id).length,
    }));
  // An open Reports or Artifacts folder groups like the Artifacts page, folds included.
  const groups =
    folder === "reports" || folder === "artifacts"
      ? branchGroups(shown, (entry) => entry.artifact!)
      : [];
  const grouped = groups.length > 1;
  const isAdded = (reference: DraftReference) => selectedKeys.has(referenceKey(reference.selector));
  const toggle = (reference: DraftReference) => {
    if (!isAdded(reference)) onPick(reference);
    else onUnpick?.(reference);
  };
  const artifactEntry = (key: string | null) =>
    key === null
      ? undefined
      : entries.find((entry) => entry.artifact && referenceKey(entry.reference.selector) === key);
  const embed = ({ artifact, reference }: Entry) => (
    <SavedArtifactEmbed
      key={artifact!.artifact_id}
      href={`artifact:${artifact!.artifact_id}`}
      projectId={projectId}
      artifactId={artifact!.artifact_id!}
      title={reference.label}
    />
  );
  const cancelPress = () => {
    window.clearTimeout(press.current.timer);
    press.current.timer = undefined;
  };
  const startPress = (event: ReactPointerEvent, key: string) => {
    if (event.pointerType === "mouse" || !previewing) return;
    cancelPress();
    press.current.opened = false;
    press.current.timer = window.setTimeout(() => {
      press.current.opened = true;
      setSheetKey(key);
    }, LONG_PRESS_MS);
  };
  const moveFocus = (step: number) => {
    const buttons = Array.from(
      list.current?.querySelectorAll<HTMLButtonElement>("button[data-reference-key]") ?? [],
    ).filter((button) => button.offsetParent !== null);
    if (!buttons.length) return;
    const index = buttons.findIndex((button) => button.dataset.referenceKey === focusedKey);
    const nextIndex =
      index < 0
        ? step > 0
          ? 0
          : buttons.length - 1
        : (index + step + buttons.length) % buttons.length;
    const next = buttons[nextIndex];
    next.scrollIntoView({ block: "nearest" });
    setFocusedKey(next.dataset.referenceKey ?? null);
  };
  const row = ({ folder: entryFolder, reference }: Entry) => {
    const key = referenceKey(reference.selector);
    const added = selectedKeys.has(key);
    return (
      <li key={key}>
        <button
          type="button"
          data-reference-key={key}
          className={key === focusedKey ? "is-focused" : undefined}
          disabled={added && !onUnpick}
          onPointerEnter={(event) => {
            if (event.pointerType === "mouse") setFocusedKey(key);
          }}
          onPointerDown={(event) => startPress(event, key)}
          onPointerUp={cancelPress}
          onPointerLeave={cancelPress}
          onPointerCancel={cancelPress}
          onContextMenu={(event) => {
            if (previewing) event.preventDefault();
          }}
          onClick={() => {
            if (press.current.opened) {
              press.current.opened = false;
              return;
            }
            toggle(reference);
          }}
        >
          <ReferenceIcon kind={reference.selector.kind} />
          <span>{reference.label}</span>
          {added ? (
            <Check size={14} aria-label="Added" />
          ) : (
            searching && !folder && entryFolder && <small>{FOLDER_LABEL[entryFolder]}</small>
          )}
        </button>
      </li>
    );
  };
  const openFolder = (id: FolderId | null) => {
    setFolder(id);
    setFocusedKey(null);
    setPreviewKey(null);
  };
  const back = () => {
    openFolder(null);
    setQuery("");
  };
  const preview = previewColumn ? artifactEntry(previewKey) : undefined;
  const sheet = artifactEntry(sheetKey);
  return (
    <section
      className={`chat-reference-picker${error ? " is-error" : ""}${previewColumn ? " has-preview" : ""}`}
      aria-label="From RCP"
    >
      <div className="chat-reference-picker-heading">
        {folder ? (
          <button type="button" aria-label="Back to RCP" onClick={back}>
            <ArrowLeft size={14} />
          </button>
        ) : (
          <Search size={14} aria-hidden="true" />
        )}
        <input
          autoFocus
          aria-label="Search RCP"
          placeholder={folder ? `Search ${FOLDER_LABEL[folder]}` : "Search RCP"}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              moveFocus(event.key === "ArrowDown" ? 1 : -1);
              return;
            }
            if (event.key === "Enter") {
              const entry = shown.find(
                (item) => referenceKey(item.reference.selector) === focusedKey,
              );
              if (!entry || (isAdded(entry.reference) && !onUnpick)) return;
              event.preventDefault();
              toggle(entry.reference);
              return;
            }
            if (event.key !== "Escape") return;
            if (sheetKey) setSheetKey(null);
            else if (folder || query) back();
            else onClose();
          }}
        />
        {error && (
          <button
            type="button"
            aria-label="Retry references"
            title={error}
            onClick={() => {
              setError(null);
              setLoading(true);
              setRetry((value) => value + 1);
            }}
          >
            <RotateCw size={14} />
          </button>
        )}
        <button type="button" aria-label="Close" onClick={onClose}>
          <X size={14} />
        </button>
      </div>
      {folder && <div className="chat-reference-path">RCP / {FOLDER_LABEL[folder]}</div>}
      {loading && <span role="status">Loading…</span>}
      <div className="chat-reference-list" ref={list}>
        <ul>
          {!searching &&
            !folder &&
            folders.map(({ id, count }) => (
              <li key={id}>
                <button type="button" disabled={count === 0} onClick={() => openFolder(id)}>
                  <Folder size={14} aria-hidden="true" />
                  <span>{FOLDER_LABEL[id]}</span>
                  <small>{count}</small>
                  <ChevronRight size={14} aria-hidden="true" />
                </button>
              </li>
            ))}
          {!grouped && shown.map(row)}
          {!loading && !error && searching && shown.length === 0 && (
            <li className="chat-reference-empty">No matches.</li>
          )}
        </ul>
        {grouped && (
          <BranchGroupList
            projectId={projectId}
            groups={groups}
            refs={null}
            renderItems={(items) => <ul>{items.map(row)}</ul>}
          />
        )}
      </div>
      {previewColumn && <div className="chat-reference-preview">{preview && embed(preview)}</div>}
      {sheet &&
        createPortal(
          <>
            <div className="chat-reference-scrim" onClick={() => setSheetKey(null)} />
            <div
              className="chat-reference-sheet"
              role="dialog"
              aria-label={sheet.reference.label}
              onPointerDown={(event) => {
                swipeStart.current = event.clientY;
              }}
              onPointerUp={(event) => {
                const start = swipeStart.current;
                swipeStart.current = null;
                if (start !== null && event.clientY - start > SWIPE_CLOSE_PX) setSheetKey(null);
              }}
            >
              {embed(sheet)}
              <button
                type="button"
                className="button primary"
                disabled={isAdded(sheet.reference) && !onUnpick}
                onClick={() => {
                  setSheetKey(null);
                  toggle(sheet.reference);
                }}
              >
                {isAdded(sheet.reference) ? "Remove" : "Pick"}
              </button>
            </div>
          </>,
          document.body,
        )}
    </section>
  );
}
