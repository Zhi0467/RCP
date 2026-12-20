import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { chromium } from "playwright";
import { createPaperTestServer, openPaper, PaperTestRoom } from "./paperTestServer.mjs";

let server, browser;
before(async () => {
  server = await createPaperTestServer();
  browser = await chromium.launch({ headless: true });
});
after(async () => {
  await browser?.close();
  await server?.close();
});
const bib =
  "@article{one, title={A Reference}, author={An Author}, year=2024, doi={10.123/example}, abstract={An abstract}}";
async function open(
  t,
  width = 1280,
  { source = "See [@one]", bibliography = bib, format = "markdown" } = {},
) {
  return openPaper(t, {
    browser,
    origin: server.origin,
    width,
    room: new PaperTestRoom(source),
    initialText: source,
    configure(fixture) {
      fixture.tree.files[0].sha256 = "source";
      fixture.tree.files[0].format = format;
      fixture.tree.files.push({
        file_id: "bib",
        path: "references.bib",
        kind: "text",
        format: "bibtex",
        sha256: "bib1",
        size: bibliography.length,
      });
      fixture.rooms.set("bib", new PaperTestRoom(bibliography));
      const respond = fixture.respond.bind(fixture);
      fixture.respond = (path, method, body) =>
        path.endsWith("/bib/raw")
          ? { body: bibliography, contentType: "text/plain" }
          : format === "typst" && path.endsWith("/engines")
            ? { json: { latex: "ready", typst: "unavailable", errors: {} } }
            : respond(path, method, body);
    },
  });
}
async function citePoint(page) {
  return page
    .locator(".cm-line")
    .first()
    .evaluate((element) => {
      const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const at = node.textContent.indexOf("one");
        if (at < 0) continue;
        const range = document.createRange();
        range.setStart(node, at);
        range.setEnd(node, at + 3);
        const rect = range.getBoundingClientRect();
        return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
      }
    });
}
test("a reference row inserts its cite and toggles a popover that opens its source", async (t) => {
  const { page, room, errors } = await open(t);
  const popover = page.getByRole("dialog", { name: "Reference" });
  const row = page.locator(".paper-reference-entry");
  await page.locator(".paper-reference-fold").click({ timeout: 5000 });
  await page.locator(".cm-content").click();
  await page.keyboard.press("ControlOrMeta+End");
  await row.click();
  await room.waitForText("See [@one][@one]");
  assert.equal(await popover.locator("h3").textContent(), "A Reference");
  assert.equal(await row.getAttribute("aria-expanded"), "true");
  const [rowBox, popoverBox] = [await row.boundingBox(), await popover.boundingBox()];
  assert.ok(popoverBox.x >= rowBox.x + rowBox.width);
  await row.click();
  await popover.waitFor({ state: "detached" });
  assert.equal(await row.getAttribute("aria-expanded"), "false");
  assert.equal(room.doc.getText("text").toString(), "See [@one][@one]");

  const point = await citePoint(page);
  await page.mouse.move(point.x, point.y);
  await page.locator(".paper-cite-tooltip").waitFor();
  assert.equal(await page.locator(".paper-cite-tooltip h3").textContent(), "A Reference");
  await page.mouse.click(point.x, point.y);
  await popover.waitFor();
  await page.keyboard.press("Escape");
  await popover.waitFor({ state: "detached" });
  await page.mouse.click(point.x, point.y);
  await popover.waitFor();
  await page.locator(".paper-document-header").click({ position: { x: 5, y: 5 } });
  await popover.waitFor({ state: "detached" });
  await page.mouse.click(point.x, point.y);
  await popover.getByRole("button", { name: "references.bib" }).click();
  await page.waitForFunction(() =>
    document.querySelector(".cm-content")?.textContent.includes("@article"),
  );
  assert.equal(await popover.count(), 0);
  assert.deepEqual(errors, []);
});
test("390px Refs opens a full-width card under the tapped row without overflow", async (t) => {
  const { page, errors } = await open(t, 390);
  await page.getByRole("button", { name: "Refs", exact: true }).click({ timeout: 5000 });
  const row = page.locator(".paper-reference-entry:visible");
  await row.click();
  const popover = page.getByRole("dialog", { name: "Reference" });
  await popover.waitFor();
  const [rowBox, popoverBox] = await popover.evaluate((card) =>
    [card.previousElementSibling, card].map((element) => element.getBoundingClientRect().toJSON()),
  );
  assert.ok(popoverBox.top >= rowBox.bottom);
  assert.ok(Math.abs(popoverBox.width - rowBox.width) < 2);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= 390));
  await row.click();
  await popover.waitFor({ state: "detached" });
  assert.deepEqual(errors, []);
});

for (const width of [1280, 390]) {
  test(`export uses the open file and shows a structured refusal at ${width}px`, async (t) => {
    const { page, context } = await openPaper(t, {
      browser,
      origin: server.origin,
      width,
      configure(fixture) {
        fixture.tree.files[0].format = "latex";
        fixture.tree.files[0].path = "main.tex";
        const respond = fixture.respond.bind(fixture);
        fixture.respond = (path, method, body) => {
          if (path.endsWith("/engines"))
            return { json: { latex: "unavailable", typst: "ready", errors: {} } };
          if (path.endsWith("/export/arxiv"))
            return {
              status: 409,
              json: { reason: "not_root", log_tail: "fixture compile diagnostic" },
            };
          return respond(path, method, body);
        };
      },
    });
    if (width === 390) await page.getByRole("button", { name: "Show files" }).click();
    const exportButton = page.getByRole("button", { name: "Export for arXiv", exact: true });
    const request = page.waitForRequest((request) => request.url().includes("/export/arxiv"));
    await exportButton.click();
    assert.equal(new URL((await request).url()).searchParams.get("file_id"), "f1");
    const dialog = page.getByRole("dialog", { name: "Export for arXiv", exact: true });
    await dialog.waitFor();
    assert.equal(await dialog.locator("pre").textContent(), "fixture compile diagnostic");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    await context.route("**/paper/export/arxiv?*", (route) =>
      route.fulfill({ body: "zip fixture", contentType: "application/zip" }),
    );
    const download = page.waitForEvent("download");
    await exportButton.click();
    assert.equal((await download).suggestedFilename(), "main-arxiv.zip");
  });
}

test("export is disabled for a non-LaTeX file", async (t) => {
  const { page } = await open(t);
  assert.ok(await page.getByRole("button", { name: "Export for arXiv" }).isDisabled());
});

test("citation clicks require glyph bounds, empty selection and no modifiers", async (t) => {
  const { page, errors } = await open(t, 1280, { source: "See @one", format: "typst" });
  await page.locator(".cm-content").waitFor();
  const bounds = await page
    .locator(".cm-line")
    .first()
    .evaluate((element) => {
      const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const at = node.textContent.indexOf("one");
        if (at < 0) continue;
        const range = document.createRange();
        range.setStart(node, at);
        range.setEnd(node, at + 3);
        const rect = range.getBoundingClientRect();
        return { left: rect.left, right: rect.right, y: rect.top + rect.height / 2 };
      }
    });
  const x = (bounds.left + bounds.right) / 2;
  await page.mouse.click(bounds.right + 40, bounds.y);
  assert.equal(await page.locator(".paper-reference-popover").count(), 0);
  for (const modifier of ["Alt", "Control", "Meta", "Shift"]) {
    await page.keyboard.down(modifier);
    await page.mouse.click(x, bounds.y);
    await page.keyboard.up(modifier);
    assert.equal(await page.locator(".paper-reference-popover").count(), 0);
  }
  await page.mouse.click(bounds.left - 20, bounds.y);
  await page.mouse.down();
  await page.mouse.move(x, bounds.y, { steps: 5 });
  await page.mouse.up();
  assert.ok(await page.evaluate(() => !!window.getSelection()?.toString()));
  assert.equal(await page.locator(".paper-reference-popover").count(), 0);
  await page.mouse.click(x, bounds.y);
  await page.locator(".paper-reference-popover").waitFor();
  assert.deepEqual(errors, []);
});

test("filtered groups disappear and keyless unreadable entries are not duplicates", async (t) => {
  const { page, errors } = await open(t, 390, { bibliography: "@article{,}\n@book{,}" });
  await page.getByRole("button", { name: "Refs", exact: true }).click({ timeout: 5000 });
  await page.locator(".paper-reference-entry:visible").first().waitFor();
  assert.equal(await page.locator(".paper-reference-entry:visible").count(), 2);
  for (const row of await page.locator(".paper-reference-entry:visible").all())
    assert.equal(await row.locator(".paper-reference-warning").count(), 1);
  await page.getByRole("searchbox", { name: "Search references" }).fill("absent");
  assert.equal(await page.locator(".paper-reference-group:visible").count(), 0);
  assert.equal(await page.locator(".paper-reference-entry:visible").count(), 0);
  assert.deepEqual(errors, []);
});
