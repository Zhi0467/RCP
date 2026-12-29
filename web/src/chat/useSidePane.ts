import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { api } from "../core/api";
import type { RepositoryFileTarget } from "../core/repositoryFileLinks";
import { openRepositoryFile } from "../artifacts/artifactViewerModel";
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
  projectId: ownProjectId,
  chatId,
  dock,
  enabled,
  comments,
}: {
  /** Null for a Space chat, whose pane takes the project of the file it opens. */
  projectId: string | null;
  chatId: string;
  dock: RefObject<HTMLElement | null>;
  enabled: boolean;
  /** Whether the member may comment on this chat's code. */
  comments: boolean;
}) {
  const [open, setOpenState] = useState<SidePaneKind | null>(() =>
    enabled && leftOpen && window.innerWidth > TABLET_MAX_WIDTH_PX ? leftOpen : null,
  );
  const [asked, setAsked] = useState<{
    chatId: string;
    projectId: string;
    place: CodePlace;
  } | null>(null);
  const linked = asked?.chatId === chatId ? asked : null;
  const projectId = ownProjectId ?? linked?.projectId ?? null;
  const [fullChatId, setFullChatId] = useState<string | null>(null);
  const setOpen = useCallback((next: SidePaneKind | null) => {
    leftOpen = next;
    setOpenState(next);
    if (next !== "code") setFullChatId(null);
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
    (project: string, place: CodePlace) => {
      setAsked({ chatId, projectId: project, place });
      setOpen("code");
    },
    [chatId, setOpen],
  );
  const base = enabled && projectId ? codeUrl(projectId, chatId) : null;
  const chatRef = useRef(chatId);
  chatRef.current = chatId;
  if (fullChatId !== null && fullChatId !== chatId) setFullChatId(null);

  /** Opens a file of the chat's folders as code, here or in a window; false when none
   *  of them holds it. */
  const openLink = useCallback(
    async (project: string, target: RepositoryFileTarget) => {
      const found = await api<{ repositories: CodeRepository[] }>(codeUrl(project, chatId)).catch(
        () => null,
      );
      const place = found && placeInCode(target, found.repositories);
      if (!place) return false;
      if (chatRef.current !== chatId) return true;
      if (enabled) show(project, place);
      else openRepositoryFile({ projectId: project, ...target, chat: { id: chatId, comments } });
      return true;
    },
    [enabled, chatId, comments, show],
  );

  const request = useCommentThreadRequest();
  useEffect(() => {
    if (!enabled || !ownProjectId) return;
    if (request?.targetKind !== "code" || request.projectId !== ownProjectId) return;
    const place = codeTargetPlace(request.targetId, chatId);
    if (place) show(ownProjectId, place);
  }, [enabled, request, ownProjectId, chatId, show]);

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
    projectId,
    base,
    open: shown,
    setOpen,
    openLink,
    asked: linked?.place ?? null,
    beside: shown !== null && beside,
    /** Whether the code fills the page, with the chat hidden behind it. */
    full: shown === "code" && beside && fullChatId === chatId,
    setFull: (full: boolean) => setFullChatId(full ? chatId : null),
    layout: {
      top: room.top,
      width: beside ? split.width : room.width,
      /** The same width in CSS, which stays right while the dock itself moves. */
      cssWidth: beside ? `min(${split.wanted}px, 100% - ${MIN_CHAT_WIDTH}px)` : undefined,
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
