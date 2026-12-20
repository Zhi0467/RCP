import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { test } from "node:test";
import { chromium } from "playwright";
import { createPaperViteServer } from "./paperTestServer.mjs";

const repository = new URL("../..", import.meta.url).pathname;

/** The backend's own pinned install, so the compile proves the shipped asset set. */
function installTypst() {
  return execFileSync(
    "uv",
    [
      "run",
      "--quiet",
      "python",
      "-c",
      `import asyncio, sys
from pathlib import Path
from rcp.paper.engines import EngineStore
store = EngineStore(Path(sys.argv[1]))
if not asyncio.run(store.ensure("typst")):
    sys.exit(store.error("typst"))
print(store.asset("all-in-one-lite.bundle.js").parent)`,
      join(tmpdir(), "rcp-test-paper-engines"),
    ],
    { cwd: repository, encoding: "utf8" },
  ).trim();
}

test("the pinned Typst compiler renders target()-aware and ordinary documents", async (t) => {
  const assets = installTypst();
  const { server, close } = await createPaperViteServer([
    {
      name: "typst-compile-test",
      resolveId(id) {
        if (id === "/typst-compile-test.ts") return id;
      },
      load(id) {
        if (id !== "/typst-compile-test.ts") return;
        return `import { TypstCompiler, CompileError } from '/src/paper/typstPreview.ts';
          const compiler = new TypstCompiler();
          window.compile = async (text) => {
            try {
              const pdf = await compiler.compile(
                [{ path: 'main.typ', bytes: new TextEncoder().encode(text) }],
                'main.typ',
                new AbortController().signal,
              );
              return { head: new TextDecoder().decode(pdf.slice(0, 5)) };
            } catch (error) {
              return { compileError: error instanceof CompileError, message: error.message };
            }
          };`;
      },
    },
  ]);
  t.after(close);
  const browser = await chromium.launch({ headless: true });
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.route("**/api/paper-assets/typst/*", async (route) => {
    const name = basename(new URL(route.request().url()).pathname);
    route.fulfill({
      body: await readFile(join(assets, name)),
      contentType: name.endsWith(".wasm")
        ? "application/wasm"
        : name.endsWith(".js")
          ? "text/javascript"
          : "font/otf",
    });
  });
  await page.route("**/typst-compile-test.html", async (route) =>
    route.fulfill({
      contentType: "text/html",
      body: await server.transformIndexHtml(
        "/typst-compile-test.html",
        '<!doctype html><html><body><script type="module" src="/typst-compile-test.ts"></script></body></html>',
      ),
    }),
  );
  await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/typst-compile-test.html`);
  await page.waitForFunction(() => typeof window.compile === "function");
  const compile = (text) => page.evaluate((source) => window.compile(source), text);

  assert.deepEqual(
    await compile(
      '#context if target() == "html" { html.elem("p")[Web] } else [Print]\n= Results\nText.',
    ),
    { head: "%PDF-" },
  );
  assert.deepEqual(await compile("= Introduction\n$ x^2 $ and `code`."), { head: "%PDF-" });
  const broken = await compile("#undefined-name");
  assert.equal(broken.compileError, true);
  assert.match(broken.message, /^main\.typ:1: /);
});
