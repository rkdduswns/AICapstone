import {captureErrorMessage} from "./capture.mjs";
import {linkActiveSource} from "./automatic.mjs";

/** 브라우저 이벤트가 겹치면 마지막 활성 탭을 한 번 더 확인한다. 실패한 전송은 쌓지 않는다. */
let running = false, changed = false;
async function update() {
  changed = true;
  if (running) return;
  running = true;
  try {
    do {
      changed = false;
      // 최근에 시도한 결과 한 건만 브라우저 세션 동안 표시한다. 주소·작업 ID·본문은 넣지 않는다.
      let notice;
      try {
        const result = await linkActiveSource(chrome, /Edg\//.test(navigator.userAgent) ? "edge" : "chrome");
        if (result) notice = result.hasText ? "URL과 본문을 연결했습니다." : "URL을 연결했습니다.";
      } catch (error) {
        notice = captureErrorMessage(error);
      }
      if (notice) await chrome.storage.session.set({automaticNotice: notice});
    } while (changed);
  } finally { running = false; }
}
chrome.tabs.onActivated.addListener(update);
chrome.tabs.onUpdated.addListener((_id, change, tab) => {
  // 문서 재로드 없는 페이지 이동도 새 URL로 연결한다.
  if (tab.active && (change.url || change.status === "complete")) update();
});
chrome.windows.onFocusChanged.addListener(update);
// 상태를 팝업에 전달하기 위한 세션 저장은 새 캡처를 일으키지 않는다.
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && ["token", "port", "autoSites", "bodySites"].some(key => key in changes)) update();
});
