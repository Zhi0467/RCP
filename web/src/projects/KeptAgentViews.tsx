import {
  Activity,
  Suspense,
  lazy,
  useLayoutEffect,
  useRef,
  type ComponentProps,
  type ReactNode,
} from "react";
import type { ResourceStore } from "../core/resourceStore";
import { ResourcePresentationContext } from "../core/useResource";

const ChatsWorkspace = lazy(() =>
  import("../chat/ChatsWorkspace").then((module) => ({ default: module.ChatsWorkspace })),
);

export type AgentsViewProps = ComponentProps<typeof ChatsWorkspace>;

/** Agents views of recently shown projects that stay mounted, hidden, across tab switches. */
export const KEPT_AGENT_VIEWS = 4;

const SHOWN_ONLY_CALLBACKS = [
  "onBoardChange",
  "onSelect",
  "onResumeTask",
  "onRetryTask",
  "onComposerRetryTaken",
  "onInspectTask",
  "onOpenInbox",
  "onOpenNode",
  "onStopWatcher",
  "onNewSession",
  "onRemoveDraft",
  "onArchiveChange",
] as const satisfies readonly (keyof AgentsViewProps)[];

interface KeptView {
  backendKey: string | null;
  projectId: string;
  panelKey: string;
  shownAt: number;
  element: ReactNode;
}

function shownOnly(props: AgentsViewProps, isShown: () => boolean): AgentsViewProps {
  const guarded: Record<string, unknown> = { ...props };
  for (const name of SHOWN_ONLY_CALLBACKS) {
    const callback = props[name] as ((...args: never[]) => void) | undefined;
    if (callback)
      guarded[name] = (...args: never[]) => {
        if (isShown()) callback(...args);
      };
  }
  return guarded as unknown as AgentsViewProps;
}

/**
 * Renders the Agents view of the shown project and keeps the last ones shown
 * mounted inside hidden `Activity` boundaries, so a project tab return shows
 * the same DOM. `shown` refiles the shown project's entry; pass it only when
 * the panel is ready and the snapshot belongs to `projectId`.
 */
export function KeptAgentViews({
  store,
  backendKey,
  projectId,
  openProjectIds,
  shown,
  visible,
  fallback,
}: {
  store: ResourceStore;
  backendKey: string | null;
  projectId: string | null;
  openProjectIds: ReadonlySet<string>;
  shown: { panelKey: string; props: AgentsViewProps } | null;
  visible: boolean;
  fallback: ReactNode;
}) {
  const views = useRef(new Map<string, KeptView>()).current;
  const serial = useRef(0);
  const shownKey = useRef<string | null>(null);
  const retained = useRef(new Set<string>()).current;
  const key = JSON.stringify([backendKey, projectId]);
  for (const [viewKey, view] of views)
    if (view.backendKey !== backendKey || !openProjectIds.has(view.projectId))
      views.delete(viewKey);
  if (shown && projectId) {
    const isShown = () => shownKey.current === key;
    views.set(key, {
      backendKey,
      projectId,
      panelKey: shown.panelKey,
      shownAt: ++serial.current,
      element: <ChatsWorkspace {...shownOnly(shown.props, isShown)} />,
    });
  }
  while (views.size > KEPT_AGENT_VIEWS) {
    const oldest = [...views].reduce((left, right) =>
      right[1].shownAt < left[1].shownAt ? right : left,
    );
    views.delete(oldest[0]);
  }
  const visibleKey = visible && views.has(key) ? key : null;
  useLayoutEffect(() => {
    shownKey.current = visibleKey;
    for (const [viewKey, view] of views) {
      store.retainPresentation(viewKey, view.panelKey);
      retained.add(viewKey);
    }
    for (const viewKey of retained)
      if (!views.has(viewKey)) {
        store.releasePresentation(viewKey);
        retained.delete(viewKey);
      }
  });
  return [...views].map(([viewKey, view]) => (
    <Activity key={viewKey} mode={viewKey === visibleKey ? "visible" : "hidden"}>
      <ResourcePresentationContext.Provider value={view.panelKey}>
        <Suspense fallback={fallback}>{view.element}</Suspense>
      </ResourcePresentationContext.Provider>
    </Activity>
  ));
}
