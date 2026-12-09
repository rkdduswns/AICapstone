"""Exercise the packaged PowerShell helper against a disposable local Ollama API."""

import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell setup")
SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "setup_ollama_windows.ps1"
MODEL = "example/project"
TAG = MODEL + ":latest"


@pytest.fixture
def instance(tmp_path):
    state = SimpleNamespace(
        tags=[], tag_http=200, malformed=False, pull_result={"status": "success"},
        store_model=True, delay=0, pulls=[], gets=0,
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != "/api/tags":
                self.send_error(404)
                return
            state.gets += 1
            tags = {"models": [{"name": name} for name in state.tags]}
            self.reply(state.tag_http, {"service": "another app"} if state.malformed else tags)

        def do_POST(self):
            if self.path != "/api/pull":
                self.send_error(404)
                return
            state.pulls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if state.delay:
                time.sleep(state.delay)
            if state.store_model:
                state.tags.append(TAG)
            self.reply(200, state.pull_result)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    guard_file = tmp_path / "unexpected-action"
    env = {
        **os.environ, "SETUP_TEST_SCRIPT": str(SCRIPT), "SETUP_TEST_GUARD": str(guard_file),
        "CONTEXTTRACE_OLLAMA_MODEL": MODEL, "CONTEXTTRACE_OLLAMA_URL": endpoint,
        "LOCALAPPDATA": str(tmp_path), "ProgramFiles": str(tmp_path),
        "OLLAMA_INSTALL_DIR": str(tmp_path), "TEMP": str(tmp_path),
    }

    def run(*, skip_model=False):
        # A failed expectation must never install software or launch a real server on the test host.
        command = """
            function Invoke-WebRequest { Add-Content $env:SETUP_TEST_GUARD 'install'; throw 'unexpected install' }
            function Start-Process { Add-Content $env:SETUP_TEST_GUARD 'serve'; throw 'unexpected launch' }
            & $env:SETUP_TEST_SCRIPT
        """.rstrip() + (" -SkipModel" if skip_model else "")
        result = subprocess.run(
            [str(ps), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command],
            env=env, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if guard_file.exists():
            pytest.fail(f"Unexpected setup action: {guard_file.read_text(errors='replace')}")
        return result

    try:
        yield state, run
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_prepared_model_and_skip_model_require_no_download(instance):
    state, run = instance
    state.tags.append(TAG)
    assert run().returncode == 0
    state.tags.clear()
    assert run(skip_model=True).returncode == 0
    assert state.gets == 2 and not state.pulls


def test_concurrent_missing_model_pulls_once_and_verifies_tags(instance):
    state, run = instance
    state.delay = 1.5
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [executor.submit(run) for _ in range(2)]
        assert all(future.result().returncode == 0 for future in results)
    assert state.pulls == [{"model": MODEL, "stream": False}]
    assert state.gets == 3


@pytest.mark.parametrize("pull_result", [{"error": "test failure"}, {"status": "success"}])
def test_failed_or_unverified_pull_can_be_retried(instance, pull_result):
    state, run = instance
    state.pull_result = pull_result
    state.store_model = False
    assert run().returncode != 0
    state.pull_result = {"status": "success"}
    state.store_model = True
    assert run().returncode == 0
    assert len(state.pulls) == 2


@pytest.mark.parametrize("http,malformed", [(404, False), (200, True)])
def test_unrelated_http_service_does_not_trigger_installation(instance, http, malformed):
    state, run = instance
    state.tag_http, state.malformed = http, malformed
    assert run().returncode != 0
    assert not state.pulls
