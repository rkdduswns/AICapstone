import {CaptureError, capturePage} from "./capture.mjs";

/** 기존 사이트 허용은 URL·제목에만 적용하고, 본문은 별도로 허용한 사이트에서만 읽는다. */
export async function linkActiveSource(api, browser, fetcher = fetch, isCurrent = () => true) {
  async function active() {
    if (!isCurrent()) return;
    const win = await api.windows.getLastFocused();
    if (!win.focused || win.incognito) return;
    const [tab] = await api.tabs.query({windowId: win.id, active: true});
    if (!tab?.url || tab.incognito || tab.status !== "complete") return;
    const url = new URL(tab.url);
    if (!["https:", "http:"].includes(url.protocol)) return;
    const {autoSites = [], bodySites = []} = await api.storage.local.get(["autoSites", "bodySites"]);
    if (!autoSites.includes(url.origin)) return;
    if (!await api.permissions.contains({origins: [url.protocol + "//" + url.hostname + "/*"]})) {
      throw new CaptureError("브라우저에서 사이트 권한이 해제되었습니다. 이 사이트 자동 연결을 다시 켜 주세요.");
    }
    if (!isCurrent()) return;
    return {tab, includeBody: bodySites.includes(url.origin)};
  }
  const first = await active();
  if (!first) return;
  const settings = await api.storage.local.get({port: 8765, token: ""});
  // 작업을 확인하는 동안 탭·사이트 권한·본문 허용 상태가 바뀌면 전송을 중지한다.
  async function activeTab() {
    const current = await active();
    if (current?.tab.id === first.tab.id && current.tab.url === first.tab.url
        && current.includeBody === first.includeBody) return current.tab;
  }
  return capturePage(api, settings, fetcher, browser, {includeBody: first.includeBody, activeTab});
}
