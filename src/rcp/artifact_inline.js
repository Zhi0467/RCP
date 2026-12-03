// The viewer shell inside a reply. `inlineConfig` is defined by the shell document.
// The shell fills the fixed frame the chat gives it, and the content scrolls inside;
// comment mode forwards selections to the chat, and the chat's pins are located in the content.
const inlineRoot = document.documentElement;
const inlineFrame = document.getElementById("preview");
const inlineImage = document.getElementById("previewImage");
const inlineOrigin = window.location.origin;
const toChat = (value) => {
  if (window.parent !== window) window.parent.postMessage(value, inlineOrigin);
};

// The content renders with the reply's appearance, so a theme switch reloads it.
let inlineAppearance = "";
const inlineErrorChannel = errorChannel;
let inlineLoadGeneration = 0;
function loadInlineContent() {
  if (!inlineFrame) return;
  const next = inlineConfig.followAppearance === false
    ? "fixed"
    : `${inlineRoot.dataset.theme}/${inlineRoot.dataset.colorMode}`;
  if (next === inlineAppearance) return;
  inlineAppearance = next;
  errorChannel = `${inlineErrorChannel}:${++inlineLoadGeneration}`;
  clearPageError();
  const url = new URL(inlineConfig.contentUrl, window.location.href);
  url.searchParams.set("error_channel", errorChannel);
  url.searchParams.set("presentation", "inline");
  url.searchParams.set("theme", inlineRoot.dataset.theme || "aqua");
  url.searchParams.set("color_mode", inlineRoot.dataset.colorMode || "light");
  inlineFrame.src = url.pathname + url.search;
}
loadInlineContent();
new MutationObserver(loadInlineContent).observe(inlineRoot, {
  attributes: true,
  attributeFilter: ["data-theme", "data-color-mode"],
});

// Comment mode: off until the chat asks, so a game or a chart reacts to the pointer.
let commentMode = false;
let clearImageSelection = null;
let imageLayer = null;
const bounded = (value, limit) =>
  String(value || "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, limit);
const unit = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1;
function boundedSelection(raw) {
  if (!raw || typeof raw !== "object") return null;
  if (raw.kind === "text" && typeof raw.text === "string" && raw.text.trim())
    return {
      kind: "text",
      text: bounded(raw.text, 4096),
      surrounding_text: bounded(raw.surrounding_text, 6144),
    };
  if (raw.kind === "element")
    return {
      kind: "element",
      path: bounded(raw.path, 512) || "body",
      label: bounded(raw.label, 256),
      text: bounded(raw.text, 512),
    };
  if (
    raw.kind === "box" &&
    raw.rect &&
    ["x", "y", "width", "height"].every((key) => unit(raw.rect[key])) &&
    raw.viewport &&
    Number.isFinite(raw.viewport.width) &&
    Number.isFinite(raw.viewport.height)
  )
    return {
      kind: "box",
      rect: {
        x: raw.rect.x,
        y: raw.rect.y,
        width: raw.rect.width,
        height: raw.rect.height,
      },
      viewport: {
        width: Math.max(1, Math.min(32768, Math.round(raw.viewport.width))),
        height: Math.max(1, Math.min(32768, Math.round(raw.viewport.height))),
      },
      elements: (Array.isArray(raw.elements) ? raw.elements : []).slice(0, 8).map((element) => ({
        path: bounded(element?.path, 512) || "body",
        label: bounded(element?.label, 256),
        text: bounded(element?.text, 512),
        ...(element?.region &&
        ["x", "y", "width", "height"].every((key) => unit(element.region[key]))
          ? {
              region: {
                x: element.region.x,
                y: element.region.y,
                width: element.region.width,
                height: element.region.height,
              },
            }
          : {}),
      })),
    };
  return null;
}
function offerSelection(raw) {
  const selection = raw === null ? null : boundedSelection(raw);
  if (raw !== null && !selection) return;
  toChat({
    type: "rcp-artifact-selection",
    version: 1,
    selection,
    description: selection ? describeSelection(selection) : "",
  });
}
function applyCommentMode() {
  if (inlineFrame?.contentWindow)
    inlineFrame.contentWindow.postMessage(
      { type: commentMode ? "rcp-artifact-selection-enable" : "rcp-artifact-selection-disable" },
      "*",
    );
  if (imageLayer) imageLayer.hidden = !commentMode;
  if (!commentMode) clearImageSelection?.();
}
if (inlineImage && inlineConfig.selectable) {
  imageLayer = document.createElement("div");
  imageLayer.id = "boxLayer";
  imageLayer.hidden = true;
  imageLayer.setAttribute("aria-hidden", "true");
  inlineImage.parentElement.append(imageLayer);
  // The image is shown whole at its own aspect, so a box over the layer is
  // already a fraction of the image; the viewport names its natural size.
  clearImageSelection = installArtifactSelection(
    imageLayer,
    (selection) =>
      offerSelection(
        selection && {
          ...selection,
          viewport: {
            width: inlineImage.naturalWidth || selection.viewport.width,
            height: inlineImage.naturalHeight || selection.viewport.height,
          },
        },
      ),
    () => commentMode,
  );
}
const locations = new Map();
function locateInline(value) {
  if (typeof value.id !== "string" || value.id.length > 128) return;
  if (value.anchor) locations.set(value.id, value.anchor);
  else locations.delete(value.id);
  if (inlineFrame?.contentWindow) {
    inlineFrame.contentWindow.postMessage(value, "*");
    return;
  }
  const anchor = value.anchor;
  if (!inlineImage || !anchor) return;
  const image = inlineImage.getBoundingClientRect();
  const box = anchor.kind === "box" ? anchor.rect : anchor.kind === "whole" ? { x: 0, y: 0, width: 1, height: 1 } : null;
  toChat({
    type: "rcp-artifact-position",
    version: 1,
    id: value.id,
    rect:
      box && ["x", "y", "width", "height"].every((key) => unit(box[key]))
        ? {
            x: image.x + box.x * image.width,
            y: image.y + box.y * image.height,
            width: box.width * image.width,
            height: box.height * image.height,
          }
        : null,
  });
}
if (inlineFrame)
  inlineFrame.addEventListener("load", () => {
    if (commentMode) applyCommentMode();
    for (const [id, anchor] of locations)
      inlineFrame.contentWindow?.postMessage(
        { type: "rcp-artifact-locate", version: 1, id, anchor, scroll: false },
        "*",
      );
  });

window.addEventListener("message", (event) => {
  const value = event.data;
  if (!value || typeof value !== "object") return;
  if (inlineFrame && event.source === inlineFrame.contentWindow) {
    if (value.type === "rcp-artifact-position" && value.version === 1) {
      const frame = inlineFrame.getBoundingClientRect();
      const rect = value.rect;
      toChat({
        type: "rcp-artifact-position",
        version: 1,
        id: value.id,
        rect:
          rect && ["x", "y", "width", "height"].every((key) => Number.isFinite(rect[key]))
            ? { x: frame.x + rect.x, y: frame.y + rect.y, width: rect.width, height: rect.height }
            : null,
      });
      return;
    }
    if (
      value.type === "rcp-paper-source" &&
      value.version === 1 &&
      typeof value.word === "string" &&
      value.word.trim() &&
      Number.isSafeInteger(value.occurrence) &&
      value.occurrence >= 0
    ) {
      toChat({
        type: "rcp-paper-source",
        version: 1,
        word: value.word.trim().slice(0, 256),
        occurrence: value.occurrence,
      });
      return;
    }
    if (
      value.type === "rcp-paper-selection" &&
      value.version === 1 &&
      typeof value.text === "string"
    ) {
      const rect = value.rect;
      const text = value.text.trim().slice(0, 4096);
      toChat({
        type: "rcp-paper-selection",
        version: 1,
        text,
        rect:
          text && rect && ["x", "y", "width", "height"].every((key) => unit(rect[key]))
            ? { x: rect.x, y: rect.y, width: rect.width, height: rect.height }
            : null,
      });
      return;
    }
    if (
      inlineConfig.selectable &&
      commentMode &&
      value.type === "rcp-artifact-selection" &&
      value.version === 1 &&
      "selection" in value
    )
      offerSelection(value.selection);
    return;
  }
  if (event.source !== window.parent || event.origin !== inlineOrigin) return;
  if (value.type === "rcp-artifact-locate" && value.version === 1) {
    locateInline(value);
  } else if (value.type === "rcp-inline-comment-mode" && value.version === 1) {
    commentMode = inlineConfig.selectable && value.enabled === true;
    applyCommentMode();
  } else if (value.type === "rcp-inline-selection-clear" && value.version === 1) {
    if (inlineFrame?.contentWindow)
      inlineFrame.contentWindow.postMessage({ type: "rcp-artifact-selection-clear" }, "*");
    clearImageSelection?.();
  }
});
