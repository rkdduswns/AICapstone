import assert from "node:assert/strict";
import test from "node:test";

async function workerFixture(t) {
  const event = () => ({addListener(listener) { this.fire = listener; }});
  const active = event(), updates = event(), focus = event(), installed = event(), startup = event(), alarms = event(), changes = event();
  const tab = {id: 1, windowId: 1, active: true, status: "complete", url: "https://example.test/first", title: "페이지"};
  const state = {recordId: "3", process: "chrome.exe", focused: true, body: "로딩 중", reads: 0, requests: 0, pendingTabs: []};
  const settings = {autoSites: ["https://example.test"], bodySites: [], port: 8765, token: "test"};
  const writes = [], visits = [], openedTabs = [], activatedTabs = [], scheduled = new Map();
  globalThis.chrome = {
    runtime: {id: "test", getURL: path => "chrome-extension://test/" + path,
      onInstalled: installed, onMessage: event(), onStartup: startup},
    alarms: {onAlarm: alarms, get: async name => scheduled.get(name), clear: async name => scheduled.delete(name),
      create: async (name, value) => scheduled.set(name, value)},
    tabs: {onActivated: active, onUpdated: updates, query: async query => query.url ? state.pendingTabs : [{...tab}],
      get: async id => state.pendingTabs.find(tab => tab.id === id),
      update: async (id, options) => activatedTabs.push({id, ...options}), create: async tab => openedTabs.push(tab)},
    windows: {onFocusChanged: focus, WINDOW_ID_NONE: -1,
      getLastFocused: async () => ({id: state.windowId ?? 1, focused: state.focused})},
    storage: {onChanged: changes, local: {get: async () => settings, set: async v => Object.assign(settings, v),
      setAccessLevel: async value => assert.deepEqual(value, {accessLevel: "TRUSTED_CONTEXTS"})},
      session: {set: async () => {}}},
    permissions: {contains: async permission => !permission.permissions, onAdded: event(), onRemoved: event()},
    scripting: {executeScript: async () => {
      state.reads++;
      return [{result: {url: tab.url, text: state.body, truncated: false}}];
    }},
  };
  t.after(() => { delete globalThis.chrome; });
  let clock = 1000;
  t.mock.method(Date, "now", () => clock);
  const timers = new Map();
  t.mock.method(globalThis, "setTimeout", (callback, delay) => {
    timers.set(callback, delay);
    return callback;
  });
  t.mock.method(globalThis, "clearTimeout", callback => timers.delete(callback));
  const tick = async delay => {
    assert.equal(timers.size, 1);
    const [[callback, due]] = timers;
    assert.equal(due, delay);
    timers.delete(callback);
    clock += due;
    await callback();
  };
  /** 전경 작업은 초 단위로, 읽을 수 있는 본문은 별도 주기로 확인한다. */
  const poll = async count => {
    for (let i = 0; i < count; i++) await tick(1000);
  };
  t.mock.method(globalThis, "fetch", async (url, options) => {
    state.requests++;
    if (url.endsWith("/browser/visit")) {
      visits.push(JSON.parse(options.body));
      if (state.visitResponse) return state.visitResponse();
      return {ok: false, status: 404};
    }
    if (options.body) writes.push(JSON.parse(options.body));
    const data = url.endsWith("/activity/current") ? {
      collection_status: "collecting", record_id: state.recordId, window: {process_name: state.process},
    } : {id: Number(state.recordId), activity_record_id: state.recordId};
    return {ok: true, json: async () => ({ok: true, error: null, data})};
  });
  await import("../../src/browser/extension/worker.mjs?" + encodeURIComponent(t.name));
  return {active, updates, focus, installed, startup, alarms, changes, tab, state, settings, writes, visits,
    openedTabs, activatedTabs, scheduled, timers, tick, poll};
}

test("거쳐간 탭과 로딩 중 주소는 건너뛰고, 완료한 주소가 2초 유지되어야 연결한다", async t => {
  const f = await workerFixture(t);
  await f.active.fire({windowId: 1, tabId: 1});
  Object.assign(f.tab, {id: 2, url: "https://example.test/intermediate", status: "loading"});
  await f.active.fire({windowId: 1, tabId: 2});
  await f.updates.fire(f.tab.id, {status: "loading"}, f.tab);
  assert.equal(f.timers.size, 0);
  assert.deepEqual(f.visits, [{browser: "chrome"}]);
  assert.equal(f.writes.length, 0);
  assert.equal(f.state.reads, 0);
  Object.assign(f.tab, {url: "https://example.test/articleView.html?idxno=123456", status: "complete"});
  await f.updates.fire(f.tab.id, {status: "complete"}, f.tab);
  await f.tick(2000);
  assert.deepEqual(f.writes.map(source => source.url), [f.tab.url]);
  await f.updates.fire(99, {status: "loading"}, {...f.tab, windowId: 99});
  await f.poll(1);
  assert.equal(f.writes.length, 1);
  f.tab.url = "https://example.test/articleView.html?idxno=123457"; // SPA에서 탭 이벤트가 누락된 경우
  await f.poll(1);
  assert.equal(f.writes.length, 1);
  await f.tick(2000);
  assert.equal(f.writes[1].url, f.tab.url);
});

test("복귀 이벤트 직후 이전 창이 조회돼도 실제 전경 창이 확인된 뒤 새 작업에 URL·본문을 연결한다", async t => {
  const f = await workerFixture(t);
  f.settings.bodySites = [...f.settings.autoSites];
  await f.focus.fire(1);
  await f.tick(2000);
  await f.focus.fire(-1);
  f.state.recordId = "4";
  f.state.focused = false;
  await f.focus.fire(1);
  f.state.focused = true;
  f.state.windowId = f.tab.windowId = 2;
  await f.tick(150);
  assert.equal(f.writes.length, 2);
  f.state.windowId = f.tab.windowId = 1;
  await f.tick(150);
  const [dwell] = f.timers.keys();
  await f.updates.fire(1, {status: "complete"}, f.tab);
  await f.active.fire({windowId: 1, tabId: 1});
  assert.ok(f.timers.has(dwell));
  await f.tick(2000);
  assert.deepEqual(f.writes.slice(-2), [
    {browser: "chrome", url: f.tab.url, page_title: f.tab.title, record_id: "4"},
    {browser_source_id: 4, content_text: f.state.body, truncated: false},
  ]);
});

test("방문 시작에는 브라우저 종류만 보내고 각 방문 확인값은 2초 뒤 첫 URL에만 붙인다", async t => {
  const f = await workerFixture(t);
  f.settings.bodySites = [...f.settings.autoSites];
  f.state.visitResponse = () => {
    const visit_id = String(f.visits.length).repeat(32);
    return {ok: true, json: async () => ({ok: true, error: null, data: {visit_id}})};
  };
  await f.focus.fire(1);
  assert.deepEqual(f.visits, [{browser: "chrome"}]);
  assert.deepEqual(f.writes, []);
  assert.equal(f.state.reads, 0);
  await f.tick(2000);
  assert.equal(f.writes[0].visit_id, "1".repeat(32));
  assert.ok(!("visit_id" in f.writes[1]));
  f.state.recordId = "4";
  await f.poll(1);
  assert.equal(f.writes[2].record_id, "4");
  assert.ok(!("visit_id" in f.writes[2]));
  assert.equal(f.visits.length, 1);
  await f.focus.fire(-1);
  f.state.recordId = "5";
  await f.focus.fire(1);
  await f.tick(2000);
  assert.equal(f.writes[4].visit_id, "2".repeat(32));
  assert.equal(f.writes[4].record_id, "5");
});

test("지연된 방문 응답이 새 탭으로 넘어가지 않고 새 작업 확인도 지연시키지 않는다", async t => {
  const f = await workerFixture(t);
  let resolveVisit;
  f.state.visitResponse = () => new Promise(resolve => { resolveVisit = resolve; });
  await f.focus.fire(1);
  f.tab.id = 2;
  f.tab.url = "https://example.test/next";
  f.state.visitResponse = () => new Promise(() => {});
  await f.active.fire({windowId: 1, tabId: 2});
  resolveVisit({ok: true, json: async () => ({ok: true, error: null, data: {visit_id: "b".repeat(32)}})});
  await f.tick(2000);
  assert.deepEqual(f.writes, [{browser: "chrome", url: f.tab.url, page_title: f.tab.title, record_id: "3"}]);
});

test("활성 탭 조회가 한 박자 늦어도 다른 탭의 데이터를 보내지 않고, 전경을 잃으면 재시도를 취소한다", async t => {
  const f = await workerFixture(t);
  await f.active.fire({windowId: 1, tabId: 2});
  await f.tick(150);
  assert.equal(f.state.requests, 0);
  f.tab.id = 2;
  f.tab.url = "https://example.test/second";
  await f.tick(150);
  await f.tick(2000);
  assert.deepEqual(f.writes.map(source => source.url), [f.tab.url]);
  await f.active.fire({windowId: 1, tabId: 3});
  await f.focus.fire(-1);
  assert.equal(f.timers.size, 0);
});

test("작업 조회가 연속 세 번 실패해도 같은 전경 페이지에서 알람 없이 복구한다", async t => {
  const f = await workerFixture(t);
  f.state.process = "winword.exe";
  await f.focus.fire(1);
  await f.tick(2000);
  await f.poll(2);
  assert.equal(f.writes.length, 0);
  f.state.process = "chrome.exe";
  f.state.recordId = "8";
  await f.tick(3000);
  assert.equal(f.writes[0].record_id, "8");
  assert.equal(f.visits.length, 1);
});

test("완료 신호 직후 남은 임시 주소가 사라지면 알람을 기다리지 않고 최종 주소의 체류를 확인한다", async t => {
  const f = await workerFixture(t);
  f.tab.pendingUrl = "https://example.test/final";
  await f.updates.fire(f.tab.id, {status: "complete"}, f.tab);
  for (let i = 0; i < 3; i++) await f.tick(150);
  assert.equal(f.state.requests, 0);
  f.tab.url = f.tab.pendingUrl;
  delete f.tab.pendingUrl;
  await f.tick(1000);
  assert.equal(f.writes.length, 0);
  await f.tick(2000);
  assert.deepEqual(f.writes.map(source => source.url), [f.tab.url]);
});

test("방문 시작도 제외 사이트와 설치 동의 대기 중에는 보내지 않는다", async t => {
  const f = await workerFixture(t);
  f.settings.excludedSites = [...f.settings.autoSites];
  await f.startup.fire();
  f.settings.excludedSites = [];
  f.settings.setupPending = true;
  await f.changes.fire({setupPending: {}}, "local");
  assert.equal(f.state.requests, 0);
  assert.equal(f.timers.size, 0);
});

test("현재 탭의 새 작업과 늦게 바뀐 본문을 다시 연결하고 그대로인 본문은 재전송하지 않는다", async t => {
  const f = await workerFixture(t);
  f.settings.bodySites = [...f.settings.autoSites];
  await f.startup.fire();
  const bodies = () => f.writes.filter(item => item.content_text).map(item => [item.browser_source_id, item.content_text]);
  await f.tick(2000);
  f.state.body = "나중에 표시된 기사";
  await f.poll(8);
  assert.equal(f.state.reads, 1);
  await f.poll(1);
  assert.deepEqual(bodies(), [[3, "로딩 중"], [3, f.state.body]]);
  await f.poll(9);
  assert.equal(f.state.reads, 3);
  assert.equal(bodies().length, 2);
  f.state.process = "winword.exe";
  await f.poll(1);
  assert.equal(f.state.reads, 3);
  f.state.process = "chrome.exe";
  f.state.recordId = "4"; // 브라우저 탭에서는 아무런 이벤트도 발생하지 않는다.
  await f.poll(1);
  assert.deepEqual(f.writes.slice(-2), [
    {browser: "chrome", url: f.tab.url, page_title: f.tab.title, record_id: "4"},
    {browser_source_id: 4, content_text: f.state.body, truncated: false},
  ]);
  f.state.focused = false;
  const requests = f.state.requests;
  await f.poll(1);
  assert.equal(f.timers.size, 0);
  await f.alarms.fire({name: "check-focused-source"});
  assert.equal(f.state.requests, requests);
  f.state.focused = true;
  await f.alarms.fire({name: "check-focused-source"});
  assert.equal(f.state.requests, requests + 1);
  f.settings.excludedSites = [...f.settings.autoSites];
  await f.changes.fire({excludedSites: {}}, "local");
  assert.equal(f.timers.size, 0);
  assert.equal(f.state.requests, requests + 1);
});

test("이전 설정을 유지하고 연결·자동 허용 프로필에만 복구 알람을 둔다", async t => {
  const f = await workerFixture(t);
  await f.installed.fire({reason: "update"});
  assert.deepEqual(f.openedTabs, []);
  assert.deepEqual([...f.scheduled.values()], [{periodInMinutes: 0.5}]);
  f.settings.autoSites = [];
  await f.changes.fire({autoSites: {}}, "local");
  assert.equal(f.scheduled.size, 0);
  f.settings.token = "";
  await f.installed.fire({reason: "update"});
  await f.installed.fire({reason: "install"});
  assert.deepEqual(f.openedTabs, [{url: "chrome-extension://test/popup.html?setup"}]);
});

test("통합 설치가 기다리면 올바른 연결 탭을 활성화하고 키 선택 탭을 열지 않는다", async t => {
  const f = await workerFixture(t);
  f.settings.token = "";
  const id = "ac".repeat(16);
  chrome.runtime.id = id;
  const url = "http://127.0.0.1:9876/browser/setup?extension=" + id + "#" + "x".repeat(43);
  f.state.pendingTabs = [{id: 5, url: url.replace(id, "c".repeat(32))}, {id: 8, url, incognito: true}, {id: 9, url}];
  await f.installed.fire({reason: "install"});
  assert.deepEqual(f.openedTabs, []);
  assert.deepEqual(f.activatedTabs, [{id: 9, active: true}]);
  f.state.pendingTabs.pop();
  await f.installed.fire({reason: "update"});
  assert.deepEqual(f.openedTabs, [{url: "chrome-extension://test/popup.html?setup"}]);
});

test("사용자가 팝업에서 선택한 원래 창·탭의 URL과 본문을 워커에서 끝까지 등록한다", async t => {
  const event = () => ({addListener(listener) { this.fire = listener; }});
  const messages = event();
  const popup = "chrome-extension://fixture/popup.html";
  const tab = {id: 3, windowId: 2, status: "complete", url: "https://page.test/guide", title: "테스트"};
  let foreground = true;
  const posts = [];
  globalThis.chrome = {
    runtime: {id: "fixture", getURL: () => popup, onInstalled: event(), onMessage: messages, onStartup: event()},
    alarms: {onAlarm: event()},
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

test("전경을 유지한 같은 창의 중복 포커스 알림은 설정된 체류 시간을 초기화하지 않는다", async t => {
  const f = await workerFixture(t);
  await f.focus.fire(1);
  const [timer] = f.timers.keys();
  await f.focus.fire(1);
  assert.ok(f.timers.has(timer));
  assert.equal(f.visits.length, 1);
  await f.tick(2000);
  assert.deepEqual(f.writes.map(item => item.url), [f.tab.url]);
});

test("같은 창으로 재전환하더라도 URL이 달라지면 새 주소의 체류 시간을 잰다", async t => {
  const f = await workerFixture(t);
  await f.focus.fire(1);
  const [timer] = f.timers.keys();
  f.tab.url = "https://example.test/new";
  await f.focus.fire(1);
  assert.ok(!f.timers.has(timer));
  assert.equal(f.visits.length, 2);
  await f.tick(2000);
  assert.deepEqual(f.writes.map(item => item.url), [f.tab.url]);
});

test("첫 URL 연결 시점의 임시 주소가 사라지면 같은 탭을 다시 확인한 뒤 온전히 2초를 잰다", async t => {
  const f = await workerFixture(t);
  await f.focus.fire(1);
  f.tab.pendingUrl = "https://example.test/next";
  await f.tick(2000);
  assert.equal(f.writes.length, 0);
  f.tab.url = f.tab.pendingUrl;
  delete f.tab.pendingUrl;
  await f.tick(150);
  assert.equal(f.visits.length, 2);
  assert.equal(f.writes.length, 0);
  await f.tick(2000);
  assert.deepEqual(f.writes.map(item => item.url), [f.tab.url]);
});

test("조회 중 남은 임시 주소가 1.45초 후 사라져도 최종 주소만 저장한다", async t => {
  const f = await workerFixture(t);
  f.tab.pendingUrl = "https://example.test/next";
  await f.focus.fire(1);
  for (let i = 0; i < 3; i++) await f.tick(150);
  await f.tick(1000);
  assert.equal(f.visits.length, 0);
  f.tab.url = f.tab.pendingUrl;
  delete f.tab.pendingUrl;
  await f.tick(1000);
  assert.equal(f.writes.length, 0);
  await f.tick(2000);
  assert.deepEqual(f.writes.map(item => item.url), [f.tab.url]);
});

test("첫 URL 연결 재확인 중 전경을 잃으면 대기와 본문 수집을 취소한다", async t => {
  const f = await workerFixture(t);
  f.settings.bodySites = [...f.settings.autoSites];
  await f.focus.fire(1);
  f.state.focused = false;
  await f.tick(2000);
  assert.equal(f.timers.size, 1);
  await f.focus.fire(-1);
  assert.equal(f.timers.size, 0);
  assert.equal(f.writes.length, 0);
  assert.equal(f.state.reads, 0);
});

test("중복 포커스 확인 도중 창에서 나가면 늦은 응답이 이전 탭을 되살리지 않는다", async t => {
  const f = await workerFixture(t);
  await f.focus.fire(1);
  const checking = f.focus.fire(1);
  await f.focus.fire(-1);
  f.tab.url = "https://example.test/later";
  await checking;
  assert.equal(f.timers.size, 0);
  assert.equal(f.visits.length, 1);
  assert.equal(f.writes.length, 0);
});

test("주소 재확인 도중 사이트를 제외하면 방문과 본문 전송을 재개하지 않는다", async t => {
  const f = await workerFixture(t);
  f.settings.bodySites = [...f.settings.autoSites];
  await f.focus.fire(1);
  f.tab.pendingUrl = f.tab.url;
  await f.tick(2000);
  delete f.tab.pendingUrl;
  f.settings.excludedSites = [...f.settings.autoSites];
  await f.changes.fire({excludedSites: {}}, "local");
  assert.equal(f.timers.size, 0);
  assert.equal(f.visits.length, 1);
  assert.equal(f.writes.length, 0);
  assert.equal(f.state.reads, 0);
});
