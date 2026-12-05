import assert from "node:assert/strict";
import test from "node:test";

import {
  CHAT_LIST_MAX_WIDTH,
  CHAT_LIST_MIN_WIDTH,
  CHAT_LIST_MIN_WIDTH_COMPACT,
  CHAT_SCROLL_MEMORY_LIMIT,
  chatListWidthBounds,
  chatScrollRestore,
  isChatListToggleShortcut,
  parseSavedChatScrolls,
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
  const line = { lineId: "message:a", offset: -40 };
  assert.deepEqual(savedChatScroll({ ...view, top: 1170 }, 48, line), {
    atBottom: true,
    lineId: "message:a",
    offset: -40,
    top: 1170,
  });
  assert.deepEqual(savedChatScroll({ ...view, top: 600 }, 48, null), {
    atBottom: false,
    lineId: null,
    offset: 0,
    top: 600,
  });
});

test("a chat reopens at its bottom unless the reader left it above, and a turn link wins", () => {
  const bottom = { stick: true, place: null };
  const above = { atBottom: false, lineId: "message:a", offset: -40, top: 600 };
  assert.deepEqual(chatScrollRestore(undefined, false), bottom);
  assert.deepEqual(chatScrollRestore({ ...above, atBottom: true }, false), bottom);
  assert.deepEqual(chatScrollRestore(above, false), { stick: false, place: above });
  assert.deepEqual(chatScrollRestore(above, true), { stick: false, place: null });
  assert.deepEqual(chatScrollRestore(undefined, true), { stick: false, place: null });
});

test("stored chat places keep the newest well-formed entries", () => {
  const place = { atBottom: false, lineId: "message:a", offset: 0, top: 10 };
  assert.deepEqual(parseSavedChatScrolls(null), []);
  assert.deepEqual(parseSavedChatScrolls("not json"), []);
  assert.deepEqual(parseSavedChatScrolls(JSON.stringify({ a: place })), []);
  assert.deepEqual(
    parseSavedChatScrolls(
      JSON.stringify([
        ["a", place],
        ["b", { top: 1 }],
        [3, place],
      ]),
    ),
    [["a", place]],
  );
  const many = Array.from({ length: CHAT_SCROLL_MEMORY_LIMIT + 5 }, (_, index) => [
    `chat-${index}`,
    place,
  ]);
  const kept = parseSavedChatScrolls(JSON.stringify(many));
  assert.equal(kept.length, CHAT_SCROLL_MEMORY_LIMIT);
  assert.equal(kept[0][0], "chat-5");
});
