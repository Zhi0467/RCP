import { useMemo, useState } from "react";
import { File, Folder, FolderOpen } from "lucide-react";

interface TreeFolder {
  path: string;
  name: string;
  folders: TreeFolder[];
  files: { path: string; name: string }[];
}

const byName = (a: { name: string }, b: { name: string }) =>
  a.name.localeCompare(b.name, undefined, { numeric: true });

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
  return root;
}

function parents(path: string): string[] {
  const parts = path.split("/").slice(0, -1);
  return parts.map((_, index) => parts.slice(0, index + 1).join("/"));
}

/** Which folders the member opened in each checkout, for as long as the page lives. */
const opened = new Map<string, ReadonlySet<string>>();

export function CodeFiles({
  root,
  files,
  selected,
  unsaved,
  depth = 0,
  onOpen,
}: {
  root: string;
  files: readonly string[];
  selected: string | null;
  unsaved: (path: string) => boolean;
  depth?: number;
  onOpen: (path: string) => void;
}) {
  const tree = useMemo(() => codeTree(files), [files]);
  const [open, setOpenState] = useState(() => opened.get(root) ?? new Set<string>());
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
  const rows = (folder: TreeFolder, level: number): React.ReactNode => (
    <>
      {folder.folders.map((item) => {
        const shown = open.has(item.path);
        return (
          <div key={item.path}>
            <FolderRow
              name={item.name}
              open={shown}
              depth={level}
              onToggle={() => {
                const next = new Set(open);
                if (!next.delete(item.path)) next.add(item.path);
                setOpen(next);
              }}
            />
            {shown && rows(item, level + 1)}
          </div>
        );
      })}
      {folder.files.map((file) => (
        <FileRow
          key={file.path}
          path={file.path}
          name={file.name}
          depth={level}
          selected={file.path === selected}
          unsaved={unsaved(file.path)}
          onOpen={() => onOpen(file.path)}
        />
      ))}
    </>
  );
  return rows(tree, depth);
}

const inset = (depth: number) => ({ paddingLeft: 8 + depth * 14 });

export function FolderRow({
  name,
  open,
  depth,
  onToggle,
}: {
  name: string;
  open: boolean;
  depth: number;
  onToggle: () => void;
}) {
  return (
    <div className="paper-row">
      <button
        type="button"
        className="paper-folder"
        aria-expanded={open}
        style={inset(depth)}
        onClick={onToggle}
      >
        {open ? <FolderOpen size={15} /> : <Folder size={15} />}
        <span>{name}</span>
      </button>
    </div>
  );
}

export function FileRow({
  path,
  name,
  depth,
  selected,
  unsaved,
  onOpen,
}: {
  path: string;
  name: string;
  depth: number;
  selected: boolean;
  unsaved: boolean;
  onOpen: () => void;
}) {
  return (
    <div className={`paper-row${selected ? " selected" : ""}`}>
      <button
        type="button"
        className="paper-file"
        aria-current={selected || undefined}
        title={path}
        style={inset(depth)}
        onClick={onOpen}
      >
        <File size={15} />
        <span>{name}</span>
        {unsaved && <i className="code-dot" title="Unsaved" />}
      </button>
    </div>
  );
}
