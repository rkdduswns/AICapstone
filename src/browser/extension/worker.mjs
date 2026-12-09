import {CaptureError, captureErrorMessage, capturePage} from "./capture.mjs";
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
const POLL_MS = 3000;
let timer, revision = 0, watching = false, windowId, lastNotice;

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
}

// 주소·본문은 저장하지 않고 이 전경 방문의 작업과 본문 지문만 메모리에서 비교한다.
async function update() {
  stop();
  const visit = revision;
  const current = () => visit === revision;
  watching = true;
  const {token} = await chrome.storage.local.get("token");
  if (!current()) return;
  if (!token) { stop(); return; }
  async function check(previous, checkpoint, failures) {
    if (!current()) return;
    let page;
    try {
      page = await focusedSource(chrome);
      if (!current()) return;
      if (!page) { stop(); return; }
      windowId = page.tab.windowId;
      if (!samePage(page, previous)) {
        // 탭 이벤트를 받지 못한 SPA 주소 변경에도 새 주소에서 온전히 2초 체류했는지 확인한다.
        timer = setTimeout(() => check(page, {}, 0), DWELL_MS);
        return;
      }
      const browser = /Edg\//.test(navigator.userAgent) ? "edge" : "chrome";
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
    if (!page || failures >= 3) { stop(); return; }
    timer = setTimeout(() => check(page, checkpoint, failures), POLL_MS);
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
  if (windowId === undefined || info.windowId === windowId) return update();
});
chrome.tabs.onUpdated.addListener((_id, change, tab) => {
  if (tab.active && (windowId === undefined || tab.windowId === windowId) && (change.url || change.status)) return update();
});
chrome.windows.onFocusChanged.addListener(id => id === chrome.windows.WINDOW_ID_NONE ? stop() : update());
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
