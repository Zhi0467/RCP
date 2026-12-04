import { useEffect, useRef, useState } from "react";
import { api } from "../core/api";
import { errorMessage } from "../core/errors";
import { resourceKeyId } from "../core/resourceStore";
import { useRefreshRuntime } from "../core/useResource";
import { artifactStateProfile, artifactsProfile } from "./artifactResources";

/** The server's display name limit, `ARTIFACT_DISPLAY_TITLE_MAX_CHARS`. */
export const ARTIFACT_NAME_MAX_CHARS = 240;
/** A drag handle's double click keeps its own meaning, so one click waits it out. */
const HANDLE_RENAME_DELAY_MS = 300;

/** An artifact's display name; clicking it renames it in place. A blank name restores
 * the default. The stored file and its download name never change. */
export function ArtifactName({
  projectId,
  artifactId,
  name,
  className,
  inHandle = false,
}: {
  projectId: string;
  artifactId: string;
  name: string;
  className?: string;
  /** Inside a window's drag handle: dragging and double clicking the name keep working. */
  inHandle?: boolean;
}) {
  const { store } = useRefreshRuntime();
  const [editing, setEditing] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const done = useRef(false);
  const clickTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(clickTimer.current), []);
  useEffect(() => setPending(null), [name]);
  const shown = pending || name;

  const save = async (title: string) => {
    setPending(title);
    setFailure(null);
    try {
      await api(
        `/api/projects/${encodeURIComponent(projectId)}/artifacts/${encodeURIComponent(artifactId)}`,
        { method: "PATCH", body: JSON.stringify({ display_title: title }) },
      );
      store.invalidate(resourceKeyId(artifactsProfile(projectId).key));
      store.invalidate(resourceKeyId(artifactStateProfile(projectId, artifactId).key));
    } catch (cause) {
      setPending(null);
      setFailure(errorMessage(cause));
    }
  };

  const finish = (value: string | null) => {
    if (done.current) return;
    done.current = true;
    setEditing(false);
    if (value !== null && value !== shown) void save(value);
  };

  if (editing)
    return (
      <form
        className={`artifact-name-edit ${className ?? ""}`}
        onSubmit={(event) => {
          event.preventDefault();
          const value = new FormData(event.currentTarget).get("title");
          finish(typeof value === "string" ? value.trim() : "");
        }}
      >
        <input
          name="title"
          aria-label="Artifact name"
          autoFocus
          maxLength={ARTIFACT_NAME_MAX_CHARS}
          defaultValue={shown}
          onFocus={(event) => event.currentTarget.select()}
          onBlur={(event) => event.currentTarget.form?.requestSubmit()}
          onKeyDown={(event) => {
            if (event.key === "Escape") finish(null);
          }}
        />
      </form>
    );
  const start = () => {
    done.current = false;
    setEditing(true);
  };
  const classes = `artifact-name${failure ? " failed" : ""} ${className ?? ""}`;
  if (inHandle)
    return (
      <span
        className={classes}
        title={failure ?? undefined}
        onClick={(event) => {
          window.clearTimeout(clickTimer.current);
          if (event.detail === 1)
            clickTimer.current = window.setTimeout(start, HANDLE_RENAME_DELAY_MS);
        }}
      >
        {shown}
      </span>
    );
  return (
    <button type="button" className={classes} title={failure ?? undefined} onClick={start}>
      {shown}
    </button>
  );
}
