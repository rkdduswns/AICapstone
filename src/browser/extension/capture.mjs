/** 페이지 주소·제목 등이 들어갈 수 있는 브라우저 예외는 그대로 표시하거나 보관하지 않는다. */
export class CaptureError extends Error {}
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
  return {url: location.href, title: document.title, text: text.slice(0, splitPair ? limit - 1 : limit), truncated};
}

/** 현재 페이지를 명시적인 작업 ID에 연결한다. 토큰·본문을 로그에 남기지 않는다. */
export async function capturePage(api, settings, fetcher = fetch, browser = "chrome", {includeBody = true, activeTab} = {}) {
  const port = Number(settings.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535 || !settings.token?.trim()) {
    throw new CaptureError("Backend 포트와 연결 토큰을 먼저 저장해 주세요.");
  }
  const base = `http://127.0.0.1:${port}`;
  /** 요청 목적지는 고정 loopback 경로이며 응답의 URL을 네트워크 목적지로 쓰지 않는다. */
  async function request(path, payload) {
    const response = await fetcher(base + path, {
      method: payload ? "POST" : "GET",
      redirect: "error",
      signal: AbortSignal.timeout(10000),
      headers: {"Content-Type": "application/json", Authorization: `Bearer ${settings.token}`},
      ...(payload ? {body: JSON.stringify(payload)} : {}),
    });
    if (!response.ok) {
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
  }
  // 수동 연결은 팝업의 활성 탭, 자동 연결은 사이트 권한까지 확인된 활성 탭만 사용한다.
  const getTab = activeTab || (async () => (await api.tabs.query({active: true, currentWindow: true}))[0]);
  const tab = await getTab();
  if (!tab?.id || tab.incognito || !/^https?:\/\//i.test(tab.url || "")) {
    throw new CaptureError("일반 웹페이지에서 실행해 주세요. 시크릿·내부 페이지·로컬 파일은 수집하지 않습니다.");
  }
  async function confirmTab() {
    const current = await getTab();
    if (current?.id !== tab.id || current.url !== tab.url || current.incognito) {
      throw new CaptureError("페이지가 이동했거나 연결 권한이 변경됐습니다.");
    }
    return current;
  }
  const activity = await request("/activity/current");
  if (activity.collection_status === "paused") throw new CaptureError("기록이 일시정지되어 있습니다.");
  if (activity.collection_status === "blocked") throw new CaptureError("이 브라우저는 프로그램 차단 대상입니다.");
  const process = browser === "edge" ? "msedge.exe" : "chrome.exe";
  if (activity.collection_status !== "collecting" || activity.window?.process_name?.toLowerCase() !== process
      || !/^[1-9]\d*$/.test(activity.record_id || "")) {
    throw new CaptureError("현재 활성 브라우저 작업을 확인할 수 없습니다. 해당 탭으로 돌아가 다시 시도해 주세요.");
  }
  let snapshot = await confirmTab();
  if (includeBody) {
    const [{result} = {}] = await api.scripting.executeScript({
      target: {tabId: tab.id},
      args: [tab.url],
      func: readPage,
    });
    if (!result || result.url !== tab.url) throw new CaptureError("페이지가 이동했습니다.");
    snapshot = result;
    await confirmTab();
  }
  const source = await request("/browser/source", {
    browser, url: snapshot.url, page_title: (snapshot.title || tab.title || "웹페이지").slice(0, 500),
    record_id: activity.record_id,
  });
  if (!Number.isSafeInteger(source.id) || source.id < 1 || !source.activity_record_id) {
    throw new CaptureError("출처 연결 결과를 확인할 수 없습니다. 최근 기록을 새로고침해 주세요.");
  }
  const hasText = includeBody && Boolean(snapshot.text?.trim());
  const truncated = hasText && snapshot.truncated === true;
  if (hasText) {
    try {
      await confirmTab();
      await request("/browser/content", {
        browser_source_id: source.id, content_text: snapshot.text, truncated,
      });
    } catch (error) {
      throw new CaptureError(`출처는 연결됐지만 본문은 저장하지 못했습니다. ${captureErrorMessage(error)}`);
    }
  }
  return {recordId: String(source.activity_record_id), hasText, truncated};
}
