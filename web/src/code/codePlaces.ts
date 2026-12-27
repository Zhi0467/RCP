import type { RepositoryFileTarget } from "../core/repositoryFileLinks.ts";

/** A repository folder as one chat's agent sees it. */
export interface CodeRepository {
  alias: string;
  root: string;
  worktree: boolean;
}

/** A file to open, at a line when one is named. */
export interface CodePlace {
  alias: string;
  path: string;
  line?: number;
}

export function codeUrl(projectId: string, chatId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}/chats/${encodeURIComponent(chatId)}/code`;
}

const RENDERED = /\.(png|jpe?g|gif|webp|svg|md|markdown)$/i;

/** Where a linked file sits in the chat's folders; null keeps the link's own preview. */
export function placeInCode(
  target: RepositoryFileTarget,
  repositories: readonly CodeRepository[],
): CodePlace | null {
  if (RENDERED.test(target.path)) return null;
  const inside = repositories.flatMap(({ alias, root }) => {
    const folder = `${root.replace(/\/+$/, "")}/`;
    return target.path.startsWith(folder) && target.path.length > folder.length
      ? [{ alias, path: target.path.slice(folder.length) }]
      : [];
  });
  if (inside.length !== 1) return null;
  return { ...inside[0], ...(target.line ? { line: target.line } : {}) };
}

/** A code comment's target: its chat, then the file. Mirrors `code_target_parts`. */
export function codeTargetId(chatId: string, place: CodePlace): string {
  return `${chatId}:${place.alias}:${place.path}`;
}

export function codeTargetPlace(targetId: string, chatId: string): CodePlace | null {
  const [chat, alias, ...path] = targetId.split(":");
  return chat === chatId && alias && path.length ? { alias, path: path.join(":") } : null;
}
