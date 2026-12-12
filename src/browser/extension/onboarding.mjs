import {webHosts} from "./automatic.mjs";
import {validCode} from "./installer.mjs";

const scope = document.getElementById("scope");
const apply = document.getElementById("apply");
const cancel = document.getElementById("cancel");
const status = document.getElementById("status");
const parts = /^#([1-9]\d{0,4})\/([A-Za-z0-9_-]{43})$/.exec(location.hash);
history.replaceState(null, "", location.pathname);
let claim, outcome, previous, saved, hadTabs, hadWebHosts, grantedNow = false, permissionsRetained = false;
class SetupExpired extends Error {}

async function post(action, data) {
  const response = await fetch("http://127.0.0.1:" + parts[1] + "/browser/setup/" + action, {
    method: "POST", credentials: "omit", redirect: "error", cache: "no-store", referrerPolicy: "no-referrer",
    headers: {"Content-Type": "application/json"}, signal: AbortSignal.timeout(6000), body: JSON.stringify(data),
  });
  if (response.status === 403 || response.status === 410) throw new SetupExpired();
  if (!response.ok) throw new Error();
  const result = await response.json();
  if (result.ok !== true || result.error !== null || !result.data) throw new Error();
  return result.data;
}

if (parts && Number(parts[1]) <= 65535) {
  try {
    const data = await post("claim", {code: parts[2]});
    if (typeof data.token !== "string" || !/^[\x21-\x7e]{1,1024}$/.test(data.token) ||
        typeof data.receipt !== "string" || !validCode.test(data.receipt) ||
        typeof data.collect_urls !== "boolean" || typeof data.collect_body !== "boolean" ||
        (data.collect_body && !data.collect_urls)) throw new Error();
    claim = data;
    [hadTabs, hadWebHosts] = await Promise.all([
      chrome.permissions.contains({permissions: ["tabs"]}), chrome.permissions.contains({origins: webHosts}),
    ]);
    previous = await chrome.storage.local.get({port: 8765, token: "", allUrls: hadTabs, globalBody: false,
      setupPromptShown: false, setupPending: false, setupRevision: ""});
    scope.textContent = data.collect_body ?
      "모든 사이트에서 전경 탭의 URL·제목과 화면에 표시된 본문을 자동 저장합니다. 기존 사이트별 제외 설정을 유지합니다." :
      data.collect_urls ? "모든 사이트에서 전경 탭의 URL과 제목을 자동 저장합니다. 본문은 개별 허용한 사이트에서 저장합니다." :
      "전체 사이트의 자동 저장 기본값을 끕니다. 개별 허용 사이트는 계속 저장할 수 있습니다. 모두 멈추려면 확장 팝업에서 ‘개별 허용까지 모두 끄기’를 누르세요.";
    apply.disabled = cancel.disabled = false;
  } catch { claim = undefined; }
}
if (!claim) scope.textContent = "설치 프로그램에서 브라우저 연결을 다시 열어 주세요.";

async function release(permission) {
  try {
    if (await chrome.permissions.contains(permission) && !await chrome.permissions.remove(permission)) permissionsRetained = true;
  } catch {
    permissionsRetained = true;
  }
}

async function undoAttempt() {
  const current = await chrome.storage.local.get(Object.keys(previous));
  // 다른 마법사나 수동 설정에서 이미 바꾼 연결은 이전 요청이 되돌리지 않는다.
  const expected = saved || previous;
  if ((current.setupRevision || "") === expected.setupRevision) {
    if (saved) {
      const restore = {};
      for (const key of Object.keys(saved)) {
        if (current[key] === saved[key]) restore[key] = previous[key];
      }
      await chrome.storage.local.set(restore);
    }
    if (grantedNow && claim.collect_body && !hadWebHosts) await release({origins: webHosts});
    if (grantedNow && !hadTabs) await release({permissions: ["tabs"]});
  }
  grantedNow = false;
  saved = undefined;
}
async function discardRequest() {
  await undoAttempt();
  outcome = undefined;
  claim = previous = saved = undefined;
  status.textContent = "연결 요청이 만료되었거나 교체되었습니다. 설치 프로그램에서 브라우저 연결을 다시 열어 주세요.";
  apply.hidden = cancel.hidden = true;
}

async function report() {
  try {
    const data = await post("complete", {receipt: claim.receipt, granted: outcome});
    if (data.state !== (outcome ? "complete" : "denied")) throw new Error();
    const current = await chrome.storage.local.get("setupRevision");
    if (outcome && current.setupRevision === saved.setupRevision) {
      await chrome.storage.local.set({setupPending: false});
      // 완료된 요청의 소프트웨어 범위를 적용한 뒤 불필요해진 브라우저 권한도 해제한다.
      if (!claim.collect_body) await release({origins: webHosts});
      if (!claim.collect_urls) await release({permissions: ["tabs"]});
    }
    status.textContent = outcome ? "브라우저 연결을 마쳤습니다. 설치 프로그램으로 돌아가세요." :
      "설정을 취소했습니다. 설치 프로그램으로 돌아가세요.";
    if (permissionsRetained) status.textContent += " 선택한 저장 범위를 적용했습니다. 남은 선택 권한은 브라우저의 확장 관리에서 해제할 수 있습니다.";
    apply.hidden = cancel.hidden = true;
    claim = previous = saved = undefined;
  } catch (error) {
    if (error instanceof SetupExpired) {
      await discardRequest();
      return;
    }
    status.textContent = "설치 프로그램에 결과를 전달하지 못했습니다. 다시 보내 주세요.";
    apply.textContent = "설치 프로그램에 결과 다시 보내기";
    apply.disabled = false;
  }
}
async function finish(accept) {
  apply.disabled = cancel.disabled = true;
  if (outcome !== undefined) return navigator.locks.request("browser-setup", report);
  try {
    // 브라우저는 실제 클릭 직후에만 선택 권한 요청을 허용한다.
    const requested = claim.collect_body ? {permissions: ["tabs"], origins: webHosts} : {permissions: ["tabs"]};
    outcome = accept && (!claim.collect_urls || await chrome.permissions.request(requested));
    grantedNow = outcome && claim.collect_urls;
  } catch {
    outcome = undefined;
    status.textContent = "브라우저 권한을 확인하지 못했습니다. 다시 시도해 주세요.";
    apply.disabled = cancel.disabled = false;
    return;
  }
  await navigator.locks.request("browser-setup", applyAndReport);
}
async function applyAndReport() {
  try {
    if (outcome) {
      const verified = await post("check", {receipt: claim.receipt});
      if (verified.state !== "claimed") throw new SetupExpired();
      // 권한 창이 열린 사이 바뀐 기존 설정도 복구 기준에 반영한다.
      previous = await chrome.storage.local.get(previous);
      const changes = {port: Number(parts[1]), token: claim.token, allUrls: claim.collect_urls,
        globalBody: claim.collect_body, setupPromptShown: true, setupPending: true, setupRevision: crypto.randomUUID()};
      await chrome.storage.local.set(changes);
      saved = changes;
    }
  } catch (error) {
    if (error instanceof SetupExpired) {
      await discardRequest();
      return;
    }
    await undoAttempt();
    outcome = undefined;
    status.textContent = "브라우저 설정을 적용하지 못했습니다. 다시 시도해 주세요.";
    apply.disabled = cancel.disabled = false;
    return;
  }
  claim.token = undefined;
  await report();
}
apply.addEventListener("click", () => finish(true));
cancel.addEventListener("click", () => finish(false));
