export const validCode = /^[A-Za-z0-9_-]{43}$/;

export function isSetupPage(url) {
  return url.protocol === "http:" && url.hostname === "127.0.0.1" && url.pathname === "/browser/setup";
}

export function setupLanding(address, extensionId) {
  if (typeof address !== "string") return;
  const match = /^http:\/\/127\.0\.0\.1(?::([1-9]\d{0,4}))?\/browser\/setup\?extension=([a-p]{32})#([A-Za-z0-9_-]{43})$/.exec(address);
  if (!match || match[2] !== extensionId) return;
  const port = Number(match[1] || 80);
  if (port <= 65535) return {port, code: match[3]};
}

export async function pendingInstallerTab(api) {
  const tabs = await api.tabs.query({url: "http://127.0.0.1/browser/setup*"});
  return tabs.find(tab => !tab.incognito && setupLanding(tab.url, api.runtime.id));
}

export async function activateInstallerTab(api) {
  const pending = await pendingInstallerTab(api);
  if (!pending) return false;
  let tab;
  try {
    tab = await api.tabs.get(pending.id);
  } catch {
    return false; // 설치 탭이 닫혔으면 일반 설정 안내로 돌아간다.
  }
  if (!tab || tab.incognito || tab.url !== pending.url || (tab.pendingUrl && tab.pendingUrl !== tab.url)) return false;
  try {
    await api.tabs.update(tab.id, {active: true});
    if (Number.isInteger(tab.windowId)) await api.windows.update(tab.windowId, {focused: true});
  } catch {} // 창 전환이 잠시 거부돼도 설치 탭의 연결 요청은 유효하다.
  return true;
}

// 다른 탭의 URL이나 페이지 메시지의 필드로 대상·코드·포트를 지정할 수 없다.
export async function openInstallerTab(api, sender) {
  if (sender.id !== api.runtime.id || sender.frameId !== 0 || sender.tab?.incognito ||
      !Number.isInteger(sender.tab?.id) || sender.tab.url !== sender.url) return;
  const setup = setupLanding(sender.url, api.runtime.id);
  if (!setup) return;
  const tab = await api.tabs.get(sender.tab.id);
  if (tab.incognito || tab.url !== sender.url || (tab.pendingUrl && tab.pendingUrl !== tab.url)) return;
  await api.tabs.update(tab.id, {url: api.runtime.getURL("onboarding.html") + "#" + setup.port + "/" + setup.code});
  return true;
}
