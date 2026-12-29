import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { flushSync } from "react-dom";
import { ChevronRight } from "lucide-react";
import { ChangeLetter } from "./CodeChanges";
import { CodeFileIcon } from "./CodeFileIcon";

interface TreeFolder {
  path: string;
  name: string;
  folders: TreeFolder[];
  files: { path: string; name: string }[];
}

const byName = (a: { name: string }, b: { name: string }) =>
  a.name.localeCompare(b.name, undefined, { numeric: true });

/** A folder holding only one folder shares its row, as `outer/inner`. */
function joined(folder: TreeFolder): TreeFolder {
  const folders = folder.folders.map(joined);
  const only = folders[0];
  return folder.path && only && folders.length === 1 && !folder.files.length
    ? { ...only, name: `${folder.name}/${only.name}` }
    : { ...folder, folders };
}

export function codeTree(paths: readonly string[]): TreeFolder {
  const root: TreeFolder = { path: "", name: "", folders: [], files: [] };
  const known = new Map([["", root]]);
  const folder = (path: string): TreeFolder => {
    const found = known.get(path);
    if (found) return found;
    const cut = path.lastIndexOf("/");
    const made: TreeFolder = { path, name: path.slice(cut + 1), folders: [], files: [] };
    folder(cut < 0 ? "" : path.slice(0, cut)).folders.push(made);
    known.set(path, made);
    return made;
  };
  for (const path of paths) {
    const cut = path.lastIndexOf("/");
    folder(cut < 0 ? "" : path.slice(0, cut)).files.push({ path, name: path.slice(cut + 1) });
  }
  for (const item of known.values()) {
    item.folders.sort(byName);
    item.files.sort(byName);
  }
  return joined(root);
}

function parents(path: string): string[] {
  const parts = path.split("/").slice(0, -1);
  return parts.map((_, index) => parts.slice(0, index + 1).join("/"));
}

/** Which folders the member opened in each checkout, for as long as the page lives. */
const opened = new Map<string, ReadonlySet<string>>();
const NONE_OPEN: ReadonlySet<string> = new Set();

export function forgetOpenFolders(roots: readonly string[]) {
  roots.forEach((root) => opened.delete(root));
}

export function CodeFiles({
  root,
  files,
  selected,
  unsaved,
  letters,
  guides,
  collapsed,
  searching,
  onOpen,
}: {
  root: string;
  files: readonly string[];
  selected: string | null;
  unsaved: (path: string) => boolean;
  letters: ReadonlyMap<string, string>;
  /** The folders already drawn around this tree, outermost first. */
  guides: readonly string[];
  /** Moves when the member collapses every folder. */
  collapsed: number;
  /** Whether search results stand in the tree's place. */
  searching: boolean;
  onOpen: (path: string) => void;
}) {
  const tree = useMemo(() => codeTree(files), [files]);
  const [open, setOpenState] = useState(() => opened.get(root) ?? NONE_OPEN);
  const setOpen = (next: ReadonlySet<string>) => {
    opened.set(root, next);
    setOpenState(next);
  };
  const [revealed, setRevealed] = useState<string | null>(null);
  if (selected !== revealed) {
    setRevealed(selected);
    const hidden = selected ? parents(selected).filter((path) => !open.has(path)) : [];
    if (hidden.length) setOpen(new Set([...open, ...hidden]));
  }
  const [seen, setSeen] = useState(collapsed);
  if (collapsed !== seen) {
    setSeen(collapsed);
    setOpenState(NONE_OPEN);
  }
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const row = host.current?.querySelector<HTMLElement>("[aria-current]");
    if (row) reveal(row);
  }, [selected, searching]);
  const home = selected?.includes("/") ? selected.slice(0, selected.lastIndexOf("/")) : "";
  const here = selected === null ? null : home;
  const rows = (folder: TreeFolder, around: readonly string[]): ReactNode => (
    <>
      {folder.folders.map((item) => {
        const shown = open.has(item.path);
        return (
          <div key={item.path}>
            <FolderRow
              name={item.name}
              open={shown}
              guides={around}
              here={here}
              onToggle={() => {
                const next = new Set(open);
                if (!next.delete(item.path))
                  [...parents(item.path), item.path].forEach((path) => next.add(path));
                setOpen(next);
              }}
            />
            {shown && rows(item, [...around, item.path])}
          </div>
        );
      })}
      {folder.files.map((file) => (
        <FileRow
          key={file.path}
          path={file.path}
          name={file.name}
          guides={around}
          here={here}
          selected={file.path === selected}
          unsaved={unsaved(file.path)}
          change={letters.get(file.path)}
          onOpen={() => onOpen(file.path)}
        />
      ))}
    </>
  );
  return <div ref={host}>{rows(tree, guides)}</div>;
}

/** Centers a row that is out of view or under the folders held at the top. */
function reveal(row: HTMLElement) {
  const list = row.closest(".code-files");
  const box = row.getBoundingClientRect();
  if (!list || !box.height) return;
  const view = list.getBoundingClientRect();
  const held = parseFloat(getComputedStyle(row).scrollMarginTop) || 0;
  if (box.top >= view.top + held && box.bottom <= view.bottom) return;
  list.scrollTop += box.top - view.top - (view.height - box.height) / 2;
}

/** Up and Down walk the rows, Right opens a folder, Left closes it or goes to its parent. */
export function walkRows(event: KeyboardEvent<HTMLElement>) {
  if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
  const rows = [...event.currentTarget.querySelectorAll<HTMLElement>(".code-row:not([hidden] *)")];
  const at = rows.findIndex((row) => row === event.target);
  const row = rows[at];
  if (!row) return;
  const depth = (item: HTMLElement) => item.querySelectorAll(".code-guide").length;
  const expanded = row.getAttribute("aria-expanded");
  if (event.key === "ArrowDown") rows[at + 1]?.focus();
  else if (event.key === "ArrowUp") rows[at - 1]?.focus();
  else if (event.key === "ArrowRight") {
    if (expanded === "false") row.click();
    else if (expanded && depth(rows[at + 1] ?? row) > depth(row)) rows[at + 1]?.focus();
  } else if (event.key === "ArrowLeft") {
    if (expanded === "true") row.click();
    else
      rows
        .slice(0, at)
        .reverse()
        .find((item) => depth(item) < depth(row))
        ?.focus();
  } else return;
  event.preventDefault();
}

/** Folders nested deeper than this scroll away with their files. */
const HELD_FOLDERS = 5;

export const rowDepth = (guides: readonly string[]) =>
  ({ "--depth": Math.min(guides.length, HELD_FOLDERS) }) as CSSProperties;

export function Guides({ guides, here }: { guides: readonly string[]; here: string | null }) {
  return guides.map((path) => (
    <span key={path} className={`code-guide${path === here ? " here" : ""}`} />
  ));
}

export function FolderRow({
  name,
  open,
  guides = [],
  here = null,
  onToggle,
}: {
  name: string;
  open: boolean;
  guides?: readonly string[];
  here?: string | null;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      className={`code-row${guides.length < HELD_FOLDERS ? " holds" : ""}`}
      aria-expanded={open}
      style={rowDepth(guides)}
      onClick={(event) => {
        flushSync(onToggle);
        event.currentTarget.scrollIntoView({ block: "nearest" });
      }}
    >
      <Guides guides={guides} here={here} />
      <span className="code-icon" aria-hidden="true">
        <ChevronRight className="code-chevron" />
      </span>
      <span className="code-name">{name}</span>
    </button>
  );
}

export function FileRow({
  path,
  name,
  folder,
  guides = [],
  here = null,
  selected,
  unsaved,
  change,
  onOpen,
}: {
  path: string;
  name: string;
  /** Where the file sits, shown when its row stands outside the tree. */
  folder?: string;
  guides?: readonly string[];
  here?: string | null;
  selected: boolean;
  unsaved: boolean;
  change?: string;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      className="code-row"
      aria-current={selected || undefined}
      title={path}
      style={rowDepth(guides)}
      onClick={onOpen}
    >
      <Guides guides={guides} here={here} />
      <CodeFileIcon name={name} />
      <span className="code-name">{name}</span>
      {folder && <span className="code-folder">{folder}</span>}
      {unsaved && <i className="code-dot" title="Unsaved" />}
      {change && <ChangeLetter change={change} />}
    </button>
  );
}
