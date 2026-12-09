import assert from "node:assert/strict";
import test from "node:test";

test("빠르게 거친 탭은 건너뛰고 마지막 탭은 후속 이벤트 없이 자동 연결한다", async t => {
  // 서비스 워커에 실제 확장 이벤트를 전달하고 타이머만 직접 진행한다.
  const event = () => ({addListener(listener) { this.fire = listener; }});
  const activated = event();
  let current = {id: 1, status: "complete", url: "https://example.test/first", title: "처음"};
  const settings = {autoSites: ["https://example.test"], port: 8765, token: "test"};
  const writes = [];
  globalThis.chrome = {
    tabs: {onActivated: activated, onUpdated: event(), query: async () => [current]},
    windows: {onFocusChanged: event(), getLastFocused: async () => ({id: 1, focused: true})},
    storage: {onChanged: event(), local: {get: async () => settings}, session: {set: async () => {}}},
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
});
