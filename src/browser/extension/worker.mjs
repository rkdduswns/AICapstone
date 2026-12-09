import {captureErrorMessage} from "./capture.mjs";
import {linkActiveSource} from "./automatic.mjs";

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
      if (result) notice = result.hasText ? "URL과 본문을 연결했습니다." : "URL을 연결했습니다.";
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
