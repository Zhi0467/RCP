import type { ReactNode } from "react";
import type { SidePaneLayout } from "./useSidePane";
import { ResizeHandle } from "../ui/ResizeHandle";

/** The resizable frame beside a chat, or over it where both do not fit. */
export function SidePane({
  id,
  label,
  className = "",
  layout,
  beside,
  onKeyDown,
  children,
}: {
  id: string;
  label: string;
  className?: string;
  layout: SidePaneLayout;
  beside: boolean;
  onKeyDown?: (event: React.KeyboardEvent) => void;
  children: ReactNode;
}) {
  return (
    <aside
      id={id}
      className={`side-pane ${id}${beside ? "" : " covers"} ${className}`}
      style={{ top: layout.top, width: beside ? layout.width : undefined }}
      aria-label={label}
      onKeyDown={onKeyDown}
    >
      {layout.handle && (
        <ResizeHandle
          label={`Resize ${label.toLowerCase()}`}
          controls={id}
          className="side-pane-resize"
          {...layout.handle}
        />
      )}
      {children}
    </aside>
  );
}
