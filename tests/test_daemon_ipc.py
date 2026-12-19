from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

from compositor import WindowInfo
from daemon import AutomationService, _UnixRpcServer
from perception import PerceptionEngine
from PIL import Image


class FakeCompositor:
    def __init__(self, img: Image.Image) -> None:
        self.img = img
        self.win = WindowInfo("0x1", "mail", "Compose", "1", True, 100, 100, 800, 600, 1.25)

    def list_windows(self):
        return [self.win]

    def resolve_window(self, address=None):
        return self.win

    def capture_window(self, win):
        return self.img

    def cursor_pos(self):
        return (200, 200)


class FakeOcr:
    def detect(self, image):
        return [((100, 100, 200, 140), "Send", 0.99), ((300, 100, 400, 140), "Save", 0.99)]


class FakeDetector:
    def detect(self, image):
        return []


def _rpc_call(sock_path: Path, method: str, params: dict | None = None) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(str(sock_path))
        payload = {"id": "1", "method": method, "params": params or {}}
        client.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        line = client.makefile("r", encoding="utf-8").readline()
        return json.loads(line)


def test_daemon_socket_roundtrip_observe_act_cancel_and_omaviz_events(tmp_path: Path):
    omaviz_sock = tmp_path / "omaviz.sock"
    omaviz_events: list[dict] = []

    def _omaviz_listener():
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
            srv.bind(str(omaviz_sock))
            srv.listen(8)
            srv.settimeout(2.0)
            while True:
                try:
                    conn, _ = srv.accept()
                except TimeoutError:
                    break
                except OSError:
                    break
                with conn:
                    data = conn.recv(4096).decode("utf-8").strip()
                    if data:
                        omaviz_events.append(json.loads(data))

    ov_thread = threading.Thread(target=_omaviz_listener, daemon=True)
    ov_thread.start()

    img = Image.new("RGB", (1000, 750), (30, 30, 30))
    executed: list[tuple[str, tuple[int, int] | None]] = []

    class FakeExec:
        def execute(self, action, **kwargs):
            executed.append((action, kwargs.get("target_xy")))
            return {"status": "ok"}

    svc = AutomationService(
        compositor=FakeCompositor(img),
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        executor=FakeExec(),
        omaviz_sock=omaviz_sock,
        confirm_fn=lambda **kw: kw["target_desc"] != "Send",
        model_ttl_sec=0.01,
    )
    daemon_sock = tmp_path / "daemon.sock"
    server = _UnixRpcServer(daemon_sock, svc)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        win_resp = _rpc_call(daemon_sock, "windows")
        assert win_resp["ok"] is True
        assert win_resp["result"]["count"] == 1

        obs_resp = _rpc_call(daemon_sock, "observe", {"ascii": True})
        assert obs_resp["ok"] is True
        assert obs_resp["result"]["count"] == 2
        frame_id = obs_resp["result"]["frame_id"]

        # Element 1 is "Send" -> gated and cancelled by fake confirm_fn
        cancel_resp = _rpc_call(daemon_sock, "act", {"action": "click", "target": 1, "frame_id": frame_id})
        assert cancel_resp["ok"] is True
        assert cancel_resp["result"]["status"] == "cancelled_by_user"
        assert executed == []

        # Element 2 is "Save" -> executes at logical center (100 + 350/1000*800 = 380, 100 + 120/750*600 = 196)
        ok_resp = _rpc_call(daemon_sock, "act", {"action": "click", "target": 2, "frame_id": frame_id})
        assert ok_resp["ok"] is True
        assert ok_resp["result"]["status"] == "ok"
        assert executed == [("click", (380, 196))]

        safety_resp = _rpc_call(daemon_sock, "safety_status")
        assert safety_resp["ok"] is True
        assert "pattern_count" in safety_resp["result"]

        abort_resp = _rpc_call(daemon_sock, "abort")
        assert abort_resp["ok"] is True
        assert abort_resp["result"]["aborted"] is True

        time.sleep(0.02)
        assert svc.maybe_unload_models() is True
    finally:
        server.shutdown()
        server.server_close()

    assert any(ev.get("event") == "highlight" for ev in omaviz_events)
    assert any(ev.get("event") == "clear" for ev in omaviz_events)
