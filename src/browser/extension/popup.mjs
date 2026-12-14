import {CaptureError, captureErrorMessage} from "./capture.mjs";
import {automaticSiteAccess, webHosts} from "./automatic.mjs";
import {activateInstallerTab, pendingInstallerTab} from "./installer.mjs";

const port = document.getElementById("port");
const token = document.getElementById("token");
const keyFile = document.getElementById("key-file");
const status = document.getElementById("status");
const save = document.getElementById("save");
const link = document.getElementById("link");
const capture = document.getElementById("capture");

// 자동 전송 결과와 사용자가 방금 누른 버튼의 결과를 별도로 표시한다.
const automaticStatus = document.getElementById("automatic-status");
function showAutomatic(notice) {
  automaticStatus.textContent = notice ? "마지막 자동 연결 · " + notice : "자동 연결 시도 기록이 없습니다.";
}
let updated = false;
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "session" && changes.automaticNotice) {
    updated = true;
    showAutomatic(changes.automaticNotice.newValue);
  }
});
const last = await chrome.storage.session.get("automaticNotice");
if (!updated) showAutomatic(last.automaticNotice);

/** 로컬 확장 저장소만 사용하며 웹사이트나 동기화 저장소에 토큰을 전달하지 않는다. */
const settings = await chrome.storage.local.get({port: 8765, token: "", setupPending: false});
let paired = Boolean(settings.token.trim()) && !settings.setupPending;
port.value = settings.port;
token.value = settings.token;
const saveScope = changes => navigator.locks.request("browser-setup", () =>
  chrome.storage.local.set({...changes, setupRevision: crypto.randomUUID()}));
/** 지정 포트가 강써치인지 확인한 뒤, 수집을 일으키지 않는 인증 요청으로 키를 확인한다. */
async function saveConnection() {
  const value = Number(port.value), key = token.value.trim();
  if (!Number.isInteger(value) || value < 1 || value > 65535 || !key) {
    status.textContent = "올바른 포트와 토큰을 입력해 주세요.";
    return;
  }
  const base = "http://127.0.0.1:" + value;
  const options = {redirect: "error", credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(6000)};
  const isBackend = payload => payload?.ok === true && payload.error === null &&
    payload.data?.service === "contexttrace-backend" && payload.data.api_version === 1;
  save.disabled = keyFile.disabled = port.disabled = token.disabled = true;
  status.textContent = "Backend 연결 키를 확인하는 중입니다.";
  try {
    const health = await fetch(base + "/health", options);
    if (!health.ok || !isBackend(await health.json())) throw new CaptureError("지정한 포트에서 강써치 Backend를 확인하지 못했습니다.");
    const response = await fetch(base + "/browser/connection", {...options, method: "POST",
      headers: {"Content-Type": "application/json", Authorization: "Bearer " + key}, body: "{}"});
    const legacy = response.status === 404 || response.status === 405;
    if (!legacy) {
      if (response.status === 401) throw new CaptureError("연결 키가 일치하지 않습니다. 실행 중인 강써치의 연결 키를 선택해 주세요.");
      const payload = response.ok && await response.json();
      if (!isBackend(payload) || payload.data.connected !== true) throw new CaptureError("Backend에서 키를 확인하지 못했습니다.");
    }
    await saveScope({port: value, token: key, setupPending: false});
    paired = true;
    document.getElementById("wizard-hint").hidden = resumeSetup.hidden = true;
    await renderSites();
    status.textContent = legacy ? "설정을 저장했습니다. 연결 키를 확인하려면 최신 Backend를 실행해 주세요." :
      "Backend 연결을 확인하고 설정을 저장했습니다.";
  } catch (error) {
    status.textContent = error instanceof CaptureError ? error.message : "강써치 Backend 실행 상태와 포트를 확인해 주세요.";
  } finally {
    save.disabled = keyFile.disabled = port.disabled = token.disabled = false;
  }
}
// 파일 대화상자가 떠도 사라지지 않는 확장 설정 탭에서 키를 선택한다.
const setup = new URLSearchParams(location.search).has("setup");
const resumeSetup = document.getElementById("resume-setup");
document.getElementById("wizard-hint").hidden = paired;
if (!paired) resumeSetup.hidden = !await pendingInstallerTab(chrome);
resumeSetup.addEventListener("click", async () => {
  if (!await activateInstallerTab(chrome)) {
    resumeSetup.hidden = true;
    status.textContent = "강써치의 통합 설정에서 ‘선택한 설정 적용’을 눌러 주세요.";
  }
});
document.getElementById("open-key").hidden = setup;
document.getElementById("key-picker").hidden = !setup;
document.getElementById("setup-hint").hidden = !setup;
keyFile.addEventListener("change", async () => {
  const file = keyFile.files[0];
  if (!file) return;
  try {
    if (file.size < 1 || file.size > 1024) throw new Error();
    const value = (await file.text()).trim();
    // 단일 bearer 토큰만 가져온다. 문서 본문·여러 줄·파일 이름은 표시하거나 기록하지 않는다.
    if (value.length < 64 || !/^[A-Za-z0-9._~+/-]+=*$/.test(value)) throw new Error();
    token.value = value;
    await saveConnection();
  } catch {
    status.textContent = "연결 키를 읽지 못했습니다. 강써치의 browser-token 파일을 선택해 주세요.";
  } finally {
    keyFile.value = "";
  }
});
save.addEventListener("click", saveConnection);
async function connectPage(includeBody) {
  link.disabled = capture.disabled = save.disabled = true;
  status.textContent = "페이지를 연결하는 중입니다.";
  try {
    const response = await chrome.runtime.sendMessage({
      type: "capture-active", body: includeBody, tabId: tab.id, windowId: tab.windowId, url: tab.url,
    });
    if (response.error) {
      status.textContent = response.error;
      return;
    }
    const result = response.result;
    const linked = result.hasText ? "출처와 본문을" : "출처를";
    const note = includeBody && !result.hasText ? " 저장할 수 있는 본문을 찾지 못했습니다." :
      result.truncated ? " 길이 제한으로 웹 본문의 일부만 저장했습니다." : "";
    status.textContent = `작업 #${result.recordId}에 ${linked} 연결했습니다.${note}`;
  } catch (error) {
    status.textContent = captureErrorMessage(error);
  } finally {
    link.disabled = capture.disabled = !paired || !url;
    save.disabled = false;
  }
}
link.addEventListener("click", () => connectPage(false));
capture.addEventListener("click", () => connectPage(true));

// URL만 연결하는 전역 권한과 본문을 읽는 사이트별 호스트 권한을 각각 사용자 클릭에서 요청한다.
const allSites = document.getElementById("all-sites");
const allBodies = document.getElementById("all-bodies");
const site = document.getElementById("site");
const bodySite = document.getElementById("body-site");
const siteStatus = document.getElementById("site-status");
const scopeStatus = document.getElementById("scope-status");
const stopAll = document.getElementById("stop-all");
const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
const url = tab?.url && !tab.incognito && /^https?:\/\//i.test(tab.url) ? new URL(tab.url) : null;
const tabsPermission = {permissions: ["tabs"]};
let access;
const readSites = () => chrome.storage.local.get({
  autoSites: [], bodySites: [], excludedSites: [], bodyExcludedSites: [], allUrls: false, globalBody: false,
});
async function renderSites() {
  // 설정 탭에서도 전역 선택 상태를 표시한다.
  access = await automaticSiteAccess(chrome, url);
  // 전체 기본값만 끄는 경우에도 유지하는 개별 허용 설정을 함께 표시한다.
  const {autoSites, bodySites, excludedSites, bodyExcludedSites, allUrls, globalBody} = await readSites();
  const individual = new Set(autoSites.filter(origin => !excludedSites.includes(origin)));
  const bodies = new Set(bodySites.filter(origin => !excludedSites.includes(origin) && !bodyExcludedSites.includes(origin)));
  const defaults = access.allBodies ? "URL·본문" : access.allSites ? "URL만" : "꺼짐";
  scopeStatus.textContent = `전체 기본값 ${defaults} / 개별 허용 설정 URL ${individual.size}곳, 본문 ${bodies.size}곳`;
  if (!access.allSites && [...bodies].some(origin => !individual.has(origin))) {
    scopeStatus.textContent += " (본문은 URL을 허용한 곳에서만 저장)";
  }
  stopAll.disabled = !(access.allSites || allUrls || globalBody || autoSites.length || bodySites.length);
  siteStatus.hidden = !url;
  if (url) {
    const state = !paired ? "강써치 연결 필요" : access.missingHost ? "브라우저 사이트 접근 권한 필요" :
      access.body ? "URL·본문 자동 저장 켜짐" : access.enabled ? "URL 자동 저장 켜짐 / 본문 자동 저장 꺼짐" :
      "URL·본문 자동 저장 꺼짐";
    siteStatus.textContent = "현재 사이트 · " + state;
  }
  allSites.textContent = access.allSites ? (individual.size ? "URL 기본값 끄기 (개별 허용 유지)" :
    "모든 사이트 URL 자동 연결 끄기") : "모든 사이트 URL 자동 연결 켜기";
  allSites.disabled = !access.allSites && !paired;
  allBodies.textContent = access.allBodies ? (bodies.size ? "본문 기본값 끄기 (개별 허용 유지)" :
    "모든 사이트 본문 자동 저장 끄기") : "모든 사이트 본문 자동 저장 켜기";
  allBodies.disabled = !access.allBodies && !paired;
  site.textContent = !url ? "일반 웹페이지에서 사이트 설정 가능" :
    access.enabled ? "이 사이트 자동 연결 끄기" : "이 사이트 자동 연결 켜기";
  site.disabled = !url || (!paired && !access.enabled);
  bodySite.disabled = !url || (!paired && !access.body);
  bodySite.textContent = access.body ? "이 사이트 본문 자동 저장 끄기" :
    access.enabled ? "이 사이트 본문 자동 저장 켜기" : "이 사이트 URL·본문 자동 연결 켜기";
  link.disabled = capture.disabled = !url || !paired;
}
await renderSites();
if (!paired) status.textContent = "직접 연결하려면 연결 키를 선택하거나 토큰을 입력하고 저장해 주세요.";

// 허용 목록을 비우되 차단 예외와 연결 키는 보존한다. 권한 회수에 실패해도 수집은 먼저 중지한다.
stopAll.addEventListener("click", async () => {
  stopAll.disabled = true;
  let stopped = false;
  try {
    await saveScope({allUrls: false, globalBody: false, autoSites: [], bodySites: []});
    stopped = true;
    // 이전에 허용했다가 제외한 호스트의 선택 권한도 반납한다. 로컬 서버 통신은 유지한다.
    const granted = await chrome.permissions.getAll();
    const permissions = granted.permissions.filter(value => value === "tabs");
    const origins = granted.origins.filter(origin => /^https?:\/\//.test(origin) && origin !== "http://127.0.0.1/*");
    if ((permissions.length || origins.length) && !await chrome.permissions.remove({permissions, origins})) {
      throw new Error();
    }
    status.textContent = "개별 허용을 포함해 웹페이지 자동 저장을 모두 껐습니다.";
  } catch {
    status.textContent = stopped ? "웹페이지 자동 저장은 껐습니다. 남은 사이트 권한은 확장 관리에서 확인해 주세요." :
      "설정을 저장하지 못했습니다. 전체 수집을 멈추려면 강써치에서 기록을 일시정지하세요.";
  } finally {
    await renderSites();
  }
});

allSites.addEventListener("click", async () => {
  if (access.allSites) {
    await disableGlobalBody();
    await saveScope({allUrls: false});
    await chrome.permissions.remove(tabsPermission);
  } else if (!await chrome.permissions.request(tabsPermission)) {
    status.textContent = "탭 권한을 허용하면 모든 사이트의 URL을 자동으로 연결할 수 있습니다.";
    return;
  } else {
    await saveScope({allUrls: true});
  }
  await renderSites();
  status.textContent = access.allSites ? "전경 탭의 URL 자동 연결을 켰습니다." : "URL 기본값을 껐습니다. " + scopeStatus.textContent;
});
async function disableGlobalBody() {
  const {globalBody} = await chrome.storage.local.get("globalBody");
  if (!globalBody) return;
  await saveScope({globalBody: false});
  await chrome.permissions.remove({origins: webHosts});
}
allBodies.addEventListener("click", async () => {
  if (access.allBodies) {
    await disableGlobalBody();
  } else {
    if (!await chrome.permissions.request({permissions: ["tabs"], origins: webHosts})) {
      status.textContent = "모든 사이트 본문을 저장하려면 브라우저의 사이트 접근을 허용해 주세요.";
      return;
    }
    await saveScope({allUrls: true, globalBody: true});
  }
  await renderSites();
  status.textContent = access.allBodies ? "허용한 전경 웹페이지의 URL과 본문을 자동 저장합니다." :
    "본문 기본값을 껐습니다. " + scopeStatus.textContent;
});
if (url) {
  const {origin} = url;
  const origins = [url.protocol + "//" + url.hostname + "/*"];
  site.addEventListener("click", async () => {
    if (!access.enabled && !access.allSites && !await chrome.permissions.request({origins})) return;
    const {autoSites, bodySites, excludedSites} = await readSites();
    const otherSites = autoSites.filter(value => value !== origin);
    const otherExclusions = excludedSites.filter(value => value !== origin);
    await chrome.storage.local.set({
      autoSites: !access.enabled && !access.allSites ? [...otherSites, origin] : otherSites,
      bodySites: bodySites.filter(value => value !== origin),
      excludedSites: access.enabled ? [...otherExclusions, origin] : otherExclusions,
    });
    await renderSites();
  });
  bodySite.addEventListener("click", async () => {
    if (!access.body && !await chrome.permissions.request({origins})) {
      status.textContent = "브라우저에서 이 사이트의 접근을 허용하면 본문을 저장할 수 있습니다.";
      return;
    }
    const {autoSites, bodySites, excludedSites, bodyExcludedSites} = await readSites();
    const others = bodySites.filter(value => value !== origin);
    // 이 사이트의 본문 허용 한 번으로 URL과 본문을 같은 작업에 연결한다. 다른 사이트의 권한은 건드리지 않는다.
    const otherExclusions = bodyExcludedSites.filter(value => value !== origin);
    const changes = {bodySites: access.body ? others : [...others, origin],
      bodyExcludedSites: access.body ? [...otherExclusions, origin] : otherExclusions};
    if (!access.body && !access.enabled) {
      if (!access.allSites && !autoSites.includes(origin)) changes.autoSites = [...autoSites, origin];
      changes.excludedSites = excludedSites.filter(value => value !== origin);
    }
    await chrome.storage.local.set(changes);
    await renderSites();
    status.textContent = access.body ? "이 사이트에서 URL과 본문을 자동 연결합니다." : "이 사이트의 본문 자동 저장을 껐습니다.";
  });
}
