import {
  createContext,
  createElement,
  Fragment,
  memo,
  useContext,
  useMemo,
  type ComponentProps,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import ReactMarkdown, { defaultUrlTransform, type Components } from "react-markdown";
import rehypeKatex from "rehype-katex";
import { ANSWER_SYNTAX_PLUGINS, KATEX_OPTIONS } from "./markdownSyntax";
import type { Element as HastElement } from "hast";
import type { InlineCode, Link, Parent, Root, RootContent, Strong, Text } from "mdast";
import { segmentGlossaryText, type GlossaryIndex } from "../graph/glossary";
import { MarkdownCodeBlock } from "./MarkdownCodeBlock";
import { artifactReferenceId, isReferenceHrefCandidate } from "./repositoryFileLinks";
import type { GraphNode } from "./types";
import { LINK_SCOPE_MEMORY, PARSED_ANSWER_MEMORY } from "./uiConstants";

export { ANSWER_SYNTAX_PLUGINS } from "./markdownSyntax";

// The lookbehind starts a candidate only at a word boundary (the same boundary
// isNodeReferenceBoundary checks); without it a long run of letters with no slash
// backtracks quadratically and freezes the page.
const NODE_REFERENCE_CANDIDATE =
  /(?<![A-Za-z0-9_\/-])[a-z][a-z0-9]*(?:_[a-z0-9]+)*\/[a-z0-9]+(?:-[a-z0-9]+)*/g;
const NODE_REFERENCE_HREF_PREFIX = "#rcp-node=";
const NON_TEXT_CHILDREN = new Set([
  "code",
  "definition",
  "html",
  "image",
  "imageReference",
  "inlineCode",
  "link",
  "linkReference",
]);
const HTML_VOID_ELEMENTS = new Set([
  "area",
  "base",
  "br",
  "col",
  "embed",
  "hr",
  "img",
  "input",
  "link",
  "meta",
  "param",
  "source",
  "track",
  "wbr",
]);

type MarkdownLinkProps = ComponentProps<"a"> & { node?: unknown };

function isParent(node: RootContent): node is Extract<RootContent, Parent> {
  return "children" in node;
}

function isNodeReferenceBoundary(value: string, start: number, end: number): boolean {
  const before = value[start - 1];
  const after = value[end];
  return (!before || !/[A-Za-z0-9_\/-]/.test(before)) && (!after || !/[A-Za-z0-9_\/-]/.test(after));
}

function nodeReferenceHref(nodeId: string): string {
  return `${NODE_REFERENCE_HREF_PREFIX}${encodeURIComponent(nodeId)}`;
}

function nodeIdFromReferenceHref(
  href: string | undefined,
  nodeIds: ReadonlySet<string>,
): string | null {
  if (!href?.startsWith(NODE_REFERENCE_HREF_PREFIX)) return null;
  try {
    const nodeId = decodeURIComponent(href.slice(NODE_REFERENCE_HREF_PREFIX.length));
    return nodeIds.has(nodeId) ? nodeId : null;
  } catch {
    return null;
  }
}

function linkTextNode(text: Text, nodeIds: ReadonlySet<string>): RootContent[] {
  const matches: Array<{ id: string; start: number; end: number }> = [];
  const pattern = new RegExp(NODE_REFERENCE_CANDIDATE.source, "g");
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text.value))) {
    const start = match.index;
    const end = start + match[0].length;
    if (nodeIds.has(match[0]) && isNodeReferenceBoundary(text.value, start, end)) {
      matches.push({ id: match[0], start, end });
    }
  }
  if (matches.length === 0) return [text];

  const children: RootContent[] = [];
  let cursor = 0;
  for (const match of matches) {
    if (match.start > cursor)
      children.push({ type: "text", value: text.value.slice(cursor, match.start) });
    const link: Link = {
      type: "link",
      title: null,
      url: nodeReferenceHref(match.id),
      children: [{ type: "text", value: match.id }],
    };
    children.push(link);
    cursor = match.end;
  }
  if (cursor < text.value.length) children.push({ type: "text", value: text.value.slice(cursor) });
  return children;
}

function linkInlineCodeNode(code: InlineCode, nodeIds: ReadonlySet<string>): RootContent {
  if (!nodeIds.has(code.value)) return code;
  return {
    type: "link",
    title: null,
    url: nodeReferenceHref(code.value),
    children: [code],
  };
}

function transformNodeReferences(node: Parent, nodeIds: ReadonlySet<string>): void {
  const children: RootContent[] = [];
  for (const child of node.children) {
    if (child.type === "text") {
      children.push(...linkTextNode(child, nodeIds));
    } else if (child.type === "inlineCode") {
      children.push(linkInlineCodeNode(child, nodeIds));
    } else {
      if (!NON_TEXT_CHILDREN.has(child.type) && isParent(child)) {
        transformNodeReferences(child, nodeIds);
      }
      children.push(child);
    }
  }
  node.children = children;
}

function nodeReferencePlugin(nodeIds: ReadonlySet<string>) {
  return function attachNodeReferencePlugin() {
    return function transform(tree: Root): void {
      transformNodeReferences(tree, nodeIds);
    };
  };
}

function glossaryNodes(text: Text, glossaryIndex: GlossaryIndex): RootContent[] {
  return segmentGlossaryText(text.value, glossaryIndex).map((segment) => {
    if (segment.kind === "text") return { type: "text", value: segment.text };
    const definitionNode: Strong = {
      type: "strong",
      data: {
        hName: "dfn",
        hProperties: {
          className: ["glossary-definition"],
          "data-definition": segment.plainDefinition,
          tabIndex: 0,
        },
      },
      children: [{ type: "text", value: segment.text }],
    };
    return definitionNode;
  });
}

function transformGlossaryDefinitions(node: Parent, glossaryIndex: GlossaryIndex): void {
  const children: RootContent[] = [];
  let htmlDepth = 0;
  for (const child of node.children) {
    if (child.type === "html") {
      htmlDepth = htmlDepthAfter(child.value, htmlDepth);
      children.push(child);
    } else if (htmlDepth > 0) {
      children.push(child);
    } else if (child.type === "text") {
      children.push(...glossaryNodes(child, glossaryIndex));
    } else {
      if (!NON_TEXT_CHILDREN.has(child.type) && isParent(child)) {
        transformGlossaryDefinitions(child, glossaryIndex);
      }
      children.push(child);
    }
  }
  node.children = children;
}

function htmlDepthAfter(value: string, initialDepth: number): number {
  let depth = initialDepth;
  const tags = value.matchAll(/<\s*(\/)?\s*([A-Za-z][\w:-]*)[^>]*?(\/)?\s*>/g);
  for (const tag of tags) {
    const name = tag[2]?.toLowerCase();
    if (!name || HTML_VOID_ELEMENTS.has(name)) continue;
    if (tag[1]) depth = Math.max(0, depth - 1);
    else if (!tag[3]) depth += 1;
  }
  return depth;
}

function glossaryDefinitionPlugin(glossaryIndex?: GlossaryIndex) {
  return function attachGlossaryDefinitionPlugin() {
    return function transform(tree: Root): void {
      if (glossaryIndex) transformGlossaryDefinitions(tree, glossaryIndex);
    };
  };
}

// An emoji's glyph runs into a narrow space, so each one gets its own spaced box.
const EMOJI =
  /\p{Regional_Indicator}{2}|(?:\p{Emoji_Presentation}|\p{Extended_Pictographic}\uFE0F)(?:\p{Emoji_Modifier}|\uFE0F|[\u{E0020}-\u{E007F}]|\u200D\p{Extended_Pictographic}\uFE0F?\p{Emoji_Modifier}?)*/gu;

function emojiNodes(text: Text): RootContent[] {
  const children: RootContent[] = [];
  let cursor = 0;
  for (const match of text.value.matchAll(EMOJI)) {
    if (match.index > cursor)
      children.push({ type: "text", value: text.value.slice(cursor, match.index) });
    children.push({
      type: "emphasis",
      data: { hName: "span", hProperties: { className: ["chat-emoji"] } },
      children: [{ type: "text", value: match[0] }],
    });
    cursor = match.index + match[0].length;
  }
  if (!cursor) return [text];
  if (cursor < text.value.length) children.push({ type: "text", value: text.value.slice(cursor) });
  return children;
}

function transformEmoji(node: Parent): void {
  node.children = node.children.flatMap((child) => {
    if (child.type === "text") return emojiNodes(child);
    if (!NON_TEXT_CHILDREN.has(child.type) && isParent(child)) transformEmoji(child);
    return [child];
  });
}

function emojiPlugin() {
  return transformEmoji;
}

interface MarkdownLinkContextValue {
  nodeIds: ReadonlySet<string>;
  onOpenNode?: (nodeId: string) => void;
  onOpenRepositoryFileLink?: (href: string) => void;
  /** Renders an image source the reply embeds in place; null keeps the plain image. */
  renderEmbed?: (src: string, alt: string) => ReactNode | null;
}

const MarkdownLinkContext = createContext<MarkdownLinkContextValue>({ nodeIds: new Set() });

// One stable component type for every render: a component created per render
// makes React replace each link's DOM on any re-render of the answer, which
// cuts a reader's text selection that starts or ends inside a link.
function MarkdownLink({ href, children, className, node, ...props }: MarkdownLinkProps) {
  const { nodeIds, onOpenNode, onOpenRepositoryFileLink, renderEmbed } =
    useContext(MarkdownLinkContext);
  // An artifact shown in place is interactive and carries its own actions, so a
  // link around it would swallow those clicks; it renders without the link.
  if (renderEmbed && wrapsEmbed(node, renderEmbed)) return createElement(Fragment, null, children);
  const nodeId = nodeIdFromReferenceHref(href, nodeIds);
  const repositoryFile =
    !nodeId && Boolean(onOpenRepositoryFileLink) && isReferenceHrefCandidate(href);
  const nextClassName = [
    className,
    nodeId ? "chat-node-reference" : null,
    repositoryFile ? "chat-repository-file-reference" : null,
  ]
    .filter(Boolean)
    .join(" ");
  const onClick =
    nodeId && onOpenNode
      ? (event: MouseEvent<HTMLAnchorElement>) => {
          if (event.defaultPrevented) return;
          event.preventDefault();
          onOpenNode(nodeId);
        }
      : repositoryFile && href && onOpenRepositoryFileLink
        ? (event: MouseEvent<HTMLAnchorElement>) => {
            if (event.defaultPrevented) return;
            event.preventDefault();
            onOpenRepositoryFileLink(href);
          }
        : undefined;
  const onKeyDown =
    nodeId && onOpenNode
      ? (event: ReactKeyboardEvent<HTMLAnchorElement>) => {
          if (event.defaultPrevented || event.key !== "Enter") return;
          event.preventDefault();
          onOpenNode(nodeId);
        }
      : undefined;
  const external = /^(https?:|mailto:)/i.test(href ?? "");
  // A path the app does not handle would navigate the whole page onto a backend URL.
  if (!nodeId && !repositoryFile && !external && !/^\/?#\//.test(href ?? ""))
    return createElement("span", { className: className || undefined }, children);
  return createElement(
    "a",
    {
      ...props,
      href,
      className: nextClassName || undefined,
      "aria-label": nodeId ? `Open node ${nodeId}` : props["aria-label"],
      onClick,
      onKeyDown,
    },
    children,
  );
}

function wrapsEmbed(
  node: unknown,
  renderEmbed: NonNullable<MarkdownLinkContextValue["renderEmbed"]>,
): boolean {
  const element = node as HastElement | undefined;
  if (!element || !Array.isArray(element.children)) return false;
  return element.children.some((child) => {
    if (child.type !== "element") return false;
    const src = child.properties?.src;
    if (child.tagName === "img" && typeof src === "string") {
      const alt = child.properties?.alt;
      return renderEmbed(src, typeof alt === "string" ? alt : "") !== null;
    }
    return wrapsEmbed(child, renderEmbed);
  });
}

type MarkdownImageProps = ComponentProps<"img"> & { node?: unknown };

// An image whose source is an artifact the turn wrote renders that artifact in place.
function MarkdownImage({ node: _node, ...props }: MarkdownImageProps) {
  const { renderEmbed } = useContext(MarkdownLinkContext);
  void _node;
  const embedded =
    renderEmbed && typeof props.src === "string" ? renderEmbed(props.src, props.alt ?? "") : null;
  return embedded ?? createElement("img", props);
}

// A saved artifact reference survives the default transform, which drops unknown schemes.
function keepReferenceUrls(url: string): string {
  return artifactReferenceId(url) ? url : defaultUrlTransform(url);
}

const MARKDOWN_COMPONENTS: Components = {
  a: MarkdownLink,
  img: MarkdownImage,
  pre: MarkdownCodeBlock,
};

interface MarkdownAnswerProps {
  text: string;
  nodes?: Readonly<Record<string, GraphNode>>;
  onOpenNode?: (nodeId: string) => void;
  glossaryIndex?: GlossaryIndex;
  onOpenRepositoryFileLink?: (href: string) => void;
  renderEmbed?: (src: string, alt: string) => ReactNode | null;
}

export function MarkdownAnswer({
  text,
  nodes,
  onOpenNode,
  glossaryIndex,
  onOpenRepositoryFileLink,
  renderEmbed,
}: MarkdownAnswerProps) {
  const linkedNodes = onOpenNode && nodes ? nodes : null;
  const nodeIds = useMemo(
    () => new Set(linkedNodes ? Object.keys(linkedNodes) : []),
    [linkedNodes],
  );
  const value = useMemo(
    () => ({ nodeIds, onOpenNode, onOpenRepositoryFileLink, renderEmbed }),
    [nodeIds, onOpenNode, onOpenRepositoryFileLink, renderEmbed],
  );
  return createElement(
    MarkdownLinkContext.Provider,
    { value },
    createElement(MarkdownBody, { text, linkedNodes, glossaryIndex }),
  );
}

const fingerprintIds = new Map<string, number>();
const linkScopeIds = new WeakMap<object, number>();
let nextFingerprintId = 0;

function fingerprintId(fingerprint: string): number {
  const id = fingerprintIds.get(fingerprint) ?? nextFingerprintId++;
  fingerprintIds.delete(fingerprint);
  fingerprintIds.set(fingerprint, id);
  for (const stale of fingerprintIds.keys()) {
    if (fingerprintIds.size <= LINK_SCOPE_MEMORY) break;
    fingerprintIds.delete(stale);
  }
  return id;
}

function nodeScope(linkedNodes: Readonly<Record<string, GraphNode>> | null): number {
  if (!linkedNodes) return -1;
  let id = linkScopeIds.get(linkedNodes);
  if (id === undefined) {
    id = fingerprintId(`nodes\n${Object.keys(linkedNodes).sort().join("\n")}`);
    linkScopeIds.set(linkedNodes, id);
  }
  return id;
}

function glossaryScope(glossaryIndex: GlossaryIndex | undefined): number {
  if (!glossaryIndex) return -1;
  let id = linkScopeIds.get(glossaryIndex);
  if (id === undefined) {
    id = fingerprintId(
      `glossary\n${[...glossaryIndex.entriesByInitial.values()]
        .flat()
        .map((entry) => `${entry.normalizedTerm}\t${entry.plainDefinition}`)
        .join("\n")}`,
    );
    linkScopeIds.set(glossaryIndex, id);
  }
  return id;
}

const parsedBodies = new Map<string, ReactElement>();

function parsedBodyKey(
  text: string,
  linkedNodes: Readonly<Record<string, GraphNode>> | null,
  glossaryIndex: GlossaryIndex | undefined,
): string {
  return `${nodeScope(linkedNodes)}\0${glossaryScope(glossaryIndex)}\0${text}`;
}

function parsedBody(
  text: string,
  linkedNodes: Readonly<Record<string, GraphNode>> | null,
  glossaryIndex: GlossaryIndex | undefined,
): ReactElement {
  const key = parsedBodyKey(text, linkedNodes, glossaryIndex);
  let body = parsedBodies.get(key);
  if (body) {
    parsedBodies.delete(key);
  } else {
    body = ReactMarkdown({
      children: text,
      remarkPlugins: [
        ...ANSWER_SYNTAX_PLUGINS,
        nodeReferencePlugin(new Set(linkedNodes ? Object.keys(linkedNodes) : [])),
        glossaryDefinitionPlugin(glossaryIndex),
        emojiPlugin,
      ],
      rehypePlugins: [[rehypeKatex, KATEX_OPTIONS]],
      components: MARKDOWN_COMPONENTS,
      urlTransform: keepReferenceUrls,
    });
  }
  parsedBodies.set(key, body);
  for (const stale of parsedBodies.keys()) {
    if (parsedBodies.size <= PARSED_ANSWER_MEMORY) break;
    parsedBodies.delete(stale);
  }
  return body;
}

/** Whether `MarkdownAnswer` with these props draws a body parsed before, at no cost. */
export function markdownAnswerParsed({
  text,
  nodes,
  onOpenNode,
  glossaryIndex,
}: Pick<MarkdownAnswerProps, "text" | "nodes" | "onOpenNode" | "glossaryIndex">): boolean {
  const linkedNodes = onOpenNode && nodes ? nodes : null;
  return parsedBodies.has(parsedBodyKey(text, linkedNodes, glossaryIndex));
}

// Parsing is the costly part, and callers pass fresh callbacks on every render
// (each keystroke in a composer). The parse depends only on these props; the
// callbacks reach links and images through the context above.
const MarkdownBody = memo(function MarkdownBody({
  text,
  linkedNodes,
  glossaryIndex,
}: {
  text: string;
  linkedNodes: Readonly<Record<string, GraphNode>> | null;
  glossaryIndex?: GlossaryIndex;
}) {
  return parsedBody(text, linkedNodes, glossaryIndex);
});
