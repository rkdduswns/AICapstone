// 설치 프로그램이 연 정확한 로컬 페이지의 최상위 문서에서만 확장 설정 화면으로 전환한다.
if (window === window.top && location.protocol === "http:" && location.hostname === "127.0.0.1" &&
    !location.username && !location.password && location.pathname === "/browser/setup" &&
    /^[a-p]{32}$/.test(chrome.runtime.id)) {
  const query = "?extension=" + chrome.runtime.id;
  const setup = location.search === query && /^#[A-Za-z0-9_-]{43}$/.test(location.hash);
  // 별도 관리 탭에서는 연결 코드나 권한을 요청하지 않는다.
  const manager = !location.hash && (location.search === query + "&manager=chrome" ||
    location.search === query + "&manager=edge");
  if (setup || manager) chrome.runtime.sendMessage({type: "open-installer-setup"}).catch(() => {});
}
