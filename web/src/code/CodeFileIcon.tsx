import type { ReactNode } from "react";
import {
  AlignLeft,
  FileArchive,
  GitBranch,
  Image,
  Lock,
  Scale,
  Settings,
  SquareTerminal,
  Table2,
} from "lucide-react";

type Tint = "blue" | "teal" | "gold" | "red" | "green" | "plain";
type Glyph = readonly [ReactNode, Tint];

const python = (
  <svg
    viewBox="0 0 24 24"
    fill="none"
    strokeWidth="2.4"
    strokeLinecap="round"
    strokeLinejoin="round"
  >
    <path
      stroke="var(--paper-accent)"
      d="M12 7H6a3 3 0 0 0-3 3v3a3 3 0 0 0 3 3h1v-2a2 2 0 0 1 2-2h5a2 2 0 0 0 2-2V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2"
    />
    <path
      stroke="var(--paper-warning)"
      d="M19 8a2 2 0 0 1 2 2v4a3 3 0 0 1-3 3h-6m4 0v2a2 2 0 0 1-2 2h-4a2 2 0 0 1-2-2"
    />
  </svg>
);

const GLYPHS: Readonly<Record<string, Glyph>> = {
  python: [python, "plain"],
  typescript: ["TS", "blue"],
  javascript: ["JS", "gold"],
  rust: ["RS", "red"],
  go: ["GO", "teal"],
  c: ["C", "blue"],
  cpp: ["C+", "blue"],
  html: ["<>", "red"],
  css: ["#", "blue"],
  json: ["{ }", "gold"],
  markdown: ["M↓", "blue"],
  tex: ["TeX", "teal"],
  notebook: ["NB", "gold"],
  settings: [<Settings />, "plain"],
  shell: [<SquareTerminal />, "green"],
  table: [<Table2 />, "green"],
  image: [<Image />, "teal"],
  archive: [<FileArchive />, "plain"],
  lock: [<Lock />, "plain"],
  git: [<GitBranch />, "red"],
  license: [<Scale />, "gold"],
  text: [<AlignLeft />, "plain"],
};

const BY_NAME: Readonly<Record<string, string>> = {
  ".gitignore": "git",
  ".gitattributes": "git",
  ".gitmodules": "git",
  license: "license",
  "license.md": "license",
  "license.txt": "license",
  copying: "license",
  makefile: "settings",
  dockerfile: "settings",
  "package-lock.json": "lock",
};

const BY_EXTENSION = new Map(
  Object.entries({
    python: "py pyi",
    typescript: "ts tsx mts cts",
    javascript: "js jsx mjs cjs",
    rust: "rs",
    go: "go",
    c: "c h",
    cpp: "cc cpp cxx hpp hh cu cuh",
    html: "html htm xml",
    css: "css scss",
    json: "json jsonl jsonc",
    markdown: "md mdx",
    tex: "tex bib sty cls",
    notebook: "ipynb",
    settings: "toml yaml yml ini cfg conf env",
    shell: "sh bash zsh fish sbatch slurm",
    table: "csv tsv parquet",
    image: "png jpg jpeg gif svg webp pdf",
    archive: "zip gz tar tgz zst",
    lock: "lock",
  }).flatMap(([kind, extensions]) => extensions.split(" ").map((item) => [item, kind] as const)),
);

export function codeFileKind(name: string): string {
  const lower = name.toLowerCase();
  return BY_NAME[lower] ?? BY_EXTENSION.get(lower.slice(lower.lastIndexOf(".") + 1)) ?? "text";
}

export function CodeFileIcon({ name }: { name: string }) {
  const kind = codeFileKind(name);
  const [glyph, tint] = GLYPHS[kind]!;
  return (
    <span className={`code-icon ${tint}`} data-kind={kind} aria-hidden="true">
      {glyph}
    </span>
  );
}
