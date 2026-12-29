import { lazy, Suspense } from "react";
import type { CodePlace } from "./codePlaces.ts";

const PaperPdf = lazy(() => import("../paper/PaperPdf"));

/** Where a file's rendered bytes come from; the viewer shell sits beside it. */
export function renderedUrl(base: string, place: CodePlace, route: "content" | "view"): string {
  const query = new URLSearchParams({ path: place.path });
  return `${base}/${encodeURIComponent(place.alias)}/${route}?${query}`;
}

/** One version of a file in the viewers the app already has: artifacts' and Paper's PDF. */
export function RenderedFile({
  projectId,
  base,
  place,
  version,
  pdf,
  title,
  tools,
}: {
  projectId: string;
  base: string;
  place: CodePlace;
  version: string;
  pdf: boolean;
  title: string;
  /** The title bar's slot for the PDF's own buttons. */
  tools: HTMLElement | null;
}) {
  const at = `&version=${encodeURIComponent(version)}`;
  if (pdf) {
    const url = renderedUrl(base, place, "content");
    return (
      <Suspense fallback={null}>
        <PaperPdf
          url={url + at}
          scrollKey={url}
          name={place.path.split("/").pop()}
          projectId={projectId}
          toolbar={tools}
        />
      </Suspense>
    );
  }
  const page = /\.(md|markdown)$/i.test(place.path) ? " page" : "";
  return (
    <iframe
      key={version}
      className={`code-preview code-rendered${page}`}
      src={renderedUrl(base, place, "view") + at}
      title={title}
    />
  );
}
