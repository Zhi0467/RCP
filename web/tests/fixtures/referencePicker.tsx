import { useState } from "react";
import { createRoot } from "react-dom/client";
import { ResourceRuntime, activateProject } from "./resourceRuntime";
import { ProjectReferencePicker } from "../../src/chat/ProjectReferencePicker";
import { referenceKey, type DraftReference } from "../../src/core/projectReferences";
import "../../src/styles.css";

function Composer() {
  const [references, setReferences] = useState<DraftReference[]>([]);
  const [open, setOpen] = useState(true);
  return (
    <main style={{ display: "flex", flexDirection: "column", height: "100vh" }}>
      <output aria-label="Picked">{references.map((item) => item.label).join("|")}</output>
      <div style={{ flex: 1 }} />
      <div className="chat-composer">
        <div className="chat-composer-row">
          <div className="chat-add-picker">
            <button type="button" className="icon-button" onClick={() => setOpen(true)}>
              +
            </button>
            {open && (
              <ProjectReferencePicker
                projectId="project"
                target={{ kind: "main" }}
                nodes={{}}
                selectedKeys={new Set(references.map((item) => referenceKey(item.selector)))}
                onPick={(item) => setReferences((current) => [...current, item])}
                onUnpick={(item) =>
                  setReferences((current) =>
                    current.filter(
                      (candidate) =>
                        referenceKey(candidate.selector) !== referenceKey(item.selector),
                    ),
                  )
                }
                onClose={() => setOpen(false)}
              />
            )}
          </div>
          <textarea rows={1} aria-label="Message" placeholder="Message the agent" />
        </div>
      </div>
    </main>
  );
}

activateProject("project");
createRoot(document.getElementById("root")!).render(
  <ResourceRuntime>
    <Composer />
  </ResourceRuntime>,
);
