import {isSetupPage} from "./installer.mjs";

/** 페이지 주소·제목 등이 들어갈 수 있는 브라우저 예외는 그대로 표시하거나 보관하지 않는다. */
export class CaptureError extends Error {}
class PendingVisit extends Error {
  constructor(startedAt, remaining) {
    super("Browser visit is pending");
    this.startedAt = startedAt;
    // 네트워크 이동 시간만큼 부족한 경우만 남은 시간을 기다리고 구버전은 기존 2초를 적용한다.
    this.remaining = /^[1-9]\d{0,3}$/.test(remaining) && Number(remaining) <= MIN_VIEW_MS
      ? Number(remaining) : MIN_VIEW_MS;
  }
}
const MIN_VIEW_MS = 2000;
const BODY_REFRESH_MS = 9000;
export function captureErrorMessage(error) {
  return error instanceof CaptureError ? error.message : "Backend 연결과 현재 탭의 확장 권한을 확인해 주세요.";
}

/** Chrome이 별도 문맥에 주입하므로 외부 변수에 의존하지 않고 읽을 수 있는 본문만 추출한다. */
function readPage(expectedUrl) {
  if (location.href !== expectedUrl || document.visibilityState !== "visible") return null;
  const skip = "form, input, textarea, select, button, script, style, noscript, template, " +
    "iframe, [contenteditable], [role~='textbox' i], [hidden], [inert], [aria-hidden='true' i]";
  function excluded(element) {
    if (element.matches(skip) || element.isContentEditable) return true;
    const style = getComputedStyle(element);
    return style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse" ||
      style.contentVisibility === "hidden" || style.opacity === "0";
  }

  const limit = 100000;
  const root = document.querySelector("main, article") || document.body;
  let text = "";
  let previousParent;
  // main 자체가 편집기나 비공개 컨테이너 안에 있을 때도 그 하위 텍스트를 읽지 않는다.
  let visible = root && document.designMode !== "on";
  for (let parent = root; visible && parent; parent = parent.parentElement) visible = !excluded(parent);
  if (visible) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (node.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
        return excluded(node) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
      },
    });
    // 금지한 하위 트리는 건너뛰고 한도 초과 여부를 판별하는 한 글자까지만 복사한다.
    const range = document.createRange();
    for (let node; text.length <= limit && (node = walker.nextNode());) {
      range.selectNodeContents(node);
      // 접힌 details 등 계산 스타일만으로 알 수 없는 미표시 텍스트도 제외한다.
      if (!range.getClientRects().length) continue;
      if (text && previousParent !== node.parentElement) text += " ";
      text += node.data.slice(0, limit + 1 - text.length);
      previousParent = node.parentElement;
    }
  }
  const truncated = text.length > limit;
  const splitPair = truncated && /[\uD800-\uDBFF]/.test(text[limit - 1]) && /[\uDC00-\uDFFF]/.test(text[limit]);
  return {url: location.href, text: text.slice(0, splitPair ? limit - 1 : limit), truncated,
    retryEmpty: Boolean(visible && !text.trim())};
}

/** 방문 시작과 실제 저장 모두 설정한 로컬 포트로만 보내고 리디렉션은 허용하지 않는다. */
function localClient(settings, fetcher) {
  const port = Number(settings.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535 || !settings.token?.trim()) {
    throw new CaptureError("Backend 포트와 연결 토큰을 먼저 저장해 주세요.");
  }
  const base = `http://127.0.0.1:${port}`;
  return async function request(path, payload) {
    const response = await fetcher(base + path, {
      method: payload ? "POST" : "GET",
      redirect: "error",
      credentials: "omit",
      signal: AbortSignal.timeout(path === "/browser/visit" ? MIN_VIEW_MS : 10000),
      headers: payload ? {"Content-Type": "application/json", Authorization: `Bearer ${settings.token}`}
                       : {Accept: "application/json"},
      ...(payload ? {body: JSON.stringify(payload)} : {}),
    });
    if (!response.ok) {
      // 새 방문을 시작한 409에만 시작 시각 헤더가 있다. 오류 본문은 다른 충돌과 같은 형식이다.
      const startedAt = response.headers?.get("X-ContextTrace-Visit-Start");
      if (path === "/browser/source" && response.status === 409 && startedAt) {
        throw new PendingVisit(startedAt, response.headers.get("X-ContextTrace-Visit-Remaining-Ms"));
      }
      throw new CaptureError(({
        401: "연결 토큰을 확인해 주세요.",
        403: "일시정지 또는 개인정보 보호 정책으로 저장이 거부됐습니다.",
        409: "활성 작업이 바뀌었습니다. 원래 브라우저 창에서 다시 연결해 주세요.",
        503: "Backend 상태와 서버의 브라우저 연결 토큰 설정을 확인해 주세요.",
      })[response.status] || "Backend 요청에 실패했습니다.");
    }
    const body = await response.json();
    if (body.ok !== true || body.error !== null || !body.data) {
      throw new CaptureError("호환되지 않는 Backend 응답입니다.");
    }
    return body.data;
  };
}

/** 실제 주소·제목은 보내지 않고 서버가 지금부터 창의 체류 시간을 관측할 수 있게 한다. */
export async function beginBrowserVisit(settings, browser, fetcher = fetch) {
  try {
    const request = localClient(settings, fetcher);
    const {visit_id: visitId} = await request("/browser/visit", {browser});
    if (typeof visitId === "string" && /^[0-9a-f]{32}$/.test(visitId)) return visitId;
  } catch {
    // 구버전 서버나 일시적인 연결 오류여도 체류 후 현재 작업 ID를 확인하는 절차는 계속한다.
  }
}

/** 현재 페이지를 명시적인 작업 ID에 연결한다. 토큰·본문을 로그에 남기지 않는다. */
export async function capturePage(api, settings, fetcher = fetch, browser = "chrome",
    {includeBody = true, activeTab, waitForPage = false, checkpoint} = {}) {
  const request = localClient(settings, fetcher);
  // 수동 연결은 팝업의 활성 탭, 자동 연결은 사이트 권한까지 확인된 활성 탭만 사용한다.
  const getTab = activeTab || (async () => (await api.tabs.query({active: true, currentWindow: true}))[0]);
  const tab = await getTab();
  if (!tab?.id || tab.incognito || !/^https?:\/\//i.test(tab.url || "") || isSetupPage(new URL(tab.url))) {
    throw new CaptureError("일반 웹페이지에서 실행해 주세요. 시크릿·내부 페이지·로컬 파일은 수집하지 않습니다.");
  }
  async function confirmTab() {
    const current = await getTab();
    if (current?.id !== tab.id || current.windowId !== tab.windowId || current.url !== tab.url || current.incognito) {
      throw new CaptureError("페이지가 이동했거나 연결 권한이 변경됐습니다.");
    }
    return current;
  }
  const process = browser === "edge" ? "msedge.exe" : "chrome.exe";
  async function currentActivity() {
    const activity = await request("/activity/current");
    if (activity.collection_status === "paused") throw new CaptureError("기록이 일시정지되어 있습니다.");
    if (activity.collection_status === "blocked") throw new CaptureError("이 브라우저는 프로그램 차단 대상입니다.");
    if (activity.collection_status !== "collecting" || activity.window?.process_name?.toLowerCase() !== process) {
      throw new CaptureError("현재 활성 브라우저 작업을 확인할 수 없습니다. 해당 탭으로 돌아가 다시 시도해 주세요.");
    }
    return activity;
  }
  let activity = await currentActivity();
  const expectedWindow = activity.window;
  // URL 차단 규칙이 있으면 서버는 탭 주소가 승인되기 전 작업을 만들지 않는다.
  const pending = current => current.record_id === null &&
    typeof current.pending_browser_id === "string" && /^[0-9a-f]{32}$/.test(current.pending_browser_id);
  const linkable = current => /^[1-9]\d*$/.test(current.record_id || "") || pending(current);
  /** 대기 중 창을 바꿨다가 돌아와도 새 작업에는 이전 페이지를 붙이지 않는다. */
  async function waitForVisit(startedAt, remaining, knownId) {
    await new Promise(resolve => setTimeout(resolve, remaining));
    await confirmTab();
    const current = await currentActivity();
    if ((startedAt && current.timing?.started_at !== startedAt) || (knownId && current.record_id !== knownId)
        || current.window.process_id !== expectedWindow.process_id
        // 같은 제목의 새 URL을 재확인할 때는 서버가 제목을 가리고 새 표식만 내준다.
        || (!pending(current) && current.window.window_title !== expectedWindow.window_title)
        || (pending(activity) && activity.pending_browser_id !== current.pending_browser_id)
        || !linkable(current)) {
      throw new CaptureError("활성 작업이 바뀌었습니다. 원래 브라우저 창에서 다시 연결해 주세요.");
    }
    return current;
  }
  const timing = activity.timing;
  if (activity.record_id === null && timing?.started_at && Number.isInteger(timing.active_duration_ms)
      && timing.active_duration_ms >= 0 && timing.active_duration_ms < MIN_VIEW_MS) {
    activity = await waitForVisit(timing.started_at, waitForPage ? MIN_VIEW_MS : MIN_VIEW_MS - timing.active_duration_ms);
  } else if (waitForPage && linkable(activity)) {
    // 팝업은 서비스 워커의 마지막 탭 전환 시각을 모르므로 클릭한 탭에서도 체류를 확인한다.
    activity = await waitForVisit(timing?.started_at, MIN_VIEW_MS, activity.record_id);
  }
  if (!linkable(activity)) {
    throw new CaptureError("현재 활성 브라우저 작업을 확인할 수 없습니다. 해당 탭으로 돌아가 다시 시도해 주세요.");
  }
  // 본문 접근이 막힌 페이지도 주소를 먼저 연결하고, 수집 정책이 거부한 탭의 DOM은 읽지 않는다.
  const snapshot = await confirmTab();
  if (snapshot.status === "loading" || snapshot.pendingUrl) {
    throw new CaptureError("페이지 로딩을 마친 뒤 다시 연결해 주세요.");
  }
  const title = (snapshot.title || tab.title || "웹페이지").slice(0, 500);
  // 체크포인트는 한 전경 탭의 같은 URL·권한에서만 유지한다. 새 OS 작업은 같은 페이지라도 별도로 연결한다.
  if (checkpoint && checkpoint.recordId === String(activity.record_id) && checkpoint.title === title &&
      (!includeBody || Date.now() < checkpoint.nextBodyCheck)) return;
  const saveSource = (current, visitId) => request("/browser/source", {
    browser, url: snapshot.url, page_title: title,
    ...(pending(current) ? {pending_browser_id: current.pending_browser_id} : {record_id: current.record_id}),
    visit_id: visitId,
  });
  // 같은 탭에서 이후에 생긴 다른 작업과 본문 재확인에는 이전 방문 확인값을 재사용하지 않는다.
  const visitId = checkpoint?.visitId;
  if (checkpoint) delete checkpoint.visitId;
  let source;
  try {
    source = await saveSource(activity, visitId);
  } catch (error) {
    if (!(error instanceof PendingVisit)) throw error;
    const next = await waitForVisit(error.startedAt, error.remaining);
    await confirmTab();
    source = await saveSource(next);
  }
  if (!Number.isSafeInteger(source.id) || source.id < 1 || !source.activity_record_id) {
    throw new CaptureError("출처 연결 결과를 확인할 수 없습니다. 최근 기록을 새로고침해 주세요.");
  }
  const recordId = String(source.activity_record_id);
  let hasText = false, truncated = false, digest;
  const sameSource = checkpoint && checkpoint.recordId === recordId && checkpoint.sourceId === source.id;
  if (includeBody) {
    try {
      let result;
      // 탭 로드 완료 뒤 본문을 그리는 페이지는 URL을 한 번 저장한 채 같은 탭에서 잠시 더 확인한다.
      // 이미 떠났거나 권한을 거둔 탭, 편집 화면의 본문은 다시 읽지 않는다.
      for (const delay of [0, 500, 1500, 3000]) {
        if (delay) await new Promise(resolve => setTimeout(resolve, delay));
        await confirmTab();
        const [frame] = await api.scripting.executeScript({
          target: {tabId: tab.id}, args: [tab.url], func: readPage,
        });
        result = frame?.result;
        if (!result || result.url !== tab.url) throw new CaptureError("페이지가 이동했습니다.");
        await confirmTab();
        if (!result.retryEmpty) break;
      }
      hasText = Boolean(result.text?.trim());
      truncated = hasText && result.truncated === true;
      if (hasText) {
        if (checkpoint) {
          const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(result.text));
          digest = Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, "0")).join("");
        }
        if (!sameSource || digest !== checkpoint.digest || truncated !== checkpoint.truncated) {
          await confirmTab();
          await request("/browser/content", {
            browser_source_id: source.id, content_text: result.text, truncated,
          });
        }
      } else if (sameSource && checkpoint.digest) {
        // 잠시 비어 있는 동적 화면은 이 출처에 이미 저장한 본문을 지우지 않는다.
        digest = checkpoint.digest;
        truncated = checkpoint.truncated;
        hasText = true;
      }
    } catch (error) {
      throw new CaptureError(`출처는 연결됐지만 본문은 저장하지 못했습니다. ${captureErrorMessage(error)}`);
    }
  }
  if (checkpoint) {
    const unchanged = sameSource && checkpoint.title === title && checkpoint.digest === digest && checkpoint.truncated === truncated;
    Object.assign(checkpoint, {recordId, sourceId: source.id, title, digest, truncated, nextBodyCheck: Date.now() + BODY_REFRESH_MS});
    if (unchanged) return;
  }
  return {recordId, hasText, truncated};
}
