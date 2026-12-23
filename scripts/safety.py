"""Safety policy gate (config.toml / legacy rules.toml + desktop confirm) and Escx2 / input override watcher."""

from __future__ import annotations

import json
import re
import selectors
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gate_policy import GateDecision, evaluate_gate, normalize_gate_mode
from oa_config import load_raw_config, resolve_config_path

DEFAULT_PATTERNS = ("delete", "remove", "send", "submit", "publish", "purchase", "sudo", "rm -rf")
DEFAULT_DENY_APPS = (
    # Password managers & secret vaults
    "1password",
    "bitwarden",
    "keepassxc",
    "org.keepassxc.keepassxc",
    "proton pass",
    "proton-pass",
    "dashlane",
    "enpass",
    "seahorse",
    "org.gnome.seahorse.application",
    "kwalletmanager",
    "org.kde.kwalletmanager",
    "kwalletd5",
    "kwalletd6",
    "buttercup",
    "nordpass",
    "keeperpasswordmanager",
    "pwsafe",
    "com.belmoussaoui.authenticator",
    "otpclient",
    "yubioath-flutter",
    "yubikey-authenticator",
    # OS auth, keyring, GPG, SSH & FIDO prompts
    "polkit-gnome-authentication-agent-1",
    "org.kde.polkit-kde-authentication-agent-1",
    "hyprpolkitagent",
    "lxqt-policykit-agent",
    "xfce-polkit",
    "gcr-prompter",
    "pinentry",
    "pinentry-gtk-2",
    "pinentry-gnome3",
    "pinentry-qt",
    "pinentry-qt5",
    "pinentry-curses",
    "ksshaskpass",
    "ssh-askpass",
    "x11-ssh-askpass",
    # Crypto wallets & privacy browsers
    "electrum",
    "exodus",
    "ledger live",
    "trezor-suite",
    "monero-wallet-gui",
    "sparrow",
    "feather",
    "tor browser",
)
# Global title regexes (safe on terminals, editors, and browsers).
DEFAULT_DENY_TITLES = (
    r"\b(pinentry|unlock\s+keyring|polkit\s+agent|authentication\s+required|enter\s+passphrase|gpg\s+passphrase|ssh\s+passphrase)\b",
    r"(\s[-—|·]\s|\()(inprivate|incognito|private\s+browsing)\b",
    r"\b(bitwarden|1password|proton\s+pass|dashlane|lastpass|vaultwarden|metamask|phantom\s+wallet|rabby\s+wallet)\b",
)
# Browser-only title regexes to avoid false positives on dev docs/editors (e.g. auth.py, Stripe Billing Docs).
DEFAULT_DENY_TITLES_BROWSER = (
    r"(^|\s[-—|·]\s)(sign\s+in|log\s+in|login|single\s+sign[- ]on|authorize\s+application|oauth\s+consent)(\s[-—|·]\s|$)",
    r"\b(two[- ]factor|2fa|multi[- ]factor|mfa\s+verification|verify\s+your\s+identity|enter\s+(verification|security|one[- ]time)\s+code|recovery\s+codes?|backup\s+codes?|security\s+key|passkey\s+sign[- ]in)\b",
    r"\b(checkout|complete\s+(your\s+)?payment|payment\s+(details|method)|enter\s+card\s+details|credit\s+card\s+payment|upi\s+payment|razorpay\s+checkout|stripe\s+checkout|paypal\s+checkout|google\s+pay|apple\s+pay)\b",
    r"\b(online\s+banking|net\s*banking|internet\s+banking|account\s+summary\s+[-—|]\s+.*bank|wire\s+transfer)\b",
)
BROWSER_APPS = (
    "firefox",
    "zen",
    "chromium",
    "google-chrome",
    "chrome",
    "brave",
    "vivaldi",
    "librewolf",
    "epiphany",
    "ladybird",
)
ACTION_SPEEDS = ("fast", "balanced", "deliberate")
VIRTUAL_KEYWORDS = ("ydotool", "uinput", "virtual")
BUS_VIRTUAL = 0x06
ESC_CODE = 1


def default_rules_path() -> Path:
    return resolve_config_path()


def normalize_action_speed(value: object, *, default: str = "fast") -> str:
    speed = str(value or default).strip().lower()
    if speed not in ACTION_SPEEDS:
        allowed = "|".join(ACTION_SPEEDS)
        raise ValueError(f"unsupported action_speed {value!r}; expected {allowed}")
    return speed


@dataclass(frozen=True)
class AppRule:
    speed: str | None = None
    instructions: str = ""


@dataclass(frozen=True)
class SafetyPolicy:
    patterns: tuple[str, ...] = DEFAULT_PATTERNS
    allow_apps: tuple[str, ...] = ()
    deny_apps: tuple[str, ...] = DEFAULT_DENY_APPS
    deny_titles: tuple[str, ...] = DEFAULT_DENY_TITLES
    deny_titles_browser: tuple[str, ...] = DEFAULT_DENY_TITLES_BROWSER
    allow_commands: tuple[str, ...] = ()
    ask_commands: tuple[str, ...] = ()
    deny_commands: tuple[str, ...] = ()
    mode: str = "smart"
    app_rules: dict[str, AppRule] = field(default_factory=dict)
    strict_exit: bool = False
    prompt_timeout_sec: int = 30
    action_speed: str = "fast"
    rules_path: Path = field(default_factory=default_rules_path)


def load_policy(path: Path | None = None) -> SafetyPolicy:
    data, target = load_raw_config(path)
    if not target.is_file():
        return SafetyPolicy(rules_path=target)
    gate = data.get("gate", {})
    execution = data.get("execution", {})
    raw_speed = execution.get("action_speed", gate.get("action_speed", "fast"))
    apps_raw = data.get("apps", {})
    app_rules: dict[str, AppRule] = {}
    if isinstance(apps_raw, dict):
        for name, cfg in apps_raw.items():
            if not isinstance(cfg, dict):
                continue
            sp = cfg.get("action_speed", cfg.get("speed"))
            app_rules[str(name).strip().lower()] = AppRule(
                speed=normalize_action_speed(sp) if sp is not None else None,
                instructions=" ".join(str(cfg.get("instructions") or "").split()),
            )
    return SafetyPolicy(
        patterns=tuple(str(p) for p in gate.get("patterns", DEFAULT_PATTERNS)),
        allow_apps=tuple(str(a).lower() for a in gate.get("allow_apps", ())),
        deny_apps=tuple(str(a).lower() for a in gate.get("deny_apps", DEFAULT_DENY_APPS)),
        deny_titles=tuple(str(t) for t in gate.get("deny_titles", DEFAULT_DENY_TITLES)),
        deny_titles_browser=tuple(str(t) for t in gate.get("deny_titles_browser", DEFAULT_DENY_TITLES_BROWSER)),
        allow_commands=tuple(str(c).strip() for c in gate.get("allow_commands", ()) if str(c).strip()),
        ask_commands=tuple(str(c).strip() for c in gate.get("ask_commands", ()) if str(c).strip()),
        deny_commands=tuple(str(c).strip() for c in gate.get("deny_commands", ()) if str(c).strip()),
        mode=normalize_gate_mode(gate.get("mode", "smart")),
        app_rules=app_rules,
        strict_exit=bool(gate.get("strict_exit", False)),
        prompt_timeout_sec=max(1, int(gate.get("prompt_timeout_sec", 30))),
        action_speed=normalize_action_speed(raw_speed),
        rules_path=target,
    )


@dataclass(frozen=True)
class PrivacyVerdict:
    action: str  # "allow" | "mask" | "deny"
    reason: str = ""
    mask_rects: tuple[tuple[int, int, int, int], ...] = ()
    redacted_windows: tuple[str, ...] = ()


def logical_rect_to_px_rect(
    win_rect: tuple[int, int, int, int],
    origin: tuple[int, int],
    scale: float,
    frame_size: tuple[int, int],
    *,
    pad_px: int = 6,
) -> tuple[int, int, int, int] | None:
    """Convert logical (x, y, w, h) relative to capture origin into padded physical pixel (x1, y1, x2, y2)."""
    wx, wy, ww, wh = win_rect
    ox, oy = origin
    fw, fh = frame_size
    if ww <= 0 or wh <= 0 or fw <= 0 or fh <= 0:
        return None
    sc = max(0.1, float(scale))
    x1 = max(0, int((wx - ox) * sc) - pad_px)
    y1 = max(0, int((wy - oy) * sc) - pad_px)
    x2 = min(fw, int((wx - ox + ww) * sc) + pad_px)
    y2 = min(fh, int((wy - oy + wh) * sc) + pad_px)
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def _rect_intersection(
    a: tuple[int, int, int, int],
    b: tuple[int, int, int, int],
) -> tuple[int, int, int, int] | None:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2 - x1, y2 - y1)


def check_workspace_privacy(
    policy: SafetyPolicy,
    *,
    windows: list[Any],
    layers: list[str] | tuple[str, ...] = (),
    target_window: Any | None = None,
    full_monitor: bool = True,
    pad_px: int = 6,
) -> PrivacyVerdict:
    """3-tier workspace privacy check: ALLOW | MASK | DENY."""
    for ns in layers:
        if rule := match_privacy_zone(policy, app=str(ns), title=str(ns)):
            return PrivacyVerdict(action="deny", reason=rule)

    active = target_window if target_window is not None else next((w for w in windows if getattr(w, "focused", False)), None)
    if active is not None and (rule := match_privacy_zone(policy, app=getattr(active, "app", ""), title=getattr(active, "title", ""))):
        return PrivacyVerdict(action="deny", reason=rule)

    if not windows:
        return PrivacyVerdict(action="allow")

    if full_monitor:
        ref = target_window if target_window is not None else (active or windows[0])
        origin = (int(getattr(ref, "monitor_x", getattr(ref, "x", 0))), int(getattr(ref, "monitor_y", getattr(ref, "y", 0))))
        scale = float(getattr(ref, "scale", 1.0) or 1.0)
        fw = int(getattr(ref, "monitor_w", 0) or round(int(getattr(ref, "w", 0)) * scale))
        fh = int(getattr(ref, "monitor_h", 0) or round(int(getattr(ref, "h", 0)) * scale))
        masks: list[tuple[int, int, int, int]] = []
        redacted: list[str] = []
        for win in windows:
            if getattr(win, "hidden", False):
                continue
            rule = match_privacy_zone(policy, app=getattr(win, "app", ""), title=getattr(win, "title", ""))
            if not rule:
                continue
            px = logical_rect_to_px_rect(
                (int(win.x), int(win.y), int(win.w), int(win.h)),
                origin, scale, (fw, fh), pad_px=pad_px,
            )
            if px is not None:
                masks.append(px)
                redacted.append(f"{win.app}:{rule}")
        if masks:
            return PrivacyVerdict(action="mask", reason=redacted[0], mask_rects=tuple(masks), redacted_windows=tuple(redacted))
        return PrivacyVerdict(action="allow")

    if target_window is None:
        return PrivacyVerdict(action="allow")

    t_rect = (int(target_window.x), int(target_window.y), int(target_window.w), int(target_window.h))
    t_area = max(1, t_rect[2] * t_rect[3])
    t_scale = float(getattr(target_window, "scale", 1.0) or 1.0)
    t_frame = (round(t_rect[2] * t_scale), round(t_rect[3] * t_scale))
    t_addr = str(getattr(target_window, "address", ""))
    masks = []
    redacted = []
    for win in windows:
        if getattr(win, "hidden", False) or str(getattr(win, "address", "")) == t_addr:
            continue
        if not (getattr(win, "floating", False) or getattr(win, "pinned", False)):
            continue
        rule = match_privacy_zone(policy, app=getattr(win, "app", ""), title=getattr(win, "title", ""))
        if not rule:
            continue
        ov = _rect_intersection(t_rect, (int(win.x), int(win.y), int(win.w), int(win.h)))
        if ov is None:
            continue
        if (ov[2] * ov[3]) / float(t_area) > 0.50:
            return PrivacyVerdict(action="deny", reason=f"overlap:{win.app}:{rule}")
        px = logical_rect_to_px_rect(ov, (t_rect[0], t_rect[1]), t_scale, t_frame, pad_px=pad_px)
        if px is not None:
            masks.append(px)
            redacted.append(f"{win.app}:{rule}")
    if masks:
        return PrivacyVerdict(action="mask", reason=redacted[0], mask_rects=tuple(masks), redacted_windows=tuple(redacted))
    return PrivacyVerdict(action="allow")


def apply_privacy_mask(img: Any, mask_rects: tuple[tuple[int, int, int, int], ...] | list[tuple[int, int, int, int]]) -> Any:
    """Fill each (x1, y1, x2, y2) physical pixel rect with solid #000000 in memory."""
    if not mask_rects:
        return img
    if hasattr(img, "shape") and hasattr(img, "copy"):
        out = img.copy()
        h, w = out.shape[:2]
        for x1, y1, x2, y2 in mask_rects:
            out[max(0, y1) : min(h, y2), max(0, x1) : min(w, x2)] = 0
        return out
    from PIL import ImageDraw

    out = img.copy()
    draw = ImageDraw.Draw(out)
    for x1, y1, x2, y2 in mask_rects:
        draw.rectangle([x1, y1, x2, y2], fill=(0, 0, 0))
    return out


def point_in_denied_rect(x: float, y: float, rects: tuple[tuple[int, int, int, int], ...] | list[tuple[int, int, int, int]]) -> bool:
    return any(x1 <= x <= x2 and y1 <= y <= y2 for x1, y1, x2, y2 in rects)


def check_point_privacy(
    policy: SafetyPolicy,
    x: float,
    y: float,
    windows: list[Any],
    *,
    pad_logical: int = 6,
) -> str | None:
    """Return matched rule if logical point (x, y) falls inside any visible denied window rect."""
    for win in windows:
        if getattr(win, "hidden", False):
            continue
        rule = match_privacy_zone(policy, app=getattr(win, "app", ""), title=getattr(win, "title", ""))
        if not rule:
            continue
        if (win.x - pad_logical) <= x <= (win.x + win.w + pad_logical) and (win.y - pad_logical) <= y <= (win.y + win.h + pad_logical):
            return f"{win.app}:{rule}"
    return None


__all__ = [
    "GateDecision",
    "PrivacyVerdict",
    "SafetyPolicy",
    "apply_privacy_mask",
    "check_point_privacy",
    "check_workspace_privacy",
    "evaluate_gate",
    "logical_rect_to_px_rect",
    "point_in_denied_rect",
]


def is_browser_app(app: str) -> bool:
    low = app.strip().lower()
    return bool(low) and any(tok in low for tok in BROWSER_APPS)


def match_privacy_zone(policy: SafetyPolicy, *, app: str = "", title: str = "") -> str | None:
    low_app = app.strip().lower()
    for denied in policy.deny_apps:
        tok = denied.strip().lower()
        if tok and (low_app == tok or tok in low_app):
            return f"app:{denied}"
    if title:
        for pat in policy.deny_titles:
            if pat and re.search(pat, title, flags=re.IGNORECASE):
                return f"title:{pat}"
        if is_browser_app(low_app):
            for pat in policy.deny_titles_browser:
                if pat and re.search(pat, title, flags=re.IGNORECASE):
                    return f"title:{pat}"
    return None


def resolve_app_rule(policy: SafetyPolicy, app: str) -> AppRule | None:
    low = app.strip().lower()
    if not low:
        return None
    if low in policy.app_rules:
        return policy.app_rules[low]
    for key, rule in policy.app_rules.items():
        if low.startswith(key) or key in low:
            return rule
    return None


def _split_camel_case(text: str) -> str:
    """Insert spaces at CamelCase/acronym boundaries for OCR-merged labels like DeleteRule."""
    step1 = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", step1)


def match_destructive_pattern(
    policy: SafetyPolicy,
    *,
    app: str = "",
    label: str = "",
    neighbor: str = "",
    text: str = "",
    key: str = "",
) -> str | None:
    if app.lower() in policy.allow_apps:
        return None
    haystack = " ".join(part for part in (label, neighbor, text, key) if part)
    if not haystack:
        return None
    split_haystack = _split_camel_case(haystack)
    for pat in policy.patterns:
        rx = rf"(?i)(?<!\w){re.escape(pat)}(?!\w)"
        if re.search(rx, haystack) or re.search(rx, split_haystack):
            return pat
    return None


def _confirm_via_shell_plugin(
    *,
    app: str,
    action: str,
    target_desc: str,
    timeout_sec: int,
) -> bool | None:
    """Use the archer.hud (or legacy safety-prompt) Omarchy shell overlay; None on fallback."""
    req_id = uuid.uuid4().hex[:12]
    payload = json.dumps({
        "id": req_id,
        "subtitle": app or "On your laptop",
        "title": f"Allow {action} on {target_desc or 'target'}?",
        "timeoutMs": timeout_sec * 1000,
    }, separators=(",", ":"))
    ipc_target: str | None = None
    result_file: Path | None = None
    for candidate in ("hud", "safety-prompt"):
        try:
            proc = subprocess.run(["omarchy", "shell", candidate, "prompt", payload], capture_output=True, text=True, timeout=3, check=False)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            continue
        try:
            info = json.loads(proc.stdout)
            result_file = Path(str(info["resultFile"]))
            ipc_target = candidate
            break
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
    if ipc_target is None or result_file is None:
        return None

    deadline = time.monotonic() + timeout_sec + 1.5
    while time.monotonic() < deadline:
        if result_file.is_file():
            try:
                res = json.loads(result_file.read_text(encoding="utf-8"))
                decision = res.get("decision")
                if decision in ("allow", "cancel", "timeout"):
                    result_file.unlink(missing_ok=True)
                    return decision == "allow"
            except (json.JSONDecodeError, OSError):
                pass
        time.sleep(0.05)
    subprocess.run(["omarchy", "shell", ipc_target, "cancel", req_id], capture_output=True, check=False)
    result_file.unlink(missing_ok=True)
    return False


def confirm_desktop_action(
    *,
    app: str,
    action: str,
    target_desc: str,
    timeout_sec: int = 30,
) -> bool:
    """Prompt via archer.safety-prompt shell overlay, falling back to menu select / zenity."""
    plugin_res = _confirm_via_shell_plugin(
        app=app,
        action=action,
        target_desc=target_desc,
        timeout_sec=timeout_sec,
    )
    if plugin_res is not None:
        return plugin_res

    prompt = f"{app or 'desktop'}: {action} on {target_desc or 'target'}?"
    try:
        proc = subprocess.run(
            ["omarchy", "menu", "select", prompt, "Approve", "Cancel"],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip() == "Approve":
            return True
        if proc.returncode == 0:
            return False
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    try:
        zen = subprocess.run(
            ["zenity", "--question", "--title=omarchy-automation safety gate", f"--text={prompt}", f"--timeout={timeout_sec}"],
            capture_output=True,
            timeout=timeout_sec + 2,
            check=False,
        )
        return zen.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def is_virtual_input_device(name: str, bustype: int | None = None, phys: str = "") -> bool:
    """Filter out ydotool / uinput virtual devices so injected inputs never self-abort."""
    if bustype == BUS_VIRTUAL:
        return True
    blob = f"{name} {phys}".lower()
    return any(tok in blob for tok in VIRTUAL_KEYWORDS)


class AbortWatcher:
    """Watches for double-Esc (<=400ms) or physical user input during an active run."""

    def __init__(
        self,
        *,
        cursor_fn: Callable[[], tuple[int, int]] | None = None,
        esc_window_sec: float = 0.40,
        cursor_delta_px: int = 12,
        poll_interval_sec: float = 0.05,
        on_abort: Callable[[], None] | None = None,
    ) -> None:
        self.abort_event = threading.Event()
        self.interrupt_event = threading.Event()
        self._active_run = threading.Event()
        self._stop = threading.Event()
        self._cursor_fn = cursor_fn
        self._on_abort = on_abort
        self._esc_window = esc_window_sec
        self._cursor_delta = cursor_delta_px
        self._poll_interval = poll_interval_sec
        self._last_esc_ts = 0.0
        self._expected_cursor: tuple[int, int] | None = None
        self._evdev_active = False
        self._fallback_mode = "none"
        self._thread: threading.Thread | None = None
        self._ignore_rel_names = ("kanata",)
        self._synthetic_lock = threading.Lock()
        self._synthetic_until: dict[int, float] = {}

    @property
    def evdev_active(self) -> bool:
        return self._evdev_active

    @property
    def fallback_mode(self) -> str:
        return self._fallback_mode

    def begin_run(self, expected_cursor: tuple[int, int] | None = None, *, clear_abort: bool = True) -> None:
        if clear_abort:
            self.abort_event.clear()
        self.interrupt_event.clear()
        self._expected_cursor = expected_cursor
        self._active_run.set()

    def set_expected_cursor(self, pos: tuple[int, int]) -> None:
        self._expected_cursor = pos

    def end_run(self) -> None:
        self._active_run.clear()

    def trigger_abort(self) -> None:
        self.abort_event.set()

    def trigger_interrupt(self) -> None:
        self.interrupt_event.set()

    def expect_synthetic_keys(
        self,
        codes: list[int] | tuple[int, ...],
        ttl_sec: float = 0.45,
        *,
        now: float | None = None,
    ) -> None:
        """Allow passthrough remappers (e.g. kanata) to echo synthetic ydotool keys briefly."""
        base = time.monotonic() if now is None else now
        deadline = base + max(0.05, ttl_sec)
        with self._synthetic_lock:
            for code in codes:
                if code != ESC_CODE and deadline > self._synthetic_until.get(int(code), 0.0):
                    self._synthetic_until[int(code)] = deadline

    def process_evdev_event(
        self,
        ev_type: int,
        ev_code: int,
        ev_value: int,
        now: float,
        *,
        device_name: str = "",
    ) -> bool:
        """Process one non-virtual evdev event; Esc x 2 aborts, other physical input interrupts."""
        if ev_type == 1 and ev_code == ESC_CODE:
            if ev_value == 1:
                if self._last_esc_ts and (now - self._last_esc_ts) <= self._esc_window:
                    self._last_esc_ts = 0.0
                    self.abort_event.set()
                    if self._on_abort is not None:
                        self._on_abort()
                    return True
                self._last_esc_ts = now
            return False
        if self._active_run.is_set() and ev_type in (1, 2):
            low_name = device_name.lower()
            is_passthrough = any(tok in low_name for tok in self._ignore_rel_names)
            if ev_type == 1:
                if ev_value == 0:
                    return False
                if is_passthrough:
                    with self._synthetic_lock:
                        if self._synthetic_until.get(ev_code, 0.0) >= now:
                            return False
            if ev_type == 2 and (abs(ev_value) < 2 or is_passthrough):
                return False
            self.interrupt_event.set()
            return True
        return False

    def check_cursor_delta(self, current: tuple[int, int]) -> bool:
        if not self._active_run.is_set() or self._expected_cursor is None:
            return False
        dx = abs(current[0] - self._expected_cursor[0])
        dy = abs(current[1] - self._expected_cursor[1])
        if dx > self._cursor_delta or dy > self._cursor_delta:
            self.interrupt_event.set()
            return True
        return False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        devices = self._open_physical_evdev_devices()
        if devices:
            self._evdev_active = True
            self._fallback_mode = "none"
            self._thread = threading.Thread(target=self._run_evdev, args=(devices,), daemon=True)
        else:
            self._evdev_active = False
            self._fallback_mode = "cursor_delta"
            self._thread = threading.Thread(target=self._run_cursor_poll, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._active_run.clear()
        if self._thread:
            self._thread.join(timeout=1.0)

    def _open_physical_evdev_devices(self) -> list[object]:
        try:
            import evdev
        except ImportError:
            return []
        opened: list[object] = []
        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
                info = getattr(dev, "info", None)
                bustype = getattr(info, "bustype", None)
                if is_virtual_input_device(dev.name or "", bustype=bustype, phys=dev.phys or ""):
                    dev.close()
                    continue
                opened.append(dev)
            except OSError:
                continue
        return opened

    def _run_evdev(self, devices: list[object]) -> None:
        sel = selectors.DefaultSelector()
        for dev in devices:
            sel.register(dev, selectors.EVENT_READ)
        try:
            while not self._stop.is_set():
                for key, _ in sel.select(timeout=0.1):
                    dev = key.fileobj
                    try:
                        dev_name = getattr(dev, "name", "") or ""
                        for event in dev.read():
                            self.process_evdev_event(
                                event.type,
                                event.code,
                                event.value,
                                time.monotonic(),
                                device_name=dev_name,
                            )
                    except OSError:
                        continue
        finally:
            sel.close()
            for dev in devices:
                try:
                    dev.close()
                except OSError:
                    pass

    def _run_cursor_poll(self) -> None:
        while not self._stop.is_set():
            if self._active_run.is_set() and self._cursor_fn is not None:
                try:
                    self.check_cursor_delta(self._cursor_fn())
                except OSError:
                    break
            time.sleep(self._poll_interval)
