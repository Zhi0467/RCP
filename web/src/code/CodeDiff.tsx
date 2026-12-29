import { useEffect, useMemo, useRef, useState, type HTMLAttributes, type ReactNode } from "react";
import { EditorState } from "@codemirror/state";
import { Decoration, EditorView, gutter, GutterMarker, lineNumbers } from "@codemirror/view";
import { File as FileIcon, Folder } from "lucide-react";
import { api } from "../core/api";
import { errorMessage } from "../core/errors";
import { codeColors } from "./codeEditorState";
import { diffRows, type DiffRow, type ShownDiff } from "./codeGit";

const REFRESH_MS = 4000;
const LINE_CLASS: Partial<Record<DiffRow["kind"], string>> = {
  "+": "code-added",
  "-": "code-removed",
  "@": "code-gap",
};

interface Diff {
  binary: boolean;
  lines: string[];
  more: number;
}

class Sign extends GutterMarker {
  readonly sign: string;
  constructor(sign: string) {
    super();
    this.sign = sign;
  }
  override eq(other: Sign) {
    return other.sign === this.sign;
  }
  override toDOM() {
    return document.createTextNode(this.sign);
  }
}
const SIGNS = { "+": new Sign("+"), "-": new Sign("−"), "@": null, " ": null };

function diffState(path: string, rows: readonly DiffRow[]): EditorState {
  const doc = rows.map((row) => row.text.replace(/\r$/, "")).join("\n");
  return EditorState.create({
    doc,
    extensions: [
      EditorState.lineSeparator.of("\n"),
      lineNumbers({ formatNumber: (line) => String(rows[line - 1]?.number ?? "") }),
      gutter({
        class: "code-signs",
        lineMarker: (view, block) =>
          SIGNS[rows[view.state.doc.lineAt(block.from).number - 1]?.kind ?? " "],
        initialSpacer: () => SIGNS["+"],
      }),
      codeColors(path),
      EditorView.lineWrapping,
      EditorState.readOnly.of(true),
      EditorView.editable.of(false),
      EditorView.contentAttributes.of({ "aria-label": "Diff", tabindex: "0" }),
      EditorView.decorations.of((view) =>
        Decoration.set(
          rows.flatMap((row, index) => {
            const name = LINE_CLASS[row.kind];
            return name
              ? [Decoration.line({ class: name }).range(view.state.doc.line(index + 1).from)]
              : [];
          }),
        ),
      ),
    ],
  });
}

/** One changed file against the staged copy, or the staged copy against the last commit. */
export function CodeDiff({
  url,
  shown,
  title,
  deleted,
  index,
  treeFolded,
  bar,
  controls,
  onTree,
  onOpen,
}: {
  url: string;
  shown: ShownDiff;
  title: string;
  deleted: boolean;
  /** Moves when the staged content does. */
  index: string | undefined;
  treeFolded: boolean;
  bar?: HTMLAttributes<HTMLElement>;
  controls: ReactNode;
  onTree: () => void;
  onOpen: () => void;
}) {
  const { path, staged } = shown;
  const address = `${url}/diff?${new URLSearchParams({ path, staged: String(staged) })}`;
  const [answer, setAnswer] = useState<{ address: string; diff: Diff } | null>(null);
  const [failure, setFailure] = useState<{ address: string; message: string } | null>(null);
  useEffect(() => {
    let current = true;
    const read = async () => {
      if (document.visibilityState !== "visible") return;
      try {
        const diff = await api<Diff>(address);
        if (!current) return;
        setFailure(null);
        setAnswer((last) =>
          last?.address === address && JSON.stringify(last.diff) === JSON.stringify(diff)
            ? last
            : { address, diff },
        );
      } catch (cause) {
        if (current) setFailure({ address, message: errorMessage(cause) });
      }
    };
    void read();
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      current = false;
      clearInterval(timer);
    };
  }, [address, index]);

  const diff = answer && answer.address.startsWith(`${url}/`) ? answer.diff : null;
  const rows = useMemo(() => (diff ? diffRows(diff.lines) : []), [diff]);
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const drawn = useRef<string | null>(null);
  useEffect(() => {
    if (!rows.length || !host.current) return;
    const state = diffState(path, rows);
    const same = drawn.current === path;
    drawn.current = path;
    if (!view.current) view.current = new EditorView({ parent: host.current, state });
    else {
      const top = view.current.scrollDOM.scrollTop;
      view.current.setState(state);
      view.current.scrollDOM.scrollTop = same ? top : 0;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the rows arrive with their path
  }, [rows]);
  useEffect(
    () => () => {
      view.current?.destroy();
      view.current = null;
    },
    [],
  );
  const count = (kind: string) => rows.filter((row) => row.kind === kind).length;
  const added = count("+");
  const removed = count("-");
  const failed = failure?.address === address ? failure.message : null;
  return (
    <>
      <header className="paper-bar" {...bar}>
        <button
          type="button"
          className="icon-button"
          aria-label="Files"
          title="Files"
          aria-pressed={!treeFolded}
          onClick={onTree}
        >
          <Folder size={16} />
        </button>
        <strong className="paper-path" title={`${title} (${staged ? "staged" : "not staged"})`}>
          <bdi>{title}</bdi>
        </strong>
        <span className="paper-grow" />
        <span className="code-counts">
          {added > 0 && <span className="code-plus">+{added}</span>}
          {removed > 0 && <span className="code-minus">−{removed}</span>}
        </span>
        {!deleted && (
          <button
            type="button"
            className="icon-button"
            aria-label="Open file"
            title="Open file"
            onClick={onOpen}
          >
            <FileIcon size={16} />
          </button>
        )}
        {controls}
      </header>
      {failed ? (
        <div className="code-refused" role="alert">
          <p>{failed}</p>
        </div>
      ) : (
        diff && !rows.length && <p className="code-refused">{diff.binary ? "Binary file" : ""}</p>
      )}
      <div className="paper-code code-diff" ref={host} hidden={failed !== null || !rows.length} />
      {diff && diff.more > 0 && !failed && (
        <p className="code-none">{diff.more} more lines not shown</p>
      )}
    </>
  );
}
