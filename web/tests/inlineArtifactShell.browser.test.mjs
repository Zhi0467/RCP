import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import test from "node:test";
import { chromium } from "playwright";

// The real shell and content, rendered by the backend exactly as the routes serve them.
const rendered = JSON.parse(
  execFileSync(
    "uv",
    [
      "run",
      "python",
      "-c",
      `import json
from rcp.artifacts import AgentArtifactDescriptor
from rcp.artifact_comments import selection_frame_addon
from rcp.artifact_views import InlineAppearance, artifact_content, artifact_viewer_document
page = b"""<!doctype html><html><body><style>:root{color-scheme:light dark}body{margin:0}.box{height:500px;width:100%}</style>
<div class=box id=box></div><button id=grow onclick="box.style.height='700px'">grow</button>
<p id=ink style="color:light-dark(rgb(1, 2, 3), rgb(4, 5, 6))">ink</p></body></html>"""
d = AgentArtifactDescriptor(artifact_id="a"*24, name="page.html", media_type="text/html", size_bytes=1)
shell, shell_csp = artifact_viewer_document(d, content_url="/content?version_id=v1", state="temporary", presentation="inline", selectable=True)
content, _, csp = artifact_content("page.html", "text/html", page, frame_addon=selection_frame_addon(), inline=InlineAppearance("aqua", "dark"))
svg_shell, svg_csp = artifact_viewer_document(AgentArtifactDescriptor(artifact_id="b"*24, name="plot.svg", media_type="image/svg+xml", size_bytes=1), content_url="/plot.svg", state="temporary", presentation="inline")
print(json.dumps({"shell": shell, "shellCsp": shell_csp, "content": content, "contentCsp": csp, "svgShell": svg_shell, "svgCsp": svg_csp}))`,
    ],
    { cwd: new URL("../..", import.meta.url), encoding: "utf8" },
  )
    .trim()
    .split("\n")
    .pop(),
);

test("an inline artifact fills its fixed frame, blends in dark mode, and selects only in comment mode", async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ colorScheme: "light" });
    const contentRequests = [];
    await page.route("http://rcp.test/app", (route) =>
      route.fulfill({
        contentType: "text/html",
        body: `<html data-theme="aqua" data-color-mode="dark" style="color-scheme:dark;background:#282e36">
<body style="margin:0"><iframe id="embed" src="/viewer" style="border:0;width:600px;height:480px"></iframe>
<script>window.received=[];addEventListener("message",(e)=>{if(e.source===embed.contentWindow&&e.origin===location.origin)received.push(e.data)})</script></body></html>`,
      }),
    );
    await page.route("http://rcp.test/viewer", (route) =>
      route.fulfill({
        contentType: "text/html",
        body: rendered.shell,
        headers: { "Content-Security-Policy": rendered.shellCsp },
      }),
    );
    await page.route("http://rcp.test/content?**", (route) => {
      contentRequests.push(new URL(route.request().url()).searchParams);
      return route.fulfill({
        contentType: "text/html",
        body: rendered.content,
        headers: { "Content-Security-Policy": rendered.contentCsp },
      });
    });
    await page.goto("http://rcp.test/app");
    await page.waitForFunction(() => window.frames[0]?.frames[0]?.frames.length === 1);
    // The shell asked for content in the reply's appearance.
    assert.equal(contentRequests[0].get("presentation"), "inline");
    assert.equal(contentRequests[0].get("color_mode"), "dark");
    assert.equal(contentRequests[0].get("version_id"), "v1");

    const shell = page.frame({ url: "http://rcp.test/viewer" });
    const wrapper = shell.childFrames()[0];
    const artifact = wrapper.childFrames()[0];
    await artifact.locator("#grow").waitFor();
    // Every nested frame fills the chat's fixed frame, and taller content scrolls inside.
    const preview = await shell.locator("#preview").boundingBox();
    assert.equal(Math.round(preview.height), 480);
    assert.equal(
      await artifact.evaluate(() => document.documentElement.clientHeight),
      Math.round(preview.height),
    );
    await artifact.locator("#grow").click();
    assert.equal(Math.round((await shell.locator("#preview").boundingBox()).height), 480);
    assert.ok(await artifact.evaluate(() => document.scrollingElement.scrollHeight > 700));

    // Every frame declares the reply's scheme, so the nested page stays transparent,
    // even though the page itself asked for "light dark" (the OS preference here is light).
    assert.equal(
      await artifact.evaluate(() => getComputedStyle(document.documentElement).colorScheme),
      "dark",
    );
    assert.equal(
      await artifact.evaluate(() => getComputedStyle(document.getElementById("ink")).color),
      "rgb(4, 5, 6)",
    );
    assert.equal(
      await artifact.evaluate(() => getComputedStyle(document.body).backgroundColor),
      "rgba(0, 0, 0, 0)",
    );
    assert.equal(
      await wrapper.evaluate(() => getComputedStyle(document.documentElement).colorScheme),
      "dark",
    );

    // A drag selects nothing until the chat turns comment mode on.
    const box = await page.locator("#embed").boundingBox();
    const drag = async () => {
      await page.mouse.move(box.x + 40, box.y + 40);
      await page.mouse.down();
      await page.mouse.move(box.x + 240, box.y + 200, { steps: 6 });
      await page.mouse.up();
      await page.waitForTimeout(200);
    };
    const selections = () =>
      page.evaluate(() =>
        window.received.filter((m) => m.type === "rcp-artifact-selection" && m.selection),
      );
    await drag();
    assert.equal((await selections()).length, 0);
    await page.evaluate(() =>
      document
        .getElementById("embed")
        .contentWindow.postMessage(
          { type: "rcp-inline-comment-mode", version: 1, enabled: true },
          location.origin,
        ),
    );
    await page.waitForTimeout(200);
    await drag();
    const [selection] = await selections();
    assert.equal(selection?.selection?.kind, "box");
    assert.ok(selection.description.length > 0);
    await artifact.locator("#ink").click();
    await page.waitForFunction(() =>
      window.received.some(
        (m) => m.type === "rcp-artifact-selection" && m.selection?.kind === "element",
      ),
    );
    const picked = (await selections()).find((m) => m.selection.kind === "element");
    assert.equal(picked.selection.text, "ink");
    assert.ok(picked.selection.path.length > 0);
    // Clearing a comment drops the page's text selection too; a drag over text still
    // highlighted would move that text instead of selecting.
    await artifact.evaluate(() => getSelection().selectAllChildren(document.getElementById("ink")));
    await page.evaluate(() =>
      document
        .getElementById("embed")
        .contentWindow.postMessage(
          { type: "rcp-inline-selection-clear", version: 1 },
          location.origin,
        ),
    );
    await artifact.waitForFunction(() => getSelection().toString() === "", null, { timeout: 3000 });
    // So do the page's own dismissals: Escape and a plain click on blank space.
    const selectInk = () =>
      artifact.evaluate(() => getSelection().selectAllChildren(document.getElementById("ink")));
    await selectInk();
    await artifact.locator("body").press("Escape");
    await artifact.waitForFunction(() => getSelection().toString() === "", null, { timeout: 3000 });
    await selectInk();
    await page.mouse.click(box.x + 300, box.y + 100);
    await artifact.waitForFunction(() => getSelection().toString() === "", null, { timeout: 3000 });
    await page.evaluate(() =>
      document
        .getElementById("embed")
        .contentWindow.postMessage(
          { type: "rcp-inline-comment-mode", version: 1, enabled: false },
          location.origin,
        ),
    );
    await page.waitForTimeout(200);
    const offered = (await selections()).length;
    await drag();
    assert.equal((await selections()).length, offered);
  } finally {
    await browser.close();
  }
});

const errorPages = JSON.parse(
  execFileSync(
    "uv",
    [
      "run",
      "python",
      "-c",
      `
import json
from rcp.artifact_comments import comment_panel
from rcp.artifact_views import artifact_content, artifact_viewer_document
from rcp.artifacts import AgentArtifactDescriptor, FrameAddon
from rcp.limits import ARTIFACT_ERROR_MAX_CHARS
d = AgentArtifactDescriptor(artifact_id="a"*24, name="page.html", media_type="text/html", size_bytes=1)
result = {"limit": ARTIFACT_ERROR_MAX_CHARS}
for mode in ("panel", "inline"):
    result[mode], result[mode+"Csp"] = artifact_viewer_document(d, content_url="/content", state="temporary", presentation=mode, selectable=True, panel=comment_panel({"projectId":"p", "artifactId":d.artifact_id, "mediaType":"text/html"}))
for name, script in {"sync":"throw new Error('broken <img src=x>')", "quiet":"", "reject":"Promise.reject('rejected')", "long":"throw new Error('x'.repeat(10000))"}.items():
    addon = FrameAddon(frame_script="send({kind:'rcp-artifact-error',message:'extra-key',count:1,extra:1});", wrapper_script="") if name == "quiet" else None
    result[name], _, result[name+"Csp"] = artifact_content("page.html", "text/html", ("<!doctype html><p id=drawn>drawn</p><script>"+script+"</script>").encode(), frame_addon=addon)
print(json.dumps(result))`,
    ],
    { cwd: new URL("../..", import.meta.url), encoding: "utf8", maxBuffer: 16 * 1024 * 1024 },
  )
    .trim()
    .split("\n")
    .pop(),
);

async function errorPage(t, mode, content) {
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage();
  const posts = [];
  await page.route("http://rcp.test/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() === "POST") posts.push(path);
    if (path.endsWith("/state")) return route.fulfill({ json: { can_comment: true } });
    if (path.endsWith("/comment-threads")) return route.fulfill({ json: { threads: [] } });
    if (path.endsWith("/members")) return route.fulfill({ json: [] });
    const body =
      path === "/app"
        ? `<iframe id=embed src=/shell style="width:1000px;height:600px"></iframe><a download href=/download></a><script>window.received=[];addEventListener('message',e=>received.push(e.data))</script>`
        : path === "/shell"
          ? errorPages[mode]
          : errorPages[content];
    const policy =
      path === "/shell"
        ? errorPages[mode + "Csp"]
        : path === "/app"
          ? null
          : errorPages[content + "Csp"];
    return route.fulfill({
      contentType: "text/html",
      body,
      headers: policy ? { "Content-Security-Policy": policy } : {},
    });
  });
  await page.goto("http://rcp.test/app");
  const shell = page.frame({ url: "http://rcp.test/shell" });
  const wrapper = shell.childFrames()[0],
    artifact = wrapper.childFrames()[0];
  return { page, shell, wrapper, artifact, posts };
}

test("script errors preserve the drawing and actions and prefill only a human comment", async (t) => {
  const { page, shell, artifact, posts } = await errorPage(t, "panel", "sync");
  await shell.locator('#pageError[data-count="1"]').waitFor();
  assert.ok(
    (await shell.locator("#pageErrorMessage").textContent()).endsWith("broken <img src=x>"),
  );
  assert.equal(await shell.locator("#pageError img").count(), 0);
  assert.equal(await artifact.locator("#drawn").count(), 1);
  assert.equal(await page.locator("a[download]").count(), 1);
  await shell.getByRole("button", { name: "Comment", exact: true }).waitFor();
  await shell.locator("#askFix").click();
  const draft = shell.getByRole("textbox", { name: "Comment" });
  assert.ok((await draft.inputValue()).endsWith("broken <img src=x>"));
  assert.deepEqual(posts, []);
});

test("rejections count and a flood coalesces into bounded updates", async (t) => {
  const { page, artifact } = await errorPage(t, "inline", "reject");
  await page.waitForFunction(() => received.some((v) => v.kind === "rcp-artifact-error"));
  await artifact.evaluate(() => {
    for (let i = 0; i < 100; i++)
      dispatchEvent(new ErrorEvent("error", { error: new Error("flood") }));
  });
  await page.waitForFunction(() => received.some((v) => v.count === 101));
  const errors = await page.evaluate(() => received.filter((v) => v.kind === "rcp-artifact-error"));
  assert.equal(errors[0].count, 1);
  assert.equal(errors.at(-1).count, 101);
  assert.ok(errors.length <= 3);
  assert.equal(errors[0].message, "rejected");
});

test("direct page forgeries and extra keys never reach the caption", async (t) => {
  const { page, wrapper, artifact } = await errorPage(t, "inline", "quiet");
  await artifact.evaluate(() => {
    parent.postMessage({ kind: "rcp-artifact-error", message: "forged", count: 1 }, "*");
    parent.parent.postMessage({ kind: "rcp-artifact-error", message: "forged", count: 1 }, "*");
  });
  await wrapper.evaluate(() => {
    const channel = new URL(location.href).searchParams.get("error_channel");
    parent.postMessage(
      { kind: "rcp-artifact-error", message: "forged", count: 1, channel, extra: 1 },
      "*",
    );
    parent.postMessage(
      { kind: "rcp-artifact-error", message: "stale", count: 1, channel: "old" },
      "*",
    );
    parent.postMessage({ marker: true }, "*");
  });
  // A following legitimate summary acts as the message-queue fence.
  await artifact.evaluate(() =>
    dispatchEvent(new ErrorEvent("error", { error: new Error("real") })),
  );
  await page.waitForFunction(() => received.some((v) => v.kind === "rcp-artifact-error"));
  assert.deepEqual(
    await page.evaluate(() =>
      received.filter((v) => v.kind === "rcp-artifact-error").map((v) => v.message),
    ),
    ["real"],
  );
});

test("error strings are truncated at the server bound without serializing objects", async (t) => {
  const { page, artifact } = await errorPage(t, "inline", "long");
  await page.waitForFunction(() => received.some((v) => v.kind === "rcp-artifact-error"));
  assert.equal(
    await page.evaluate(() => received.find((v) => v.kind === "rcp-artifact-error").message.length),
    errorPages.limit,
  );
  await artifact.evaluate(() => {
    Promise.reject({
      toString() {
        window.serialized = true;
        return "secret";
      },
    });
  });
  await page.waitForFunction(() => received.some((v) => v.count === 2));
  assert.equal(await artifact.evaluate(() => window.serialized), undefined);
  assert.equal(
    await page.evaluate(() => typeof received.find((v) => v.count === 2).message),
    "string",
  );
});

test("a content reload clears the old notice and rejects the previous generation", async (t) => {
  const { page, shell, wrapper } = await errorPage(t, "inline", "sync");
  await page.waitForFunction(() => received.some((v) => v.kind === "rcp-artifact-error"));
  await page.route("http://rcp.test/content?**", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: errorPages.quiet,
      headers: { "Content-Security-Policy": errorPages.quietCsp },
    }),
  );
  const previous = new URL(wrapper.url()).searchParams.get("error_channel");
  await page.evaluate(() => {
    received.length = 0;
    document.documentElement.dataset.theme = "classic";
  });
  await page.waitForFunction(() => received.some((v) => v.kind === "rcp-artifact-error-clear"));
  await shell.waitForFunction(
    (old) =>
      new URL(document.getElementById("preview").src).searchParams.get("error_channel") !== old,
    previous,
  );
  await shell
    .childFrames()[0]
    .evaluate(
      (channel) =>
        parent.postMessage(
          { kind: "rcp-artifact-error", message: "stale", count: 1, channel },
          "*",
        ),
      previous,
    );
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 50)));
  assert.equal(
    await page.evaluate(() => received.filter((v) => v.kind === "rcp-artifact-error").length),
    0,
  );
});

test("an inline SVG without its own width or height fills its frame", async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.route("http://rcp.test/viewer", (route) =>
      route.fulfill({
        contentType: "text/html",
        body: rendered.svgShell,
        headers: { "Content-Security-Policy": rendered.svgCsp },
      }),
    );
    await page.route("http://rcp.test/plot.svg", (route) =>
      route.fulfill({
        contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 330"><rect width="640" height="330"/></svg>',
      }),
    );
    await page.setViewportSize({ width: 390, height: 480 });
    await page.goto("http://rcp.test/viewer");
    await page.locator("#previewImage").evaluate((image) => image.decode());
    const box = await page.locator("#previewImage").boundingBox();
    assert.equal(Math.round(box.width), 390);
    assert.equal(Math.round(box.height), Math.round((390 * 330) / 640));
  } finally {
    await browser.close();
  }
});
