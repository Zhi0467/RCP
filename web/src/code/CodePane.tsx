import { X } from "lucide-react";
import type { DockThreads } from "../comments/react/useComments";
import { SidePane } from "../chat/SidePane";
import type { SidePaneLayout } from "../chat/useSidePane";
import type { CodePlace } from "./codePlaces.ts";
import { CodeView, TREE_BESIDE_WIDTH } from "./CodeView";

export { CodeWindow } from "./CodeWindow";

/** The code view docked beside a chat. */
export function CodePane({
  layout,
  beside,
  onClose,
  ...view
}: {
  projectId: string;
  chatId: string;
  base: string;
  asked: CodePlace | null;
  revision: string;
  layout: SidePaneLayout;
  beside: boolean;
  dock: DockThreads | null;
  canPost: boolean;
  /** Puts text in this chat's message box. */
  onAsk?: (text: string) => void;
  onClose: () => void;
}) {
  return (
    <CodeView
      {...view}
      beside={beside}
      narrow={!beside || layout.width < TREE_BESIDE_WIDTH}
      canSave
      controls={
        <button type="button" className="icon-button" aria-label="Close code" onClick={onClose}>
          <X size={16} />
        </button>
      }
      frame={({ className, onKeyDown, children }) => (
        <SidePane
          id="code-pane"
          label="Code"
          className={className}
          layout={layout}
          beside={beside}
          onKeyDown={onKeyDown}
        >
          {children}
        </SidePane>
      )}
    />
  );
}
