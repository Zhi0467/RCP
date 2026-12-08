import { useState } from "react";
import { api } from "../core/api";
import { errorMessage } from "../core/errors";
import type { RunArtifactEntry } from "../core/types";
import { useRunArtifacts } from "../experiments/useRunArtifacts";

export function saveArtifact(projectId: string, artifactId: string): Promise<unknown> {
  return api(
    `/api/projects/${encodeURIComponent(projectId)}/artifacts/${encodeURIComponent(artifactId)}/keep`,
    { method: "POST" },
  );
}

/** Whether this run artifact is an episode report still waiting for the member's Save. */
export function unsavedReport(artifact: Pick<RunArtifactEntry, "supplier" | "can_keep">): boolean {
  return artifact.supplier === "episode_ending" && Boolean(artifact.can_keep);
}

/** The episode's report entry, shared with every view of the run's artifacts. */
export function useEpisodeReport(projectId: string | null, episodeId: string | null) {
  const runArtifacts = useRunArtifacts(projectId ?? undefined, episodeId ?? undefined, true);
  return {
    entry:
      runArtifacts.artifacts.find((artifact) => artifact.supplier === "episode_ending") ?? null,
    saved: runArtifacts.reload,
  };
}

/** The primary Save to Artifacts action an unsaved report carries on every surface. */
export function SaveReportButton({
  projectId,
  artifactId,
  onSaved,
  compact = false,
}: {
  projectId: string;
  artifactId: string;
  onSaved: () => void;
  compact?: boolean;
}) {
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  return (
    <>
      <button
        type="button"
        className={`button primary report-save${compact ? " compact" : ""}`}
        disabled={saving}
        onClick={() => {
          setFailure(null);
          setSaving(true);
          saveArtifact(projectId, artifactId)
            .then(onSaved, (error: unknown) => setFailure(errorMessage(error)))
            .finally(() => setSaving(false));
        }}
      >
        Save to Artifacts
      </button>
      {failure && (
        <p className="report-save-failure" role="alert">
          {failure}
        </p>
      )}
    </>
  );
}
