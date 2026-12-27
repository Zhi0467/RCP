import type { Repository } from "./types";

export interface RepositoryFileTarget {
  path: string;
  line: number | null;
}

export type RepositoryFileErrorReason = "invalid" | "no-match" | "ambiguous";

export type RepositoryFileResolution =
  | { kind: "resolved"; target: RepositoryFileTarget }
  | { kind: "error"; reason: RepositoryFileErrorReason; message: string };

// Mirror ARTIFACT_REFERENCE_SCHEME in src/rcp/agents/artifact_contract.py.
const ARTIFACT_REFERENCE = /^artifact:([A-Za-z0-9_-]+)$/;

/** The saved artifact an `artifact:ID` link or embed names, or null for any other href. */
export function artifactReferenceId(href: string | undefined): string | null {
  return ARTIFACT_REFERENCE.exec(href ?? "")?.[1] ?? null;
}

export function isRepositoryFileHrefCandidate(href: string | undefined): boolean {
  return Boolean(href && parseAbsoluteFileHref(href));
}

/** An original a reply references in place: a repository file path or a saved artifact id. */
export function isReferenceHrefCandidate(href: string | undefined): boolean {
  return (
    isRepositoryFileHrefCandidate(href) ||
    artifactReferenceId(href) !== null ||
    turnArtifactLocation(href ?? "") !== null
  );
}

/** A repository file link's absolute path and line, before any repository claims it. */
export function repositoryFileHrefTarget(href: string): RepositoryFileTarget | null {
  return parseAbsoluteFileHref(href);
}

export function resolveRepositoryFileHref(
  href: string,
  repositories: readonly Repository[],
): RepositoryFileResolution {
  const parsed = parseAbsoluteFileHref(href);
  if (!parsed) {
    return { kind: "error", reason: "invalid", message: "Repository file link is invalid." };
  }

  const matches = repositories.flatMap((repository) => {
    const root = normalizeRepositoryRoot(repository.path);
    if (!root || !pathIsWithinRoot(parsed.path, root)) return [];
    return [repository];
  });

  if (matches.length === 0) {
    return {
      kind: "error",
      reason: "no-match",
      message: "Repository file link does not match a configured repository.",
    };
  }

  if (matches.length > 1) {
    const aliases = [...new Set(matches.map((repository) => repository.alias))].sort();
    return {
      kind: "error",
      reason: "ambiguous",
      message: `Repository file link matches multiple repositories: ${aliases.join(", ")}.`,
    };
  }

  return {
    kind: "resolved",
    target: {
      path: parsed.path,
      line: parsed.line,
    },
  };
}

/** The turn folder and file name of a cited `.../turns/<folder>/artifacts/<name>`,
 * absolute or relative to the run workspace. */
export function turnArtifactLocation(href: string): { folder: string; name: string } | null {
  const parsed = parseAbsoluteFileHref(href.startsWith("turns/") ? `/${href}` : href);
  if (!parsed || parsed.line !== null) return null;
  const parts = parsed.path.split("/");
  const name = parts.at(-1);
  if (parts.length < 5 || parts.at(-2) !== "artifacts" || parts.at(-4) !== "turns" || !name) {
    return null;
  }
  return { folder: parts.at(-3) as string, name };
}

/** Images and Markdown read better rendered, so their links keep the preview. */
export function readsRendered(path: string): boolean {
  return /\.(png|jpe?g|gif|webp|svg|md|markdown)$/i.test(path);
}

export function repositoryFilePreviewUrl(projectId: string, target: RepositoryFileTarget): string {
  const query = new URLSearchParams({ path: target.path });
  if (target.line !== null) query.set("line", String(target.line));
  return `/api/projects/${encodeURIComponent(projectId)}/repositories/files/preview?${query}`;
}

function parseAbsoluteFileHref(href: string): { path: string; line: number | null } | null {
  if (!href.startsWith("/") || href.startsWith("//") || href.includes("?") || href.includes("#")) {
    return null;
  }

  let decoded: string;
  try {
    decoded = decodeURIComponent(href);
  } catch {
    return null;
  }
  if (!isConservativeAbsolutePosixPath(decoded)) return null;

  const slash = decoded.lastIndexOf("/");
  const basename = decoded.slice(slash + 1);
  const suffix = /^(.*):([1-9]\d*):[1-9]\d*$/.exec(basename) ?? /^(.*):([1-9]\d*)$/.exec(basename);
  if (!suffix?.[1]) return { path: decoded, line: null };

  const line = Number(suffix[2]);
  if (!Number.isSafeInteger(line)) return { path: decoded, line: null };
  return { path: `${decoded.slice(0, slash + 1)}${suffix[1]}`, line };
}

function normalizeRepositoryRoot(path: string): string | null {
  const normalized = path === "/" ? path : path.replace(/\/+$/, "");
  return isConservativeAbsolutePosixPath(normalized) ? normalized : null;
}

function isConservativeAbsolutePosixPath(path: string): boolean {
  if (
    !path.startsWith("/") ||
    path.startsWith("//") ||
    path.includes("\\") ||
    path.includes("\0")
  ) {
    return false;
  }
  if (path === "/") return true;
  return !path
    .split("/")
    .some((part, index) => index > 0 && (part === "" || part === "." || part === ".."));
}

function pathIsWithinRoot(path: string, root: string): boolean {
  return root === "/" ? path.startsWith("/") : path === root || path.startsWith(`${root}/`);
}
