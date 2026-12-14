import test from "node:test";
import assert from "node:assert/strict";
import {runInNewContext} from "node:vm";
import {capturePage} from "../../src/browser/extension/capture.mjs";

/** 브라우저의 필터가 거부한 하위 트리는 탐색하지 않는 작은 가상 DOM이다. */
function pageContext(state, title) {
  const root = {matches: () => false};
  const elements = state.sections || [{text: state.pageText}];
  const nodeFilter = {SHOW_ELEMENT: 1, SHOW_TEXT: 4, FILTER_ACCEPT: 1, FILTER_REJECT: 2, FILTER_SKIP: 3};
  return {
    Node: {TEXT_NODE: 3}, NodeFilter: nodeFilter, getComputedStyle: el => el.style || {},
    document: {
      title, visibilityState: "visible", designMode: state.designMode || "off", querySelector: () => root,
      createTreeWalker(_root, _flags, filter) {
        const nodes = [];
        for (const section of elements) {
          const el = {style: section.style, matches: selector => Boolean(section.selector && selector.includes(section.selector))};
          if (filter.acceptNode(el) === nodeFilter.FILTER_REJECT) continue;
          const node = {nodeType: 3, parentElement: el, data: section.text, rendered: section.rendered !== false};
          if (filter.acceptNode(node) === nodeFilter.FILTER_ACCEPT) nodes.push(node);
        }
        return {nextNode: () => nodes.shift()};
      },
      createRange() {
        let selected;
        return {selectNodeContents: node => { selected = node; }, getClientRects: () => selected.rendered ? [{}] : []};
      },
    },
  };
}

/** 개인 데이터 없이 브라우저 API와 네트워크 경계만 가상화한다. */
function fixture() {
  const calls = [];
  let tab = {id: 7, url: "https://example.test/a", title: "가상 페이지"};
  const state = {process: "chrome.exe", recordId: "12", paused: false, fail: 0, scriptReads: 0,
    pageText: "가상 본문", denyContent: false, deniedBodyReads: 0};
  const api = {
    tabs: {query: async () => [tab]},
    scripting: {executeScript: async ({func, args}) => {
      state.scriptReads++;
      // Chrome처럼 별도 실행 문맥에서 주입 함수를 실행한다.
      const result = runInNewContext(`(${func})(...args)`, {
        args,
        location: {href: tab.url},
        ...pageContext(state, tab.title),
      });
      return [{result}];
    }},
  };
  const fetcher = async (url, options) => {
    calls.push({url, options});
    if (state.fail) return {ok: false, status: state.fail};
    if (state.denyContent && url.endsWith("/browser/content")) {
      return {ok: false, status: 403, json: async () => {
        state.deniedBodyReads++;
        return {ok: true, data: {id: 9}, error: null};
      }};
    }
    const data = url.endsWith("/activity/current") ? {
      collection_status: state.paused ? "paused" : "collecting", record_id: state.recordId,
      window: {process_name: state.process},
    } : url.endsWith("/browser/source") ? {id: 3, activity_record_id: 12} : {id: 9};
    return {ok: true, json: async () => ({ok: true, data, error: null})};
  };
  return {api, calls, state, fetcher, setTab: value => {tab = value;}};
}
const settings = {port: 8765, token: "synthetic-token"};

test("명시적 작업 ID로 출처와 본문을 고정된 loopback에 보낸다", async () => {
  const f = fixture();
  assert.deepEqual(await capturePage(f.api, settings, f.fetcher),
    {recordId: "12", hasText: true, truncated: false});
  assert.equal(f.calls.length, 3);
  assert.equal(JSON.parse(f.calls[1].options.body).record_id, "12");
  assert.deepEqual(JSON.parse(f.calls[2].options.body),
    {browser_source_id: 3, content_text: "가상 본문", truncated: false});
  assert.ok(f.calls.every(call => call.url.startsWith("http://127.0.0.1:8765/")));
  assert.ok(f.calls.every(call => call.options.redirect === "error"));
});
test("URL 규칙이 있으면 대기 표식으로 먼저 주소를 확인하고 허용된 탭에서만 본문을 읽는다", async () => {
  for (const blocked of [true, false]) {
    const f = fixture();
    const marker = "abc1".repeat(8);
    const fetcher = (url, options) => {
      if (url.endsWith("/activity/current")) {
        return {ok: true, json: async () => ({ok: true, error: null, data: {
          collection_status: "collecting", window: {process_name: "chrome.exe"},
          record_id: null, pending_browser_id: marker,
        }})};
      }
      if (blocked) f.state.fail = 403;
      return f.fetcher(url, options);
    };
    const result = capturePage(f.api, settings, fetcher);
    if (blocked) await assert.rejects(result, /차단|허용|거부/);
    else assert.equal((await result).recordId, "12");
    const source = JSON.parse(f.calls[0].options.body);
    assert.equal(source.pending_browser_id, marker);
    assert.ok(!("record_id" in source));
    assert.equal(f.state.scriptReads, Number(!blocked));
    assert.equal(f.calls.length, blocked ? 1 : 2);
  }
});
test("URL 확인을 기다리다 같은 제목의 다른 탭으로 바뀌면 새 표식에 저장하지 않는다", async t => {
  const f = fixture();
  let reads = 0;
  const fetcher = async url => {
    assert.ok(url.endsWith("/activity/current"));
    const marker = (++reads === 1 ? "a" : "b").repeat(32);
    return {ok: true, json: async () => ({ok: true, error: null, data: {
      collection_status: "collecting", window: {process_name: "chrome.exe"},
      record_id: null, pending_browser_id: marker, timing: {started_at: "same", active_duration_ms: 500},
    }})};
  };
  t.mock.method(globalThis, "setTimeout", resume => resume());
  await assert.rejects(capturePage(f.api, settings, fetcher), /활성 작업이 바뀌었습니다/);
  assert.equal(f.state.scriptReads, 0);
});
test("편집·입력·숨김 영역을 본문과 함께 보내지 않는다", async () => {
  const f = fixture();
  f.state.sections = [
    {text: "읽기 본문"}, {selector: "[contenteditable]", text: "편집 중"},
    {selector: "[role~='textbox' i]", text: "작성 중"}, {selector: "textarea", text: "입력값"},
    {style: {display: "none"}, text: "숨은 내용"}, {rendered: false, text: "접힌 내용"},
    {text: "다음 문장"},
  ];
  await capturePage(f.api, settings, f.fetcher);
  assert.equal(JSON.parse(f.calls[2].options.body).content_text, "읽기 본문 다음 문장");

  f.state.designMode = "on";
  const result = await capturePage(f.api, settings, f.fetcher);
  assert.equal(result.hasText, false);
  assert.equal(f.calls.filter(call => call.url.endsWith("/browser/content")).length, 1);
});

test("본문이 한도에 맞으면 전체로 전송한다", async () => {
  const f = fixture(); f.state.pageText = "가".repeat(100000);
  assert.equal((await capturePage(f.api, settings, f.fetcher)).truncated, false);
  assert.equal(JSON.parse(f.calls[2].options.body).truncated, false);
});
test("한도보다 긴 본문을 표시하고 경계의 문자는 쪼개지 않는다", async () => {
  for (const tail of ["나다", "🙂"]) {
    const f = fixture();
    const prefix = "가".repeat(99999);
    f.state.pageText = prefix + tail;
    const result = await capturePage(f.api, settings, f.fetcher);
    const payload = JSON.parse(f.calls[2].options.body);
    assert.equal(result.truncated, true);
    assert.equal(payload.truncated, true);
    assert.equal(payload.content_text, tail === "🙂" ? prefix : prefix + "나");
  }
});
test("출처 연결 이후 본문 403은 응답 본문을 읽지 않고 저장 거부로 알린다", async () => {
  const f = fixture();
  f.state.pageText = "가".repeat(100001);
  f.state.denyContent = true;
  await assert.rejects(capturePage(f.api, settings, f.fetcher),
    /출처는 연결됐지만 본문은 저장하지 못했습니다.*개인정보 보호 정책/);
  assert.equal(f.calls.length, 3);
  assert.equal(f.state.deniedBodyReads, 0);
});
test("일시정지 상태는 페이지 본문을 읽기 전에 중단한다", async () => {
  const f = fixture(); f.state.paused = true;
  await assert.rejects(capturePage(f.api, settings, f.fetcher), /일시정지/);
  assert.equal(f.state.scriptReads, 0);
});
test("현재 프로세스가 다른 앱이면 연결하지 않는다", async () => {
  const f = fixture(); f.state.process = "word.exe";
  await assert.rejects(capturePage(f.api, settings, f.fetcher), /활성 브라우저/);
  assert.equal(f.calls.length, 1);
});
test("Edge 프로세스와 브라우저 종류를 함께 전달한다", async () => {
  const f = fixture(); f.state.process = "msedge.exe";
  await capturePage(f.api, settings, f.fetcher, "edge");
  assert.equal(JSON.parse(f.calls[1].options.body).browser, "edge");
});
test("본문을 읽는 동안 탭이 바뀌어도 이미 연결한 원래 주소만 남긴다", async () => {
  const f = fixture();
  f.api.scripting.executeScript = async () => {
    f.setTab({id: 8, url: "https://example.test/b"});
    return [{result: {url: "https://example.test/a", title: "가상 페이지", text: "본문"}}];
  };
  await assert.rejects(capturePage(f.api, settings, f.fetcher), /이동/);
  assert.deepEqual(f.calls.map(call => new URL(call.url).pathname), ["/activity/current", "/browser/source"]);
  assert.equal(JSON.parse(f.calls[1].options.body).url, "https://example.test/a");
});

test("차단된 URL은 DOM을 읽지 않고, 본문 접근 실패는 허용된 URL 연결을 취소하지 않는다", async () => {
  const f = fixture();
  const rejectSource = (url, options) => url.endsWith("/browser/source")
    ? {ok: false, status: 403} : f.fetcher(url, options);
  await assert.rejects(capturePage(f.api, settings, rejectSource), /개인정보 보호/);
  assert.equal(f.state.scriptReads, 0);
  f.api.scripting.executeScript = async () => { throw new Error("restricted document"); };
  await assert.rejects(capturePage(f.api, settings, f.fetcher), /출처는 연결됐지만/);
  assert.equal(f.calls.filter(call => call.url.endsWith("/browser/source")).length, 1);
  assert.equal(f.calls.filter(call => call.url.endsWith("/browser/content")).length, 0);
});

test("늦게 표시된 본문은 원래 URL에 한 번만 연결하고, 대기 중 탭을 바꾸면 다시 읽지 않는다", async t => {
  for (const switchTab of [false, true]) {
    const f = fixture();
    f.state.pageText = "";
    t.mock.method(globalThis, "setTimeout", (resume, delay) => {
      assert.equal(delay, 500);
      if (switchTab) f.setTab({id: 9, url: "https://example.test/other"});
      f.state.pageText = "늦게 표시된 본문";
      resume();
    });
    const pending = capturePage(f.api, settings, f.fetcher);
    if (switchTab) await assert.rejects(pending, /페이지가 이동/);
    else assert.equal((await pending).hasText, true);
    assert.equal(f.state.scriptReads, switchTab ? 1 : 2);
    assert.equal(f.calls.filter(call => call.url.endsWith("/browser/source")).length, 1);
    const bodies = f.calls.filter(call => call.url.endsWith("/browser/content"));
    assert.equal(bodies.length, switchTab ? 0 : 1);
    if (!switchTab) assert.equal(JSON.parse(bodies[0].options.body).content_text, "늦게 표시된 본문");
    t.mock.restoreAll();
  }
});
test("로컬 파일과 내부 페이지는 네트워크 요청 전에 거부한다", async () => {
  const f = fixture(); f.setTab({id: 1, url: "file:///C:/private/report.pdf"});
  await assert.rejects(capturePage(f.api, settings, f.fetcher), /일반 웹페이지/);
  f.setTab({id: 1, url: "http://127.0.0.1:8765/browser/setup?extension=" + "a".repeat(32) + "#" + "k".repeat(43)});
  await assert.rejects(capturePage(f.api, settings, f.fetcher), /일반 웹페이지/);
  assert.equal(f.calls.length, 0);
});
test("잘못된 토큰과 활성 작업 변경은 오류로 안내한다", async () => {
  for (const code of [401, 409]) {
    const f = fixture(); f.state.fail = code;
    await assert.rejects(capturePage(f.api, settings, f.fetcher), /토큰|활성 작업/);
  }
});
test("잘못된 포트는 연결을 만들지 않는다", async () => {
  const f = fixture();
  await assert.rejects(capturePage(f.api, {...settings, port: "8765/other"}, f.fetcher), /포트/);
  assert.equal(f.calls.length, 0);
});

test("자동 연결은 허용 사이트의 포그라운드 제목·주소만 저장한다", async () => {
  const {linkActiveSource} = await import("../../src/browser/extension/automatic.mjs");
  const f = fixture();
  f.setTab({id: 7, status: "complete", url: "https://example.test/a", title: "페이지"});
  let focused = true, allowed = false;
  f.api.windows = {getLastFocused: async () => ({id: 1, focused})};
  f.api.storage = {local: {get: async () => ({autoSites:["https://example.test"], ...settings})}};
  f.api.permissions = {contains: async () => allowed};
  await assert.rejects(linkActiveSource(f.api, "chrome", f.fetcher), /사이트 권한/);
  allowed = true; focused = false;
  await linkActiveSource(f.api, "chrome", f.fetcher);
  assert.equal(f.calls.length, 0);
  focused = true;
  await linkActiveSource(f.api, "chrome", f.fetcher);
  assert.equal(f.state.scriptReads, 0);
  assert.deepEqual(f.calls.map(c => new URL(c.url).pathname), ["/activity/current", "/browser/source"]);
  assert.equal(JSON.parse(f.calls[1].options.body).record_id, "12");
});

test("활성 사이트에서 본문까지 별도 허용하면 같은 작업의 출처와 본문을 보낸다", async () => {
  const {linkActiveSource} = await import("../../src/browser/extension/automatic.mjs");
  const f = fixture();
  const origin = "https://example.test";
  f.setTab({id: 7, status: "complete", url: origin + "/a", title: "페이지"});
  f.api.windows = {getLastFocused: async () => ({id: 1, focused: true})};
  f.api.storage = {local: {get: async () => ({autoSites: [origin], bodySites: [origin], ...settings})}};
  f.api.permissions = {contains: async () => true};
  await linkActiveSource(f.api, "chrome", f.fetcher);
  assert.equal(f.state.scriptReads, 1);
  assert.deepEqual(f.calls.map(c => new URL(c.url).pathname), ["/activity/current", "/browser/source", "/browser/content"]);
});

test("한 번 허용한 탭 권한으로 처음 방문한 사이트의 URL을 연결하고 본문은 별도로 검사한다", async () => {
  const {linkActiveSource} = await import("../../src/browser/extension/automatic.mjs");
  const f = fixture();
  const origin = "https://example.test";
  const tab = {id: 7, status: "loading", url: origin + "/new", title: "새 자료"};
  const local = {...settings, bodySites: [], excludedSites: []};
  let tabs = false, host = false;
  f.setTab(tab);
  f.api.windows = {getLastFocused: async () => ({id: 1, focused: true})};
  f.api.storage = {local: {get: async () => local}};
  f.api.permissions = {contains: async query => query.permissions ? tabs : host};
  const link = () => linkActiveSource(f.api, "chrome", f.fetcher);
  await link();
  assert.equal(f.calls.length, 0);

  tabs = true;
  await link();
  assert.equal(f.calls.length, 0); // 리디렉션 도중의 URL은 저장하지 않는다.
  f.setTab({...tab, status: "complete", pendingUrl: origin + "/redirect"});
  await link();
  assert.equal(f.calls.length, 0);
  tab.status = "complete";
  f.setTab(tab);
  await link();
  assert.deepEqual(f.calls.map(call => new URL(call.url).pathname), ["/activity/current", "/browser/source"]);
  assert.equal(JSON.parse(f.calls[1].options.body).url, tab.url);
  assert.equal(JSON.parse(f.calls[1].options.body).record_id, "12");
  assert.equal(f.state.scriptReads, 0);
  local.bodySites = [origin];
  f.setTab({...tab, status: "complete"});
  await link();
  assert.equal(f.state.scriptReads, 0);  // 본문에 동의했던 사이트여도 호스트 권한이 회수되면 URL만 처리한다.
  host = true;
  await link();
  assert.equal(f.state.scriptReads, 1);
  assert.equal(new URL(f.calls.at(-1).url).pathname, "/browser/content");

  const existing = f.calls.length;
  local.excludedSites = [origin];
  await link();
  local.excludedSites = [];
  f.setTab({...tab, incognito: true});
  await link();
  f.setTab({...tab, url: "file:///example.pdf"});
  await link();
  tabs = false;
  f.setTab(tab);
  await link();
  assert.equal(f.calls.length, existing);
});

test("작업 ID 대기 중에는 DOM을 읽지 않고 같은 방문이 확정된 뒤 한 번만 저장한다", async t => {
  for (const sameVisit of [true, false]) {
    const f = fixture();
    let pending = true;
    const fetcher = (url, options) => {
      if (!url.endsWith("/activity/current")) return f.fetcher(url, options);
      return {ok: true, json: async () => ({ok: true, error: null, data: {
        collection_status: "collecting", record_id: pending ? null : "12", window: {process_name: "chrome.exe"},
        timing: {started_at: pending || sameVisit ? "first" : "other", active_duration_ms: pending ? 450 : 2000},
      }})};
    };
    t.mock.method(globalThis, "setTimeout", (resume, delay) => {
      assert.equal(delay, 1550);
      assert.equal(f.state.scriptReads, 0);
      pending = false;
      resume();
    });
    const result = capturePage(f.api, settings, fetcher);
    if (sameVisit) assert.equal((await result).recordId, "12");
    else await assert.rejects(result, /활성 작업이 바뀌었습니다/);
    assert.equal(f.state.scriptReads, Number(sameVisit));
    t.mock.restoreAll();
  }
});

test("서버가 같은 제목의 URL 전환으로 시작한 방문만 다시 연결한다", async t => {
  for (const sameVisit of [true, false]) {
    const f = fixture();
    const posts = [];
    let split = false;
    const fetcher = async (url, options) => {
      if (url.endsWith("/browser/source")) {
        posts.push(JSON.parse(options.body).record_id);
        if (!split) {
          split = true;
          return {ok: false, status: 409,
            headers: new Headers({"X-ContextTrace-Visit-Start": "split", "Retry-After": "2"}),
            json: async () => ({ok: false, data: null, error: {code: "HTTP_ERROR", message: "요청을 처리할 수 없습니다."}})};
        }
      }
      if (url.endsWith("/activity/current") && split) {
        return {ok: true, json: async () => ({ok: true, error: null, data: {
          collection_status: "collecting", record_id: "15", window: {process_name: "chrome.exe"},
          timing: {started_at: sameVisit ? "split" : "unrelated", active_duration_ms: 2000},
        }})};
      }
      return f.fetcher(url, options);
    };
    t.mock.method(globalThis, "setTimeout", (resume, delay) => { assert.equal(delay, 2000); resume(); });
    const result = capturePage(f.api, settings, fetcher, "chrome", {includeBody: false});
    if (sameVisit) await result;
    else await assert.rejects(result, /활성 작업이 바뀌었습니다/);
    assert.deepEqual(posts, sameVisit ? ["12", "15"] : ["12"]);
    t.mock.restoreAll();
  }
});

test("방문 관측의 남은 시간만 기다리되 같은 주소의 탭이 다른 창으로 옮겨졌으면 포기한다", async t => {
  for (const [header, delay, moved] of [["4", 4, false], ["1", 1, true], ["0", 2000, false],
    ["2001", 2000, false], ["1.5", 2000, false]]) {
    const f = fixture();
    const tab = {windowId: 3, id: 7, url: "https://example.test/article", title: "기사"};
    f.setTab(tab);
    const posts = [];
    const fetcher = async (url, options) => {
      if (url.endsWith("/browser/source")) {
        posts.push(JSON.parse(options.body));
        if (posts.length === 1) return {ok: false, status: 409, headers: new Headers({
          "X-ContextTrace-Visit-Start": "split", "X-ContextTrace-Visit-Remaining-Ms": header,
        })};
        return {ok: true, json: async () => ({ok: true, error: null, data: {id: 3, activity_record_id: 15}})};
      }
      if (url.endsWith("/activity/current") && posts.length) {
        return {ok: true, json: async () => ({ok: true, error: null, data: {
          collection_status: "collecting", record_id: "15", window: {process_name: "chrome.exe"},
          timing: {started_at: "split", active_duration_ms: 2000},
        }})};
      }
      return f.fetcher(url, options);
    };
    t.mock.method(globalThis, "setTimeout", (resume, wait) => {
      assert.equal(wait, delay);
      if (moved) f.setTab({...tab, windowId: 4});
      resume();
    });
    const checkpoint = {visitId: "a".repeat(32)};
    const result = capturePage(f.api, settings, fetcher, "chrome", {includeBody: false, checkpoint});
    if (moved) await assert.rejects(result, /이동/);
    else assert.equal((await result).recordId, "15");
    assert.equal(posts[0].visit_id, "a".repeat(32));
    assert.deepEqual(posts.map(post => post.record_id), moved ? ["12"] : ["12", "15"]);
    if (!moved) assert.ok(!("visit_id" in posts[1]));
    t.mock.restoreAll();
  }
});


test("수동 연결도 이미 열린 브라우저 창에서 방금 바뀐 탭은 2초 뒤 확인한다", async t => {
  const f = fixture();
  t.mock.method(globalThis, "setTimeout", (resume, delay) => {
    assert.equal(delay, 2000);
    assert.equal(f.state.scriptReads, 0);
    f.setTab({id: 8, url: "https://example.test/new"});
    resume();
  });
  await assert.rejects(capturePage(f.api, settings, f.fetcher, "chrome", {waitForPage: true}), /이동/);
  assert.equal(f.calls.length, 1);
  assert.equal(f.state.scriptReads, 0);
});
