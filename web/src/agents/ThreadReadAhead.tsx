import type { AgentThread } from "../core/types";
import { useThreadReadAhead } from "./useAgentThread";

/** Keeps the kept views of threads out of view current; it loads apart from the first page. */
export function ThreadReadAhead({
  threads,
  openId,
}: {
  threads: AgentThread[] | null;
  openId: string | null;
}) {
  useThreadReadAhead(threads, openId);
  return null;
}
