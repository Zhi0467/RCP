import type { Element as HastElement, ElementContent, Root } from "hast";

/**
 * Copies each element's source lines to `data-line-start`/`data-line-end`; runs before
 * `rehype-katex`. KaTeX replaces display math with its own markup, so a block around it
 * keeps the lines.
 */
export function rehypeSourceLines() {
  return (tree: Root) => {
    const visit = (parent: { children: ElementContent[] }) => {
      parent.children = parent.children.map((child) => {
        if (child.type !== "element") return child;
        visit(child);
        if (!child.position) return child;
        const lines = {
          dataLineStart: child.position.start.line,
          dataLineEnd: child.position.end.line,
        };
        if (isDisplayMath(child))
          return { type: "element", tagName: "div", properties: lines, children: [child] };
        child.properties = { ...child.properties, ...lines };
        return child;
      });
    };
    visit(tree as unknown as { children: ElementContent[] });
  };
}

function isDisplayMath(element: HastElement) {
  return (
    element.tagName === "pre" &&
    element.children.some(
      (child) =>
        child.type === "element" &&
        child.tagName === "code" &&
        String(child.properties.className ?? "").includes("math"),
    )
  );
}
