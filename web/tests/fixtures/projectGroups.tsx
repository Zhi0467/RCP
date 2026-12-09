import { useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "../../src/core/api";
import { useTheme } from "../../src/ui/useTheme";
import { ProjectLanding } from "../../src/projects/ProjectLanding";
import type { ProjectCard, ProjectCreationControl, ProjectGroup } from "../../src/core/types";
import "../../src/styles.css";

const noop = () => undefined;
const resolved = async () => undefined;
const creation: ProjectCreationControl = {
  requires_authenticated_member: false,
  intents: [
    {
      intent: "use_existing_checkout_personally",
      eligible: true,
      preselected: true,
      primary_action_label: "Use existing checkout",
      required_fields: ["repositories"],
      pinned_source_project_id: null,
      unavailable_reason: null,
    },
  ],
};

function Fixture() {
  const appearance = useTheme();
  const [shelf, setShelf] = useState<{ projects: ProjectCard[]; groups: ProjectGroup[] } | null>(
    null,
  );
  const load = useCallback(async () => setShelf(await api("/api/test-shelf")), []);
  useEffect(() => void load(), [load]);
  if (!shelf) return null;
  return (
    <ProjectLanding
      themeChoice={appearance.theme}
      colorModeChoice={appearance.mode}
      onThemeChoiceChange={appearance.setTheme}
      onColorModeChoiceChange={appearance.setMode}
      palette={appearance.palette}
      projects={shelf.projects}
      groups={shelf.groups}
      onGroupsChanged={load}
      groupFiling={null}
      onGroupFilingTaken={noop}
      invitations={[]}
      onAnswerInvitation={resolved}
      spaceRuns={[]}
      onOpen={noop}
      onOpenExperiment={noop}
      onArchiveEpisode={resolved}
      onCreate={noop}
      projectCreation={creation}
      onDelete={noop}
      openProjectTabs={[]}
      onActivateProjectTab={noop}
      onCloseProjectTab={noop}
      identity={null}
      identityError={null}
      onRequestIdentityName={noop}
      onRefresh={resolved}
    />
  );
}

if (!location.hash) location.hash = "#/cards";
createRoot(document.getElementById("root")!).render(<Fixture />);
