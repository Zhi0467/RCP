import { useMemo, useState } from "react";
import { ChevronRight } from "lucide-react";
import { CodeFileIcon } from "./CodeFileIcon";
import type { FoundMatch } from "./codeRequests";
import { Guides, rowDepth } from "./CodeTree";

const LEAD = 18;
const IN_FILE: readonly string[] = [""];

export function splitPath(path: string) {
  const cut = path.lastIndexOf("/");
  return { name: path.slice(cut + 1), folder: path.slice(0, Math.max(cut, 0)) };
}

/** Lines that contain the searched text, under the file that holds them. */
export function CodeMatches({
  matches,
  query,
  label,
  onOpen,
}: {
  matches: readonly FoundMatch[];
  query: string;
  label: (alias: string, path: string) => string;
  onOpen: (match: FoundMatch) => void;
}) {
  const files = useMemo(() => {
    const found = new Map<string, FoundMatch[]>();
    for (const match of matches) {
      const key = `${match.alias}:${match.path}`;
      const lines = found.get(key);
      if (lines) lines.push(match);
      else found.set(key, [match]);
    }
    return [...found];
  }, [matches]);
  return files.map(([key, lines]) => (
    <FileMatches
      key={key}
      path={label(lines[0]!.alias, lines[0]!.path)}
      lines={lines}
      query={query}
      onOpen={onOpen}
    />
  ));
}

function FileMatches({
  path,
  lines,
  query,
  onOpen,
}: {
  path: string;
  lines: readonly FoundMatch[];
  query: string;
  onOpen: (match: FoundMatch) => void;
}) {
  const [open, setOpen] = useState(true);
  const { name, folder } = splitPath(path);
  return (
    <div>
      <button
        type="button"
        className="code-row holds"
        aria-expanded={open}
        title={path}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="code-icon" aria-hidden="true">
          <ChevronRight className="code-chevron" />
        </span>
        <CodeFileIcon name={name} />
        <span className="code-name">{name}</span>
        <span className="code-folder">{folder}</span>
        <span className="code-count">{lines.length}</span>
      </button>
      {open &&
        lines.map((match) => (
          <button
            type="button"
            key={match.line}
            className="code-row code-hit"
            style={rowDepth(IN_FILE)}
            title={`${path}:${match.line}`}
            onClick={() => onOpen(match)}
          >
            <Guides guides={IN_FILE} here={null} />
            <Marked text={match.text.trim()} query={query} />
          </button>
        ))}
    </div>
  );
}

function Marked({ text, query }: { text: string; query: string }) {
  const at = text.toLowerCase().indexOf(query.toLowerCase());
  if (at < 0) return <span className="code-name">{text}</span>;
  const from = at > LEAD ? at - LEAD : 0;
  return (
    <span className="code-name">
      {from > 0 && "…"}
      {text.slice(from, at)}
      <mark>{text.slice(at, at + query.length)}</mark>
      {text.slice(at + query.length)}
    </span>
  );
}
