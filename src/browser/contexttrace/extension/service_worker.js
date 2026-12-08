"use strict";

const NATIVE_HOST = "com.contexttrace.auth";
const API_BASE = "http://127.0.0.1:8765";
const MAX_CAPTURED_URL_LENGTH = 4096;
const MAX_CAPTURED_TITLE_LENGTH = 500;
const MAX_CAPTURED_TEXT_LENGTH = 100000;
const recentCaptures = new Map();
const MIN_VIEW_MS = 2000;

function getToken() {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendNativeMessage(NATIVE_HOST, { type: "get_token" }, (response) => {
      if (chrome.runtime.lastError) {
        reject(new Error("ContextTrace native host is not available"));
        return;
      }
      if (!response || response.ok !== true || typeof response.token !== "string") {
        reject(new Error("ContextTrace authentication is unavailable"));
        return;
      }
      resolve(response.token);
    });
  });
}

// 응답 리디렉션을 따라가며 토큰이나 페이지 내용을 다른 주소로 보내지 않는다.
async function apiPost(path, payload, token) {
  const response = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Authorization": `Bearer ${token}`
    },
    body: JSON.stringify(payload),
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(10000)
  });
  if (path === "/browser/source" && response.status === 409) {
    const startedAt = response.headers?.get("X-ContextTrace-Visit-Start");
    if (startedAt && (await response.json()).detail === "Browser visit is pending") return {pendingVisit: startedAt};
  }
  if (!response.ok) throw new Error(`ContextTrace API returned ${response.status}`);
  return response.json();
}

// DOM을 읽기 전과 전송 직전에 Backend와 Chrome 양쪽에서 같은 활성 작업을 확인한다.
async function currentChromeActivity(sender) {
  if (sender.frameId !== 0 || !sender.tab?.active || sender.tab.incognito ||
      !/^https?:\/\//i.test(sender.url || "")) return null;
  const response = await fetch(API_BASE + "/activity/current", {
    cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000)
  });
  if (!response.ok) return null;
  const body = await response.json();
  const activity = body?.data;
  if (body?.ok !== true || body.error !== null || activity?.collection_status !== "collecting" ||
      activity.window?.process_name?.toLowerCase() !== "chrome.exe") return null;
  const win = await chrome.windows.getLastFocused({populate: true});
  const tab = win.tabs?.find(tab => tab.active);
  if (!win.focused || win.incognito || win.id !== sender.tab.windowId || !tab || tab.incognito ||
      tab.id !== sender.tab.id || tab.url !== sender.url || (tab.pendingUrl && tab.pendingUrl !== tab.url)) return null;
  return activity;
}

function savedId(activity) {
  return typeof activity?.record_id === "string" && /^[1-9]\d*$/.test(activity.record_id) ? activity.record_id : null;
}

// 페이지 로드 직후에는 창 ID가 먼저 생긴 경우에도 같은 탭에서 2초 머문 뒤 본문을 읽는다.
async function eligibleVisit(sender) {
  const first = await currentChromeActivity(sender);
  const recordId = savedId(first);
  const startedAt = first?.timing?.started_at;
  if (!recordId && !(first?.record_id === null && startedAt)) return null;
  await new Promise(resolve => setTimeout(resolve, MIN_VIEW_MS));
  const current = await currentChromeActivity(sender);
  if (!current || (startedAt && current.timing?.started_at !== startedAt)
      || current.window.process_id !== first.window.process_id || current.window.window_title !== first.window.window_title
      || (recordId && current.record_id !== recordId)) return null;
  return savedId(current);
}

async function capturePage(message, sender) {
  if (typeof message.url !== "string" || message.url !== sender.url || message.url.length > MAX_CAPTURED_URL_LENGTH ||
      typeof message.page_title !== "string" || typeof message.content_text !== "string" ||
      typeof message.recordId !== "string" || !/^[1-9]\d*$/.test(message.recordId)) return;
  const token = await getToken();
  if (savedId(await currentChromeActivity(sender)) !== message.recordId) return;
  const tabId = sender.tab.id;
  // 같은 문서라도 다른 방문이면 새 작업에 연결한다.
  const previous = recentCaptures.get(tabId);
  if (sender.documentId && previous?.documentId === sender.documentId &&
      previous.recordId === message.recordId) return true;
  const saveSource = recordId => apiPost("/browser/source", {
    browser: "chrome",
    url: message.url,
    page_title: message.page_title.slice(0, MAX_CAPTURED_TITLE_LENGTH),
    record_id: recordId
  }, token);
  let source = await saveSource(message.recordId);
  if (source?.pendingVisit) {
    // 같은 제목의 URL 이동으로 서버가 지정한 새 방문만 확인한다.
    await new Promise(resolve => setTimeout(resolve, MIN_VIEW_MS));
    const current = await currentChromeActivity(sender);
    const nextId = savedId(current);
    if (!nextId || current.timing?.started_at !== source.pendingVisit) return;
    if (!sender.documentId || !await chrome.tabs.sendMessage(tabId, {type: "confirm_view"},
        {documentId: sender.documentId})) return;
    source = await saveSource(nextId);
  }
  const sourceId = source?.data?.id;
  const linkedId = source?.data?.activity_record_id;
  if (source?.ok !== true || source.error !== null || !Number.isSafeInteger(sourceId) || sourceId < 1 ||
      typeof linkedId !== "string" || !/^[1-9]\d*$/.test(linkedId)) return;

  // 제목이 같은 다른 URL로 이동하면 서버가 작업을 나눈다. 확정된 작업에서만 본문을 보낸다.
  if (savedId(await currentChromeActivity(sender)) !== linkedId) return;
  await apiPost("/browser/content", {
    browser_source_id: sourceId,
    content_text: message.content_text.slice(0, MAX_CAPTURED_TEXT_LENGTH)
  }, token);
  if (sender.documentId) recentCaptures.set(tabId, {documentId: sender.documentId, recordId: linkedId});
  return true;
}

chrome.tabs.onRemoved.addListener(tabId => recentCaptures.delete(tabId));
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type === "can_capture") {
    eligibleVisit(sender).then(sendResponse, () => sendResponse(null));
    return true;
  }
  if (message?.type === "capture_page") {
    capturePage(message, sender).then(saved => sendResponse(saved === true), () => sendResponse(false));
    return true;
  }
});

chrome.runtime.onInstalled.addListener(() => {
  // Trigger a connection check; no token is displayed or stored in extension storage.
  getToken().catch(() => {});
});
