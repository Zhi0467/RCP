import assert from "node:assert/strict";
import test from "node:test";

import {
  CHAT_LIST_MAX_WIDTH,
  CHAT_LIST_MIN_WIDTH,
  CHAT_LIST_MIN_WIDTH_COMPACT,
  chatListWidthBounds,
  chatScrollRestore,
  isChatListToggleShortcut,
  savedChatScroll,
} from "../src/chat/chatLayout.ts";

test("chat list width keeps a full chat surface at desktop sizes", () => {
  assert.deepEqual(chatListWidthBounds(1200), {
    minimum: CHAT_LIST_MIN_WIDTH,
    maximum: CHAT_LIST_MAX_WIDTH,
  });
  assert.deepEqual(chatListWidthBounds(780), {
    minimum: CHAT_LIST_MIN_WIDTH,
    maximum: 420,
  });
});

test("chat list width uses a compact minimum on narrow screens", () => {
  assert.deepEqual(chatListWidthBounds(390), {
    minimum: CHAT_LIST_MIN_WIDTH_COMPACT,
    maximum: CHAT_LIST_MIN_WIDTH_COMPACT,
  });
});

test("command B toggles the chat list exactly once", () => {
  const key = (value, extra = {}) => ({
    key: value,
    metaKey: true,
    altKey: false,
    ctrlKey: false,
    shiftKey: false,
    repeat: false,
    ...extra,
  });
  assert.equal(isChatListToggleShortcut(key("b")), true);
  assert.equal(isChatListToggleShortcut(key("B")), true);
  assert.equal(isChatListToggleShortcut(key("b", { repeat: true })), false);
  assert.equal(isChatListToggleShortcut(key("b", { metaKey: false, ctrlKey: true })), false);
  assert.equal(isChatListToggleShortcut(key("b", { shiftKey: true })), false);
});

test("a chat saves the bottom by distance alone, even after the reader nudged it up", () => {
  const view = { scrollHeight: 2000, clientHeight: 800 };
  assert.deepEqual(savedChatScroll({ ...view, top: 1170 }, 48), { atBottom: true, top: 1170 });
  assert.deepEqual(savedChatScroll({ ...view, top: 600 }, 48), { atBottom: false, top: 600 });
});

test("a chat reopens at its bottom unless the reader left it above, and a turn link wins", () => {
  const bottom = { stick: true, top: null };
  assert.deepEqual(chatScrollRestore(undefined, false), bottom);
  assert.deepEqual(chatScrollRestore({ atBottom: true, top: 1200 }, false), bottom);
  assert.deepEqual(chatScrollRestore({ atBottom: false, top: 600 }, false), {
    stick: false,
    top: 600,
  });
  assert.deepEqual(chatScrollRestore({ atBottom: false, top: 600 }, true), {
    stick: false,
    top: null,
  });
  assert.deepEqual(chatScrollRestore(undefined, true), { stick: false, top: null });
});
