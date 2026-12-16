"""
High-level automation API for linux-automation.
"""
from __future__ import annotations

import time

import browser as system_browser
import clipboard as system_clip
import events as system_events
import hyprland
import input as system_input
import ocr as system_ocr


def click(x=0, y=0, button="left"):
    """Click at global logical coords ``(x, y)``. ``button`` is ``"left"`` or ``"right"``."""
    btn = "0x110" if button == "left" else "0x111"
    if x or y:
        system_input.move_pointer(x, y)
    system_input.run_ydotool(["click", btn])


def type_text(text: str):
    """Type a string via ``wtype`` on Wayland, falling back to ``ydotool``."""
    system_input.type_text(text)


def hotkey(keys: str, window_address: str | None = None):
    """Press a key combination like ``"ctrl+c"`` or ``"super+return"``."""
    system_input.hotkey(keys, window_address=window_address)


def dispatch_batch(commands: list[str]) -> str:
    """Execute multiple Hyprland dispatchers in a single compositor frame via ``[[BATCH]]``."""
    return hyprland.dispatch_batch(commands)


def launch(cmd: str, workspace: str | int | None = None, background: bool = False) -> str:
    """
    Spawn ``cmd`` detached in a planned workspace via Hyprland UNIX socket
    (enforcing max 2 apps per workspace). When ``background=True``, launches
    silently on that workspace without stealing focus.
    """
    target_ws = hyprland.find_planned_or_available_workspace(workspace)
    if cmd.endswith(".desktop"):
        exec_str = f"gtk-launch {cmd}"
    else:
        exec_str = f"nohup {cmd} >/dev/null 2>&1 &"
    if background:
        hyprland.dispatch_lua(f"exec [workspace {target_ws} silent] {exec_str}")
    else:
        hyprland.dispatch_batch([
            f'hl.dsp.focus({{ workspace = "{hyprland._lua_quote(str(target_ws))}" }})',
            f'hl.dsp.exec_cmd("{hyprland._lua_quote(exec_str)}")',
        ])
    return target_ws


def organize_workspaces():
    return hyprland.organize_workspaces()


def wait(seconds: float):
    time.sleep(seconds)


def wait_for_event(event_name: str, match: str | None = None, timeout: float = 10.0) -> dict | None:
    return system_events.wait_for_event(event_name, match=match, timeout=timeout)


def focus(target: str):
    hyprland.focus_window(target)


def find_window(class_name: str):
    clients = hyprland.get_json("clients") or []
    for c in clients:
        if class_name.lower() in str(c.get("class", "")).lower():
            return c
    return None


def find_window_by_title(title_substring: str):
    clients = hyprland.get_json("clients") or []
    for c in clients:
        if title_substring.lower() in str(c.get("title", "")).lower():
            return c
    return None


def move_window(target_workspace: str, target: str | None = None, silent: bool = False):
    return hyprland.move_window_to_workspace(str(target_workspace), target=target, silent=silent)


def move_window_pixel(x: int, y: int, target: str | None = None, relative: bool = False):
    return hyprland.move_window_pixel(x, y, target=target, relative=relative)


def resize_window(width_delta: int = 0, height_delta: int = 0, target: str | None = None):
    return hyprland.resize_window(width_delta, height_delta, target=target)


def resize_window_pixel(width: int, height: int, target: str | None = None, relative: bool = False):
    return hyprland.resize_window_pixel(width, height, target=target, relative=relative)


def float_window(state: str = "toggle", target: str | None = None):
    return hyprland.set_window_float(state=state, target=target)


def fullscreen(mode: str = "fullscreen", state: str = "toggle", target: str | None = None):
    return hyprland.set_window_fullscreen(mode=mode, state=state, target=target)


def maximize(state: str = "toggle", target: str | None = None):
    return hyprland.set_window_fullscreen(mode="maximized", state=state, target=target)


def pin_window(target: str | None = None):
    return hyprland.pin_window(target=target)


def center_window(target: str | None = None):
    return hyprland.center_window(target=target)


def close_window(target: str | None = None):
    return hyprland.close_window(target=target)


def toggle_special(scratchpad_name: str = "special"):
    hyprland.toggle_special(scratchpad_name)


def copy(text: str):
    """Set the Wayland clipboard without deadlocking on ``wl-copy`` ownership."""
    system_clip.copy_text(text)


def paste() -> str:
    return system_clip.paste_text()


def capture(mode="fullscreen", output=None, delay=0.0, window=None):
    import screen
    return screen.capture(mode=mode, output=output, delay=delay, window=window)


def ocr(source="region", file=None, boxes=False):
    return system_ocr.run_ocr(source=source, file=file, boxes=boxes)


def browser_open(url: str):
    return system_browser.run_agent_browser(["open", url])


def browser_click(selector: str):
    return system_browser.run_agent_browser(["click", selector])


def browser_extract(selector: str | None = None):
    args = ["get", "text", selector] if selector else ["snapshot"]
    return system_browser.run_agent_browser(args)
