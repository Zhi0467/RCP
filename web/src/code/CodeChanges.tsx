import { useSyncExternalStore } from "react";
import { ArrowDown, ArrowUp, GitBranch, Minus, Plus } from "lucide-react";
import { CodeFileIcon } from "./CodeFileIcon";
import {
  committable,
  pushable,
  stageable,
  type CodeChange,
  type CodeGit,
  type ShownDiff,
} from "./codeGit";
import type { CodeRepository } from "./codePlaces.ts";
import "./code-changes.css";

const NAMES: Record<string, string> = {
  M: "Modified",
  A: "Added",
  D: "Deleted",
  T: "Type changed",
  U: "Untracked",
  "!": "Conflict",
};

export function ChangeLetter({ change }: { change: string }) {
  return (
    <em className="code-letter" data-change={change} title={NAMES[change]}>
      {change}
    </em>
  );
}

/** Pull and push, with how many commits each would move. */
export function CodeSync({ git, onPulled }: { git: CodeGit; onPulled: () => void }) {
  const { changes, busy } = useSyncExternalStore(git.subscribe, git.getSnapshot);
  if (!changes?.branch) return null;
  const { ahead, behind, upstream } = changes;
  return (
    <span className="code-sync">
      <button
        type="button"
        aria-label="Pull"
        title={upstream ? `Pull from ${upstream}` : "This branch isn't on the remote yet"}
        data-waiting={behind > 0}
        data-busy={busy === "pull"}
        disabled={busy !== null || !upstream}
        onClick={() => void git.sync("pull").then((done) => done && onPulled())}
      >
        <ArrowDown size={14} />
        {behind > 0 && behind}
      </button>
      <button
        type="button"
        aria-label="Push"
        title={upstream ? "Push" : "Push this new branch"}
        data-waiting={pushable(changes)}
        data-busy={busy === "push"}
        disabled={busy !== null || !pushable(changes)}
        onClick={() => void git.sync("push")}
      >
        <ArrowUp size={14} />
        {ahead > 0 && ahead}
      </button>
    </span>
  );
}

export function RepositoryChanges({
  git,
  repository,
  nested,
  shown,
  onShow,
  onPulled,
  onAsk,
}: {
  git: CodeGit;
  repository: CodeRepository;
  /** Several checkouts each name themselves and carry their own pull and push. */
  nested: boolean;
  shown: ShownDiff | null;
  onShow: (diff: ShownDiff) => void;
  onPulled: () => void;
  onAsk?: (text: string) => void;
}) {
  const state = useSyncExternalStore(git.subscribe, git.getSnapshot);
  const { changes, failure, busy, message } = state;
  const { alias } = repository;
  const row = (item: CodeChange, staged: boolean) => (
    <ChangeRow
      key={item.path}
      item={item}
      staged={staged}
      selected={shown?.alias === alias && shown.path === item.path && shown.staged === staged}
      disabled={busy !== null}
      onShow={() => onShow({ alias, path: item.path, staged })}
      onMove={() => void (staged ? git.unstage([item.path]) : git.stage([item.path]))}
    />
  );
  const all = !changes?.staged_count;
  return (
    <section className="code-changes" aria-label={`Changes in ${alias}`}>
      {nested && (
        <header className="code-changes-repository">
          <strong>{alias}</strong>
          <span className="code-branch" title={changes?.branch ?? undefined}>
            {changes?.branch && (
              <>
                <GitBranch size={12} />
                <span>{changes.branch}</span>
              </>
            )}
          </span>
          <CodeSync git={git} onPulled={onPulled} />
        </header>
      )}
      {failure?.code === "unread" && <p className="code-none">{failure.message}</p>}
      {failure && failure.code !== "unread" && (
        <div className="code-notice code-git-failure" role="alert">
          <span>{failure.message}</span>
          {failure.code === "code_git_diverged" && onAsk && (
            <button
              type="button"
              className="button compact"
              onClick={() =>
                onAsk(
                  `In ${repository.root}, merge ${changes?.upstream ?? "the remote branch"} into ${changes?.branch ?? "this branch"}, then push it.`,
                )
              }
            >
              Ask the agent
            </button>
          )}
        </div>
      )}
      {changes && (changes.staged_count > 0 || changes.unstaged_count > 0) && (
        <form
          className="code-commit"
          onSubmit={(event) => {
            event.preventDefault();
            void git.commit();
          }}
        >
          <textarea
            aria-label="Commit message"
            placeholder="Commit message"
            title="⌘Enter / Ctrl+Enter commits"
            rows={2}
            value={message}
            onChange={(event) => git.type(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey)) return;
              event.preventDefault();
              void git.commit();
            }}
          />
          <button className="button primary compact" disabled={!committable(state)}>
            {all ? "Commit all" : "Commit"}
          </button>
        </form>
      )}
      {changes && !changes.staged_count && !changes.unstaged_count && (
        <p className="code-none">No changes</p>
      )}
      {changes && changes.staged_count > 0 && (
        <Group
          name="Staged"
          count={changes.staged_count}
          listed={changes.staged.length}
          action="Unstage all"
          disabled={busy !== null}
          onAll={() => void git.unstage(changes.staged.map((item) => item.path))}
        >
          {changes.staged.map((item) => row(item, true))}
        </Group>
      )}
      {changes && changes.unstaged_count > 0 && (
        <Group
          name="Not staged"
          count={changes.unstaged_count}
          listed={changes.unstaged.length}
          action="Stage all"
          disabled={busy !== null || !stageable(changes).length}
          onAll={() => void git.stage(stageable(changes))}
        >
          {changes.unstaged.map((item) => row(item, false))}
        </Group>
      )}
    </section>
  );
}

function Group({
  name,
  count,
  listed,
  action,
  disabled,
  onAll,
  children,
}: {
  name: string;
  count: number;
  listed: number;
  action: "Stage all" | "Unstage all";
  disabled: boolean;
  onAll: () => void;
  children: React.ReactNode;
}) {
  return (
    <div role="group" aria-label={name}>
      <div className="code-group">
        <span>
          {name} <i>{count}</i>
        </span>
        <button
          type="button"
          className="code-act"
          aria-label={action}
          title={action}
          disabled={disabled}
          onClick={onAll}
        >
          {action === "Stage all" ? <Plus size={14} /> : <Minus size={14} />}
        </button>
      </div>
      {children}
      {count > listed && <p className="code-none">{count - listed} more not listed</p>}
    </div>
  );
}

function ChangeRow({
  item,
  staged,
  selected,
  disabled,
  onShow,
  onMove,
}: {
  item: CodeChange;
  staged: boolean;
  selected: boolean;
  disabled: boolean;
  onShow: () => void;
  onMove: () => void;
}) {
  const cut = item.path.lastIndexOf("/");
  const name = item.path.slice(cut + 1);
  const action = staged ? "Unstage" : "Stage";
  return (
    <div className="code-change" data-change={item.change}>
      <button
        type="button"
        className="code-row"
        aria-current={selected || undefined}
        title={item.path}
        onClick={onShow}
      >
        <CodeFileIcon name={name} />
        <span className="code-name">{name}</span>
        {cut > 0 && <small>{item.path.slice(0, cut)}</small>}
      </button>
      <button
        type="button"
        className="code-act"
        aria-label={`${action} ${item.path}`}
        title={action}
        disabled={disabled}
        onClick={onMove}
      >
        {staged ? <Minus size={14} /> : <Plus size={14} />}
      </button>
      <ChangeLetter change={item.change} />
    </div>
  );
}
