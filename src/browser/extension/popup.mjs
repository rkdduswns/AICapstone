import {capturePage, captureErrorMessage} from "./capture.mjs";
import {automaticSiteAccess} from "./automatic.mjs";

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
const settings = await chrome.storage.local.get({port: 8765, token: ""});
let paired = Boolean(settings.token.trim());
port.value = settings.port;
token.value = settings.token;
// 파일 대화상자가 떠도 사라지지 않는 확장 설정 탭에서 키를 선택한다.
const setup = new URLSearchParams(location.search).has("setup");
document.getElementById("open-key").hidden = setup;
document.getElementById("key-picker").hidden = !setup;
keyFile.addEventListener("change", async () => {
  const file = keyFile.files[0];
  if (!file) return;
  try {
    if (file.size < 1 || file.size > 1024) throw new Error();
    const value = (await file.text()).trim();
    // 단일 bearer 토큰만 가져온다. 문서 본문·여러 줄·파일 이름은 표시하거나 기록하지 않는다.
    if (value.length < 64 || !/^[A-Za-z0-9._~+/-]+=*$/.test(value)) throw new Error();
    token.value = value;
    status.textContent = "연결 키를 읽었습니다. 연결 설정 저장을 눌러 주세요.";
  } catch {
    status.textContent = "연결 키를 읽지 못했습니다. 강써치의 browser-token 파일을 선택해 주세요.";
  } finally {
    keyFile.value = "";
  }
});
save.addEventListener("click", async () => {
  const value = Number(port.value);
  if (!Number.isInteger(value) || value < 1 || value > 65535 || !token.value.trim()) {
    status.textContent = "올바른 포트와 토큰을 입력해 주세요.";
    return;
  }
  await chrome.storage.local.set({port: value, token: token.value.trim()});
  paired = true;
  await renderSites();
  status.textContent = "연결 설정을 저장했습니다.";
});
async function connectPage(includeBody) {
  link.disabled = capture.disabled = save.disabled = true;
  status.textContent = "페이지를 연결하는 중입니다.";
  try {
    const saved = await chrome.storage.local.get({port: 8765, token: ""});
    const browser = /Edg\//.test(navigator.userAgent) ? "edge" : "chrome";
    const result = await capturePage(chrome, saved, fetch, browser, {includeBody, waitForPage: true});
    const linked = result.hasText ? "출처와 본문을" : "출처를";
    const note = result.truncated ? " 길이 제한으로 웹 본문의 일부만 저장했습니다." : "";
    status.textContent = `작업 #${result.recordId}에 ${linked} 연결했습니다.${note}`;
  } catch (error) {
    status.textContent = captureErrorMessage(error);
  } finally {
    link.disabled = capture.disabled = save.disabled = false;
  }
}
link.addEventListener("click", () => connectPage(false));
capture.addEventListener("click", () => connectPage(true));

// URL만 연결하는 전역 권한과 본문을 읽는 사이트별 호스트 권한을 각각 사용자 클릭에서 요청한다.
const allSites = document.getElementById("all-sites");
const site = document.getElementById("site");
const bodySite = document.getElementById("body-site");
const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
const url = tab?.url && !tab.incognito && /^https?:\/\//i.test(tab.url) ? new URL(tab.url) : null;
const tabsPermission = {permissions: ["tabs"]};
let access;
async function renderSites() {
  access = url ? await automaticSiteAccess(chrome, url)
    : {allSites: await chrome.permissions.contains(tabsPermission)};
  allSites.textContent = access.allSites ? "모든 사이트 URL 자동 연결 끄기" : "모든 사이트 URL 자동 연결 켜기";
  allSites.disabled = !access.allSites && !paired;
  site.textContent = !url ? "일반 웹페이지에서 사이트 설정 가능" :
    access.enabled ? "이 사이트 자동 연결 끄기" : "이 사이트 자동 연결 켜기";
  site.disabled = !url || (!paired && !access.enabled);
  bodySite.disabled = !access.enabled;
  bodySite.textContent = access.body ? "이 사이트 본문 자동 저장 끄기" : "이 사이트 본문 자동 저장 켜기";
}
await renderSites();
if (!paired) status.textContent = "연결 키 파일을 선택하거나 토큰을 입력한 뒤 연결 설정을 저장해 주세요.";

allSites.addEventListener("click", async () => {
  if (access.allSites) {
    await chrome.permissions.remove(tabsPermission);
  } else if (!await chrome.permissions.request(tabsPermission)) {
    status.textContent = "탭 권한을 허용하면 모든 사이트의 URL을 자동으로 연결할 수 있습니다.";
    return;
  }
  await renderSites();
  status.textContent = access.allSites ? "전경 탭의 URL 자동 연결을 켰습니다." : "모든 사이트 URL 자동 연결을 껐습니다.";
});
if (url) {
  const {origin} = url;
  const origins = [url.protocol + "//" + url.hostname + "/*"];
  const readSites = () => chrome.storage.local.get({autoSites: [], bodySites: [], excludedSites: []});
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
    if (!access.body && !await chrome.permissions.request({origins})) return;
    const {bodySites} = await readSites();
    const others = bodySites.filter(value => value !== origin);
    await chrome.storage.local.set({bodySites: access.body ? others : [...others, origin]});
    await renderSites();
  });
}
