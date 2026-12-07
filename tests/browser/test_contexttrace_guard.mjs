import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const worker = readFileSync(new URL("../../src/browser/contexttrace/extension/service_worker.js", import.meta.url), "utf8");

// 소스 전용 확장의 독립 출처에 대해 UI 포커스와 서버 판정이 서로 바뀌는 순간을 모사한다.
function fixture() {
  let handler;
  const writes = [];
  const tab = {id: 9, windowId: 3, url: "https://example.test/page", active: true, incognito: false};
  const sender = {frameId: 0, documentId: "example-document", url: tab.url, tab};
  const win = {id: 3, focused: true, tabs: [tab]};
  const activity = {record_id: "14", collection_status: "collecting", window: {process_name: "chrome.exe"}};
  const chrome = {
    windows: {getLastFocused: async () => win},
    tabs: {onRemoved: {addListener() {}}},
    runtime: {
      onMessage: {addListener(fn) { handler = fn; }},
      onInstalled: {addListener() {}},
      sendNativeMessage(_host, _request, cb) { cb({ok: true, token: "fixture"}); }
    }
  };
  const state = {afterWrite: () => {}};
  const fetch = async (url, options) => {
    let data = activity;
    if (options.method === "POST") {
      writes.push(JSON.parse(options.body));
      state.afterWrite();
      data = {id: 5};
    }
    return {ok: true, json: async () => ({ok: true, error: null, data})};
  };
  runInNewContext(worker, {chrome, fetch, AbortSignal});
  const send = message => new Promise(resolve => handler(message, sender, resolve));
  const capture = () => send({type: "capture_page", recordId: "14", url: tab.url,
    page_title: "가상 제목", content_text: "가상 본문"});
  return {send, capture, activity, win, writes, state};
}

test("차단되었거나 포커스가 없는 Chrome은 DOM 읽기와 출처 전송을 허용하지 않는다", async () => {
  const f = fixture();
  f.activity.collection_status = "blocked";
  assert.equal(await f.send({type: "can_capture"}), null);
  assert.equal(await f.capture(), false);
  f.activity.collection_status = "collecting";
  f.win.focused = false;
  assert.equal(await f.send({type: "can_capture"}), null);
  assert.equal(await f.capture(), false);
  assert.equal(f.writes.length, 0);
});

test("독립 출처 전송 후 작업이 바뀌면 본문을 보내지 않는다", async () => {
  const f = fixture();
  assert.equal(await f.send({type: "can_capture"}), "14");
  f.state.afterWrite = () => { f.activity.record_id = "15"; };
  assert.equal(await f.capture(), false);
  assert.equal(f.writes.length, 1);
  assert.ok(!("record_id" in f.writes[0]));
});
