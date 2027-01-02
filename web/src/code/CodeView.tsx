import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
  type HTMLAttributes,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import type { StateEffect } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { CopyMinus, Eye, Folder, GitBranch, PanelLeft, RotateCcw, Search } from "lucide-react";
import { repositoryFilePreviewUrl } from "../core/repositoryFileLinks";
import { useRepositoryFilePreview } from "../core/useRepositoryFilePreview";
import { ResizeHandle } from "../ui/ResizeHandle";
import { useStoredSplit } from "../ui/useStoredSplit";
import type { DockThreads } from "../comments/react/useComments";
import { CodeComments } from "./CodeComments";
import { freshLines } from "./codeEditorState";
import {
  codeFile,
  codeFileKey,
  subscribeUnsaved,
  unsavedCodeKeys,
  type CodeFile,
} from "./codeFile";
import { useCommentThreadRequest } from "../comments/commentThreadRequest";
import { codeTargetId, renderedKind, type CodePlace, type CodeRepository } from "./codePlaces.ts";
import { RenderedFile, renderedUrl } from "./RenderedFile";
import { useCodeRepositories, useCodeSearch, useCodeTree } from "./codeRequests";
import { CodeChangesList, CodeTabs, useWatchedChanges } from "./CodeChangesList";
import { CodeSync } from "./CodeChanges";
import { CodeDiff } from "./CodeDiff";
import { changeLetters, codeGit, currentDiff, type CodeGit, type ShownDiff } from "./codeGit";
import { CodeMatches, splitPath } from "./CodeMatches";
import { CodeFiles, FileRow, FolderRow, forgetOpenFolders, walkRows } from "./CodeTree";
import "./code-pane.css";

const REFRESH_MS = 2000;
/** Below this width the open file needs the whole view, so its tree starts folded. */
export const TREE_BESIDE_WIDTH = 600;
const NAME_MATCHES = 50;
const TREE_WIDTH = 210;
const TREE_MIN = 150;
const TREE_MAX = 480;
const FILE_MIN = 170;

/** The file each chat last showed, and where the member had scrolled each file. */
const lastPlaces = new Map<string, CodePlace>();
const scrolls = new WeakMap<CodeFile, StateEffect<unknown>>();

interface CodeFrame {
  className: string;
  onKeyDown: (event: KeyboardEvent) => void;
  children: ReactNode;
}

/** The file tree and the open file, in whatever frame holds them. */
export function CodeView({
  projectId,
  chatId,
  base,
  asked,
  revision: turns,
  beside,
  room,
  narrow,
  canSave,
  dock,
  canPost,
  onAsk,
  bar,
  controls,
  frame,
}: {
  projectId: string;
  /** Null for folders no chat owns, which take no comments. */
  chatId: string | null;
  base: string;
  /** The file a link in the chat asked for. */
  asked: CodePlace | null;
  /** Moves when a turn starts or ends, after which files may differ. */
  revision: string;
  /** Whether the tree and the file fit side by side. */
  beside: boolean;
  /** The width the tree and the file share. */
  room: number;
  /** Whether an asked file starts with the tree folded. */
  narrow: boolean;
  canSave: boolean;
  dock: DockThreads | null;
  canPost: boolean;
  onAsk?: (text: string) => void;
  bar?: HTMLAttributes<HTMLElement>;
  controls: ReactNode;
  frame: (frame: CodeFrame) => ReactNode;
}) {
  const [pulls, setPulls] = useState(0);
  const revision = `${turns}:${pulls}`;
  const repositories = useCodeRepositories(base, revision);
  const listed = repositories.value?.repositories ?? NO_REPOSITORIES;
  const [place, setPlaceState] = useState<CodePlace | null>(
    () => asked ?? (chatId ? lastPlaces.get(chatId) : null) ?? null,
  );
  const [folded, setFolded] = useState(() => place !== null && narrow);
  const setPlace = useCallback(
    (next: CodePlace) => {
      if (chatId) lastPlaces.set(chatId, { alias: next.alias, path: next.path });
      setPlaceState({ ...next });
    },
    [chatId],
  );
  const [tab, setTab] = useState<"files" | "changes">("files");
  const [wantedDiff, setWantedDiff] = useState<ShownDiff | null>(null);
  const [taken, setTaken] = useState(asked);
  if (asked !== taken) {
    setTaken(asked);
    setWantedDiff(null);
    if (asked) {
      setPlace(asked);
      if (narrow) setFolded(true);
    }
  }
  const repository = listed.find((item) => item.alias === place?.alias);
  const file = useMemo(
    () => (repository && place ? codeFile(repository.root, place.path, canSave) : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- a file is its folder and path
    [repository?.root, place?.path],
  );
  const open = (next: CodePlace) => {
    setPlace(next);
    setWantedDiff(null);
    if (!beside) setFolded(true);
  };
  const watched = canSave ? listed : NO_REPOSITORIES;
  const gits = useWatchedChanges(base, watched, revision, tab === "changes");
  const diffAt = watched.findIndex((item) => item.alias === wantedDiff?.alias);
  const diffChanges = gits.shown[diffAt]?.changes ?? null;
  const diff = wantedDiff && diffAt >= 0 ? currentDiff(diffChanges, wantedDiff) : null;
  const showsMain = diff !== null || place !== null;
  const save = () => {
    if (file && place && repository && !diff)
      void file.save(base, place.alias).then(() => codeGit(base, repository).read());
  };
  const branchOf = repository ?? listed[0];
  const tree = useCodeTree(base, branchOf, revision);
  const [collapsed, setCollapsed] = useState(0);
  const titleOf = ({ alias, path }: CodePlace) => (listed.length > 1 ? `${alias}/${path}` : path);
  const title = place && titleOf(place);
  const bounds = {
    minimum: TREE_MIN,
    maximum: Math.max(TREE_MIN, Math.min(TREE_MAX, room - FILE_MIN)),
  };
  const split = useStoredSplit("rcp:code-tree-width", bounds, TREE_WIDTH);
  const column = useRef<HTMLDivElement>(null);
  const columnId = useId();
  return frame({
    className: folded && showsMain ? "tree-folded" : "",
    onKeyDown: (event) => {
      if (event.key.toLowerCase() !== "s" || !(event.metaKey || event.ctrlKey)) return;
      event.preventDefault();
      save();
    },
    children: (
      <>
        <div
          className="code-tree"
          id={columnId}
          ref={column}
          style={{ "--code-tree-width": `${split.width}px` } as CSSProperties}
        >
          <header className="paper-bar" {...bar}>
            <span className="code-branch" title={tree.value?.branch ?? undefined}>
              {tree.value?.branch && (tab === "files" || gits.all.length === 1) && (
                <>
                  <GitBranch size={13} />
                  <span>{tree.value.branch}</span>
                </>
              )}
            </span>
            {tab === "files" ? (
              <button
                type="button"
                className="icon-button code-collapse"
                aria-label="Collapse folders"
                title="Collapse folders"
                onClick={() => {
                  forgetOpenFolders(listed.map((item) => item.root));
                  setCollapsed((count) => count + 1);
                }}
              >
                <CopyMinus size={15} />
              </button>
            ) : (
              gits.all.length === 1 && (
                <CodeSync git={gits.all[0]} onPulled={() => setPulls((count) => count + 1)} />
              )
            )}
            {showsMain && !beside && (
              <button
                type="button"
                className="icon-button"
                aria-label="Fold files"
                onClick={() => setFolded(true)}
              >
                <PanelLeft size={16} />
              </button>
            )}
            {!showsMain && !beside && controls}
          </header>
          {watched.length > 0 && <CodeTabs tab={tab} shown={gits.shown} onTab={setTab} />}
          {tab === "changes" && (
            <CodeChangesList
              repositories={watched}
              gits={gits.all}
              diff={diff}
              onShow={(next) => {
                setWantedDiff(next);
                if (!beside) setFolded(true);
              }}
              onPulled={() => setPulls((count) => count + 1)}
              onAsk={onAsk}
            />
          )}
          <CodeBrowser
            hidden={tab === "changes"}
            gits={canSave ? gits.all : NO_GITS}
            base={base}
            repositories={listed}
            error={repositories.error}
            onRetry={repositories.read}
            revision={revision}
            place={place}
            collapsed={collapsed}
            onOpen={open}
          />
        </div>
        {beside && !(folded && showsMain) && (
          <div className="code-divider">
            <ResizeHandle
              label="Resize files"
              controls={columnId}
              className="side-pane-resize"
              width={split.width}
              {...bounds}
              widthAt={(clientX) => {
                const left = column.current?.getBoundingClientRect().left;
                return left === undefined ? null : clientX - left;
              }}
              onResize={split.resize}
            />
          </div>
        )}
        <div className="code-main">
          {diff ? (
            <CodeDiff
              url={gits.all[diffAt].url}
              shown={diff}
              title={titleOf(diff)}
              deleted={
                (diff.staged ? diffChanges?.staged : diffChanges?.unstaged)?.find(
                  (item) => item.path === diff.path,
                )?.change === "D"
              }
              index={diffChanges?.index}
              treeFolded={folded}
              bar={bar}
              controls={controls}
              onTree={() => setFolded((value) => !value)}
              onOpen={() => open({ alias: diff.alias, path: diff.path })}
            />
          ) : file && place && repository && title ? (
            <OpenFile
              key={codeFileKey(repository.root, place.path)}
              file={file}
              place={place}
              title={title}
              repository={repository}
              projectId={projectId}
              chatId={chatId}
              base={base}
              revision={revision}
              treeFolded={folded}
              dock={dock}
              canPost={canPost}
              canSave={canSave}
              bar={bar}
              controls={controls}
              onTree={() => setFolded((value) => !value)}
              onSave={save}
            />
          ) : (
            <header className="paper-bar" {...bar}>
              <span className="paper-grow" />
              {controls}
            </header>
          )}
        </div>
      </>
    ),
  });
}

const neverChanges = () => () => undefined;
const NO_REPOSITORIES: readonly CodeRepository[] = [];
const NO_GITS: readonly CodeGit[] = [];
const NO_GUIDES: readonly string[] = [];
const REPOSITORY_GUIDE: readonly string[] = [""];

function OpenFile({
  file,
  place,
  title,
  repository,
  projectId,
  chatId,
  base,
  revision,
  treeFolded,
  dock,
  canPost,
  canSave,
  bar,
  controls,
  onTree,
  onSave,
}: {
  file: CodeFile;
  place: CodePlace;
  title: string;
  repository: CodeRepository;
  projectId: string;
  chatId: string | null;
  base: string;
  revision: string;
  treeFolded: boolean;
  dock: DockThreads | null;
  canPost: boolean;
  canSave: boolean;
  bar?: HTMLAttributes<HTMLElement>;
  controls: ReactNode;
  onTree: () => void;
  onSave: () => void;
}) {
  const state = useSyncExternalStore(file.subscribe, file.getSnapshot);
  const { alias } = repository;
  const kind = renderedKind(place.path);
  const isText = kind === null || kind === "text";
  const [source, setSource] = useState(() => Boolean(place.line) || state.unsaved);
  const [placed, setPlaced] = useState(place);
  if (place !== placed) {
    setPlaced(place);
    if (place.line) setSource(true);
  }
  const request = useCommentThreadRequest();
  if (
    !source &&
    chatId &&
    request?.targetKind === "code" &&
    request.targetId === codeTargetId(chatId, place)
  )
    setSource(true);
  const editing = kind === null || (isText && (source || state.unsaved));
  const [tools, setTools] = useState<HTMLElement | null>(null);
  useEffect(() => {
    if (!isText) return;
    const read = () => {
      if (document.visibilityState === "visible") void file.refresh(base, alias);
    };
    read();
    const timer = setInterval(() => {
      if (!file.getSnapshot().error) read();
    }, REFRESH_MS);
    document.addEventListener("visibilitychange", read);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", read);
    };
  }, [file, base, alias, revision, isText]);

  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const [shown, setShown] = useState<string | null>(null);
  const moved = useRef(new Set<() => void>());
  const subscribe = useCallback((listener: () => void) => {
    moved.current.add(listener);
    return () => {
      moved.current.delete(listener);
    };
  }, []);
  useEffect(() => {
    if (!state.loaded || !host.current) return;
    const editor = new EditorView({
      parent: host.current,
      state: file.state,
      scrollTo: scrolls.get(file),
      dispatchTransactions: (transactions, target) => {
        target.update(transactions);
        file.accept(target.state);
        moved.current.forEach((listener) => listener());
      },
    });
    view.current = editor;
    file.view = editor;
    const observer = new ResizeObserver(() => moved.current.forEach((listener) => listener()));
    observer.observe(editor.dom);
    setShown(file.path);
    return () => {
      scrolls.set(file, editor.scrollSnapshot());
      observer.disconnect();
      file.view = null;
      view.current = null;
      setShown(null);
      editor.destroy();
    };
  }, [file, state.loaded, editing]);

  useEffect(() => {
    const editor = view.current;
    if (!shown || !editor || !place.line) return;
    const line = Math.min(place.line, editor.state.doc.lines);
    const { from } = editor.state.doc.line(line);
    editor.dispatch({
      selection: { anchor: from },
      effects: [EditorView.scrollIntoView(from, { y: "center" }), freshLines.of([line])],
    });
  }, [place, shown]);

  const previewUrl =
    editing && state.error && !repository.worktree
      ? repositoryFilePreviewUrl(projectId, {
          path: `${repository.root.replace(/\/+$/, "")}/${place.path}`,
          line: place.line ?? null,
        })
      : null;
  const preview = useRepositoryFilePreview(previewUrl);
  const unread = !editing && (!isText || state.error !== null);
  const checked = useRepositoryFilePreview(
    unread ? renderedUrl(base, place, "content") : null,
    revision,
  );
  const version = unread ? (checked?.version ?? null) : state.sha;
  return (
    <>
      <header className="paper-bar" {...bar}>
        <button
          type="button"
          className="icon-button"
          aria-label="Files"
          title="Files"
          aria-pressed={!treeFolded}
          onClick={onTree}
        >
          <Folder size={16} />
        </button>
        <strong className="paper-path" title={canSave ? title : `${title} (read-only)`}>
          <bdi>{title}</bdi>
        </strong>
        {state.unsaved && <i className="code-dot" title="Unsaved" />}
        <span className="paper-grow" />
        {kind === "pdf" && <span ref={setTools} />}
        {kind === "text" && state.loaded && (
          <button
            type="button"
            className="icon-button code-preview-toggle"
            aria-label="Preview"
            title={state.unsaved ? "Save to preview" : "Preview"}
            aria-pressed={!editing}
            disabled={state.unsaved}
            onClick={() => setSource(!source)}
          >
            <Eye size={16} />
          </button>
        )}
        {state.loaded && canSave && (
          <button
            type="button"
            className="button primary compact code-save"
            title={state.readOnly ? "Mixed line endings can't be saved here" : "Save (⌘S / Ctrl+S)"}
            disabled={!state.unsaved || state.saving || state.clash !== null || state.readOnly}
            onClick={onSave}
          >
            Save
          </button>
        )}
        {controls}
      </header>
      {state.clash !== null && (
        <div className="code-notice" role="alert">
          <strong>The agent changed lines you edited</strong>
          <button type="button" className="button compact" onClick={() => file.resolveClash(true)}>
            Keep mine
          </button>
          <button type="button" className="button compact" onClick={() => file.resolveClash(false)}>
            Use agent’s
          </button>
          <pre>{state.clash || "(removed)"}</pre>
        </div>
      )}
      {state.missing && (
        <div className="code-notice" role="alert">
          <strong>This file was deleted.{canSave && " Save puts it back."}</strong>
        </div>
      )}
      {state.saveError && (
        <div className="code-notice failed" role="alert">
          <strong>{state.saveError}</strong>
          <button type="button" className="button compact" onClick={onSave}>
            Retry
          </button>
        </div>
      )}
      {!editing ? (
        checked?.problem ? (
          <div className="code-refused" role="alert">
            <p>{state.error ?? checked.problem}</p>
          </div>
        ) : (
          version && (
            <RenderedFile
              projectId={projectId}
              base={base}
              place={place}
              version={version}
              pdf={kind === "pdf"}
              title={title}
              tools={tools}
            />
          )
        )
      ) : previewUrl && preview && !preview.problem ? (
        <iframe className="code-preview" src={previewUrl} title={title} />
      ) : state.error ? (
        (!previewUrl || preview) && (
          <div className="code-refused" role="alert">
            <p>{state.error}</p>
          </div>
        )
      ) : (
        <div className="paper-code paper-well" ref={host} />
      )}
      {chatId && (
        <CodeComments
          projectId={projectId}
          chatId={chatId}
          place={place}
          where={title}
          view={view}
          shown={shown}
          subscribe={subscribe}
          dock={dock}
          canPost={canPost}
        />
      )}
    </>
  );
}

function CodeBrowser({
  hidden,
  gits,
  base,
  repositories,
  error,
  onRetry,
  revision,
  place,
  collapsed,
  onOpen,
}: {
  hidden: boolean;
  /** Each repository's changes, or none where nothing can be changed. */
  gits: readonly CodeGit[];
  base: string;
  repositories: readonly CodeRepository[];
  error: string | null;
  onRetry: () => void;
  revision: string;
  place: CodePlace | null;
  collapsed: number;
  onOpen: (place: CodePlace) => void;
}) {
  const [text, setText] = useState("");
  const [names, setNames] = useState<ReadonlyMap<string, readonly string[]>>(() => new Map());
  const search = useCodeSearch(base, repositories, text);
  const several = repositories.length > 1;
  const onNames = useCallback(
    (alias: string, files: readonly string[]) =>
      setNames((current) =>
        current.get(alias) === files ? current : new Map(current).set(alias, files),
      ),
    [],
  );
  const wanted = search.query.toLowerCase();
  const named = !wanted
    ? []
    : repositories
        .flatMap(({ alias }) => (names.get(alias) ?? []).map((path) => ({ alias, path })))
        .filter(({ path }) => path.toLowerCase().includes(wanted))
        .slice(0, NAME_MATCHES);
  const label = (alias: string, path: string) => (several ? `${alias}/${path}` : path);
  const found = search.found;
  return (
    <>
      <label className="code-search" hidden={hidden}>
        <Search size={14} aria-hidden="true" />
        <input
          type="search"
          aria-label="Search files and text"
          autoComplete="off"
          maxLength={200}
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
      </label>
      <div className="code-files" hidden={hidden} onKeyDown={walkRows}>
        {error && !repositories.length && <Refused message={error} onRetry={onRetry} />}
        <div className="code-folders" hidden={Boolean(wanted)}>
          {repositories.map((repository, index) => (
            <RepositoryFiles
              git={gits[index]}
              key={`${repository.alias}:${repository.root}`}
              base={base}
              repository={repository}
              nested={several}
              revision={revision}
              place={place}
              collapsed={collapsed}
              searching={Boolean(wanted)}
              onNames={onNames}
              onOpen={onOpen}
            />
          ))}
        </div>
        {wanted && (
          <>
            {named.map(({ alias, path }) => (
              <FileRow
                key={`${alias}:${path}`}
                path={path}
                {...splitPath(label(alias, path))}
                selected={place?.alias === alias && place.path === path}
                unsaved={false}
                onOpen={() => onOpen({ alias, path })}
              />
            ))}
            {found && (
              <CodeMatches
                matches={found.matches}
                query={found.query}
                label={label}
                onOpen={onOpen}
              />
            )}
            {found?.truncated && <p className="code-none">More matches not shown</p>}
            {found?.error && <Refused message={found.error} />}
            {!search.searching && !found?.error && !named.length && !found?.matches.length && (
              <p className="code-none">No matches</p>
            )}
          </>
        )}
      </div>
    </>
  );
}

function Refused({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <p className="code-none" role="alert">
      {message}
      {onRetry && (
        <button
          type="button"
          className="icon-button"
          aria-label="Retry"
          title="Retry"
          onClick={onRetry}
        >
          <RotateCcw size={14} />
        </button>
      )}
    </p>
  );
}

function RepositoryFiles({
  git,
  base,
  repository,
  nested,
  revision,
  place,
  collapsed,
  searching,
  onNames,
  onOpen,
}: {
  git: CodeGit | undefined;
  base: string;
  repository: CodeRepository;
  nested: boolean;
  revision: string;
  place: CodePlace | null;
  collapsed: number;
  searching: boolean;
  onNames: (alias: string, files: readonly string[]) => void;
  onOpen: (place: CodePlace) => void;
}) {
  const { alias, root } = repository;
  const here = place?.alias === alias ? place.path : null;
  const [open, setOpen] = useState(!nested || here !== null);
  const [revealed, setRevealed] = useState(here);
  if (here !== revealed) {
    setRevealed(here);
    if (here !== null) setOpen(true);
  }
  const [seen, setSeen] = useState(collapsed);
  if (collapsed !== seen) {
    setSeen(collapsed);
    if (nested) setOpen(false);
  }
  const tree = useCodeTree(base, open || searching ? repository : undefined, revision);
  const files = tree.value?.files;
  useEffect(() => {
    if (files) onNames(alias, files);
  }, [alias, files, onNames]);
  const changes = useSyncExternalStore(
    git?.subscribe ?? neverChanges,
    () => git?.getSnapshot().changes ?? null,
  );
  const letters = useMemo(() => changeLetters(changes), [changes]);
  const unsavedKeys = useSyncExternalStore(subscribeUnsaved, unsavedCodeKeys);
  const unsaved = useMemo(() => new Set(unsavedKeys.split("\n")), [unsavedKeys]);
  return (
    <div>
      {nested && <FolderRow name={alias} open={open} onToggle={() => setOpen((value) => !value)} />}
      {open && files && (
        <CodeFiles
          root={root}
          files={files}
          selected={here}
          letters={letters}
          unsaved={(path) => unsaved.has(codeFileKey(root, path))}
          guides={nested ? REPOSITORY_GUIDE : NO_GUIDES}
          collapsed={collapsed}
          searching={searching}
          onOpen={(path) => onOpen({ alias, path })}
        />
      )}
      {open && tree.value?.truncated && (
        <p className="code-none">Some files aren’t listed. Search finds them.</p>
      )}
      {open && tree.error && !files && <Refused message={tree.error} onRetry={tree.read} />}
    </div>
  );
}
