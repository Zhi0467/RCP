import assert from "node:assert/strict";
import test from "node:test";
import {
  codeTargetId,
  codeTargetPlace,
  placeInCode,
  sharedCodeUrl,
} from "../src/code/codePlaces.ts";
import { readsRendered } from "../src/core/repositoryFileLinks.ts";

const repositories = [
  { alias: "app", root: "/work/app", worktree: true },
  { alias: "lib", root: "/work/app-lib/", worktree: false },
];

test("a linked file opens in the chat's own folder and keeps its line", () => {
  assert.deepEqual(placeInCode({ path: "/work/app/src/a.py", line: 7 }, repositories), {
    alias: "app",
    path: "src/a.py",
    line: 7,
  });
  assert.deepEqual(placeInCode({ path: "/work/app-lib/b.py" }, repositories), {
    alias: "lib",
    path: "b.py",
  });
});

test("images and Markdown keep their preview, which can't read a chat's worktree", () => {
  assert.equal(readsRendered("/work/app-lib/plot.PNG"), true);
  assert.equal(placeInCode({ path: "/work/app-lib/plot.PNG" }, repositories), null);
  assert.equal(placeInCode({ path: "/work/app-lib/README.md" }, repositories), null);
  assert.deepEqual(placeInCode({ path: "/work/app/README.md", line: 3 }, repositories), {
    alias: "app",
    path: "README.md",
    line: 3,
  });
  assert.equal(sharedCodeUrl("a/b"), "/api/projects/a%2Fb/repositories/code");
});

test("folders and files elsewhere have no place", () => {
  for (const path of ["/work/app/", "/work/other/a.py", "/work/apple/a.py"])
    assert.equal(placeInCode({ path }, repositories), null, path);
  const nested = [...repositories, { alias: "sub", root: "/work/app/sub", worktree: false }];
  assert.equal(placeInCode({ path: "/work/app/sub/a.py" }, nested), null);
});

test("a code comment's target names its chat, repository and file", () => {
  const id = codeTargetId("chat", { alias: "app", path: "a:b.py" });
  assert.deepEqual(codeTargetPlace(id, "chat"), { alias: "app", path: "a:b.py" });
  assert.equal(codeTargetPlace(id, "other"), null);
});
