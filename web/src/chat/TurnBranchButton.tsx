import { GitBranch } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../core/errors";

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

  useEffect(() => {
    if (!open) return;
    item.current?.focus();
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent) {
        if (event.key !== "Escape") return;
        event.stopPropagation();
        setOpen(false);
        trigger.current?.focus();
        return;
      }
      if (event.target instanceof Node && root.current?.contains(event.target)) return;
      setOpen(false);
    };
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", close, true);
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", close, true);
    };
  }, [open]);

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
        <div className="agent-row-menu-list turn-branch-menu" role="menu">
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
