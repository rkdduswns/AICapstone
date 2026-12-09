import assert from "node:assert/strict";
import test from "node:test";

test("선택한 키 파일만 읽고 저장 후 URL 전체 허용과 사이트 예외를 각각 변경한다", async t => {
  // 확장 API에서 사용할 가상의 권한·설정만 제공하고 실제 브라우저 프로필에는 접근하지 않는다.
  const fields = new Map();
  const field = id => {
    if (!fields.has(id)) fields.set(id, {addEventListener(type, handler) { this[type] = handler; }});
    return fields.get(id);
  };
  const values = {};
  const grants = new Set();
  const requested = [];
  const permissions = query => query.permissions || query.origins;
  globalThis.document = {getElementById: field};
  globalThis.location = {search: "?setup"};
  globalThis.chrome = {
    tabs: {query: async () => [{id: 7, url: "https://example.test/doc"}]},
    storage: {
      session: {get: async () => ({})}, onChanged: {addListener() {}},
      local: {
        get: async defaults => Array.isArray(defaults) ? values : {...defaults, ...values},
        set: async changes => Object.assign(values, changes),
      },
    },
    permissions: {
      contains: async query => permissions(query).every(p => grants.has(p)),
      request: async query => { requested.push(query); permissions(query).forEach(p => grants.add(p)); return true; },
      remove: async query => { permissions(query).forEach(p => grants.delete(p)); return true; },
    },
  };
  t.after(() => { delete globalThis.document; delete globalThis.location; delete globalThis.chrome; });
  await import("../../src/browser/extension/popup.mjs");
  assert.equal(field("key-picker").hidden, false);
  assert.equal(field("all-sites").disabled, true);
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
  picker.files = [new Blob([key + "\n"])];
  await picker.change();
  assert.equal(field("token").value, key);
  assert.equal(values.token, undefined);
  field("port").value = "18765";
  await field("save").click();
  assert.deepEqual(values, {port: 18765, token: key});
  assert.equal(field("all-sites").disabled, false);
  await field("all-sites").click();
  assert.deepEqual(requested, [{permissions: ["tabs"]}]);
  assert.equal(field("site").textContent, "이 사이트 자동 연결 끄기");
  await field("site").click();
  assert.deepEqual(values.excludedSites, ["https://example.test"]);
  await field("site").click();
  assert.deepEqual(values.excludedSites, []);
  await field("body-site").click();
  assert.deepEqual(requested.at(-1), {origins: ["https://example.test/*"]});
  assert.deepEqual(values.bodySites, ["https://example.test"]);
  await field("all-sites").click();
  assert.ok(!grants.has("tabs"));
  assert.equal(field("site").textContent, "이 사이트 자동 연결 켜기");
});
