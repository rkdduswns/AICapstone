(() => {
  "use strict";

  // 실제 문서의 렌더 상태를 기준으로 서식·입력·숨김 영역의 하위 노드를 통째로 건너뛴다.
  function excluded(element) {
    if (element.isContentEditable || element.matches("form,input,textarea,select,button,script,style,noscript,template,iframe," +
        "[contenteditable],[role~='textbox' i],[hidden],[inert],[aria-hidden='true' i]")) return true;
    const style = getComputedStyle(element);
    return style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse" ||
      style.contentVisibility === "hidden" || Number(style.opacity) === 0;
  }

  function collectVisibleText() {
    if (document.visibilityState !== "visible" || document.designMode.toLowerCase() === "on" ||
        !document.body || excluded(document.documentElement) || excluded(document.body)) return "";
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (node.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
        return excluded(node) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
      }
    });
    const range = document.createRange();
    const parts = [];
    let length = 0;
    for (let node = walker.nextNode(); node && length < 100000; node = walker.nextNode()) {
      range.selectNodeContents(node);
      if (!range.getClientRects().length) continue;
      const text = node.nodeValue.replace(/\s+/g, " ").trim();
      if (text) {
        parts.push(text);
        length += text.length + 1;
      }
    }
    return parts.join(" ").slice(0, 100000).replace(/[\uD800-\uDBFF]$/u, "");
  }

  // 대기 중 탭이나 창을 한 번이라도 떠났으면 같은 주소에 돌아와도 앞선 요청을 버린다.
  const visitUrl = location.href;
  let stayed = document.visibilityState === "visible";
  const leftPage = () => { stayed = false; };
  document.addEventListener("visibilitychange", leftPage, {once: true});
  window.addEventListener("blur", leftPage, {once: true});
  window.addEventListener("pagehide", leftPage, {once: true});
  const sameView = () => stayed && location.href === visitUrl && document.visibilityState === "visible";
  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === "confirm_view") sendResponse(sameView());
  });

  // 차단·시크릿·비활성 창은 페이지 제목과 본문을 읽기 전에 중단한다.
  async function sendSnapshot() {
    if (chrome.extension.inIncognitoContext || document.visibilityState !== "visible") return;
    const url = location.href;
    const recordId = await chrome.runtime.sendMessage({type: "can_capture"});
    if (!recordId || !sameView()) return;
    const text = collectVisibleText();
    if (!text) return;
    await chrome.runtime.sendMessage({
      type: "capture_page", recordId, url,
      page_title: document.title || "Untitled page",
      content_text: text
    });
  }

  // 확장이 갱신되었거나 검증 채널이 닫힌 문서는 전송을 중단한다.
  sendSnapshot().catch(() => {});
})();
