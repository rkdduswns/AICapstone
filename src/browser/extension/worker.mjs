import {beginBrowserVisit, CaptureError, captureErrorMessage, capturePage} from "./capture.mjs";
import {focusedSource, linkActiveSource, samePage} from "./automatic.mjs";
import {activateInstallerTab, openInstallerTab} from "./installer.mjs";

let installerHandoff;
// 첫 설치와 이전 버전에서 아직 연결하지 않은 프로필에만 설정을 한 번 안내한다.
chrome.runtime.onInstalled.addListener(async ({reason}) => {
  if (reason !== "install" && reason !== "update") return;
  await startProfile();
  if (await activateInstallerTab(chrome) || await installerHandoff) return;
  const {token, setupPromptShown} = await chrome.storage.local.get(["token", "setupPromptShown"]);
  if (token || setupPromptShown) return;
  await chrome.storage.local.set({setupPromptShown: true});
  await chrome.tabs.create({url: chrome.runtime.getURL("popup.html?setup")});
});

const ALARM = "check-focused-source";
const DWELL_MS = 2000;
const POLL_MS = 1000;
const FOCUS_RETRY_MS = 150;
let timer, revision = 0, watching = false, windowId, watchedTab, lastNotice;

async function showNotice(message) {
  if (!message || message === lastNotice) return;
  lastNotice = message;
  await chrome.storage.session.set({automaticNotice: message});
}

function stop() {
  revision++;
  clearTimeout(timer);
  watching = false;
  windowId = undefined;
  watchedTab = undefined;
}

// 주소·본문은 저장하지 않고 이 전경 방문의 작업과 본문 지문만 메모리에서 비교한다.
async function update(expected) {
  stop();
  const visit = revision;
  const current = () => visit === revision;
  watching = true;
  windowId = expected?.windowId;
  const settings = await chrome.storage.local.get({port: 8765, token: ""});
  if (!current()) return;
  if (!settings.token) { stop(); return; }
  const browser = /Edg\//.test(navigator.userAgent) ? "edge" : "chrome";
  async function check(previous, checkpoint, failures) {
    if (!current()) return;
    let page;
    try {
      page = await focusedSource(chrome);
      if (!current()) return;
      // 창 전환 알림보다 탭 조회 결과가 늦게 바뀌기도 한다. 이전 창을 연결하지 않고 짧게 다시 확인한다.
      if (!previous && expected && (!page || expected.windowId !== page.tab.windowId ||
          (expected.tabId !== undefined && expected.tabId !== page.tab.id))) {
        if (failures < 3) timer = setTimeout(() => check(undefined, checkpoint, failures + 1), FOCUS_RETRY_MS);
        // 완료 이벤트 뒤에도 임시 주소가 남을 수 있다. 한 차례 더 기다린 뒤 오래된 이벤트를 버린다.
        else if (failures === 3 && !page) timer = setTimeout(() => check(undefined, checkpoint, failures + 1), POLL_MS);
        else timer = setTimeout(() => update(), POLL_MS);
        return;
      }
      if (!page && previous && !checkpoint.recordId) {
        // 첫 저장 직전 전경이나 최종 주소가 불명확하면 후보를 버리고 2초를 처음부터 다시 잰다.
        return update({windowId: previous.tab.windowId, tabId: previous.tab.id});
      }
      if (!page) { stop(); return; }
      windowId = page.tab.windowId;
      watchedTab = page.tab;
      if (!samePage(page, previous)) {
        // 탭 이벤트를 받지 못한 SPA 주소 변경에도 새 주소에서 온전히 2초 체류했는지 확인한다.
        const next = {};
        timer = setTimeout(() => check(page, next, 0), DWELL_MS);
        // 서버의 방문 확인이 늦어져도 저장은 기다리지 않는다. 다른 창·탭으로 옮긴 뒤의 응답은 버린다.
        beginBrowserVisit(settings, browser).then(visitId => {
          if (current() && visitId && !next.recordId) next.visitId = visitId;
        });
        return;
      }
      const result = await linkActiveSource(chrome, browser, fetch, current, page, checkpoint);
      if (!current()) return;
      if (result) await showNotice(result.hasText ? "URL과 본문을 연결했습니다." :
        result.requestedBody ? "URL을 연결했습니다. 저장할 수 있는 본문을 찾지 못했습니다." : "URL을 연결했습니다.");
      failures = 0;
    } catch (error) {
      if (!current()) return;
      await showNotice(captureErrorMessage(error));
      failures++;
    }
    if (!current()) return;
    // 서버가 재시작되거나 OS 작업 전환과 겹쳐도 같은 전경 페이지를 다음 알람까지 방치하지 않는다.
    const delay = failures >= 3 ? 3000 : POLL_MS;
    timer = setTimeout(() => check(page, checkpoint, failures), delay);
  }
  await check(undefined, {}, 0);
}

// MV3 워커가 멈췄거나 초기 탭 이벤트가 없더라도, 자동 연결을 켠 프로필만 다시 확인한다.
let configuration = 0;
async function configure() {
  const version = ++configuration;
  const [settings, tabsAllowed] = await Promise.all([
    chrome.storage.local.get(["token", "autoSites", "allUrls"]), chrome.permissions.contains({permissions: ["tabs"]}),
  ]);
  if (version !== configuration) return;
  if (settings.token && ((tabsAllowed && settings.allUrls !== false) || settings.autoSites?.length)) {
    const alarm = await chrome.alarms.get(ALARM);
    if (version !== configuration) return;
    if (!alarm) await chrome.alarms.create(ALARM, {periodInMinutes: 0.5});
  } else {
    await chrome.alarms.clear(ALARM);
  }
  if (version === configuration) await update();
}
async function startProfile() {
  // 웹페이지에 주입한 스크립트에는 연결 키와 설정에 접근할 권한이 필요하지 않다.
  await chrome.storage.local.setAccessLevel({accessLevel: "TRUSTED_CONTEXTS"});
  // 이전 버전의 탭 권한을 명시적 범위로 옮긴다. 이후 새 권한 요청만으로 수집이 켜지지 않는다.
  const {allUrls} = await chrome.storage.local.get("allUrls");
  if (allUrls === undefined) {
    await chrome.storage.local.set({allUrls: await chrome.permissions.contains({permissions: ["tabs"]})});
  }
  await configure();
}
chrome.runtime.onStartup.addListener(startProfile);
chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === ALARM && !watching) return update();
});
chrome.tabs.onActivated.addListener(info => {
  if ((windowId === undefined || info.windowId === windowId) &&
      (!watchedTab || info.tabId !== watchedTab.id)) return update(info);
});
chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  if (!tab.active || (windowId !== undefined && tab.windowId !== windowId) || !(change.url || change.status)) return;
  if (change.status === "loading") return stop();
  // 같은 탭의 완료 이벤트가 중복돼도 체류 시간이나 진행 중인 본문 연결을 초기화하지 않는다.
  if (watchedTab?.id === tabId && watchedTab.url === tab.url && tab.status === "complete" && !tab.pendingUrl) return;
  return update({windowId: tab.windowId, tabId});
});
chrome.windows.onFocusChanged.addListener(async id => {
  if (id === chrome.windows.WINDOW_ID_NONE) return stop();
  // 같은 창에 대한 중복 알림은 실제 전경 탭과 주소가 유지될 때만 무시한다.
  if (watching && windowId === id && watchedTab) {
    const visit = revision;
    const page = await focusedSource(chrome).catch(() => undefined);
    if (visit !== revision) return;
    if (page && page.tab.windowId === id && page.tab.id === watchedTab.id && page.tab.url === watchedTab.url) return;
  }
  return update({windowId: id});
});
// 브라우저 설정에서 권한을 회수해도 대기 중인 자동 전송을 즉시 무효화한다.
function settingsChanged() {
  stop();
  return configure();
}
chrome.permissions.onAdded.addListener(settingsChanged);
chrome.permissions.onRemoved.addListener(async removed => {
  stop();
  if (removed.permissions?.includes("tabs")) {
    await chrome.storage.local.set({allUrls: false, globalBody: false});
  } else if (removed.origins?.some(origin => origin === "https://*/*" || origin === "http://*/*")) {
    await chrome.storage.local.set({globalBody: false});
  }
  await configure();
});
// 상태를 팝업에 전달하기 위한 세션 저장은 새 캡처를 일으키지 않는다.
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && ["token", "port", "autoSites", "bodySites", "excludedSites", "bodyExcludedSites", "globalBody", "allUrls", "setupPending"].some(key => key in changes)) return settingsChanged();
});

/** 팝업을 닫아도 사용자가 선택한 탭의 연결은 워커가 마친다. 원래 창과 URL이 계속 전경일 때만 진행한다. */
async function captureRequestedTab(message) {
  const activeTab = async () => {
    const win = await chrome.windows.getLastFocused();
    if (!win.focused || win.incognito || win.id !== message.windowId) return;
    const [tab] = await chrome.tabs.query({active: true, windowId: win.id});
    if (tab?.id === message.tabId && tab.url === message.url && !tab.incognito) return tab;
  };
  const settings = await chrome.storage.local.get({port: 8765, token: "", setupPending: false});
  if (settings.setupPending) throw new CaptureError("설치 프로그램에서 브라우저 연결을 마쳐 주세요.");
  const browser = /Edg\//.test(navigator.userAgent) ? "edge" : "chrome";
  return capturePage(chrome, settings, fetch, browser, {includeBody: message.body, activeTab, waitForPage: true});
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message?.type === "open-installer-setup") {
    installerHandoff = openInstallerTab(chrome, sender).catch(() => false);
    installerHandoff.then(() => reply({}));
    return true;
  }
  if (message?.type !== "capture-active" || typeof message.body !== "boolean" ||
      sender.id !== chrome.runtime.id || sender.url?.split("?")[0] !== chrome.runtime.getURL("popup.html")) return;
  captureRequestedTab(message).then(result => reply({result}), error => reply({error: captureErrorMessage(error)}));
  return true; // 비동기 응답을 마칠 때까지 Chrome이 메시지 채널을 유지한다.
});
