import assert from "node:assert/strict";
import test from "node:test";

test("빠르게 거친 탭은 건너뛰고 마지막 탭은 후속 이벤트 없이 자동 연결한다", async t => {
  // 서비스 워커에 실제 확장 이벤트를 전달하고 타이머만 직접 진행한다.
  const event = () => ({addListener(listener) { this.fire = listener; }});
  const activated = event();
  const installed = event(), messages = event();
  let current = {id: 1, status: "complete", url: "https://example.test/first", title: "처음"};
  const settings = {autoSites: ["https://example.test"], port: 8765, token: "test"};
  const writes = [];
  const openedTabs = [];
  globalThis.chrome = {
    runtime: {id: "test", getURL: path => "chrome-extension://test/" + path,
      onInstalled: installed, onMessage: messages},
    tabs: {onActivated: activated, onUpdated: event(), query: async () => [current],
      create: async tab => openedTabs.push(tab)},
    windows: {onFocusChanged: event(), getLastFocused: async () => ({id: 1, focused: true})},
    storage: {onChanged: event(), local: {get: async () => settings, set: async v => Object.assign(settings, v)},
      session: {set: async () => {}}},
    permissions: {contains: async () => true, onAdded: event(), onRemoved: event()},
  };
  t.after(() => { delete globalThis.chrome; });
  const timers = new Set();
  t.mock.method(globalThis, "setTimeout", (callback, delay) => {
    assert.equal(delay, 2000);
    timers.add(callback);
    return callback;
  });
  t.mock.method(globalThis, "clearTimeout", callback => timers.delete(callback));
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (options.body) writes.push(JSON.parse(options.body));
    const data = url.endsWith("/activity/current") ? {
      collection_status: "collecting", record_id: "3", window: {process_name: "chrome.exe"},
    } : {id: 1, activity_record_id: "3"};
    return {ok: true, json: async () => ({ok: true, error: null, data})};
  });
  await import("../../src/browser/extension/worker.mjs");
  activated.fire();
  current = {...current, id: 2, url: "https://example.test/second", title: "두 번째"};
  activated.fire();
  assert.equal(timers.size, 1);
  assert.deepEqual(writes, []);
  await [...timers][0]();
  assert.deepEqual(writes.map(source => source.url), [current.url]);
  await installed.fire({reason: "update"});
  assert.deepEqual(openedTabs, []);
  settings.token = "";
  await installed.fire({reason: "update"});
  await installed.fire({reason: "install"});
  assert.deepEqual(openedTabs, [{url: "chrome-extension://test/popup.html?setup"}]);
});

test("사용자가 팝업에서 선택한 원래 창·탭의 URL과 본문을 워커에서 끝까지 등록한다", async t => {
  const event = () => ({addListener(listener) { this.fire = listener; }});
  const messages = event();
  const popup = "chrome-extension://fixture/popup.html";
  const tab = {id: 3, windowId: 2, status: "complete", url: "https://page.test/guide", title: "테스트"};
  let foreground = true;
  const posts = [];
  globalThis.chrome = {
    runtime: {id: "fixture", getURL: () => popup, onInstalled: event(), onMessage: messages},
    tabs: {onActivated: event(), onUpdated: event(), query: async () => [tab]},
    windows: {onFocusChanged: event(), getLastFocused: async () => ({id: 2, focused: foreground})},
    permissions: {onAdded: event(), onRemoved: event()},
    storage: {onChanged: event(), local: {get: async () => ({port: 8765, token: "known"})}},
    scripting: {executeScript: async () => [{result: {url: tab.url, text: "허용된 본문", truncated: false}}]},
  };
  t.after(() => { delete globalThis.chrome; });
  t.mock.method(globalThis, "setTimeout", (resume, delay) => { assert.equal(delay, 2000); queueMicrotask(resume); });
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    const data = url.endsWith("/activity/current")
      ? {collection_status: "collecting", record_id: "4", window: {process_name: "chrome.exe"}}
      : {id: 8, activity_record_id: 4};
    if (opts.body) posts.push(JSON.parse(opts.body));
    return {ok: true, json: async () => ({ok: true, error: null, data})};
  });
  await import("../../src/browser/extension/worker.mjs?manual");
  const message = {type: "capture-active", body: true, tabId: tab.id, windowId: tab.windowId, url: tab.url};
  const sender = {id: "fixture", url: popup};
  assert.equal(messages.fire(message, {id: "other", url: popup}, () => assert.fail()), undefined);
  const submit = () => new Promise(resolve => assert.equal(messages.fire(message, sender, resolve), true));
  const {result} = await submit();
  assert.equal(result.hasText, true);
  assert.equal(result.recordId, "4");
  assert.equal(posts[0].record_id, "4");
  assert.equal(posts[1].browser_source_id, 8);
  foreground = false;
  assert.ok((await submit()).error);
  assert.equal(posts.length, 2);
});
