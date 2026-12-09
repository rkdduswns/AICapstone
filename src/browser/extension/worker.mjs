import {captureErrorMessage, capturePage} from "./capture.mjs";
import {linkActiveSource} from "./automatic.mjs";

// 첫 설치와 이전 버전에서 아직 연결하지 않은 프로필에만 설정을 한 번 안내한다.
chrome.runtime.onInstalled.addListener(async ({reason}) => {
  if (reason !== "install" && reason !== "update") return;
  const {token, setupPromptShown} = await chrome.storage.local.get(["token", "setupPromptShown"]);
  if (token || setupPromptShown) return;
  await chrome.storage.local.set({setupPromptShown: true});
  await chrome.tabs.create({url: chrome.runtime.getURL("popup.html?setup")});
});

/** 탭·창이 바뀌면 앞선 전송을 취소하고, 마지막 변화 후 2초 머문 페이지 한 건만 확인한다. */
let timer, revision = 0;
function update() {
  const visit = ++revision;
  clearTimeout(timer);
  timer = setTimeout(async () => {
    const current = () => visit === revision;
    let notice;
    try {
      const browser = /Edg\//.test(navigator.userAgent) ? "edge" : "chrome";
      const result = await linkActiveSource(chrome, browser, fetch, current);
      if (result) notice = result.hasText ? "URL과 본문을 연결했습니다." :
        result.requestedBody ? "URL을 연결했습니다. 저장할 수 있는 본문을 찾지 못했습니다." : "URL을 연결했습니다.";
    } catch (error) {
      notice = captureErrorMessage(error);
    }
    // 이미 떠난 탭의 실패나 주소·작업 ID·본문을 세션에 남기지 않는다.
    if (current() && notice) await chrome.storage.session.set({automaticNotice: notice});
  }, 2000);
}
chrome.tabs.onActivated.addListener(update);
chrome.tabs.onUpdated.addListener((_id, change, tab) => {
  // 문서 재로드 없는 페이지 이동도 새 URL로 연결한다.
  if (tab.active && (change.url || change.status)) update();
});
chrome.windows.onFocusChanged.addListener(update);
// 브라우저 설정에서 권한을 회수해도 대기 중인 자동 전송을 즉시 무효화한다.
chrome.permissions.onAdded.addListener(update);
chrome.permissions.onRemoved.addListener(update);
// 상태를 팝업에 전달하기 위한 세션 저장은 새 캡처를 일으키지 않는다.
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && ["token", "port", "autoSites", "bodySites", "excludedSites"].some(key => key in changes)) update();
});

/** 팝업을 닫아도 사용자가 선택한 탭의 연결은 워커가 마친다. 원래 창과 URL이 계속 전경일 때만 진행한다. */
async function captureRequestedTab(message) {
  const activeTab = async () => {
    const win = await chrome.windows.getLastFocused();
    if (!win.focused || win.incognito || win.id !== message.windowId) return;
    const [tab] = await chrome.tabs.query({active: true, windowId: win.id});
    if (tab?.id === message.tabId && tab.url === message.url && !tab.incognito) return tab;
  };
  const settings = await chrome.storage.local.get({port: 8765, token: ""});
  const browser = /Edg\//.test(navigator.userAgent) ? "edge" : "chrome";
  return capturePage(chrome, settings, fetch, browser, {includeBody: message.body, activeTab, waitForPage: true});
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message?.type !== "capture-active" || typeof message.body !== "boolean" ||
      sender.id !== chrome.runtime.id || sender.url?.split("?")[0] !== chrome.runtime.getURL("popup.html")) return;
  captureRequestedTab(message).then(result => reply({result}), error => reply({error: captureErrorMessage(error)}));
  return true; // 비동기 응답을 마칠 때까지 Chrome이 메시지 채널을 유지한다.
});
