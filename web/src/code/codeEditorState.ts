import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import {
  HighlightStyle,
  indentUnit,
  StreamLanguage,
  syntaxHighlighting,
  type StreamParser,
} from "@codemirror/language";
import { EditorState, StateEffect, StateField, type Extension } from "@codemirror/state";
import {
  Decoration,
  EditorView,
  gutter,
  GutterMarker,
  keymap,
  lineNumbers,
  type DecorationSet,
} from "@codemirror/view";
import { c, cpp, java, kotlin, scala } from "@codemirror/legacy-modes/mode/clike";
import { css } from "@codemirror/legacy-modes/mode/css";
import { diff } from "@codemirror/legacy-modes/mode/diff";
import { dockerFile } from "@codemirror/legacy-modes/mode/dockerfile";
import { go } from "@codemirror/legacy-modes/mode/go";
import { javascript, json, typescript } from "@codemirror/legacy-modes/mode/javascript";
import { julia } from "@codemirror/legacy-modes/mode/julia";
import { properties } from "@codemirror/legacy-modes/mode/properties";
import { cython, python } from "@codemirror/legacy-modes/mode/python";
import { r } from "@codemirror/legacy-modes/mode/r";
import { rust } from "@codemirror/legacy-modes/mode/rust";
import { shell } from "@codemirror/legacy-modes/mode/shell";
import { standardSQL } from "@codemirror/legacy-modes/mode/sql";
import { stex } from "@codemirror/legacy-modes/mode/stex";
import { toml } from "@codemirror/legacy-modes/mode/toml";
import { html, xml } from "@codemirror/legacy-modes/mode/xml";
import { yaml } from "@codemirror/legacy-modes/mode/yaml";
import { markdown } from "@codemirror/lang-markdown";
import { tags } from "@lezer/highlight";

const BY_EXTENSION: Record<string, StreamParser<unknown>> = {
  py: python,
  pyi: python,
  pyx: cython,
  js: javascript,
  jsx: javascript,
  mjs: javascript,
  cjs: javascript,
  ts: typescript,
  tsx: typescript,
  json,
  jsonl: json,
  ipynb: json,
  yaml,
  yml: yaml,
  toml,
  lock: toml,
  ini: properties,
  cfg: properties,
  conf: properties,
  env: properties,
  sh: shell,
  bash: shell,
  zsh: shell,
  sbatch: shell,
  slurm: shell,
  c,
  h: cpp,
  cc: cpp,
  cpp,
  cu: cpp,
  cuh: cpp,
  hpp: cpp,
  java,
  kt: kotlin,
  scala,
  go,
  rs: rust,
  r,
  jl: julia,
  sql: standardSQL,
  css,
  scss: css,
  html,
  xml,
  svg: xml,
  tex: stex,
  sty: stex,
  bib: stex,
  diff,
  patch: diff,
} as Record<string, StreamParser<unknown>>;

function language(path: string): Extension {
  const name = path.split("/").at(-1)!.toLowerCase();
  if (/\.(md|markdown|mdx)$/.test(name)) return markdown();
  if (name.startsWith("dockerfile")) return StreamLanguage.define(dockerFile);
  if (name === "makefile") return StreamLanguage.define(shell);
  const parser = BY_EXTENSION[name.split(".").at(-1)!];
  return parser ? StreamLanguage.define(parser) : [];
}

const highlight = HighlightStyle.define([
  { tag: tags.keyword, color: "var(--cobalt-dark)", fontWeight: "600" },
  { tag: [tags.string, tags.special(tags.string)], color: "var(--forest)" },
  { tag: [tags.number, tags.bool, tags.atom], color: "var(--coral)" },
  { tag: tags.comment, color: "var(--muted)", fontStyle: "italic" },
  {
    tag: [tags.definition(tags.variableName), tags.propertyName, tags.heading],
    color: "var(--teal)",
    fontWeight: "600",
  },
  { tag: tags.meta, color: "var(--muted)" },
]);

export function codeColors(path: string): Extension {
  return [language(path), syntaxHighlighting(highlight)];
}

/** Lines another writer just changed, which light up once. */
export const freshLines = StateEffect.define<readonly number[]>();
export interface CommentedRange {
  thread: string;
  from: number;
  to: number;
}
/** Where each open thread's quote is; edits carry the ranges along. */
export const setCommented = StateEffect.define<readonly CommentedRange[]>();

const lineClass = (
  state: EditorState,
  lines: readonly number[],
  className: string,
): DecorationSet =>
  Decoration.set(
    [...new Set(lines)]
      .filter((line) => line >= 1 && line <= state.doc.lines)
      .sort((a, b) => a - b)
      .map((line) => Decoration.line({ class: className }).range(state.doc.line(line).from)),
  );

const fresh = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(value, transaction) {
    for (const effect of transaction.effects)
      if (effect.is(freshLines)) return lineClass(transaction.state, effect.value, "code-fresh");
    return value.map(transaction.changes);
  },
  provide: (field) => EditorView.decorations.from(field),
});

export const commentedField = StateField.define<readonly CommentedRange[]>({
  create: () => [],
  update(value, transaction) {
    for (const effect of transaction.effects) if (effect.is(setCommented)) return effect.value;
    if (!transaction.docChanged || !value.length) return value;
    return value.map((item) => ({
      ...item,
      from: transaction.changes.mapPos(item.from, 1),
      to: transaction.changes.mapPos(item.to, -1),
    }));
  },
  provide: (field) =>
    EditorView.decorations.compute([field, "doc"], (state) =>
      lineClass(
        state,
        state.field(field).flatMap(({ from, to }) => {
          const first = state.doc.lineAt(Math.min(from, state.doc.length)).number;
          const last = state.doc.lineAt(Math.min(Math.max(from, to), state.doc.length)).number;
          return Array.from({ length: last - first + 1 }, (_, index) => first + index);
        }),
        "code-commented",
      ),
    ),
});

/** Keeps the pins' column as wide as a pin. */
const pinSpace = new (class extends GutterMarker {
  toDOM() {
    return document.createElement("span");
  }
})();

function indentation(text: string): string {
  if (/^\t/m.test(text)) return "\t";
  const found = /^( {2,8})\S/m.exec(text);
  return found?.[1].length === 2 ? "  " : "    ";
}

export function codeExtensions(path: string, text: string, readOnly: boolean): Extension {
  return [
    lineNumbers(),
    gutter({ class: "code-pins", initialSpacer: () => pinSpace }),
    history(),
    indentUnit.of(indentation(text)),
    keymap.of([indentWithTab, ...defaultKeymap, ...historyKeymap]),
    codeColors(path),
    EditorView.lineWrapping,
    EditorView.contentAttributes.of({
      "aria-label": "Code",
      spellcheck: "false",
      autocapitalize: "off",
      autocorrect: "off",
    }),
    fresh,
    commentedField,
    EditorState.readOnly.of(readOnly),
  ];
}
