import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { api } from "../core/api";
import type { RepositoryFileTarget } from "../core/repositoryFileLinks";
import { useCommentThreadRequest } from "../comments/commentThreadRequest";
import { TABLET_MAX_WIDTH_PX } from "../ui/useNarrowViewport";
import { useStoredSplit } from "../ui/useStoredSplit";
import {
  codeTargetPlace,
  codeUrl,
  placeInCode,
  type CodePlace,
  type CodeRepository,
} from "../code/codePlaces.ts";
import {
  subscribeTerminalPaneRequest,
  takeTerminalPaneRequest,
} from "../terminals/terminalPaneRequest";

const DEFAULT_WIDTH = 720;
const MIN_WIDTH = 380;
const MIN_CHAT_WIDTH = 360;

/** The pane stays as the member left it while they move between chats. */
let leftOpen: SidePaneKind | null = null;

export type SidePaneKind = "code" | "terminal";

/** Which pane a chat shows, what its code was asked to open, and where the pane sits. */
export function useSidePane({
  projectId,
  chatId,
  dock,
  enabled,
}: {
  projectId: string | null;
  chatId: string;
  dock: RefObject<HTMLElement | null>;
  enabled: boolean;
}) {
  const [open, setOpenState] = useState<SidePaneKind | null>(() =>
    enabled && leftOpen && window.innerWidth > TABLET_MAX_WIDTH_PX ? leftOpen : null,
  );
  const [asked, setAsked] = useState<{ chatId: string; place: CodePlace } | null>(null);
  const setOpen = useCallback((next: SidePaneKind | null) => {
    leftOpen = next;
    setOpenState(next);
  }, []);
  useEffect(() => {
    if (!enabled) return;
    const take = () => {
      if (takeTerminalPaneRequest()) setOpen("terminal");
    };
    take();
    return subscribeTerminalPaneRequest(take);
  }, [enabled, setOpen]);
  const show = useCallback(
    (place: CodePlace) => {
      setAsked({ chatId, place });
      setOpen("code");
    },
    [chatId, setOpen],
  );
  const base = enabled && projectId ? codeUrl(projectId, chatId) : null;
  const baseRef = useRef(base);
  baseRef.current = base;

  /** Opens a linked file here; false leaves the link to its own preview. */
  const openLink = useCallback(
    async (target: RepositoryFileTarget) => {
      if (!base) return false;
      const found = await api<{ repositories: CodeRepository[] }>(base).catch(() => null);
      const place = found && placeInCode(target, found.repositories);
      if (!place) return false;
      if (baseRef.current === base) show(place);
      return true;
    },
    [base, show],
  );

  const request = useCommentThreadRequest();
  useEffect(() => {
    if (!enabled || request?.targetKind !== "code" || request.projectId !== projectId) return;
    const place = codeTargetPlace(request.targetId, chatId);
    if (place) show(place);
  }, [enabled, request, projectId, chatId, show]);

  const [room, setRoom] = useState({ top: 0, width: 0 });
  useLayoutEffect(() => {
    const element = dock.current;
    const header = element?.querySelector<HTMLElement>(":scope > header");
    if (!open || !element || !header) return;
    const measure = () => {
      const next = { top: header.offsetHeight, width: element.offsetWidth };
      setRoom((current) =>
        current.top === next.top && current.width === next.width ? current : next,
      );
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    observer.observe(header);
    return () => observer.disconnect();
  }, [dock, open]);
  const maximum = Math.max(MIN_WIDTH, room.width - MIN_CHAT_WIDTH);
  const split = useStoredSplit(
    "rcp:side-pane-width",
    { minimum: MIN_WIDTH, maximum },
    DEFAULT_WIDTH,
  );
  const beside = room.width >= MIN_WIDTH + MIN_CHAT_WIDTH;
  const shown = base === null ? null : open;
  return {
    base,
    open: shown,
    setOpen,
    openLink,
    asked: asked?.chatId === chatId ? asked.place : null,
    beside: shown !== null && beside,
    layout: {
      top: room.top,
      width: beside ? split.width : room.width,
      handle: beside
        ? {
            width: split.width,
            minimum: MIN_WIDTH,
            maximum,
            widthAt: (clientX: number) => {
              const right = dock.current?.getBoundingClientRect().right;
              return right === undefined ? null : right - clientX;
            },
            onResize: split.resize,
          }
        : null,
    },
  };
}

export type SidePaneLayout = ReturnType<typeof useSidePane>["layout"];
