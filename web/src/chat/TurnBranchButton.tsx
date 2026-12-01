import { GitBranch } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { errorMessage } from "../core/errors";
import { useLayerDismiss } from "../core/useLayerDismiss";

/**
 * A finished turn's "Branch from here": the icon opens a one-item card, and the
 * item opens a new chat whose history ends at this turn. One request id per turn
 * lets a retry after a lost response reopen the same chat.
 */
export function TurnBranchButton({
  operationId,
  onBranch,
}: {
  operationId: string;
  onBranch: (operationId: string, requestId: string) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const requestId = useRef<string | null>(null);
  const root = useRef<HTMLSpanElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const item = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const inside = useMemo(() => [root], []);
  const close = useCallback(() => setOpen(false), []);
  useLayerDismiss(open, close, inside, trigger);

  useEffect(() => {
    if (open) item.current?.focus({ preventScroll: true });
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    menu.current?.scrollIntoView({ block: "nearest", behavior: reduced ? "auto" : "smooth" });
  }, [open, failure]);

  const branch = async () => {
    requestId.current ??= crypto.randomUUID();
    setBusy(true);
    setFailure(null);
    try {
      await onBranch(operationId, requestId.current);
      requestId.current = null;
      setOpen(false);
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <span className="chat-turn-branch-anchor" ref={root}>
      <button
        ref={trigger}
        type="button"
        className="chat-answer-annotation-button chat-turn-branch"
        aria-label="Branch from here"
        title="Branch from here"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => {
          setFailure(null);
          setOpen((current) => !current);
        }}
      >
        <GitBranch size={12} aria-hidden="true" />
      </button>
      {open && (
        <div ref={menu} className="agent-row-menu-list turn-branch-menu" role="menu">
          <button
            ref={item}
            type="button"
            role="menuitem"
            disabled={busy}
            onClick={() => void branch()}
          >
            Branch from here
          </button>
          {failure && (
            <p className="turn-branch-error" role="alert">
              {failure}
            </p>
          )}
        </div>
      )}
    </span>
  );
}
