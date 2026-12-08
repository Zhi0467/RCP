import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from "react";
import {
  Check,
  Download,
  File,
  FilePlus,
  Folder,
  FolderOpen,
  FolderPlus,
  Link,
  PanelLeft,
  Pencil,
  RotateCcw,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { api } from "../core/api";
import { readPref, writePref } from "../core/prefStorage";
import { resourceKeyId } from "../core/resourceStore";
import { useRefreshRuntime } from "../core/useResource";
import { copyShareLink, useShareLinks } from "../core/shareLinks";
import type { PaperFile } from "../core/types";
import { OverflowMenu, type OverflowMenuItem } from "../ui/OverflowMenu";
import { PaperConfirm } from "./PaperConfirm";
import { downloadPaper, type StoredPaperItem } from "./paperDownloadModel";
import { paperProfile, type PaperResource } from "./paperResources";

type TreeFolder = { path: string; name: string; children: (TreeFolder | PaperFile)[] };
/** A new or renamed file (`file` null for new), or a new or renamed folder (`from` null for new). */
type PathEdit =
  | { mode: "file"; file: PaperFile | null; path: string }
  | { mode: "folder"; from: string | null; path: string };
type FilesChange = (files: PaperFile[]) => PaperFile[];
type Removal = { name: string; remove: () => Promise<void>; hide: FilesChange; folder?: string };

const parentOf = (path: string) => path.split("/").slice(0, -1).join("/");

/** Folders exist through their files' paths, plus any this browser just created. */
function buildTree(files: PaperFile[], extraFolders: string[]): TreeFolder {
  const root: TreeFolder = { path: "", name: "", children: [] };
  const folders = new Map([["", root]]);
  const folder = (path: string): TreeFolder => {
    const known = folders.get(path);
    if (known) return known;
    const parent = folder(parentOf(path));
    const created: TreeFolder = { path, name: path.split("/").at(-1)!, children: [] };
    parent.children.push(created);
    folders.set(path, created);
    return created;
  };
  for (const path of extraFolders) folder(path);
  for (const file of files) folder(parentOf(file.path)).children.push(file);
  const name = (entry: TreeFolder | PaperFile) =>
    "file_id" in entry ? entry.path.split("/").at(-1)! : entry.name;
  for (const entry of folders.values())
    entry.children.sort((a, b) => name(a).localeCompare(name(b), undefined, { numeric: true }));
  return root;
}
const under = (path: string, folder: string) => path.startsWith(`${folder}/`);
const ancestorsOf = (path: string) =>
  path
    .split("/")
    .slice(0, -1)
    .map((_, index, parts) => parts.slice(0, index + 1).join("/"));

function readOpened(key: string): Set<string> {
  try {
    const stored: unknown = JSON.parse(readPref(key) ?? "[]");
    return new Set(Array.isArray(stored) ? stored.filter((item) => typeof item === "string") : []);
  } catch {
    return new Set();
  }
}
// A row's full path is its tooltip only while the name is cut short; otherwise it repeats the row.
const titleWhenTruncated = (path: string) => (event: PointerEvent<HTMLButtonElement>) => {
  const name = event.currentTarget.querySelector("span");
  event.currentTarget.title = name && name.scrollWidth > name.clientWidth ? path : "";
};

export function PaperFiles({
  apiBase,
  projectId,
  files,
  selected,
  onSelect,
  onFold,
  onChanged,
  exportControl,
  title,
}: {
  exportControl?: ReactNode;
  /** Replaces the plain Files heading, as the Files | Changes tabs of a linked paper. */
  title?: ReactNode;
  apiBase: string;
  projectId: string;
  files: PaperFile[];
  selected: string | null;
  /** `existsAt`: the tree revision that lists a file just created or replaced. */
  onSelect: (id: string, existsAt?: number) => void;
  onFold: () => void;
  onChanged: () => void;
}) {
  const [edit, setEdit] = useState<PathEdit | null>(null);
  const editing = edit && (edit.mode === "file" ? edit.file : edit.from);
  const openKey = `rcp.paper.openFolders.${projectId}`;
  const [opened, setOpenedState] = useState<Set<string>>(() => readOpened(openKey));
  const setOpened = (update: (current: Set<string>) => Set<string>) =>
    setOpenedState((current) => {
      const next = update(current);
      writePref(openKey, JSON.stringify([...next]));
      return next;
    });
  const selectedPath = files.find((file) => file.file_id === selected)?.path ?? "";
  const [revealed, setRevealed] = useState("");
  if (selectedPath !== revealed) {
    setRevealed(selectedPath);
    const hidden = ancestorsOf(selectedPath).filter((folder) => !opened.has(folder));
    if (hidden.length) setOpened((current) => new Set([...current, ...hidden]));
  }
  const [newFolders, setNewFolders] = useState<string[]>([]);
  const [replacing, setReplacing] = useState<{
    file: globalThis.File;
    path: string;
    existing: PaperFile;
  } | null>(null);
  const pathInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const input = pathInput.current;
    input?.focus();
    input?.setSelectionRange(input.value.length, input.value.length);
  }, [edit?.mode, editing]);
  const [deleting, setDeleting] = useState<Removal | null>(null);
  type Action = "path" | "upload" | "delete" | "download" | "link";
  type Failure = { message: string; retry: () => Promise<void> };
  const [failures, setFailures] = useState<Partial<Record<Action, Failure>>>({});
  const clearFailure = (action: Action) =>
    setFailures((current) => ({ ...current, [action]: undefined }));
  const pathFailure = failures.path;
  const deleteFailure = failures.delete;
  const uploadFailure = failures.upload;
  // Upload and download failures outside a dialog retry from the header.
  const looseKind: Action = failures.link ? "link" : failures.download ? "download" : "upload";
  const looseFailure =
    failures.link ?? failures.download ?? (replacing ? undefined : uploadFailure);
  const share = useShareLinks();
  const [busy, setBusy] = useState(false);
  const upload = useRef<HTMLInputElement>(null);
  const uploadFolder = useRef("");
  const { store } = useRefreshRuntime();
  /** `change` shows the result in the tree at once; a failure drops it and runs `restore`. */
  const perform = async (
    kind: Action,
    action: () => Promise<void>,
    change?: FilesChange,
    restore?: () => void,
  ) => {
    setBusy(true);
    clearFailure(kind);
    const mutation =
      change &&
      store.beginMutation(
        crypto.randomUUID(),
        new Map([
          [
            resourceKeyId(paperProfile(projectId).key),
            (value: unknown) => {
              const current = value as PaperResource;
              return { ...current, tree: { ...current.tree, files: change(current.tree.files) } };
            },
          ],
        ]),
      );
    try {
      await action();
      mutation?.settle();
      onChanged();
    } catch (cause) {
      mutation?.fail();
      restore?.();
      setFailures((current) => ({ ...current, [kind]: { message: String(cause), retry: action } }));
    } finally {
      setBusy(false);
    }
  };
  const expand = (path: string) =>
    setOpened((current) => new Set([...current, ...ancestorsOf(path), path]));
  const closeEdit = () => {
    setEdit(null);
    clearFailure("path");
  };
  const savePath = () => {
    const target = edit;
    const path = target?.path.trim().replace(/\/+$/, "");
    if (!target || !path) return;
    const before = { folders: newFolders, opened };
    const restore = () => {
      setNewFolders(before.folders);
      setOpened(() => before.opened);
      setEdit(target);
    };
    setEdit(null);
    if (target.mode === "folder") {
      const from = target.from;
      const parent = parentOf(path);
      const moved = (folder: string) =>
        from && (folder === from || under(folder, from))
          ? path + folder.slice(from.length)
          : folder;
      setNewFolders((current) => (from ? current.map(moved) : [...current, path]));
      if (from) setOpened((current) => new Set([...current].map(moved)));
      if (parent) expand(parent);
      if (!from || !files.some((file) => under(file.path, from))) return;
      void perform(
        "path",
        async () => {
          await api(`${apiBase}/paper/folders/rename`, {
            method: "POST",
            body: JSON.stringify({ path: from, to: path }),
          });
        },
        (current) =>
          current.map((file) =>
            under(file.path, from) ? { ...file, path: moved(file.path) } : file,
          ),
        restore,
      );
      return;
    }
    const file = target.file;
    expand(parentOf(path));
    void perform(
      "path",
      async () => {
        const receipt = await api<{ file_ids: string[]; revision: number }>(
          `${apiBase}/paper/files${file ? `/${encodeURIComponent(file.file_id)}/rename` : ""}`,
          {
            method: "POST",
            body: JSON.stringify({ path, ...(!file ? { kind: "text" } : {}) }),
          },
        );
        if (!file) onSelect(receipt.file_ids[0], receipt.revision);
      },
      (current) =>
        file
          ? current.map((item) => (item.file_id === file.file_id ? { ...item, path } : item))
          : [
              ...current,
              { file_id: `pending:${path}`, path, kind: "text", format: "", size: 0, sha256: "" },
            ],
      restore,
    );
  };
  const uploadFile = (file: globalThis.File, path: string, existing?: PaperFile) =>
    perform("upload", async () => {
      const body = new FormData();
      if (!existing) body.append("path", path);
      body.append("file", file);
      const receipt = await api<{ file_ids: string[]; revision: number }>(
        existing
          ? `${apiBase}/paper/files/${encodeURIComponent(existing.file_id)}/content`
          : `${apiBase}/paper/uploads`,
        { method: existing ? "PUT" : "POST", body },
      );
      setReplacing(null);
      expand(parentOf(path));
      onSelect(receipt.file_ids[0], receipt.revision);
    });
  const startEdit = (next: PathEdit, folder = "") => {
    clearFailure("path");
    if (folder) expand(folder);
    setEdit(next);
  };
  // The root's and a folder's menus start with these; `folder` is "" for the root.
  const createItems = (folder: string): OverflowMenuItem[] => {
    const prefix = folder ? `${folder}/` : "";
    return [
      {
        label: "New file",
        icon: FilePlus,
        onSelect: () => startEdit({ mode: "file", file: null, path: prefix }, folder),
      },
      {
        label: "New folder",
        icon: FolderPlus,
        onSelect: () => startEdit({ mode: "folder", from: null, path: prefix }, folder),
      },
      {
        label: "Upload",
        icon: Upload,
        onSelect: () => {
          uploadFolder.current = folder;
          upload.current?.click();
        },
      },
    ];
  };
  // An empty folder exists only in this browser, so it has nothing to download.
  const entryItems = (
    rename: PathEdit,
    download: StoredPaperItem | null,
    removal: Removal,
    fileId: string | null = null,
  ): OverflowMenuItem[] => [
    { label: "Rename", icon: Pencil, onSelect: () => startEdit(rename) },
    {
      label: "Download",
      icon: Download,
      disabled: !download,
      onSelect: () => {
        if (download) void perform("download", () => downloadPaper(apiBase, projectId, download));
      },
    },
    ...(share && fileId
      ? [
          {
            label: "Copy link",
            icon: Link,
            onSelect: () =>
              void perform("link", () =>
                copyShareLink(projectId, { kind: "paper", item_id: fileId, graph_target: "main" }),
              ),
          },
        ]
      : []),
    {
      label: "Delete",
      icon: Trash2,
      onSelect: () => {
        clearFailure("delete");
        setDeleting(removal);
      },
    },
  ];
  const confirmDelete = (removal: Removal) => {
    const folders = newFolders;
    setDeleting(null);
    const folder = removal.folder;
    if (folder !== undefined)
      setNewFolders((current) => current.filter((item) => item !== folder && !under(item, folder)));
    void perform("delete", removal.remove, removal.hide, () => {
      setNewFolders(folders);
      setDeleting(removal);
    });
  };
  // Cancel, then the action, which turns into its retry after a failure.
  const confirmButtons = (
    action: string,
    failure: Failure | undefined,
    cancel: () => void,
    confirm: () => void,
    retryLabel: string,
  ) => (
    <>
      <button className="button" disabled={busy} onClick={cancel}>
        Cancel
      </button>
      <button
        className={failure ? "icon-button" : "button"}
        aria-label={failure ? retryLabel : undefined}
        title={failure?.message}
        disabled={busy}
        onClick={confirm}
      >
        {failure ? <RotateCcw size={16} /> : action}
      </button>
    </>
  );
  const tree = buildTree(files, newFolders);
  const rows: ReactNode[] = [];
  const addRows = (folder: TreeFolder, depth: number) => {
    for (const entry of folder.children) {
      const indent = { paddingLeft: 8 + depth * 14 };
      if ("file_id" in entry) {
        const name = entry.path.split("/").at(-1);
        rows.push(
          <div
            key={entry.file_id}
            className={`paper-row ${selected === entry.file_id ? "selected" : ""}`}
          >
            <button
              className="paper-file"
              style={indent}
              onPointerEnter={titleWhenTruncated(entry.path)}
              aria-pressed={selected === entry.file_id}
              onClick={() => onSelect(entry.file_id)}
            >
              <File size={15} />
              <span>{name}</span>
            </button>
            <OverflowMenu
              label={`Actions for ${entry.path}`}
              triggerClassName="paper-tree-menu-button"
              portal
              items={entryItems(
                { mode: "file", file: entry, path: entry.path },
                { fileId: entry.file_id, name: name! },
                {
                  name: entry.path,
                  remove: async () => {
                    await api(`${apiBase}/paper/files/${encodeURIComponent(entry.file_id)}`, {
                      method: "DELETE",
                    });
                  },
                  hide: (current) => current.filter((item) => item.file_id !== entry.file_id),
                },
                entry.file_id,
              )}
            />
          </div>,
        );
        continue;
      }
      const open = opened.has(entry.path);
      const empty = !files.some((file) => under(file.path, entry.path));
      rows.push(
        <div key={`folder:${entry.path}`} className="paper-row">
          <button
            className="paper-folder"
            style={indent}
            onPointerEnter={titleWhenTruncated(entry.path)}
            aria-expanded={open}
            onClick={() =>
              setOpened((current) => {
                const next = new Set(current);
                if (open) next.delete(entry.path);
                else next.add(entry.path);
                return next;
              })
            }
          >
            {open ? <FolderOpen size={15} /> : <Folder size={15} />}
            <span>{entry.name}</span>
          </button>
          <OverflowMenu
            label={`Actions for ${entry.path}/`}
            triggerClassName="paper-tree-menu-button"
            portal
            items={[
              ...createItems(entry.path),
              ...entryItems(
                { mode: "folder", from: entry.path, path: entry.path },
                empty ? null : { folder: entry.path, name: `${entry.name}.zip` },
                {
                  name: `${entry.path}/`,
                  folder: entry.path,
                  remove: async () => {
                    if (!empty)
                      await api(`${apiBase}/paper/folders/delete`, {
                        method: "POST",
                        body: JSON.stringify({ path: entry.path }),
                      });
                  },
                  hide: (current) => current.filter((item) => !under(item.path, entry.path)),
                },
              ),
            ]}
          />
        </div>,
      );
      if (open) addRows(entry, depth + 1);
    }
  };
  addRows(tree, 0);
  return (
    <aside
      className={`paper-box paper-files ${Object.values(failures).some(Boolean) ? "paper-failed" : ""}`}
      data-testid="paper-files"
      aria-busy={busy}
    >
      <header className="paper-bar">
        {title ?? <strong className="paper-grow">Files</strong>}
        {exportControl}
        {looseFailure && (
          <button
            className="icon-button"
            aria-label="Retry file operation"
            title={looseFailure.message}
            onClick={() => void perform(looseKind, looseFailure.retry)}
          >
            <RotateCcw size={16} />
          </button>
        )}
        <button className="icon-button" aria-label="Fold files" onClick={onFold}>
          <PanelLeft size={16} />
        </button>
        <OverflowMenu label="File tree actions" items={createItems("")} portal />
        <input
          hidden
          type="file"
          ref={upload}
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (!file) return;
            const path = uploadFolder.current ? `${uploadFolder.current}/${file.name}` : file.name;
            const existing = files.find((entry) => entry.path === path);
            clearFailure("upload");
            if (existing) setReplacing({ file, path, existing });
            else void uploadFile(file, path);
            event.target.value = "";
          }}
        />
      </header>
      <div className="paper-tree paper-well">
        {edit && (
          <form
            className={`paper-path-form ${pathFailure ? "paper-failed" : ""}`}
            onSubmit={(event) => {
              event.preventDefault();
              savePath();
            }}
          >
            <input
              ref={pathInput}
              placeholder={edit.mode === "file" ? "folder/name.md" : "folder"}
              onKeyDown={(event) => {
                if (event.key === "Escape") closeEdit();
              }}
              aria-label={edit.mode === "file" ? "File path" : "Folder path"}
              value={edit.path}
              onChange={(event) => setEdit({ ...edit, path: event.target.value })}
            />
            <button
              className="icon-button compact"
              aria-label="Save file path"
              disabled={busy || !edit.path.trim()}
            >
              {pathFailure ? <RotateCcw size={14} /> : <Check size={14} />}
            </button>
            <button
              type="button"
              className="icon-button compact"
              aria-label="Cancel file path"
              disabled={busy}
              onClick={closeEdit}
            >
              <X size={14} />
            </button>
          </form>
        )}
        {rows}
      </div>
      {replacing && (
        <PaperConfirm
          label={`Replace ${replacing.path}?`}
          failed={Boolean(uploadFailure)}
          onClose={() => {
            setReplacing(null);
            clearFailure("upload");
          }}
        >
          {confirmButtons(
            "Replace",
            uploadFailure,
            () => {
              setReplacing(null);
              clearFailure("upload");
            },
            () => void uploadFile(replacing.file, replacing.path, replacing.existing),
            "Retry upload",
          )}
        </PaperConfirm>
      )}
      {deleting && (
        <PaperConfirm
          label={`Delete ${deleting.name}?`}
          failed={Boolean(deleteFailure)}
          onClose={() => {
            setDeleting(null);
            clearFailure("delete");
          }}
        >
          {confirmButtons(
            "Delete",
            deleteFailure,
            () => {
              setDeleting(null);
              clearFailure("delete");
            },
            () => confirmDelete(deleting),
            "Retry delete",
          )}
        </PaperConfirm>
      )}
    </aside>
  );
}
