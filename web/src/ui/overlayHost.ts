import { createContext, useContext } from "react";

/** Where a view's popovers mount: a floating window's own layer, or the page. */
export const OverlayHost = createContext<HTMLElement | null>(null);

export function useOverlayHost(): HTMLElement | null {
  return useContext(OverlayHost) ?? globalThis.document?.body ?? null;
}
