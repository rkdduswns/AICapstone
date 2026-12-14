import assert from "node:assert/strict";
import test from "node:test";
import {readFile} from "node:fs/promises";
import {runInNewContext} from "node:vm";
import {openInstallerTab, setupLanding} from "../../src/browser/extension/installer.mjs";
import {automaticSiteAccess, webHosts} from "../../src/browser/extension/automatic.mjs";

const code = "c".repeat(43), receipt = "r".repeat(43);
const extensionId = "ac".repeat(16);
const landing = "http://127.0.0.1:18765/browser/setup?extension=" + extensionId + "#" + code;

test("설치 코드는 일치하는 loopback 설치 페이지의 최상위 탭에서만 인계한다", async () => {
  const bridge = await readFile(new URL("../../src/browser/extension/installer-bridge.js", import.meta.url), "utf8");
  const matches = [];
  for (const address of [landing, landing.replace("127.0.0.1", "example.test"), landing.replace("http:", "https:"),
    landing.replace(extensionId, "b".repeat(32)), landing.replace("extension=", "other=1&extension="),
    landing.replace("/setup?", "/other?"), landing.slice(0, -1)]) {
    for (const top of [true, false]) {
      const window = {};
      window.top = top ? window : {};
      runInNewContext(bridge, {window, location: new URL(address),
        chrome: {runtime: {id: extensionId, sendMessage: async message => matches.push(Object.keys(message))}}});
    }
  }
  assert.deepEqual(matches, [["type"]]);
  assert.equal(setupLanding(landing.replace("18765", "65536"), extensionId), undefined);
  assert.equal(setupLanding(landing.replace("127.0.0.1", "guest@127.0.0.1"), extensionId), undefined);
  assert.equal(setupLanding(landing, "b".repeat(32)), undefined);
  const destination = "chrome-extension://fixture/onboarding.html";
  const updates = [];
  const tab = {id: 7, url: landing};
  const api = {runtime: {id: extensionId, getURL: () => destination},
    tabs: {get: async () => tab, update: async (...args) => updates.push(args)}};
  const sender = {id: extensionId, frameId: 0, tab: {...tab}, url: landing};
  for (const overrides of [{id: "other"}, {frameId: 2}, {url: landing + "x"}, {tab: {...tab, incognito: true}}]) {
    await openInstallerTab(api, {...sender, ...overrides});
  }
  tab.url = "https://other.test/";
  await openInstallerTab(api, sender);
  tab.url = landing;
  await openInstallerTab(api, sender);
  assert.deepEqual(updates, [[7, {url: destination + "#18765/" + code}]]);
});

test("확장 관리는 연결 코드를 사용하지 않고 같은 프로필의 안내 탭만 전환한다", async () => {
  const bridge = await readFile(new URL("../../src/browser/extension/installer-bridge.js", import.meta.url), "utf8");
  const base = landing.split("#")[0] + "&manager=";
  const updates = [], messages = [];
  const tab = {id: 9, active: true};
  const api = {runtime: {id: extensionId, sendMessage: async m => messages.push(m.type)},
    tabs: {get: async () => tab, update: async (...args) => updates.push(args)}};
  for (const address of [base + "chrome", base + "edge", base + "other", base + "chrome#" + code,
    base + "chrome&redirect=other", base.replace(extensionId, "b".repeat(32)) + "chrome",
    base.replace("127.0.0.1", "example.test") + "chrome", base.replace("127.0.0.1", "user@127.0.0.1") + "chrome"]) {
    tab.url = address;
    assert.equal(setupLanding(address, extensionId), undefined);
    const sender = {id: extensionId, frameId: 0, tab: {...tab}, url: address};
    for (const top of [true, false]) {
      const window = {};
      window.top = top ? window : {};
      runInNewContext(bridge, {window, location: new URL(address), chrome: api});
    }
    for (const overrides of [{frameId: 1}, {id: "other"}, {tab: {...tab, incognito: true}}]) {
      await openInstallerTab(api, {...sender, ...overrides});
    }
    tab.pendingUrl = "https://other.test/";
    await openInstallerTab(api, sender);
    delete tab.pendingUrl;
    await openInstallerTab(api, sender);
  }
  assert.deepEqual(messages, ["open-installer-setup", "open-installer-setup"]);
  assert.deepEqual(updates, [[9, {url: "chrome://extensions/"}], [9, {url: "edge://extensions/"}]]);
});

test("설치 적용 버튼과 브라우저 권한 승인 뒤에만 키·수집 범위를 저장하고 결과 재전송을 지원한다", async t => {
  let choice, accepted, grants, fields, writes, requests, removed, completed, reportOffline;
  let revoked = false, replacedAfterCheck = false, hostGranted = true, tabsGranted = true;
  const state = {excludedSites: ["https://never.test"], token: "old", allUrls: false};
  const field = id => fields[id] ||= {disabled: true, addEventListener(event, handler) {this[event] = handler;}};
  globalThis.document = {getElementById: field};
  globalThis.location = {hash: "#18765/" + code, pathname: "/onboarding.html"};
  globalThis.history = {replaceState(_state, _title, path) {
    assert.equal(path, "/onboarding.html");
    location.hash = "";
  }};
  globalThis.chrome = {
    storage: {local: {get: async keys => Array.isArray(keys) || typeof keys === "string" ? {...state} : {...keys, ...state},
      set: async data => {writes.push(data); Object.assign(state, data);}}},
    permissions: {request: async data => {
      grants.push(data);
      if (accepted) { tabsGranted = true; if (data.origins) hostGranted = true; }
      return accepted;
    }, contains: async data => data.origins ? hostGranted : tabsGranted,
      remove: async item => {removed.push(item); if (item.origins) hostGranted = false; else tabsGranted = false; return true;}},
  };
  if (!navigator.locks) {
    Object.defineProperty(navigator, "locks", {configurable: true, value: {request: (_name, callback) => callback()}});
    t.after(() => { delete navigator.locks; });
  }
  t.after(() => {
    for (const name of ["document", "location", "history", "chrome"]) delete globalThis[name];
  });
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const base = "http://127.0.0.1:18765/browser/setup/";
    assert.equal(options.redirect, "error");
    assert.equal(options.credentials, "omit");
    assert.equal(options.referrerPolicy, "no-referrer");
    assert.ok(options.signal);
    assert.equal(location.hash, "");
    assert.ok(url.startsWith(base));
    const action = url.slice(base.length);
    const body = JSON.parse(options.body);
    requests.push(action);
    if (action === "claim") assert.deepEqual(body, {code});
    if (action === "check") {
      assert.deepEqual(body, {receipt});
      assert.equal(writes.length, 0);
      if (revoked) return {ok: false, status: 403};
    }
    if (action === "complete") {
      assert.equal(body.receipt, receipt);
      completed.push(body.granted);
      if (replacedAfterCheck) return {ok: false, status: 403};
      if (reportOffline) throw new Error();
    }
    const data = action === "claim" ? {...choice, token: "new", receipt} :
      {state: action === "check" ? "claimed" : body.granted ? "complete" : "denied"};
    return {ok: true, json: async () => ({ok: true, data, error: null})};
  });
  let serial = 0;
  async function open(urls, body, allow, hash = "#18765/" + code) {
    choice = {collect_urls: urls, collect_body: body};
    accepted = allow;
    fields = {}; writes = []; requests = []; grants = []; removed = []; completed = [];
    location.hash = hash;
    await import("../../src/browser/extension/onboarding.mjs?case=" + (++serial));
    assert.deepEqual(writes, []);
    assert.deepEqual(grants, []);
  }
  await open(true, true, false);
  await field("apply").click();
  assert.deepEqual(grants, [{permissions: ["tabs"], origins: webHosts}]);
  assert.deepEqual(writes, []);
  assert.equal(state.token, "old");
  assert.deepEqual(completed, [false]);
  hostGranted = false; // 이전에 승인한 URL 권한만 있다.
  await open(true, true, true);
  revoked = true;
  await field("apply").click();
  assert.deepEqual(requests, ["claim", "check"]);
  assert.deepEqual(writes, []);
  assert.equal(state.token, "old");
  assert.ok(tabsGranted && !hostGranted);
  assert.equal(field("apply").hidden, true);
  revoked = false;
  await open(true, true, true);
  replacedAfterCheck = true;
  await field("apply").click();
  assert.equal(state.token, "old");
  assert.equal(state.allUrls, false);
  assert.ok(tabsGranted && !hostGranted);
  replacedAfterCheck = false;
  await open(true, false, true);
  await field("cancel").click();
  assert.deepEqual(grants, []);
  assert.deepEqual(writes, []);
  assert.deepEqual(completed, [false]);
  await open(true, true, true);
  reportOffline = true;
  await field("apply").click();
  assert.equal(writes.length, 1);
  const {setupRevision, ...defaults} = state;
  assert.ok(setupRevision);
  assert.deepEqual(defaults, {token: "new", port: 18765, allUrls: true, globalBody: true, setupPromptShown: true, setupPending: true,
    excludedSites: ["https://never.test"]});
  reportOffline = false;
  await field("apply").click();
  assert.deepEqual(requests, ["claim", "check", "complete", "complete"]);
  assert.deepEqual(completed, [true, true]);
  assert.equal(grants.length, 1);
  assert.deepEqual(writes[1], {setupPending: false});
  await open(true, false, true);
  await field("apply").click();
  assert.deepEqual(grants, [{permissions: ["tabs"]}]);
  assert.deepEqual(removed, [{origins: webHosts}]);
  assert.equal(state.globalBody, false);
  await open(false, false, true);
  await field("apply").click();
  assert.deepEqual(grants, []);
  assert.deepEqual(removed, [{permissions: ["tabs"]}]); // URL 전용을 적용할 때 이미 전체 호스트 권한을 해제했다.
  assert.equal(state.allUrls, false);
  await open(false, true, true);
  assert.equal(field("apply").disabled, true);
  await open(true, false, true, "#70000/" + code);
  assert.deepEqual(requests, []);
});

test("전체 본문은 실제 전역·사이트 권한과 동의가 모두 있을 때 기존 URL 전용·제외 사이트 밖에서만 적용한다", async () => {
  const settings = {autoSites: ["https://url-only.test"], excludedSites: ["https://excluded.test"],
    bodyExcludedSites: ["https://no-body.test"], globalBody: true};
  let broad = true, host = true, tabs = true;
  const api = {storage: {local: {get: async () => settings}}, permissions: {contains: async q =>
    q.permissions ? tabs : q.origins.length === 2 ? broad : host}};
  const access = site => automaticSiteAccess(api, new URL("https://" + site));
  assert.equal((await access("new.test")).body, true);
  settings.setupPending = true;
  assert.equal((await access("new.test")).enabled, false);
  assert.equal((await access("url-only.test")).enabled, false);
  settings.setupPending = false;
  assert.equal((await access("url-only.test")).body, false);
  assert.equal((await access("no-body.test")).body, false);
  assert.equal((await access("excluded.test")).enabled, false);
  broad = false;
  assert.equal((await access("new.test")).body, false);
  broad = true; host = false;
  assert.equal((await access("new.test")).body, false);
  host = true; tabs = false;
  assert.equal((await access("new.test")).enabled, false);
  tabs = true; settings.globalBody = false;
  assert.equal((await access("new.test")).body, false);
});
