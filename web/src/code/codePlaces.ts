import { readsRendered, type RepositoryFileTarget } from "../core/repositoryFileLinks.ts";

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

/** The project's shared checkouts, which no chat owns, to read only. */
export function sharedCodeUrl(projectId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}/repositories/code`;
}

/** Where a linked file sits in these folders; null leaves it to another view. The
 *  preview never reads a chat's worktree, so every file there opens as code. */
export function placeInCode(
  target: RepositoryFileTarget,
  repositories: readonly CodeRepository[],
): CodePlace | null {
  const inside = repositories.flatMap(({ alias, root, worktree }) => {
    const folder = `${root.replace(/\/+$/, "")}/`;
    return target.path.startsWith(folder) && target.path.length > folder.length
      ? [{ worktree, alias, path: target.path.slice(folder.length) }]
      : [];
  });
  if (inside.length !== 1) return null;
  const [{ worktree, alias, path }] = inside;
  if (!worktree && readsRendered(path)) return null;
  return { alias, path, ...(target.line ? { line: target.line } : {}) };
}

/** A code comment's target: its chat, then the file. Mirrors `code_target_parts`. */
export function codeTargetId(chatId: string, place: CodePlace): string {
  return `${chatId}:${place.alias}:${place.path}`;
}

export function codeTargetPlace(targetId: string, chatId: string): CodePlace | null {
  const [chat, alias, ...path] = targetId.split(":");
  return chat === chatId && alias && path.length ? { alias, path: path.join(":") } : null;
}

/** How a file shows rendered: text can also show its source, media never can, and null
 *  is source only. Mirrors `ARTIFACT_MEDIA_TYPES` in src/rcp/artifacts.py. */
export function renderedKind(path: string): "text" | "media" | "pdf" | null {
  if (/\.(md|markdown|html?|svg)$/i.test(path)) return "text";
  if (/\.(png|jpe?g|gif|webp|mp4|m4v|mov|webm)$/i.test(path)) return "media";
  return /\.pdf$/i.test(path) ? "pdf" : null;
}
