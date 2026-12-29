import { useMemo, useSyncExternalStore } from "react";
import { api, ApiError } from "../core/api.ts";
import { errorMessage } from "../core/errors.ts";
import type { CodeRepository } from "./codePlaces.ts";

/** Git's letter for one side of a file: `U` is untracked and `!` a merge conflict. */
export interface CodeChange {
  path: string;
  change: string;
}

export interface CodeChanges {
  branch: string | null;
  upstream: string | null;
  ahead: number;
  behind: number;
  /** Names the staged content, so a commit holds only what the member saw. */
  index: string;
  staged: CodeChange[];
  unstaged: CodeChange[];
  staged_count: number;
  unstaged_count: number;
}

export type CodeGitAction = "stage" | "unstage" | "commit" | "pull" | "push";

export interface CodeGitShown {
  changes: CodeChanges | null;
  busy: CodeGitAction | null;
  failure: { code: string | undefined; message: string } | null;
  message: string;
}

/** A diff to show; `staged` picks its side when a file has both. */
export interface ShownDiff {
  alias: string;
  path: string;
  staged: boolean;
}

const REMOTE_CHECK_MS = 180_000;
const BLANK: CodeGitShown = { changes: null, busy: null, failure: null, message: "" };
const kept = new Map<string, CodeGit>();

/** One checkout's changes, shared by every view of it; a typed message outlives the pane. */
export function codeGit(base: string, repository: CodeRepository): CodeGit {
  const key = `${base}\0${repository.root}`;
  let git = kept.get(key);
  if (!git) {
    git = new CodeGit(`${base}/${encodeURIComponent(repository.alias)}`);
    kept.set(key, git);
  }
  return git;
}

export class CodeGit {
  readonly url: string;
  private shown = BLANK;
  private listeners = new Set<() => void>();
  private turn = 0;
  private reading = false;
  private checked = 0;

  constructor(url: string) {
    this.url = url;
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };
  getSnapshot = () => this.shown;

  private show(next: Partial<CodeGitShown>) {
    this.shown = { ...this.shown, ...next };
    this.listeners.forEach((listener) => listener());
  }

  private receive(changes: CodeChanges) {
    if (JSON.stringify(changes) !== JSON.stringify(this.shown.changes)) this.show({ changes });
  }

  type(message: string) {
    this.show({ message });
  }

  /** An answer older than the member's last action is dropped. */
  async read(): Promise<void> {
    if (this.reading || this.shown.busy) return;
    this.reading = true;
    const turn = this.turn;
    try {
      const changes = await api<CodeChanges>(`${this.url}/changes`);
      if (turn !== this.turn) return;
      this.receive(changes);
      if (this.shown.failure?.code === "unread") this.show({ failure: null });
    } catch (cause) {
      if (turn === this.turn && !this.shown.changes)
        this.show({ failure: { code: "unread", message: errorMessage(cause) } });
    } finally {
      this.reading = false;
    }
  }

  /** Ask the remote for new commits; being offline is not worth a message. */
  async checkRemote(): Promise<void> {
    if (!this.shown.changes?.upstream || this.shown.busy) return;
    if (Date.now() - this.checked < REMOTE_CHECK_MS) return;
    this.checked = Date.now();
    const turn = this.turn;
    try {
      const changes = await this.post("remote/fetch", {});
      if (turn === this.turn) this.receive(changes);
    } catch {
      return;
    }
  }

  private post(path: string, body: object): Promise<CodeChanges> {
    return api<CodeChanges>(`${this.url}/${path}`, { method: "POST", body: JSON.stringify(body) });
  }

  private async act(action: CodeGitAction, run: () => Promise<CodeChanges>): Promise<boolean> {
    if (this.shown.busy) return false;
    this.turn++;
    this.show({ busy: action, failure: null });
    try {
      this.receive(await run());
      return true;
    } catch (cause) {
      const code = cause instanceof ApiError ? cause.code : undefined;
      if (cause instanceof ApiError && code === "code_index_changed")
        this.receive(cause.detail!.changes as CodeChanges);
      this.show({ failure: { code, message: errorMessage(cause) } });
      return false;
    } finally {
      this.show({ busy: null });
      if (this.shown.failure) void this.read();
    }
  }

  stage(paths: readonly string[]) {
    return this.act("stage", () => this.post("stage", { paths }));
  }

  unstage(paths: readonly string[]) {
    return this.act("unstage", () => this.post("unstage", { paths }));
  }

  /** With nothing staged, a commit takes every change, as VS Code's does. */
  async commit(): Promise<boolean> {
    const { changes, message } = this.shown;
    if (!changes || !committable(this.shown)) return false;
    const done = await this.act("commit", async () => {
      const { index } = changes.staged_count
        ? changes
        : await this.post("stage", { paths: changes.unstaged.map((item) => item.path) });
      return this.post("commit", { message, index });
    });
    if (done && this.shown.message === message) this.type("");
    return done;
  }

  sync(action: "pull" | "push") {
    return this.act(action, () => this.post(`remote/${action}`, {}));
  }
}

export function committable({ changes, message, busy }: CodeGitShown): boolean {
  if (!changes || busy || !message.trim()) return false;
  if (changes.unstaged.some((item) => item.change === "!")) return false;
  return changes.staged_count > 0 || stageable(changes).length > 0;
}

/** What Stage all takes: a conflict is resolved one file at a time. */
export function stageable(changes: CodeChanges): string[] {
  return changes.unstaged.filter((item) => item.change !== "!").map((item) => item.path);
}

export function pushable(changes: CodeChanges): boolean {
  return changes.branch !== null && (changes.ahead > 0 || changes.upstream === null);
}

/** The diff still there to show: staging a file moves its diff to the other side. */
export function currentDiff(changes: CodeChanges | null, wanted: ShownDiff): ShownDiff | null {
  if (!changes) return wanted;
  const on = (staged: boolean) =>
    (staged ? changes.staged : changes.unstaged).some((item) => item.path === wanted.path);
  if (on(wanted.staged)) return wanted;
  return on(!wanted.staged) ? { ...wanted, staged: !wanted.staged } : null;
}

export function changeCount(changes: CodeChanges | null): number {
  if (!changes) return 0;
  const both = new Set(changes.staged.map((item) => item.path));
  const twice = changes.unstaged.filter((item) => both.has(item.path)).length;
  return changes.staged_count + changes.unstaged_count - twice;
}

/** Each changed file's letter for the tree, the working copy's before the staged one. */
export function changeLetters(changes: CodeChanges | null): ReadonlyMap<string, string> {
  return new Map(
    [...(changes?.staged ?? []), ...(changes?.unstaged ?? [])].map((item) => [
      item.path,
      item.change,
    ]),
  );
}

/** Subscribes to several checkouts at once; the answers keep the checkouts' order. */
export function useCodeGits(gits: readonly CodeGit[]): readonly CodeGitShown[] {
  const joined = useMemo(() => {
    let last: readonly CodeGitShown[] = [];
    return {
      subscribe: (listener: () => void) => {
        const ends = gits.map((git) => git.subscribe(listener));
        return () => ends.forEach((end) => end());
      },
      snapshot: () => {
        const next = gits.map((git) => git.getSnapshot());
        if (next.length !== last.length || next.some((item, at) => item !== last[at])) last = next;
        return last;
      },
    };
  }, [gits]);
  return useSyncExternalStore(joined.subscribe, joined.snapshot);
}

export interface DiffRow {
  kind: " " | "+" | "-" | "@";
  /** The line's number in its own version of the file. */
  number: number | null;
  text: string;
}

export function diffRows(lines: readonly string[]): DiffRow[] {
  let before = 0;
  let after = 0;
  const rows: DiffRow[] = [];
  for (const line of lines) {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)/.exec(line);
    if (hunk) {
      before = Number(hunk[1]);
      after = Number(hunk[2]);
      if (rows.length) rows.push({ kind: "@", number: null, text: "⋯" });
      continue;
    }
    const kind = line[0] === "+" || line[0] === "-" ? line[0] : " ";
    rows.push({ kind, number: kind === "-" ? before : after, text: line.slice(1) });
    if (kind !== "+") before++;
    if (kind !== "-") after++;
  }
  return rows;
}
