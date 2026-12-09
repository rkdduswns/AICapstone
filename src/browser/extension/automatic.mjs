import {CaptureError, capturePage} from "./capture.mjs";

/** tabs 권한은 URL·제목에만 사용한다. 본문은 사이트별 허용과 실제 호스트 권한이 모두 필요하다. */
export async function automaticSiteAccess(api, url) {
  const [{autoSites = [], bodySites = [], excludedSites = []}, allSites] = await Promise.all([
    api.storage.local.get(["autoSites", "bodySites", "excludedSites"]),
    api.permissions.contains({permissions: ["tabs"]}),
  ]);
  const configured = autoSites.includes(url.origin);
  const body = bodySites.includes(url.origin);
  const excluded = excludedSites.includes(url.origin);
  const host = (configured || body) &&
    await api.permissions.contains({origins: [url.protocol + "//" + url.hostname + "/*"]});
  const enabled = !excluded && (allSites || (configured && host));
  return {allSites, enabled, body: enabled && body && host, missingHost: !excluded && configured && !allSites && !host};
}

/** 현재 브라우저의 전경 탭이 계속 허용될 때만 그 작업에 자동 연결한다. */
export async function linkActiveSource(api, browser, fetcher = fetch, isCurrent = () => true) {
  async function active() {
    if (!isCurrent()) return;
    const win = await api.windows.getLastFocused();
    if (!win.focused || win.incognito) return;
    const [tab] = await api.tabs.query({windowId: win.id, active: true});
    if (!tab?.url || tab.incognito) return;
    const url = new URL(tab.url);
    if (!["https:", "http:"].includes(url.protocol)) return;
    const access = await automaticSiteAccess(api, url);
    if (access.missingHost) {
      throw new CaptureError("브라우저에서 사이트 권한이 해제되었습니다. 이 사이트 자동 연결을 다시 켜 주세요.");
    }
    if (!access.enabled || !isCurrent()) return;
    // URL은 로딩 중에도 연결한다. DOM은 로드 완료 이벤트 이후에만 읽는다.
    return {tab, includeBody: access.body && tab.status === "complete"};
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
  const result = await capturePage(api, settings, fetcher, browser, {includeBody: first.includeBody, activeTab});
  return {...result, requestedBody: first.includeBody};
}
