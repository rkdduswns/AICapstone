"""데스크톱 연결 마법사의 일회용 코드를 브라우저 확장의 연결 정보로 교환한다."""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from backend.client_api import desktop_request

EXTENSION_ORIGIN = r"chrome-extension://[a-p]{32}"
SETUP_LIFETIME = 10 * 60
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class SetupOptions(BaseModel):
    """마법사에서 확인한 설치 폴더의 확장 ID와 사용자가 선택한 수집 항목을 받는다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    extension_id: str = Field(min_length=32, max_length=32, pattern="^[a-p]{32}$")
    collect_urls: bool
    collect_body: bool


class SetupClaim(BaseModel):
    """URL fragment로 배달한 일회용 코드만 확장으로부터 받는다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    code: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")


class SetupReceipt(BaseModel):
    """권한 창에서 돌아온 확장이 연결 시도에 발급된 영수증을 제시한다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    receipt: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")


class SetupCompletion(SetupReceipt):
    """권한 요청을 마친 확장이 영수증과 승인 결과를 제출한다."""

    granted: bool


@dataclass
class SetupGrant:
    """진행 중인 마법사 하나만 유지한다. 코드와 영수증은 해시만 보관한다."""

    options: SetupOptions
    code_hash: bytes
    expires: float
    state: str = "waiting"
    receipt_hash: bytes = b""

    def accepts_origin(self, origin: str) -> bool:
        """다른 확장이 탭 주소를 열람해도 연결은 데스크톱이 선택한 확장에만 허용한다."""
        return origin == "chrome-extension://" + self.options.extension_id


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("ascii")).digest()


def _response(data: dict) -> JSONResponse:
    return JSONResponse({"ok": True, "data": data, "error": None}, headers=NO_STORE)


def _manager_guide(browser: str) -> HTMLResponse:
    """확장이 아직 없거나 꺼져 있으면 같은 프로필의 안내 탭에서 관리 주소를 직접 열 수 있게 한다."""
    # 요청 값과 연결 코드를 문서에 삽입하지 않는다. 복사할 주소는 브라우저별 상수만 허용한다.
    name, address = {"chrome": ("Chrome", "chrome://extensions/"),
                     "edge": ("Edge", "edge://extensions/")}[browser]
    nonce = secrets.token_urlsafe(18)
    policy = ("default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; "
              f"style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'")
    return HTMLResponse(
        f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>강써치 · {name} 확장 관리</title>
<style nonce="{nonce}">
body {{margin:0;padding:5vh 16px;background:#f2f6fa;color:#19324a;font:16px/1.65 "Malgun Gothic",sans-serif}}
main {{max-width:540px;margin:auto;padding:clamp(18px,5vw,36px);background:white;border:1px solid #d8e2ed;
       border-radius:18px;word-break:keep-all;overflow-wrap:anywhere}}
header {{color:#1559aa;font-weight:700}} h1 {{font-size:25px;margin:6px 0 12px}}
p {{margin:8px 0}} section {{display:flex;gap:8px;flex-wrap:wrap;margin-top:18px}}
input,button {{padding:10px 12px;border-radius:8px}} input {{flex:1;min-width:0;border:1px solid #94a9bf;
       background:#f8fafc;color:inherit;font:16px Consolas,monospace}}
button {{color:white;background:#1559aa;font:inherit;font-weight:bold;border:0;cursor:pointer}}
button:hover {{background:#10478b}} #status {{color:#1559aa;font-weight:bold}}
ul {{border-top:1px solid #d8e2ed;padding:16px 0 0 20px;margin-bottom:0}} li+li {{margin-top:10px}}
</style></head>
<body><main>
<header>강써치 · {name}</header>
<h1>확장 관리 열기</h1>
<p><b>강써치 브라우저 연결</b> 탭은 열어 두세요. 확장 관리가 자동으로 열리지 않으면 아래 주소를 복사하세요.</p>
<section><input id="address" aria-label="확장 관리 주소" readonly value="{address}">
<button type="button" id="copy">확장 관리 주소 복사</button></section>
<p id="status" role="status"></p>
<p>이 탭에서 <b>Ctrl+L</b>로 주소창을 선택한 뒤 <b>Ctrl+V</b>로 붙여 넣고 <b>Enter</b>를 누르세요.</p>
<ul>
<li><b>처음 설치한다면</b> 개발자 모드를 켜세요. 강써치 통합 설정에서 <b>확장 폴더 경로 복사</b>를 누른 뒤
확장 관리에서 <b>압축해제된 확장 프로그램 로드</b>를 눌러 복사한 경로의 폴더를 선택하세요.</li>
<li><b>이미 설치했다면</b> ‘강써치 페이지 연결’을 켜고 새로고침하세요.</li>
</ul>
<p>설치를 마치면 <b>강써치 브라우저 연결</b> 탭으로 돌아가 권한을 확인하세요.</p>
</main>
<script nonce="{nonce}">
// 사용자가 직접 누른 경우에만 주소를 복사하고, 브라우저가 거부하면 키보드로 복사할 수 있게 한다.
document.getElementById("copy").addEventListener("click", async () => {{
  const address = document.getElementById("address");
  const status = document.getElementById("status");
  try {{
    await navigator.clipboard.writeText(address.value);
    status.textContent = "주소를 복사했습니다.";
  }} catch {{
    address.focus();
    address.select();
    status.textContent = "Ctrl+C를 눌러 선택된 주소를 복사하세요.";
  }}
}});
</script></body></html>""",
        headers={**NO_STORE, "Content-Security-Policy": policy, "X-Content-Type-Options": "nosniff"},
    )


async def _extension_origin(request: Request) -> str:
    """Chromium이 확장 페이지의 POST에 붙이는 Origin 하나와 JSON을 요구한다."""
    origins = request.headers.getlist("origin")
    if (len(origins) != 1 or not re.fullmatch(EXTENSION_ORIGIN, origins[0])
            or request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"):
        raise HTTPException(403)
    return origins[0]


def install_browser_setup_routes(app: FastAPI) -> None:
    """프로세스·앱 인스턴스 안에서만 유효한 연결을 시작하고 확장의 승인 결과를 전달한다."""
    grant: SetupGrant | None = None
    lock = Lock()

    def current_state() -> str:
        """대기와 승인 중 만료는 대기 없음으로 표시하고 이미 완료한 결과는 유지한다."""
        if grant is None or (grant.state in {"waiting", "claimed"} and monotonic() >= grant.expires):
            return "idle"
        return grant.state

    @app.post("/browser/setup/start", dependencies=[Depends(desktop_request)])
    async def start(options: SetupOptions):
        """새 코드 발행과 동시에 이전 마법사의 코드와 미완료 영수증을 폐기한다."""
        nonlocal grant
        if not app.state.browser_token:
            raise HTTPException(503)
        code = secrets.token_urlsafe(32)
        with lock:
            grant = SetupGrant(options, _digest(code), monotonic() + SETUP_LIFETIME)
        return _response({"code": code})

    @app.get("/browser/setup/status", dependencies=[Depends(desktop_request)])
    async def status():
        """데스크톱에는 연결 상태만 돌려준다."""
        with lock:
            return _response({"state": current_state()})

    @app.post("/browser/setup/claim")
    async def claim(payload: SetupClaim, origin: str = Depends(_extension_origin)):
        """활성 코드 하나를 한 번만 교환하고 이 확장만 완료할 수 있는 영수증을 발급한다."""
        with lock:
            if (grant is None or current_state() != "waiting" or not app.state.browser_token
                    or not grant.accepts_origin(origin)
                    or not hmac.compare_digest(grant.code_hash, _digest(payload.code))):
                raise HTTPException(403)
            receipt = secrets.token_urlsafe(32)
            grant.code_hash = b""
            grant.receipt_hash = _digest(receipt)
            grant.state = "claimed"
            grant.expires = monotonic() + SETUP_LIFETIME
            return _response({"token": app.state.browser_token, "collect_urls": grant.options.collect_urls
                              or grant.options.collect_body, "collect_body": grant.options.collect_body,
                              "receipt": receipt})

    def verify_receipt(origin: str, receipt: str) -> SetupGrant:
        """잠금 상태에서 현재 확장과 영수증을 대조한다. 확인만으로 유효 기간이 늘어나지 않는다."""
        if (grant is None or monotonic() >= grant.expires or not grant.accepts_origin(origin)
                or not hmac.compare_digest(grant.receipt_hash, _digest(receipt))):
            raise HTTPException(403)
        return grant

    @app.post("/browser/setup/check")
    async def check(payload: SetupReceipt, origin: str = Depends(_extension_origin)):
        """확장에 설정을 저장하기 직전, 아직 같은 연결이 승인을 기다리는지 확인한다."""
        with lock:
            if verify_receipt(origin, payload.receipt).state != "claimed":
                raise HTTPException(403)
            return _response({"state": "claimed"})

    @app.post("/browser/setup/complete")
    async def complete(payload: SetupCompletion, origin: str = Depends(_extension_origin)):
        """동일한 완료 결과는 재시도를 허용하고 다른 확장·결과·만료된 응답은 거부한다."""
        state = "complete" if payload.granted else "denied"
        with lock:
            checked = verify_receipt(origin, payload.receipt)
            if checked.state not in {"claimed", state}:
                raise HTTPException(403)
            checked.state = state
            return _response({"state": state})

    @app.get("/browser/setup", response_class=HTMLResponse)
    async def landing(request: Request):
        """확장 설치 뒤 기존 탭에서도 연결을 이어가도록 대기 중에만 같은 주소를 새로고친다."""
        # 확장 관리 탭은 승인 대기와 별개다. 정확한 형식에서만 수동 안내를 내고 자동 갱신하지 않는다.
        manager = re.fullmatch(r"extension=[a-p]{32}&manager=(chrome|edge)", request.url.query)
        if manager:
            return _manager_guide(manager[1])
        with lock:
            waiting = current_state() == "waiting"
        refresh = '<meta http-equiv="refresh" content="5">' if waiting else ""
        message = (
            "<p>강써치 확장이 설치되면 이 탭에서 브라우저 권한을 확인할 수 있습니다.</p>"
            "<p>처음 설치한다면 이 탭은 열어 두고 강써치 통합 설정에서 <b>확장 관리</b>를 누르세요. "
            "새 탭의 안내에 따라 확장 관리 화면을 열고 개발자 모드를 켜세요. "
            "<b>확장 폴더 경로 복사</b>로 복사한 폴더를 ‘압축해제된 확장 프로그램을 로드합니다’에서 선택한 뒤 "
            "이 탭으로 돌아오세요.</p>"
            if waiting else "<p>강써치의 브라우저 연결 마법사에서 현재 연결 상태를 확인하세요.</p>"
        )
        return HTMLResponse(
            '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">' + refresh
            + '<title>강써치 브라우저 연결</title></head><body><main><h1>강써치 브라우저 연결</h1>'
            + message + "</main></body></html>",
            headers={**NO_STORE, "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; "
                     "base-uri 'none'; form-action 'none'", "X-Content-Type-Options": "nosniff"},
        )
