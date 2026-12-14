"""Exercise the installed entrypoint and real loopback HTTP, not an ASGI mock."""

import os
import signal
import socket
import subprocess
import sys
import time

import httpx
import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="The desktop owns workers via Windows events.")
def test_installer_worker_pauses_new_store_before_serving_and_keeps_pause_on_restart(tmp_path):
    from desktop.launcher import worker_command
    from desktop.windows_control import WindowsStopSignal

    path = tmp_path / "activity.db"
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    for first_install in (True, False):
        signal_handle = WindowsStopSignal()
        process = None
        try:
            command = worker_command(port, signal_handle.name, path, pause_new_database=first_install)
            process = subprocess.Popen(command, env={**os.environ, "USERPROFILE": str(tmp_path)},
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            deadline = time.monotonic() + 15
            while not signal_handle.is_ready() and time.monotonic() < deadline:
                assert process.poll() is None
                time.sleep(0.1)
            assert signal_handle.is_ready()
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                assert client.get("/privacy").json()["data"]["settings"]["paused"]
                assert client.get("/activity/current").json()["data"]["collection_status"] == "paused"
        finally:
            signal_handle.request_stop()
            if process is not None:
                try:
                    process.wait(timeout=10)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
            signal_handle.close()


def run_backend(*args):
    """자식의 한글 오류 로그도 같은 UTF-8로 쓰고 읽어 PC 기본 코드 페이지와 분리한다."""
    return subprocess.run(
        [sys.executable, "-m", "backend", *args], capture_output=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=10,
    )


@pytest.mark.parametrize("port", ["0", "65536", "abc", "-1"])
def test_invalid_port(port):
    result = run_backend("--port", port)
    assert result.returncode == 2
    assert "1 to 65535" in result.stderr


def test_port_conflict():
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        result = run_backend("--port", str(occupied.getsockname()[1]))
    assert result.returncode != 0
    assert "bind" in result.stderr.lower()


def test_standalone_http_and_shutdown(tmp_path):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    # The short gap between reservation and child bind is unavoidable for this CLI test.
    with (tmp_path / "server.log").open("w+") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "backend", "--port", str(port),
             "--db-path", str(tmp_path / "activity.db")], stdout=log, stderr=log
        )
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}",
                              trust_env=False, timeout=0.5) as client:
                deadline = time.monotonic() + 10
                while True:
                    assert process.poll() is None, "backend exited before readiness"
                    try:
                        response = client.get("/health")
                        break
                    except httpx.TransportError:
                        if time.monotonic() >= deadline:
                            pytest.fail("backend did not become ready within 10 seconds")
                        time.sleep(0.05)
                assert response.status_code == 200
                assert response.json()["data"]["service"] == "contexttrace-backend"
                assert client.post("/health").status_code == 405
                assert client.get("/missing").status_code == 404
                assert client.get("/health").json()["ok"] is True
            if sys.platform != "win32":
                process.send_signal(signal.SIGTERM)
                process.wait(timeout=10)
                log.flush()
                log.seek(0)
                assert "Application shutdown complete" in log.read()
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
