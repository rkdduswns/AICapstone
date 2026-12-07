"use strict";

const NATIVE_HOST = "com.contexttrace.auth";
const API_BASE = "http://127.0.0.1:8765";
const MAX_CAPTURED_URL_LENGTH = 4096;
const MAX_CAPTURED_TITLE_LENGTH = 500;
const MAX_CAPTURED_TEXT_LENGTH = 100000;
const recentCaptures = new Map();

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
  if (!response.ok) throw new Error(`ContextTrace API returned ${response.status}`);
  return response.json();
}

// DOM을 읽기 전과 전송 직전에 Backend와 Chrome 양쪽에서 같은 활성 작업을 확인한다.
async function currentChromeRecord(sender) {
  if (sender.frameId !== 0 || !sender.tab?.active || sender.tab.incognito ||
      !/^https?:\/\//i.test(sender.url || "")) return null;
  const response = await fetch(API_BASE + "/activity/current", {
    cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000)
  });
  if (!response.ok) return null;
  const body = await response.json();
  const activity = body?.data;
  if (body?.ok !== true || body.error !== null || activity?.collection_status !== "collecting" ||
      activity.window?.process_name?.toLowerCase() !== "chrome.exe" ||
      typeof activity.record_id !== "string" || !/^[1-9]\d*$/.test(activity.record_id)) return null;
  const win = await chrome.windows.getLastFocused({populate: true});
  const tab = win.tabs?.find(tab => tab.active);
  if (!win.focused || win.incognito || win.id !== sender.tab.windowId || !tab || tab.incognito ||
      tab.id !== sender.tab.id || tab.url !== sender.url || (tab.pendingUrl && tab.pendingUrl !== tab.url)) return null;
  return activity.record_id;
}

async function capturePage(message, sender) {
  if (typeof message.url !== "string" || message.url !== sender.url || message.url.length > MAX_CAPTURED_URL_LENGTH ||
      typeof message.page_title !== "string" || typeof message.content_text !== "string" ||
      typeof message.recordId !== "string" || !/^[1-9]\d*$/.test(message.recordId)) return;
  const token = await getToken();
  if (await currentChromeRecord(sender) !== message.recordId) return;
  // 독립 출처 계약을 유지한다. 확인한 ID는 작업 전환을 감지하는 용도로만 사용한다.
  const tabId = sender.tab.id;
  if (sender.documentId && recentCaptures.get(tabId) === sender.documentId) return;
  const source = await apiPost("/browser/source", {
    browser: "chrome",
    url: message.url,
    page_title: message.page_title.slice(0, MAX_CAPTURED_TITLE_LENGTH)
  }, token);
  const sourceId = source?.data?.id;
  if (!Number.isSafeInteger(sourceId) || sourceId < 1) throw new Error("Invalid source response");

  if (await currentChromeRecord(sender) !== message.recordId) return;
  await apiPost("/browser/content", {
    browser_source_id: sourceId,
    content_text: message.content_text.slice(0, MAX_CAPTURED_TEXT_LENGTH)
  }, token);
  if (sender.documentId) recentCaptures.set(tabId, sender.documentId);
  return true;
}

chrome.tabs.onRemoved.addListener(tabId => recentCaptures.delete(tabId));
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type === "can_capture") {
    currentChromeRecord(sender).then(sendResponse, () => sendResponse(null));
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
