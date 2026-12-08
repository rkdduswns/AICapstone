import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const worker = readFileSync(new URL("../../src/browser/contexttrace/extension/service_worker.js", import.meta.url), "utf8");

// 활성 탭과 서버가 확인한 작업 ID를 따로 바꿀 수 있도록 한다.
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
  const state = {sourceReply: {id: 5, activity_record_id: "14"}, afterWrite: () => {}};
  const fetch = async (url, options) => {
    let data = activity;
    if (options.method === "POST") {
      writes.push(JSON.parse(options.body));
      state.afterWrite();
      data = url.endsWith("/browser/source") ? state.sourceReply : {id: 6};
    }
    return {ok: true, json: async () => ({ok: true, error: null, data})};
  };
  runInNewContext(worker, {chrome, fetch, AbortSignal});
  const send = message => new Promise(resolve => handler(message, sender, resolve));
  const capture = (recordId = "14") => send({type: "capture_page", recordId, url: tab.url,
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

test("출처 연결 후 다른 작업으로 전환하면 본문을 보내지 않는다", async () => {
  const f = fixture();
  assert.equal(await f.send({type: "can_capture"}), "14");
  f.state.afterWrite = () => { f.activity.record_id = "15"; };
  assert.equal(await f.capture(), false);
  assert.equal(f.writes.length, 1);
  assert.equal(f.writes[0].record_id, "14");
});

test("서버가 URL 이동으로 나눈 작업에 본문을 한 번 연결하고 이후 방문을 구분한다", async () => {
  const f = fixture();
  f.state.sourceReply.activity_record_id = "15";
  f.state.afterWrite = () => { f.activity.record_id = "15"; };
  assert.equal(await f.capture("14"), true);
  assert.equal(f.writes[0].record_id, "14");
  assert.deepEqual(f.writes[1], {browser_source_id: 5, content_text: "가상 본문"});
  assert.equal(await f.capture("15"), true);
  assert.equal(f.writes.length, 2);

  f.activity.record_id = "16";
  f.state.sourceReply = {id: 7, activity_record_id: "16"};
  f.state.afterWrite = () => {};
  assert.equal(await f.capture("16"), true);
  assert.equal(f.writes[2].record_id, "16");
  assert.equal(f.writes[3].browser_source_id, 7);
});

test("작업 ID를 확인할 수 없는 서버에는 독립 출처로 재시도하거나 본문을 보내지 않는다", async () => {
  const f = fixture();
  delete f.activity.record_id;
  assert.equal(await f.send({type: "can_capture"}), null);
  assert.equal(await f.capture(), false);
  assert.equal(f.writes.length, 0);

  f.activity.record_id = "14";
  delete f.state.sourceReply.activity_record_id;
  assert.equal(await f.capture(), false);
  assert.equal(f.writes.length, 1);
  assert.equal(f.writes[0].record_id, "14");
});
