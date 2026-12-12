import {CaptureError, capturePage} from "./capture.mjs";
import {isSetupPage} from "./installer.mjs";

export const webHosts = ["https://*/*", "http://*/*"];

/** 모든 본문 저장도 사용자 설정과 브라우저가 현재 부여한 권한을 함께 확인한다. */
export async function automaticSiteAccess(api, url) {
  const [{autoSites = [], bodySites = [], excludedSites = [], bodyExcludedSites = [], globalBody = false, allUrls, setupPending}, tabsAllowed] = await Promise.all([
    api.storage.local.get(["autoSites", "bodySites", "excludedSites", "bodyExcludedSites", "globalBody", "allUrls", "setupPending"]),
    api.permissions.contains({permissions: ["tabs"]}),
  ]);
  const allSites = tabsAllowed && allUrls !== false;
  const allBodies = globalBody === true && allSites && await api.permissions.contains({origins: webHosts});
  if (!url) return {allSites, allBodies};
  // 기존 사이트별 '주소만' 설정도 전체 본문 저장보다 우선한다.
  const configured = autoSites.includes(url.origin);
  const body = !bodyExcludedSites.includes(url.origin) && (bodySites.includes(url.origin) || (allBodies && !configured));
  const excluded = excludedSites.includes(url.origin);
  const host = (configured || body) &&
    await api.permissions.contains({origins: [url.protocol + "//" + url.hostname + "/*"]});
  const enabled = !setupPending && !excluded && (allSites || (configured && host));
  return {allSites, allBodies, enabled, body: enabled && body && host, missingHost: !excluded && configured && !allSites && !host};
}

/** 로딩 중의 중간 주소와 백그라운드 창은 후보에 넣지 않는다. */
export async function focusedSource(api) {
  const win = await api.windows.getLastFocused();
  if (!win.focused || win.incognito) return;
  const [tab] = await api.tabs.query({windowId: win.id, active: true});
  if (!tab?.url || tab.incognito || tab.status !== "complete" || tab.pendingUrl ||
      (tab.windowId !== undefined && tab.windowId !== win.id)) return;
  const url = new URL(tab.url);
  if (!["https:", "http:"].includes(url.protocol) || isSetupPage(url)) return;
  const access = await automaticSiteAccess(api, url);
  if (access.missingHost) {
    throw new CaptureError("브라우저에서 사이트 권한이 해제되었습니다. 이 사이트 자동 연결을 다시 켜 주세요.");
  }
  if (access.enabled) return {tab, includeBody: access.body};
}

export function samePage(left, right) {
  return Boolean(left && right && left.tab.windowId === right.tab.windowId &&
    left.tab.id === right.tab.id && left.tab.url === right.tab.url
    && left.includeBody === right.includeBody);
}

/** 현재 브라우저의 전경 탭이 계속 허용될 때만 그 작업에 자동 연결한다. */
export async function linkActiveSource(api, browser, fetcher = fetch, isCurrent = () => true,
    first, checkpoint) {
  if (!isCurrent()) return;
  first ??= await focusedSource(api);
  if (!first) return;
  const settings = await api.storage.local.get({port: 8765, token: ""});
  // 작업을 확인하는 동안 탭·사이트 권한·본문 허용 상태가 바뀌면 전송을 중지한다.
  async function activeTab() {
    if (!isCurrent()) return;
    const current = await focusedSource(api);
    if (isCurrent() && samePage(current, first)) return current.tab;
  }
  const result = await capturePage(api, settings, fetcher, browser, {includeBody: first.includeBody, activeTab, checkpoint});
  if (result) return {...result, requestedBody: first.includeBody};
}
