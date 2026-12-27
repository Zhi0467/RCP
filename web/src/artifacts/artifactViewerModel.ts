import { useSyncExternalStore } from "react";
import { readsRendered } from "../core/repositoryFileLinks";
import { resourceKeyId, type ResourceStore } from "../core/resourceStore";
import { runArtifactsProfile } from "./artifactResources";
import { graphTargetFromHash } from "../core/graphTarget";
import { parseProjectHash } from "../experiments/experimentBoardModel";
import type { ArtifactView, GraphTargetRef, RunArtifactEntry } from "../core/types";

export type ArtifactViewerTarget =
  | { kind: "artifact"; projectId: string; artifactId: string }
  | { kind: "space-artifact"; viewerUrl: string; name: string }
  | ({ kind: "repository"; code: boolean } & RepositoryFileInput);
export interface RepositoryFileInput {
  projectId: string;
  path: string;
  line?: number | null;
  /** The chat whose folders hold it, which may edit it, and whether its composer takes
   *  comments on it. */
  chat?: { id: string; comments: boolean };
}
let target: ArtifactViewerTarget | null = null;
let requestGeneration = 0;
const listeners = new Set<() => void>();
function publish(next: ArtifactViewerTarget | null) {
  requestGeneration += 1;
  target = next;
  listeners.forEach((listener) => listener());
}
export function openArtifact(input: { projectId: string; artifactId: string }): void {
  publish({ kind: "artifact", ...input });
}

/** Whether such a row offers only Download: a plain file, or a PDF with no stored viewer. */
export function artifactDownloadOnly(view: ArtifactView, stored = true): boolean {
  return view === "file" || (view === "pdf" && !stored);
}

/**
 * The graph an artifact belongs to, read from its chat link. An experiment
 * run's link names its branch in the route, which a plain chat link does not.
 */
export function artifactGraphTarget(chatHref: string): GraphTargetRef {
  return parseProjectHash(chatHref).experimentRoute?.graph_target ?? graphTargetFromHash(chatHref);
}

export function openSpaceArtifact(input: { viewerUrl: string; name: string }): void {
  publish({ kind: "space-artifact", ...input });
}
/** A chat's file and any source open as code; another image or Markdown file opens
 *  as a rendered preview. */
export function openRepositoryFile(input: RepositoryFileInput): void {
  publish({
    kind: "repository",
    code: Boolean(input.chat) || !readsRendered(input.path),
    ...input,
  });
}
export function closeArtifactViewer(): void {
  publish(null);
}
/** A finished Delete closes the viewer only while it still shows that artifact. */
export function closeArtifactIfOpen(artifactId: string): void {
  if (target?.kind === "artifact" && target.artifactId === artifactId) publish(null);
}

export function useArtifactViewerTarget() {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => target,
    () => null,
  );
}

// A collapsed viewer lives in the project's dock, which the workspace renders;
// the workspace hides the viewer while a space-level page covers the project.
export interface DockedArtifact {
  title: string;
  restore: () => void;
}
let docked: DockedArtifact | null = null;
let hidden = false;
const shellListeners = new Set<() => void>();
function subscribeShell(listener: () => void) {
  shellListeners.add(listener);
  return () => {
    shellListeners.delete(listener);
  };
}
export function publishDockedArtifact(next: DockedArtifact | null): void {
  if (docked?.title === next?.title && docked?.restore === next?.restore) return;
  docked = next;
  shellListeners.forEach((listener) => listener());
}
export function currentDockedArtifact(): DockedArtifact | null {
  return docked;
}
export function useDockedArtifact(): DockedArtifact | null {
  return useSyncExternalStore(subscribeShell, currentDockedArtifact, () => null);
}
export function setArtifactViewerHidden(next: boolean): void {
  if (hidden === next) return;
  hidden = next;
  shellListeners.forEach((listener) => listener());
}
export function useArtifactViewerHidden(): boolean {
  return useSyncExternalStore(
    subscribeShell,
    () => hidden,
    () => false,
  );
}

let resourceStore: ResourceStore | null = null;

/** The App runtime owns this binding, including backend/member replacement. */
export function bindArtifactResourceStore(store: ResourceStore): () => void {
  resourceStore = store;
  return () => {
    if (resourceStore === store) resourceStore = null;
  };
}

function storedRead(
  store: ResourceStore,
  projectId: string,
  id: string,
): Promise<RunArtifactEntry[]> {
  return new Promise<RunArtifactEntry[]>((resolve, reject) => {
    const read = () => {
      const view = store.view<RunArtifactEntry[]>(id);
      if (view.value !== undefined) {
        unsubscribe();
        resolve(view.value);
      } else if (view.error || resourceStore !== store || store.requests(projectId).length === 0) {
        unsubscribe();
        reject(view.error ?? new Error("Artifact refresh target was closed."));
      }
    };
    const unsubscribe = store.subscribe(read);
    read();
  });
}

export async function openEpisodeReport(input: {
  projectId: string;
  episodeId: string;
}): Promise<void> {
  const generation = ++requestGeneration;
  const store = resourceStore;
  if (!store) throw new Error("Artifact refresh runtime is unavailable.");
  const profile = runArtifactsProfile(input.projectId, input.episodeId);
  const unheld = !store.isHeld(resourceKeyId(profile.key));
  const id = store.register(input.projectId, profile);
  // A one-shot lookup: its registration ends with the lookup.
  const lookup =
    unheld && store.view(id).value !== undefined ? store.refresh(id) : Promise.resolve();
  const artifacts = await lookup
    .then(() => storedRead(store, input.projectId, id))
    .finally(() => store.release(input.projectId, [id]));
  if (generation !== requestGeneration || resourceStore !== store) return;
  const report = artifacts.find((artifact) => artifact.supplier === "episode_ending");
  if (!report) throw new Error("The episode report is unavailable.");
  openArtifact({ projectId: input.projectId, artifactId: report.artifact_id });
}
