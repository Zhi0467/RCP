import { ResourceRuntime, activateProject } from "./resourceRuntime";
import { createRoot } from "react-dom/client";
import { EpisodeQuestions } from "../../src/experiments/EpisodeQuestions";
import "../../src/styles.css";

/** A run's question list: escalated, handed over by the bound, held by the agent. */
activateProject("project");

createRoot(document.getElementById("root")!).render(
  <ResourceRuntime>
    <main style={{ padding: 16 }}>
      <EpisodeQuestions apiBase="/api/projects/project" episodeId="run" />
    </main>
  </ResourceRuntime>,
);
