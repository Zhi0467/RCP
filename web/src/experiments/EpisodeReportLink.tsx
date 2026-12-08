import { MAIN_GRAPH } from "../core/graphTarget";
import { setReferenceDrag } from "../core/projectReferences";
import type { GraphTargetRef } from "../core/types";
import type { AnchorHTMLAttributes, MouseEvent, ReactNode } from "react";
import { openEpisodeReport } from "../artifacts/artifactViewerModel";
import { useEpisodeReport } from "../artifacts/UnsavedReport";

interface Props extends Omit<
  AnchorHTMLAttributes<HTMLAnchorElement>,
  "children" | "href" | "onClick" | "rel" | "target"
> {
  projectId: string;
  graphTarget?: GraphTargetRef;
  episodeId: string;
  href: string;
  children: ReactNode;
  onOpenError: (message: string) => void;
}

export function EpisodeReportLink({
  projectId,
  graphTarget = MAIN_GRAPH,
  episodeId,
  href,
  children,
  onOpenError,
  ...anchorProps
}: Props) {
  const artifactId = useEpisodeReport(projectId, episodeId).entry?.artifact_id ?? null;

  const openReport = async (event: MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    try {
      await openEpisodeReport({ projectId, episodeId });
    } catch (error) {
      onOpenError(error instanceof Error ? error.message : String(error));
    }
  };

  return (
    <a
      {...anchorProps}
      href={href}
      onClick={openReport}
      draggable={Boolean(artifactId)}
      onDragStart={(event) => {
        if (!artifactId) {
          event.preventDefault();
          return;
        }
        setReferenceDrag(event.dataTransfer, projectId, graphTarget, {
          kind: "artifact",
          artifact_id: artifactId,
        });
      }}
    >
      {children}
    </a>
  );
}
