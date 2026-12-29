import { EditorState, Text, Transaction, type ChangeSpec } from "@codemirror/state";
import type { EditorView } from "@codemirror/view";
import { api, ApiError } from "../core/api";
import { errorMessage } from "../core/errors";
import { mergeCode, textChange, type LineChange } from "./mergeCode.ts";
import { codeExtensions, freshLines } from "./codeEditorState";

interface Contents {
  sha: string | null;
  text: string | null;
}

export interface CodeFileShown {
  loaded: boolean;
  /** The version on disk that was last read or saved here. */
  sha: string | null;
  /** Why the file does not open. */
  error: string | null;
  unsaved: boolean;
  saving: boolean;
  saveError: string | null;
  missing: boolean;
  /** Another writer's lines that overlap the member's unsaved ones. */
  clash: string | null;
  readOnly: boolean;
}

/** Past this many opened files, those closed without unsaved text are forgotten. */
const KEPT_FILES = 40;
const files = new Map<string, CodeFile>();
const listeners = new Set<() => void>();

const warnBeforeLeaving = (event: BeforeUnloadEvent) => {
  event.preventDefault();
  event.returnValue = "";
};
let guarding = false;
function guardUnsaved() {
  const unsaved = [...files.values()].some((file) => file.getSnapshot().unsaved);
  if (unsaved === guarding) return;
  guarding = unsaved;
  if (unsaved) window.addEventListener("beforeunload", warnBeforeLeaving);
  else window.removeEventListener("beforeunload", warnBeforeLeaving);
}

/** Tells the file tree when any file gains or loses unsaved text. */
export function subscribeUnsaved(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function unsavedCodeKeys(): string {
  return [...files]
    .filter(([, file]) => file.getSnapshot().unsaved)
    .map(([key]) => key)
    .join("\n");
}

/** One file of one checkout, whichever chat shows it; unsaved text outlives the pane.
 *  A read-only view holds its own copy, which never takes that text. */
export function codeFileKey(root: string, path: string, canSave = true): string {
  return `${canSave ? "" : "\0"}${root}\0${path}`;
}

export function codeFile(root: string, path: string, canSave = true): CodeFile {
  const key = codeFileKey(root, path, canSave);
  let file = files.get(key);
  if (!file) {
    if (files.size >= KEPT_FILES)
      for (const [other, open] of files) if (open.idle()) files.delete(other);
    file = new CodeFile(path, canSave);
    files.set(key, file);
  }
  return file;
}

function lineEnding(text: string): "\n" | "\r\n" | null {
  if (!text.includes("\r")) return "\n";
  return /\r(?!\n)|(^|[^\r])\n/.test(text) ? null : "\r\n";
}

const split = (text: string) => text.split(/\r\n?|\n/);
const linesOf = (text: Text) => [...text.iterLines()];

export class CodeFile {
  state: EditorState = EditorState.create();
  view: EditorView | null = null;
  readonly path: string;
  private readonly canSave: boolean;
  private base = Text.empty;
  private sha: string | null = null;
  private eol: "\n" | "\r\n" | null = "\n";
  private theirs: { sha: string; text: string } | null = null;
  private shown: CodeFileShown = {
    loaded: false,
    sha: null,
    error: null,
    unsaved: false,
    saving: false,
    saveError: null,
    missing: false,
    clash: null,
    readOnly: false,
  };
  private readonly watchers = new Set<() => void>();
  private reading = false;

  constructor(path: string, canSave: boolean) {
    this.path = path;
    this.canSave = canSave;
  }

  subscribe = (listener: () => void) => {
    this.watchers.add(listener);
    return () => {
      this.watchers.delete(listener);
    };
  };

  getSnapshot = () => this.shown;

  idle() {
    return !this.watchers.size && !this.shown.unsaved && !this.shown.saving;
  }

  private show(change: Partial<CodeFileShown>) {
    const next = { ...this.shown, ...change };
    if (
      Object.keys(next).every((key) => Object.is(next[key as "error"], this.shown[key as "error"]))
    )
      return;
    const unsavedChanged = next.unsaved !== this.shown.unsaved;
    this.shown = next;
    this.watchers.forEach((listener) => listener());
    if (unsavedChanged) {
      guardUnsaved();
      listeners.forEach((listener) => listener());
    }
  }

  /** The editor's new state after typing or a merge. */
  accept(state: EditorState) {
    const edited = !state.doc.eq(this.state.doc);
    this.state = state;
    if (edited) this.showUnsaved();
  }

  private showUnsaved() {
    this.show({ unsaved: this.canSave && (this.shown.missing || !this.state.doc.eq(this.base)) });
  }

  private edit(changes: ChangeSpec, lines: readonly number[] = []) {
    const spec = {
      changes,
      annotations: Transaction.addToHistory.of(false),
    };
    if (this.view) this.view.dispatch(spec);
    else this.accept(this.state.update(spec).state);
    if (this.view && lines.length) this.view.dispatch({ effects: freshLines.of(lines) });
  }

  /** Reads the file again; the first read opens it. */
  async refresh(codeBase: string, alias: string): Promise<void> {
    if (this.reading || this.shown.saving) return;
    this.reading = true;
    const known = this.theirs?.sha ?? this.sha;
    const before = this.sha;
    try {
      const query = new URLSearchParams({ path: this.path });
      if (known) query.set("known_sha", known);
      const found = await api<Contents>(`${codeBase}/${encodeURIComponent(alias)}/file?${query}`);
      if (this.shown.saving || before !== this.sha) return;
      this.receive(found);
    } catch (cause) {
      if (!this.shown.loaded) this.show({ error: errorMessage(cause) });
    } finally {
      this.reading = false;
    }
  }

  private locked() {
    return !this.canSave || this.eol === null;
  }

  private receive({ sha, text }: Contents) {
    if (sha === null) {
      if (!this.shown.loaded) this.show({ error: "This file doesn't exist." });
      else if (!this.shown.missing) {
        this.sha = null;
        this.theirs = null;
        this.show({ missing: true, clash: null, unsaved: this.canSave });
      }
      return;
    }
    if (text === null) return;
    if (!this.shown.loaded) {
      this.eol = lineEnding(text);
      this.state = EditorState.create({
        doc: Text.of(split(text)),
        extensions: codeExtensions(this.path, text, this.locked()),
      });
      this.base = this.state.doc;
      this.sha = sha;
      this.show({ loaded: true, sha, error: null, readOnly: this.locked() });
      return;
    }
    this.show({ missing: false });
    this.merge(sha, text);
  }

  private merge(sha: string, text: string) {
    const mine = linesOf(this.state.doc);
    const merged = mergeCode(linesOf(this.base), mine, split(text));
    const changed = merged.changes.flatMap((change, index) => {
      const before = merged.changes
        .slice(0, index)
        .reduce((sum, item) => sum + item.insert.length - (item.to - item.from), 0);
      return change.insert.map((_, line) => change.from + before + line + 1);
    });
    if (merged.changes.length)
      this.edit(
        merged.changes.map((change) => textChange(mine, change)),
        changed,
      );
    if (merged.clashes.length) {
      this.theirs = { sha, text };
      this.show({ clash: merged.clashes.map((change) => change.insert.join("\n")).join("\n") });
      return;
    }
    this.settle(sha, text);
  }

  /** The member's text now stands on this version of the file. */
  private settle(sha: string, text: string) {
    this.sha = sha;
    this.eol = lineEnding(text);
    this.base = Text.of(split(text));
    this.theirs = null;
    this.show({ sha, clash: null, saveError: null, readOnly: this.locked() });
    this.showUnsaved();
  }

  resolveClash(keepMine: boolean) {
    const theirs = this.theirs;
    if (!theirs) return;
    if (!keepMine) {
      const mine = linesOf(this.state.doc);
      const clashes: LineChange[] = mergeCode(linesOf(this.base), mine, split(theirs.text)).clashes;
      this.edit(clashes.map((change) => textChange(mine, change)));
    }
    this.settle(theirs.sha, theirs.text);
  }

  /** Saves; an agent's edit elsewhere in the file merges in first and the save goes again. */
  async save(codeBase: string, alias: string): Promise<void> {
    if (!this.shown.unsaved || this.shown.saving || this.shown.clash !== null) return;
    if (this.locked()) return;
    this.show({ saving: true, saveError: null });
    try {
      for (let attempt = 0; attempt < 3; attempt++) {
        const doc = this.state.doc;
        const text = linesOf(doc).join(this.eol ?? "\n");
        try {
          const { sha } = await api<{ sha: string }>(
            `${codeBase}/${encodeURIComponent(alias)}/file`,
            {
              method: "PUT",
              body: JSON.stringify({ path: this.path, text, expect_sha: this.sha }),
            },
          );
          this.show({ missing: false });
          this.settle(sha, text);
          return;
        } catch (cause) {
          if (!(cause instanceof ApiError) || cause.code !== "code_file_changed") throw cause;
          this.receive(cause.detail as unknown as Contents);
          if (this.shown.clash !== null) return;
        }
      }
      this.show({ saveError: "This file keeps changing. Save again." });
    } catch (cause) {
      this.show({ saveError: errorMessage(cause) });
    } finally {
      this.show({ saving: false });
    }
  }
}
