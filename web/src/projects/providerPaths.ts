import type { ProviderReadiness } from "../core/types";

/** One provider executable's state on a machine card and its project tile. */
export function providerPathPresentation(
  readiness: ProviderReadiness | undefined,
  value: string,
  recorded: string,
  update?: { updating: boolean; failure: string | null },
): { label: string; kind: "ready" | "absent" | "warning" | "error" | "pending"; note?: string } {
  if (update?.updating || (readiness?.updating && value === recorded))
    return { label: "Updating", kind: "pending" };
  if (update?.failure) return { label: "Update failed", kind: "warning", note: update.failure };
  if (value !== recorded) return { label: "Unsaved", kind: "pending" };
  if (readiness?.path_state === "unreachable")
    return { label: "Machine unreachable", kind: "error" };
  if (readiness?.path_state === "denied") return { label: "Recorded path unusable", kind: "error" };
  if (readiness?.path_state === "missing") {
    return { label: value ? "Recorded path missing" : "Executable missing", kind: "error" };
  }
  if (readiness?.path_state === "resolved" && readiness.update_warning)
    return { label: "Update failed", kind: "warning", note: readiness.update_warning };
  const version = readiness?.version ? ` · ${readiness.version}` : "";
  const updated =
    readiness?.updated_from == null
      ? null
      : readiness.updated_from === readiness.version
        ? "Up to date"
        : "Updated";
  const note = updated === "Updated" ? `From ${readiness!.updated_from}` : undefined;
  if (readiness?.path_state === "resolved")
    return { label: `${updated ?? "Ready"}${version}`, kind: "ready", note };
  if (!readiness) return { label: "Not checked", kind: "absent" };
  if (readiness.installed === false) return { label: "Not installed", kind: "absent" };
  return { label: `${updated ?? "Not recorded"}${version}`, kind: "warning", note };
}

/** The newer version a machine card row offers in its tag, unless a stronger state shows. */
export function offeredUpdate(
  readiness: ProviderReadiness | undefined,
  value: string,
  recorded: string,
  update: { updating: boolean; failure: string | null },
): string | null {
  const offer = readiness?.update_available;
  if (!offer || update.updating || update.failure || value !== recorded) return null;
  return providerPathPresentation(readiness, value, recorded).kind === "error" ? null : offer;
}
