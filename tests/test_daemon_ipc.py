from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import pytest
from compositor import WindowInfo
from daemon import AutomationService, _UnixRpcServer
from input_exec import InputExecutionError
from perception import PerceptionEngine
from PIL import Image


class FakeCompositor:
    def __init__(self, img: Image.Image, focused: bool = True) -> None:
        self.img = img
        self.win = WindowInfo("0x1", "mail", "Compose", "1", focused, 100, 100, 800, 600, 1.25)
        self.focused_calls: list[str] = []

    def focus_window(self, address: str) -> None:
        self.focused_calls.append(address)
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


class FakeHud:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def banner(self, **kw) -> None:
        self.events.append(("banner", kw))

    def clear(self) -> None:
        self.events.append(("clear", {}))

    def close(self) -> None:
        self.events.append(("close", {}))


def test_daemon_socket_roundtrip_observe_act_cancel_and_hud_events(tmp_path: Path):
    img = Image.new("RGB", (1000, 750), (30, 30, 30))
    executed: list[tuple[str, tuple[int, int] | None]] = []
    annotated: list[tuple[str, tuple[int, int] | None, tuple[int, int] | None, str | None]] = []
    batches: list[dict] = []

    class FakeExec:
        def execute(self, action, **kwargs):
            executed.append((action, kwargs.get("target_xy")))
            return {"status": "ok"}

        def annotate_wayscriber(self, shape, **kwargs):
            annotated.append((shape, kwargs.get("from_xy"), kwargs.get("to_xy"), kwargs.get("text")))
            return {"status": "ok", "shape": shape}

        def annotate_batch(self, **kwargs):
            batches.append(kwargs)
            return {"status": "ok", "ops_executed": len(kwargs.get("ops") or []), "committed_undos": 1, "board": kwargs.get("board", "transparent")}

    fake_hud = FakeHud()
    comp = FakeCompositor(img, focused=False)
    svc = AutomationService(
        compositor=comp,
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        executor=FakeExec(),
        hud=fake_hud,  # type: ignore[arg-type]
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

        obs_resp = _rpc_call(daemon_sock, "observe", {"window": "0x1", "ascii": True})
        assert obs_resp["ok"] is True
        assert obs_resp["result"]["count"] == 2
        assert comp.focused_calls == ["0x1"]
        frame_id = obs_resp["result"]["frame_id"]

        ann_resp = _rpc_call(daemon_sock, "annotate", {"shape": "box", "target": 2, "frame_id": frame_id})
        assert ann_resp["ok"] is True
        assert annotated[0][0] == "box"
        assert annotated[0][1] is not None and annotated[0][2] is not None

        batch_resp = _rpc_call(daemon_sock, "annotate", {"shape": "run", "frame_id": frame_id, "anchor": "id:2", "coord_space": "norm", "ops": [{"op": "path", "d": "M 0 0 L 1 1"}]})
        assert batch_resp["ok"] is True
        assert batch_resp["result"]["status"] == "ok"
        assert batches[0]["anchor_box"] == (340, 180, 420, 212)
        assert batches[0]["coord_space"] == "norm"

        # Element 1 is "Send" -> gated and cancelled by fake confirm_fn
        cancel_resp = _rpc_call(daemon_sock, "act", {"action": "click", "target": 1, "frame_id": frame_id})
        assert cancel_resp["ok"] is True
        assert cancel_resp["result"]["status"] == "cancelled_by_user"
        assert executed == []

        # Element 2 is "Save" -> executes at logical center (100 + 350/1000*800 = 380, 100 + 120/750*600 = 196)
        ok_resp = _rpc_call(daemon_sock, "act", {"action": "click", "target": 2, "frame_id": frame_id})
        assert ok_resp["ok"] is True
        assert ok_resp["result"]["status"] == "ok"
        assert "changed_tiles" in ok_resp["result"]
        assert executed == [("click", (380, 196))]

        # Act run batches click + wait
        run_resp = _rpc_call(daemon_sock, "act", {"action": "run", "frame_id": frame_id, "steps": [{"action": "wait", "ms": 1}, {"action": "click", "target": 2}]})
        assert run_resp["ok"] is True
        assert run_resp["result"]["steps_executed"] == 2

        # Pressing Return on a dialog titled with a destructive keyword triggers safety gate + strict_exit
        comp.win = WindowInfo("0x1", "mail", "Delete message?", "1", True, 100, 100, 800, 600, 1.25)
        svc.policy = type(svc.policy)(patterns=("delete", "send"), strict_exit=True)
        svc.confirm_fn = lambda **kw: False
        ret_cancel = _rpc_call(daemon_sock, "act", {"action": "press", "key": "Return", "window": "0x1"})
        assert ret_cancel["ok"] is True
        assert ret_cancel["result"]["status"] == "cancelled_by_user"
        assert ret_cancel["result"]["matched_rule"] == "delete"
        assert ret_cancel["result"]["strict_exit"] is True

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

    assert any(kind == "banner" for kind, _ in fake_hud.events)
    assert any(kind == "clear" for kind, _ in fake_hud.events)


def test_observe_wait_filter_and_act_expect_change_and_post_observe(tmp_path: Path):
    from PIL import ImageDraw

    img1 = Image.new("RGB", (1000, 750), (30, 30, 30))
    img2 = img1.copy()
    ImageDraw.Draw(img2).rectangle([300, 220, 420, 260], fill=(200, 200, 200))

    class SteppingCompositor(FakeCompositor):
        def __init__(self) -> None:
            super().__init__(img1, focused=True)
            self.frames = [img1, img2]
            self.idx = 0

        def capture_window(self, win):
            cur = self.frames[min(self.idx, len(self.frames) - 1)]
            if self.idx + 1 < len(self.frames):
                self.idx += 1
            return cur

    class MultiOcr:
        def detect(self, image):
            import numpy as np

            arr = np.asarray(image)
            ys, xs = np.where(arr[:, :, 0] > 100)
            if image.size != (1000, 750):
                if len(xs) == 0:
                    return []
                return [((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1), "Ready", 0.99)]
            base = [((100, 100, 200, 140), "Send", 0.99), ((300, 100, 400, 140), "Save", 0.99)]
            if len(xs) > 0:
                base.append(((300, 220, 420, 260), "Ready", 0.99))
            return base

    class FakeExec:
        def execute(self, action, **kwargs):
            return {"status": "ok"}

    comp = SteppingCompositor()
    svc = AutomationService(
        compositor=comp,
        perception=PerceptionEngine(ocr=MultiOcr(), detector=FakeDetector()),
        executor=FakeExec(),
        hud=FakeHud(),  # type: ignore[arg-type]
    )

    waited = svc.handle("observe", {"window": "0x1", "wait_text": "Ready", "timeout_ms": 500, "poll_ms": 1, "find": "Ready", "region": "C2:D4"})
    assert waited["timed_out"] is False
    assert waited["total"] == 3
    assert [e["label"] for e in waited["elements"]] == ["Ready"]
    assert waited["elements"][0]["id"] == 3

    # Static frame with expect_change=True reports no_change cleanly
    comp.frames = [img2]
    comp.idx = 0
    no_chg = svc.handle("act", {"action": "click", "target": 2, "frame_id": waited["frame_id"], "expect_change": True})
    assert no_chg["status"] == "no_change"
    assert no_chg["changed_tiles"] == 0

    # act with observe=True returns fresh frame_id and elements in one call
    with_obs = svc.handle("act", {"action": "paste", "text": "=SUM(A1:A3)", "window": "0x1", "observe": True})
    assert with_obs["status"] == "ok"
    assert with_obs["frame_id"] != waited["frame_id"]
    assert len(with_obs["elements"]) == 3


def test_cross_window_run_resets_frame_and_stateless_interrupt_returns_remaining(tmp_path: Path):
    w1 = WindowInfo("0x1", "browser", "Dash", "1", True, 0, 0, 800, 600, 1.0)
    w2 = WindowInfo("0x2", "sheets", "Sheet1", "1", False, 800, 0, 800, 600, 1.0)
    img = Image.new("RGB", (800, 600), (20, 20, 20))

    class MultiWinComp:
        def __init__(self) -> None:
            self.wins = [w1, w2]
            self.focused = "0x1"

        def list_windows(self):
            return [WindowInfo(w.address, w.app, w.title, w.workspace, w.address == self.focused, w.x, w.y, w.w, w.h, w.scale) for w in self.wins]

        def resolve_window(self, address=None):
            for w in self.list_windows():
                if (address and w.address == address) or (not address and w.focused):
                    return w
            return self.list_windows()[0]

        def focus_window(self, address: str) -> bool:
            self.focused = address
            return False

        def capture_window(self, win):
            return img

        def cursor_pos(self):
            return (100, 100)

    class InterruptingExec:
        def __init__(self, svc_holder: dict) -> None:
            self.calls = 0
            self.svc_holder = svc_holder

        def execute(self, action, **kwargs):
            self.calls += 1
            if self.calls == 2:
                self.svc_holder["svc"].watcher.trigger_interrupt()
                return {"status": "interrupted_by_user"}
            return {"status": "ok"}

    holder: dict = {}
    svc = AutomationService(
        compositor=MultiWinComp(),  # type: ignore[arg-type]
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        executor=InterruptingExec(holder),  # type: ignore[arg-type]
        hud=FakeHud(),  # type: ignore[arg-type]
    )
    holder["svc"] = svc

    obs1 = svc.handle("observe", {"window": "0x1"})
    # Switch to 0x2 with inherited frame_id from 0x1 -> run_engine drops stale frame_id so cell:B2/observe on 0x2 works,
    # then interrupts on step 3 returning remaining_steps + fresh snapshot.
    res = svc.handle("act", {
        "action": "run",
        "window": "0x1",
        "frame_id": obs1["frame_id"],
        "steps": [
            {"action": "click", "target": 2},
            {"action": "observe", "window": "0x2"},
            {"action": "click", "target": 2},
            {"action": "press", "key": "Return"},
        ],
    })
    assert res["status"] == "interrupted_by_user"
    assert res["steps_executed"] == 2
    assert len(res["remaining_steps"]) == 2
    assert res["remaining_steps"][0]["action"] == "click"
    assert res["window"] == "0x2"
    assert res["frame_id"] != obs1["frame_id"]

    # Implicit _last_frame_id from 0x1 must NOT be used when acting on 0x2 by target ID
    import pytest
    svc.handle("observe", {"window": "0x1"})
    with pytest.raises(InputExecutionError) as exc_info:
        svc.handle("act", {"action": "click", "target": 2, "window": "0x2"})
    assert exc_info.value.code == "unknown_target"

    # Untargeted press/type after observe must follow the active window, not snap back to stale 0x1.
    svc.handle("observe", {"window": "0x1"})
    svc.compositor.focused = "0x2"
    press_res = svc.handle("act", {"action": "press", "key": "Return"})
    assert press_res["status"] == "ok"
    assert press_res["window"] == "0x2"

    # Empty workspace (no focused window): untargeted press must NOT hijack windows[0] (0x1).
    svc.compositor.focused = ""
    empty_res = svc.handle("act", {"action": "press", "key": "Return"})
    assert empty_res["status"] == "ok"
    assert empty_res["window"] == ""

    # Empty workspace observe must capture the active monitor without focusing windows[0].
    mon_win = WindowInfo(address="", app="desktop", title="workspace:3", workspace="3", focused=False, x=0, y=0, w=1536, h=864)
    svc.compositor.active_monitor_window = lambda: mon_win  # type: ignore[attr-defined]
    obs_empty = svc.handle("observe", {})
    assert obs_empty["window"]["address"] == ""
    assert obs_empty["window"]["app"] == "desktop"
    assert svc.compositor.focused == ""

    # Active observe blocks TTL unload
    svc._active_observes = 1
    svc._last_observe_ts = 1.0
    assert svc.maybe_unload_models(now=9999.0) is False


def test_numpy_rgb_compositor_cell_resolution_and_img_size(tmp_path: Path):
    import numpy as np

    arr = np.zeros((750, 1000, 3), dtype=np.uint8)

    class RgbCompositor(FakeCompositor):
        def capture_window_rgb(self, win):
            return arr

    executed: list[tuple[str, tuple[int, int] | None]] = []

    class FakeExec:
        def execute(self, action, **kwargs):
            executed.append((action, kwargs.get("target_xy")))
            return {"status": "ok"}

    svc = AutomationService(
        compositor=RgbCompositor(Image.new("RGB", (1000, 750))),
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        executor=FakeExec(),  # type: ignore[arg-type]
        hud=FakeHud(),  # type: ignore[arg-type]
    )
    obs = svc.handle("observe", {"window": "0x1"})
    res = svc.handle("act", {"action": "click", "cell": "D4", "window": "0x1", "frame_id": obs["frame_id"]})
    assert res["status"] == "ok"
    assert executed[0][0] == "click" and executed[0][1] is not None


def test_steering_inbox_ttl_and_audit_logger_rotation(tmp_path: Path):
    from steering import AuditLogger, SteeringInbox

    inbox = SteeringInbox(ttl_sec=1.0)
    assert inbox.consume() is None
    pushed = inbox.push("  pick   second   column  ")
    assert pushed["text"] == "pick second column"
    assert inbox.peek() == "pick second column"
    assert inbox.consume() == "pick second column"
    assert inbox.consume() is None

    # Expired note must not be delivered
    inbox.push("stale instruction", ttl_sec=1.0)
    inbox._note.expires_at -= 10.0  # type: ignore[union-attr]
    assert inbox.consume() is None

    audit_path = tmp_path / "audit.jsonl"
    logger = AuditLogger(audit_path, max_bytes=1024)
    for i in range(30):
        logger.log("act", app="calc", action="click", target=f"Button_{i}_" + ("x" * 40), status="ok")
    assert audit_path.exists()
    assert audit_path.with_name("audit.jsonl.1").exists()


def test_daemon_steer_interrupts_batch_and_surfaces_steering_note(tmp_path: Path):
    from safety import SafetyPolicy
    from steering import AuditLogger

    recorded_speeds: list[str] = []

    class RecordingExec:
        def execute(self, action, **kwargs):
            recorded_speeds.append(str(kwargs.get("speed")))
            return {"status": "ok"}

    audit_path = tmp_path / "audit.jsonl"
    svc = AutomationService(
        compositor=FakeCompositor(Image.new("RGB", (1000, 750))),
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        executor=RecordingExec(),  # type: ignore[arg-type]
        policy=SafetyPolicy(action_speed="balanced"),
        audit=AuditLogger(audit_path),
        confirm_fn=lambda **_: True,
        hud=FakeHud(),  # type: ignore[arg-type]
    )

    # 1. Non-interrupting steer surfaces on immediate next act and records speed
    svc.handle("steer", {"text": "use deliberate here", "interrupt": False})
    act_res = svc.handle("act", {"action": "click", "xy": [100, 100], "speed": "deliberate"})
    assert act_res["steering_note"] == "use deliberate here"
    assert recorded_speeds == ["deliberate"]

    # Subsequent observe should NOT see consumed steering_note, while default policy speed applies
    svc.handle("act", {"action": "click", "xy": [120, 120]})
    assert recorded_speeds[-1] == "balanced"
    assert "steering_note" not in svc.handle("observe", {"window": "0x1"})

    # 2. Interrupting steer mid-run surfaces note on interrupted result AND immediate next observe
    steps = [{"action": "wait", "ms": 200}, {"action": "wait", "ms": 200}]
    run_out: dict[str, object] = {}

    def _run_batch() -> None:
        run_out.update(svc.handle("act", {"action": "run", "steps": steps}))

    t = threading.Thread(target=_run_batch)
    t.start()
    time.sleep(0.06)
    steer_res = svc.handle("steer", {"text": "switch to chart tab"})
    assert steer_res["steered"] is True
    assert steer_res["interrupted"] is True
    t.join(timeout=2.0)

    assert run_out["status"] == "interrupted_by_user"
    assert run_out["steering_note"] == "switch to chart tab"

    follow = svc.handle("observe", {"window": "0x1"})
    assert follow["steering_note"] == "switch to chart tab"
    assert "steering_note" not in svc.handle("observe", {"window": "0x1"})

    # Destructive confirm decision gets logged to audit.jsonl
    obs = svc.handle("observe", {"window": "0x1"})
    svc.handle("act", {"action": "click", "target": 1, "window": "0x1", "frame_id": obs["frame_id"]})
    audit_lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    events = [entry["event"] for entry in audit_lines]
    assert "steer" in events and "confirm_allow" in events and "act" in events


def test_privacy_block_secret_scrub_toctou_reticle_breaker_and_hud_tasks(tmp_path: Path):
    import pytest
    from compositor import MonitorInfo
    from hud_client import HudClient
    from safety import AppRule, SafetyPolicy
    from steering import AuditLogger, scrub_secrets

    assert "sk-123" not in scrub_secrets("api_key=sk-1234567890abcdef token=xyz Bearer abcdefghij")

    # 1. Privacy zone blocks observe cleanly without screen capture
    class SecretComp(FakeCompositor):
        def __init__(self) -> None:
            super().__init__(Image.new("RGB", (400, 300)))
            self.win = WindowInfo("0x9", "keepassxc", "Vault", "1", True, 0, 0, 400, 300, 1.0)
            self.captured = False

        def capture_window(self, win):
            self.captured = True
            return super().capture_window(win)

    comp_priv = SecretComp()
    svc_priv = AutomationService(
        compositor=comp_priv,
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        audit=AuditLogger(tmp_path / "priv_audit.jsonl"),
        hud=FakeHud(),  # type: ignore[arg-type]
    )
    with pytest.raises(InputExecutionError, match="privacy"):
        svc_priv.handle("observe", {"window": "0x9"})
    assert comp_priv.captured is False

    # 2. Per-app instructions, secret scrub, reticle confirm, TOCTOU drift, and circuit breaker
    class GuardComp(FakeCompositor):
        def __init__(self) -> None:
            super().__init__(Image.new("RGB", (1000, 750)))
            self.drift_to: WindowInfo | None = None

        def monitors(self):
            return [MonitorInfo("eDP-1", 0, 0, 1920, 1080, 1.25, True)]

        def list_windows(self):
            if self.drift_to is not None:
                unfocused = WindowInfo(
                    self.win.address, self.win.app, self.win.title, self.win.workspace,
                    False, self.win.x, self.win.y, self.win.w, self.win.h, self.win.scale,
                )
                return [unfocused, self.drift_to]
            return [self.win]

    class ReticleExec:
        def __init__(self) -> None:
            self.ann: list[str] = []
            self.speeds: list[str] = []

        def annotate_wayscriber(self, shape, **kwargs):
            self.ann.append(shape)
            return {"status": "ok"}

        def execute(self, action, **kwargs):
            self.speeds.append(str(kwargs.get("speed")))
            return {"status": "ok"}

    comp = GuardComp()
    ex = ReticleExec()
    audit_path = tmp_path / "audit_full.jsonl"
    svc = AutomationService(
        compositor=comp,
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        executor=ex,  # type: ignore[arg-type]
        policy=SafetyPolicy(app_rules={"mail": AppRule(speed="deliberate", instructions="Check subject first")}),
        audit=AuditLogger(audit_path),
        confirm_fn=lambda **_: True,
        hud=FakeHud(),  # type: ignore[arg-type]
    )
    obs = svc.handle("observe", {"window": "0x1"})
    assert obs["app_instructions"] == "Check subject first"

    # Reticle box drawn & cleared during confirm + per-app speed applied
    res = svc.handle("act", {"action": "click", "target": 1, "window": "0x1", "frame_id": obs["frame_id"]})
    assert res["status"] == "ok" and ex.speeds[-1] == "deliberate"
    assert ex.ann == ["box", "clear"]

    # Stuck-loop circuit breaker trips after 3 consecutive 0-change interactive steps
    breaker = svc.handle(
        "act",
        {
            "action": "run",
            "window": "0x1",
            "steps": [
                {"action": "click", "xy": [50, 50]},
                {"action": "click", "xy": [50, 50]},
                {"action": "click", "xy": [50, 50]},
                {"action": "click", "xy": [50, 50]},
            ],
        },
    )
    assert breaker["status"] == "circuit_breaker"
    assert breaker["steps_executed"] == 3 and len(breaker["remaining_steps"]) == 1

    # TOCTOU focus drift mid-confirm aborts before execution without clicking into wrong window
    def _steal_focus_during_confirm(**_kw):
        comp.drift_to = WindowInfo("0x2", "foot", "Terminal", "1", True, 0, 0, 500, 500, 1.0)
        return True

    svc.confirm_fn = _steal_focus_during_confirm
    calls_before = len(ex.speeds)
    drift_res = svc.handle("act", {"action": "click", "target": 1, "window": "0x1", "frame_id": obs["frame_id"]})
    assert drift_res["status"] == "focus_drift" and drift_res["focused_window"] == "0x2"
    assert len(ex.speeds) == calls_before

    # Audit log scrubs credentials
    svc.audit.log("act", target="sk-abcdefghijklmnop Bearer tok_123456789")
    raw_log = audit_path.read_text(encoding="utf-8")
    assert "sk-abcdefghijklmnop" not in raw_log and "tok_123456789" not in raw_log

    # HudClient pushes compact hud.sock state events (ACTING, step ratio, STANDBY)
    hud_events: list[dict] = []
    client = HudClient(runner=hud_events.append)
    client.task_set("t1", title="Sync", state="working")
    client.banner(state="acting", text="Step 1", step=1, total=4)
    client.task_done("t1")
    time.sleep(0.08)
    client.close()
    assert any(ev.get("t") == "state" and ev.get("session") == "ACTING" and ev.get("text") == "Sync" for ev in hud_events)
    assert any(ev.get("t") == "state" and ev.get("session") == "ACTING" and ev.get("text") == "1/4" for ev in hud_events)
    assert any(ev.get("t") == "state" and ev.get("session") == "STANDBY" for ev in hud_events)


def test_negative_monitor_annotate_restore_focus_and_audit_macro(tmp_path: Path):
    from audit_macro import compile_audit_macro, read_audit_entries
    from compositor import MonitorInfo
    from steering import AuditLogger

    # Multi-monitor with left monitor at negative X (-1920..0)
    left_win = WindowInfo("0xL", "genoffice", "Sheet", "2", False, -1600, 100, 1000, 750, 1.0)
    main_win = WindowInfo("0xM", "foot", "Shell", "1", True, 0, 0, 800, 600, 1.0)

    class DualComp:
        def __init__(self) -> None:
            self.active = "0xM"
            self.focused_log: list[str] = []

        def monitors(self):
            return [MonitorInfo("HDMI-A-1", -1920, 0, 1920, 1080, 1.0, False), MonitorInfo("eDP-1", 0, 0, 1920, 1080, 1.25, True)]

        def active_window_address(self):
            return self.active

        def focus_window(self, addr: str) -> bool:
            self.active = addr
            self.focused_log.append(addr)
            return False

        def list_windows(self):
            return [
                WindowInfo(left_win.address, left_win.app, left_win.title, left_win.workspace, self.active == left_win.address, left_win.x, left_win.y, left_win.w, left_win.h, left_win.scale),
                WindowInfo(main_win.address, main_win.app, main_win.title, main_win.workspace, self.active == main_win.address, main_win.x, main_win.y, main_win.w, main_win.h, main_win.scale),
            ]

        def resolve_window(self, address=None):
            for w in self.list_windows():
                if (address and w.address == address) or (not address and w.focused):
                    return w
            return self.list_windows()[0]

        def capture_window(self, win):
            return Image.new("RGB", (1000, 750), (20, 20, 20))

        def cursor_pos(self):
            return (100, 100)

    ann_calls: list[tuple[str, tuple[int, int] | None, tuple[int, int] | None]] = []

    class DualExec:
        def execute(self, action, **kwargs):
            return {"status": "ok"}

        def annotate_wayscriber(self, shape, **kwargs):
            ann_calls.append((shape, kwargs.get("from_xy"), kwargs.get("to_xy")))
            return {"status": "ok"}

    audit_path = tmp_path / "macro_audit.jsonl"
    comp = DualComp()
    svc = AutomationService(
        compositor=comp,  # type: ignore[arg-type]
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        executor=DualExec(),  # type: ignore[arg-type]
        audit=AuditLogger(audit_path),
        confirm_fn=lambda **_: True,
        hud=FakeHud(),  # type: ignore[arg-type]
    )

    obs = svc.handle("observe", {"window": "0xL"})
    ann = svc.handle("annotate", {"shape": "box", "target": 2, "frame_id": obs["frame_id"]})
    assert ann["status"] == "ok"
    assert ann_calls[0][1] is not None and ann_calls[0][1][0] < 0  # preserved negative left-monitor X!

    # Act on 0xL with restore_focus=True returns focus back to 0xM and logs replayable macro step
    comp.active = "0xM"
    res = svc.handle("act", {"action": "click", "target": 2, "window": "0xL", "frame_id": obs["frame_id"], "restore_focus": True})
    assert res["status"] == "ok"
    assert res["restored_focus"] == "0xM"
    assert comp.active == "0xM"

    svc.handle("act", {"action": "type", "text": "hello", "window": "0xL", "restore_focus": True})
    svc.audit.log("act", app="genoffice", action="type", status="ok", window="0xL", step={"action": "type", "text": "secret=sk-1234567890abcdef"})

    entries = read_audit_entries(audit_path)
    macro = compile_audit_macro(entries, app="genoffice", window="0xL")
    assert macro["step_count"] == 2
    assert [s["action"] for s in macro["steps"]] == ["click", "type"]
    assert macro["steps"][1]["text"] == "hello"


def test_observe_crop_only_skips_perception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))

    class BoomOcr:
        def detect(self, image):
            raise AssertionError("OCR must not run during crop_only")

    class BoomDetector:
        def detect(self, image):
            raise AssertionError("Detector must not run during crop_only")

    img = Image.new("RGB", (800, 600), (20, 30, 40))
    svc = AutomationService(
        compositor=FakeCompositor(img, focused=True),
        perception=PerceptionEngine(ocr=BoomOcr(), detector=BoomDetector()),
        hud=FakeHud(),  # type: ignore[arg-type]
    )
    res = svc.handle("observe", {"window": "0x1", "crop": "B2", "crop_only": True})
    assert res["crop_only"] is True
    assert res["count"] == 0
    assert Path(res["crop_path"]).is_file()


def test_act_checks_privacy_zone_before_target_resolution_and_logs_status(tmp_path: Path):
    from audit_macro import compile_audit_macro, read_audit_entries
    from dirty_crops import snap_dirty_rects_to_cached_boxes
    from grounding_layout import DetectedElement
    from steering import AuditLogger

    img = Image.new("RGB", (800, 600), (20, 30, 40))
    comp = FakeCompositor(img, focused=True)
    comp.win = WindowInfo("0x9", "chrome", "Unlock Keyring", "1", True, 0, 0, 800, 600, 1.0)
    audit_path = tmp_path / "audit.jsonl"
    svc = AutomationService(
        compositor=comp,
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        audit=AuditLogger(audit_path),
        hud=FakeHud(),  # type: ignore[arg-type]
    )
    res = svc.handle("act", {"action": "click", "window": "0x9", "cell": "A1"})
    assert res["status"] == "denied_privacy_zone"
    entries = read_audit_entries(audit_path)
    assert entries[-1]["event"] == "privacy_block"
    assert entries[-1]["status"] == "denied"

    snapped = snap_dirty_rects_to_cached_boxes(
        [(180, 10, 240, 40)],
        [DetectedElement(id=1, kind="clickable_text", label="Program: Scene", box=(100, 12, 220, 36), confidence=0.9)],
        800,
        600,
    )
    assert snapped is not None and snapped[0][0] <= 100 - 12

    stale_entries = [
        {"ts": "2020-01-01T00:00:00+00:00", "event": "act", "app": "genoffice", "status": "ok", "window": "0x1", "step": {"action": "click", "xy": [10, 10]}},
        {"ts": "2099-01-01T00:00:00+00:00", "event": "act", "app": "genoffice", "status": "ok", "window": "0x1", "step": {"action": "press", "key": "Return"}},
    ]
    macro = compile_audit_macro(stale_entries, app="genoffice", since_min=60)
    assert [s["action"] for s in macro["steps"]] == ["press"]


def test_observe_full_screen_config_and_override(tmp_path: Path):
    import argparse

    from observe_cli import handle_observe, register_observe_parser
    from safety import load_policy

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[observe]\nfull_screen = true\n", encoding="utf-8")
    pol = load_policy(cfg_path)
    img = Image.new("RGB", (800, 600), (10, 20, 30))
    comp = FakeCompositor(img, focused=True)
    mon_win = WindowInfo(address="", app="desktop", title="workspace:1", workspace="1", focused=False, x=0, y=0, w=800, h=600)
    comp.active_monitor_window = lambda: mon_win  # type: ignore[attr-defined]
    hud = FakeHud()
    svc = AutomationService(
        compositor=comp,
        perception=PerceptionEngine(ocr=FakeOcr(), detector=FakeDetector()),
        policy=pol,
        hud=hud,  # type: ignore[arg-type]
    )
    assert svc.observe_full_screen is True

    # Config true captures entire active monitor even when a window is focused.
    res_screen = svc.handle("observe", {})
    assert res_screen["window"]["address"] == ""
    assert res_screen["window"]["app"] == "desktop"
    assert any(kind == "banner" and kw.get("text") == "Observing screen" for kind, kw in hud.events)

    # Explicit full_screen=False overrides config back to focused window.
    res_win = svc.handle("observe", {"full_screen": False})
    assert res_win["window"]["address"] == "0x1"

    # Explicit window address overrides config.
    res_addr = svc.handle("observe", {"window": "0x1"})
    assert res_addr["window"]["address"] == "0x1"

    # Combining explicit window and --screen fails clearly.
    with pytest.raises(InputExecutionError, match="cannot combine --screen with --window"):
        svc.handle("observe", {"window": "0x1", "full_screen": True})

    # CLI flags --screen / --no-screen map cleanly to RPC param.
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", default=False)
    sub = parser.add_subparsers(dest="cmd")
    register_observe_parser(sub, argparse.ArgumentParser)
    seen: list[dict[str, object]] = []

    rc = handle_observe(
        parser.parse_args(["observe", "--screen"]),
        parse_fields_fn=lambda _f, d, _a, _h: d,
        maybe_reexec_venv_fn=lambda: None,
        rpc_call_fn=lambda _m, p, timeout=None: (seen.append(p) or {"elements": []}),
        emit_error_fn=lambda *_a, **_k: None,
        emit_result_fn=lambda *_a, **_k: None,
        daemon_err_cls=RuntimeError,
        rpc_err_cls=RuntimeError,
    )
    assert rc == 0 and seen[-1]["full_screen"] is True
    rc2 = handle_observe(
        parser.parse_args(["observe", "--no-screen"]),
        parse_fields_fn=lambda _f, d, _a, _h: d,
        maybe_reexec_venv_fn=lambda: None,
        rpc_call_fn=lambda _m, p, timeout=None: (seen.append(p) or {"elements": []}),
        emit_error_fn=lambda *_a, **_k: None,
        emit_result_fn=lambda *_a, **_k: None,
        daemon_err_cls=RuntimeError,
        rpc_err_cls=RuntimeError,
    )
    assert rc2 == 0 and seen[-1]["full_screen"] is False
