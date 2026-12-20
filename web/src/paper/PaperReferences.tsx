import {
  Fragment,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { ChevronRight } from "lucide-react";
import { useLayerDismiss } from "../core/useLayerDismiss";
import "./paper-references.css";
import type { PaperTree } from "../core/types";
import { readReferenceFiles, type PaperReference } from "./referenceFiles";
export type { PaperReference } from "./referenceFiles";

export function usePaperReferences(projectId: string, tree: PaperTree | undefined) {
  const cache = useRef(new Map<string, string>());
  const [result, setResult] = useState<{ entries: PaperReference[]; error: string | null }>({
    entries: [],
    error: null,
  });
  useEffect(() => {
    const controller = new AbortController();
    void readReferenceFiles(projectId, tree?.files ?? [], controller.signal, cache.current)
      .then((entries) => {
        if (!controller.signal.aborted) setResult({ entries, error: null });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setResult({ entries: [], error: String(error) });
      });
    return () => controller.abort();
  }, [projectId, tree]);
  return result;
}

function ReferencePopover({
  entry,
  inline,
  anchor,
  popover,
  onSource,
}: {
  entry: PaperReference;
  inline: boolean;
  anchor: RefObject<HTMLElement | null>;
  popover: RefObject<HTMLDivElement | null>;
  onSource: (entry: PaperReference) => void;
}) {
  const [place, setPlace] = useState<{ left: number; top: number } | null>(null);
  useLayoutEffect(() => {
    if (inline) return;
    const measure = () => {
      const row = anchor.current?.getBoundingClientRect();
      const height = popover.current?.offsetHeight ?? 0;
      if (row)
        setPlace({
          left: row.right + 10,
          top: Math.max(8, Math.min(row.top - 4, window.innerHeight - height - 8)),
        });
    };
    measure();
    window.addEventListener("resize", measure);
    document.addEventListener("scroll", measure, true);
    document.addEventListener("transitionend", measure, true);
    return () => {
      window.removeEventListener("resize", measure);
      document.removeEventListener("scroll", measure, true);
      document.removeEventListener("transitionend", measure, true);
    };
  }, [inline, anchor, popover, entry]);
  const { fields } = entry;
  const card = (
    <div
      ref={popover}
      className={`paper-cite-tooltip paper-reference-popover${inline ? " under-row" : ""}`}
      role="dialog"
      aria-label="Reference"
      style={inline ? undefined : { ...place, visibility: place ? undefined : "hidden" }}
    >
      <h3>{fields.title || entry.key || "Unreadable entry"}</h3>
      {fields.author && <p>{fields.author}</p>}
      <p>
        {[fields.journal || fields.booktitle || fields.publisher, fields.year]
          .filter(Boolean)
          .join(" · ")}
      </p>
      <button
        className="paper-reference-source button"
        title="Open in editor"
        onClick={() => onSource(entry)}
      >
        {entry.file.path}
      </button>
    </div>
  );
  return inline ? card : createPortal(card, document.body);
}

export function PaperReferences({
  entries,
  error,
  folded = false,
  inline = false,
  selected,
  onChoose,
  onClose,
  onSource,
}: {
  entries: PaperReference[];
  error: string | null;
  folded?: boolean;
  /** The chosen entry's card opens under its row, as on a phone, not beside the list. */
  inline?: boolean;
  selected: PaperReference | undefined;
  onChoose: (entry: PaperReference) => void;
  onClose: () => void;
  onSource: (entry: PaperReference) => void;
}) {
  const [open, setOpen] = useState(!folded);
  const [search, setSearch] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const row = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const inside = useMemo(() => [list, popover], []);
  useLayerDismiss(Boolean(selected), onClose, inside, row);
  useEffect(() => {
    if (!selected) return;
    setOpen(true);
    row.current?.scrollIntoView({ block: "nearest" });
  }, [selected]);
  const groups = new Map<string, PaperReference[]>();
  for (const entry of entries) {
    if (
      `${entry.key} ${Object.values(entry.fields).join(" ")}`
        .toLowerCase()
        .includes(search.toLowerCase())
    )
      groups.set(entry.file.path, [...(groups.get(entry.file.path) ?? []), entry]);
  }
  const counts = new Map<string, number>();
  for (const entry of entries)
    if (entry.key) counts.set(entry.key, (counts.get(entry.key) ?? 0) + 1);
  return (
    <section className={`paper-box paper-references ${open ? "expanded" : ""}`}>
      <button
        className="paper-bar paper-reference-fold"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <strong>References</strong>
        <span>{entries.length}</span>
        <span className="paper-grow" />
        <ChevronRight size={15} className={open ? "open" : ""} />
      </button>
      <div className="paper-reference-fold-body" inert={!open}>
        <div className="paper-reference-list paper-well" ref={list}>
          <input
            aria-label="Search references"
            placeholder="Search"
            type="search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          {error && <p role="alert">{error}</p>}
          {[...groups].map(([path, group]) => (
            <div key={path}>
              <div className="paper-reference-group">{path}</div>
              {group.map((entry) => (
                <Fragment key={entry.from}>
                  <button
                    ref={entry === selected ? row : undefined}
                    className="paper-reference-entry"
                    aria-expanded={entry === selected}
                    onClick={() => (entry === selected ? onClose() : onChoose(entry))}
                    title={entry.key}
                  >
                    <strong>{entry.fields.title || entry.key || "Unreadable entry"}</strong>
                    <span>
                      {[entry.fields.author, entry.fields.year].filter(Boolean).join(" · ")}
                    </span>
                    {entry.unreadable && (
                      <span className="paper-reference-warning">Unreadable</span>
                    )}
                    {(counts.get(entry.key) ?? 0) > 1 && (
                      <span className="paper-reference-warning">Duplicate</span>
                    )}
                  </button>
                  {entry === selected && (
                    <ReferencePopover
                      entry={entry}
                      inline={inline}
                      anchor={row}
                      popover={popover}
                      onSource={onSource}
                    />
                  )}
                </Fragment>
              ))}
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
