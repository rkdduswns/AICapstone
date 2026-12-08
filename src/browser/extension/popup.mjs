import {capturePage, captureErrorMessage} from "./capture.mjs";

const port = document.getElementById("port");
const token = document.getElementById("token");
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
port.value = settings.port;
token.value = settings.token;
save.addEventListener("click", async () => {
  const value = Number(port.value);
  if (!Number.isInteger(value) || value < 1 || value > 65535 || !token.value.trim()) {
    status.textContent = "올바른 포트와 토큰을 입력해 주세요.";
    return;
  }
  await chrome.storage.local.set({port: value, token: token.value.trim()});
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

// 사이트 권한은 사용자의 클릭에서만 요청하고 해제하면 이후 자동 연결도 중지한다.
const site = document.getElementById("site");
const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
if (tab?.url && !tab.incognito && /^https?:\/\//i.test(tab.url)) {
  const origin = new URL(tab.url).origin;
  const url = new URL(origin);
  const origins = [url.protocol + "//" + url.hostname + "/*"];
  const bodySite = document.getElementById("body-site");
  const readSites = () => chrome.storage.local.get({autoSites: [], bodySites: []});
  async function render() {
    const {autoSites, bodySites} = await readSites();
    const enabled = autoSites.includes(origin) && await chrome.permissions.contains({origins});
    site.textContent = enabled ? "이 사이트 자동 연결 끄기" : "이 사이트 자동 연결 켜기";
    site.disabled = false;
    bodySite.disabled = !enabled;
    bodySite.textContent = enabled && bodySites.includes(origin)
      ? "이 사이트 본문 자동 저장 끄기" : "이 사이트 본문 자동 저장 켜기";
    return enabled;
  }
  let enabled = await render();
  site.addEventListener("click", async () => {
    if (!enabled && !await chrome.permissions.request({origins})) return;
    const {autoSites, bodySites} = await readSites();
    const others = autoSites.filter(value => value !== origin);
    await chrome.storage.local.set({
      autoSites: enabled ? others : [...others, origin],
      bodySites: bodySites.filter(value => value !== origin),
    });
    enabled = await render();
  });
  bodySite.addEventListener("click", async () => {
    const {autoSites, bodySites} = await readSites();
    if (!autoSites.includes(origin)) return;
    await chrome.storage.local.set({bodySites: bodySites.includes(origin)
      ? bodySites.filter(value => value !== origin) : [...bodySites, origin]});
    enabled = await render();
  });
}
