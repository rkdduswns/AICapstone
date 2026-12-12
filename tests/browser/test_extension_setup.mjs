import assert from "node:assert/strict";
import test from "node:test";

test("선택한 키 파일만 읽고 저장 후 URL 전체 허용과 사이트 예외를 각각 변경한다", async t => {
  if (!navigator.locks) {
    Object.defineProperty(navigator, "locks", {configurable: true, value: {request: (_name, callback) => callback()}});
    t.after(() => { delete navigator.locks; });
  }
  // 확장 API에서 사용할 가상의 권한·설정만 제공하고 실제 브라우저 프로필에는 접근하지 않는다.
  const fields = new Map();
  const field = id => {
    if (!fields.has(id)) fields.set(id, {addEventListener(type, handler) { this[type] = handler; }});
    return fields.get(id);
  };
  const values = {};
  const grants = new Set();
  const requested = [];
  const requests = [];
  let verifyStatus = 200;
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push({url, options});
    const verify = url.endsWith("/browser/connection");
    return {ok: !verify || verifyStatus === 200, status: verify ? verifyStatus : 200,
      json: async () => ({ok: true, error: null,
        data: {service: "contexttrace-backend", api_version: 1, ...(verify && {connected: true})}})};
  });
  const permissions = query => [...(query.permissions || []), ...(query.origins || [])];
  globalThis.document = {getElementById: field};
  globalThis.location = {search: "?setup"};
  globalThis.chrome = {
    runtime: {id: "ac".repeat(16)},
    tabs: {query: async () => [{id: 7, url: "https://example.test/doc"}]},
    storage: {
      session: {get: async () => ({})}, onChanged: {addListener() {}},
      local: {
        get: async defaults => Array.isArray(defaults) ? values : {...defaults, ...values},
        set: async changes => Object.assign(values, changes),
      },
    },
    permissions: {
      getAll: async () => ({permissions: [...grants].filter(value => !value.includes("://")),
        origins: [...grants].filter(value => value.includes("://"))}),
      contains: async query => permissions(query).every(p => grants.has(p) ||
        (p.startsWith("https://") && grants.has("https://*/*"))),
      request: async query => { requested.push(query); permissions(query).forEach(p => grants.add(p)); return true; },
      remove: async query => { permissions(query).forEach(p => grants.delete(p)); return true; },
    },
  };
  t.after(() => { delete globalThis.document; delete globalThis.location; delete globalThis.chrome; });
  await import("../../src/browser/extension/popup.mjs");
  assert.equal(field("key-picker").hidden, false);
  assert.equal(field("all-sites").disabled, true);
  assert.equal(field("site-status").textContent, "현재 사이트 · 강써치 연결 필요");
  const picker = field("key-file");
  let reads = 0;
  picker.files = [{size: 1025, text: async () => { reads++; return "oversize"; }}];
  await picker.change();
  assert.equal(reads, 0);
  picker.files = [new Blob(["hidden secret\non a second line"])];
  await picker.change();
  assert.equal(field("token").value, "");
  assert.ok(!field("status").textContent.includes("hidden secret"));

  const key = "example_".repeat(8);
  field("port").value = "18765";
  picker.files = [new Blob([key + "\n"])];
  await picker.change();
  assert.equal(field("token").value, key);
  assert.equal(values.port, 18765);
  assert.equal(values.token, key);
  assert.ok(values.setupRevision);
  assert.deepEqual(requests.map(r => r.url), ["http://127.0.0.1:18765/health", "http://127.0.0.1:18765/browser/connection"]);
  assert.equal(requests[0].options.headers, undefined);
  assert.equal(requests[1].options.headers.Authorization, "Bearer " + key);
  assert.equal(field("status").textContent, "Backend 연결을 확인하고 설정을 저장했습니다.");
  verifyStatus = 401;
  field("token").value = "other";
  await field("save").click();
  assert.ok(field("status").textContent.includes("일치하지 않습니다"));
  assert.equal(values.token, key);
  verifyStatus = 503;
  await field("save").click();
  assert.equal(values.token, key);
  verifyStatus = 404;
  field("token").value = key;
  await field("save").click();
  assert.ok(field("status").textContent.includes("최신 Backend"));
  assert.equal(field("all-sites").disabled, false);
  await field("all-sites").click();
  assert.deepEqual(requested, [{permissions: ["tabs"]}]);
  assert.equal(field("site").textContent, "이 사이트 자동 연결 끄기");
  assert.equal(field("site-status").textContent, "현재 사이트 · URL 자동 저장 켜짐 / 본문 자동 저장 꺼짐");
  await field("site").click();
  assert.deepEqual(values.excludedSites, ["https://example.test"]);
  assert.equal(field("site-status").textContent, "현재 사이트 · URL·본문 자동 저장 꺼짐");
  await field("site").click();
  assert.deepEqual(values.excludedSites, []);
  await field("body-site").click();
  assert.deepEqual(requested.at(-1), {origins: ["https://example.test/*"]});
  assert.deepEqual(values.bodySites, ["https://example.test"]);
  assert.equal(field("site-status").textContent, "현재 사이트 · URL·본문 자동 저장 켜짐");
  await field("all-sites").click();
  assert.ok(!grants.has("tabs"));
  assert.equal(field("site").textContent, "이 사이트 자동 연결 켜기");
  assert.equal(field("body-site").textContent, "이 사이트 URL·본문 자동 연결 켜기");
  await field("body-site").click();
  assert.deepEqual(values.autoSites, ["https://example.test"]);
  assert.deepEqual(values.bodySites, ["https://example.test"]);
  assert.equal(field("site").textContent, "이 사이트 자동 연결 끄기");
  await field("body-site").click();
  assert.deepEqual(values.bodySites, []);
  assert.deepEqual(values.autoSites, ["https://example.test"]);
  await field("all-bodies").click();
  assert.deepEqual(requested.at(-1), {permissions: ["tabs"], origins: ["https://*/*", "http://*/*"]});
  assert.equal(values.globalBody, true);
  assert.deepEqual(values.bodyExcludedSites, ["https://example.test"]);
  assert.equal(field("body-site").textContent, "이 사이트 본문 자동 저장 켜기");
  await field("body-site").click();
  assert.deepEqual(values.bodyExcludedSites, []);
  assert.deepEqual(values.bodySites, ["https://example.test"]);
  await field("all-bodies").click();
  assert.equal(values.globalBody, false);
  assert.ok(!grants.has("https://*/*"));
  assert.ok(grants.has("tabs"));
  assert.equal(field("body-site").textContent, "이 사이트 본문 자동 저장 끄기");
  assert.match(field("status").textContent, /개별 허용 설정 URL 1곳, 본문 1곳/);
  assert.match(field("all-sites").textContent, /개별 허용 유지/);
  await field("all-sites").click();
  assert.equal(values.allUrls, false);
  assert.match(field("status").textContent, /전체 기본값 꺼짐.*URL 1곳, 본문 1곳/);
  assert.equal(field("site-status").textContent, "현재 사이트 · URL·본문 자동 저장 켜짐");

  // 전체 중지는 기본값·개별 허용을 함께 지우며 차단 목록과 연결 키는 유지한다.
  values.excludedSites = ["https://excluded.test"];
  values.bodyExcludedSites = ["https://excluded-body.test"];
  grants.add("http://127.0.0.1/*");
  grants.add("activeTab");
  grants.add("https://excluded.test/*");
  await field("all-bodies").click();
  assert.equal(field("stop-all").disabled, false);
  await field("stop-all").click();
  assert.equal(values.allUrls, false);
  assert.equal(values.globalBody, false);
  assert.deepEqual(values.autoSites, []);
  assert.deepEqual(values.bodySites, []);
  assert.deepEqual(values.excludedSites, ["https://excluded.test"]);
  assert.deepEqual(values.bodyExcludedSites, ["https://excluded-body.test"]);
  assert.equal(values.token, key);
  assert.deepEqual(grants, new Set(["http://127.0.0.1/*", "activeTab"]));
  assert.match(field("scope-status").textContent, /전체 기본값 꺼짐.*URL 0곳, 본문 0곳/);
  assert.equal(field("site-status").textContent, "현재 사이트 · URL·본문 자동 저장 꺼짐");
  assert.equal(field("stop-all").disabled, true);

  // 권한 회수가 실패해도 확장의 자동 연결은 꺼진 상태로 남는다.
  await field("body-site").click();
  chrome.permissions.remove = async () => { throw new Error(); };
  await field("stop-all").click();
  assert.match(field("status").textContent, /남은 사이트 권한/);
  assert.equal(field("site-status").textContent, "현재 사이트 · URL·본문 자동 저장 꺼짐");
  assert.deepEqual(values.autoSites, []);
  assert.deepEqual(values.bodySites, []);
});
