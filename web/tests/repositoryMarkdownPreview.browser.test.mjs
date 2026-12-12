import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import test from "node:test";
import { ago, message, mockApi, transcript, withFixture } from "./fixtures/agentThreadsApi.mjs";

const paragraphs = (count) => Array.from({ length: count }, (_, index) => `Paragraph ${index}.\n`);
const source = [
  "# Steering study\n",
  ...paragraphs(18),
  "### Results\n",
  "**Bold finding** and [guide](../../AGENTS.md).\n",
  ...paragraphs(40),
].join("\n");
const citedLine = source.split("\n").indexOf("### Results") + 1;

function renderedPreview() {
  return JSON.parse(
    execFileSync(
      "uv",
      [
        "run",
        "--no-sync",
        "python",
        "-c",
        `
import json
from rcp.repository_preview import RepositorySource, repository_source_document
source = RepositorySource(repository_alias='repo', relative_path='docs/study.md', text=${JSON.stringify(source)})
body, csp = repository_source_document(source, line=${citedLine})
print(json.dumps({'body': body.decode(), 'csp': csp}))
`,
      ],
      {
        cwd: new URL("../..", import.meta.url),
        encoding: "utf8",
        maxBuffer: 32 * 1024 * 1024,
        env: { ...process.env, PYTHONPATH: "src" },
      },
    ).trim(),
  );
}

test("a reply's link to a Markdown repository file line opens the viewer on rendered Markdown at that block", async () => {
  const rendered = renderedPreview();
  const reply = `The results are in [study.md](/repo/sa/docs/study.md:${citedLine}).`;
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({
          json: transcript("moss", [
            message("q", "user", "Where are the results?", "op-ref", { timestamp: ago(2) }),
            message("a", "assistant", reply, "op-ref", { timestamp: ago(1) }),
          ]),
        }),
      );
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      const previews = [];
      await page.route("**/api/projects/p1/repositories/files/preview?*", (route) => {
        previews.push(new URL(route.request().url()).searchParams);
        return route.fulfill({
          contentType: "text/html",
          body: rendered.body,
          headers: { "Content-Security-Policy": rendered.csp },
        });
      });
      await page.goto(`${base}?view=project`);
      const thread = page.getByRole("region", { name: "Moss" });
      await thread.getByRole("link", { name: "study.md" }).click();
      const viewer = page.locator(".artifact-viewer iframe");
      await viewer.waitFor();
      assert.deepEqual(
        previews.map((query) => [query.get("path"), query.get("line")]),
        [["/repo/sa/docs/study.md", String(citedLine)]],
      );
      const frame = await (await viewer.elementHandle()).contentFrame();
      const heading = frame.locator("h3");
      await heading.waitFor({ timeout: 3000 });
      assert.equal(await frame.locator("h1").count(), 1);
      assert.equal(await frame.locator("strong").innerText(), "Bold finding");
      assert.equal(await frame.locator(".line").count(), 0);
      const text = await frame.locator("main").innerText();
      assert.doesNotMatch(text, /\*\*|^#+ |\]\(/m);
      assert.match(text, /AGENTS\.md/);
      assert.equal(
        await heading.evaluate((element) => element.classList.contains("selected")),
        true,
      );
      const box = await heading.evaluate((element) => {
        const rect = element.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom, height: innerHeight };
      });
      assert.ok(box.top >= 0 && box.bottom <= box.height, JSON.stringify(box));
      assert.ok(await frame.evaluate(() => scrollY > 0));
      assert.ok(await frame.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert.equal(await frame.locator("a,img,form,iframe,object").count(), 0);
      if (process.env.RCP_AGENT_SHOTS)
        await page.screenshot({
          path: `${process.env.RCP_AGENT_SHOTS}/repository-markdown-${width}.png`,
        });
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});
