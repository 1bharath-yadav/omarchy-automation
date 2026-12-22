"""Shared 3-tier gate policy evaluator (manual | smart | autonomous) for oa act and oa-voice."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from safety import SafetyPolicy

GATE_MODES = ("manual", "smart", "autonomous")
GateAction = Literal["allow", "ask", "deny"]

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CHAIN_SPLIT_RE = re.compile(r"(?:&&|\|\||[;|\n])")
_UNSAFE_SHELL_RE = re.compile(r"(?:\$\(|`|<\(|>\(|>{1,2})")
_WRAPPER_PREFIXES = ("sh ", "bash ", "zsh ", "dash ", "eval ", "exec ", "sudo ", "env ")


@dataclass(frozen=True)
class GateDecision:
    """Result of evaluating a desktop or voice action against SafetyPolicy."""

    action: GateAction
    reason: str


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences so terminal styling cannot evade policy checks."""
    return _ANSI_RE.sub("", text or "")


def normalize_gate_mode(value: object, *, default: str = "smart") -> str:
    mode = str(value or default).strip().lower()
    if mode not in GATE_MODES:
        allowed = "|".join(GATE_MODES)
        raise ValueError(f"unsupported gate mode {value!r}; expected {allowed}")
    return mode


def _matches_cmd_pattern(pattern: str, text: str) -> bool:
    pat = pattern.strip()
    if not pat:
        return False
    # Multi-word or symbol patterns use case-insensitive substring; bare words use word boundaries.
    if re.search(r"\W", pat):
        return pat.lower() in text.lower()
    return bool(re.search(rf"(?i)(?<!\w){re.escape(pat)}(?!\w)", text))


def _all_segments_allowed(command: str, allow_commands: tuple[str, ...]) -> str | None:
    """Return matched prefix only if command has no unsafe shell syntax and every segment matches."""
    if not command or not allow_commands:
        return None
    if _UNSAFE_SHELL_RE.search(command):
        return None
    segments = [seg.strip() for seg in _CHAIN_SPLIT_RE.split(command) if seg.strip()]
    if not segments:
        return None
    first_match: str | None = None
    for seg in segments:
        low_seg = seg.lower()
        if any(low_seg.startswith(w) for w in _WRAPPER_PREFIXES):
            return None
        matched = next(
            (p for p in allow_commands if p and (low_seg == p.lower() or low_seg.startswith(p.lower() + " "))),
            None,
        )
        if matched is None:
            return None
        if first_match is None:
            first_match = matched
    return first_match


def evaluate_gate(
    policy: SafetyPolicy,
    *,
    app: str = "",
    title: str = "",
    label: str = "",
    neighbor: str = "",
    text: str = "",
    key: str = "",
    command: str = "",
) -> GateDecision:
    """Evaluate one action against SafetyPolicy with strict deny > ask > allow > mode precedence."""
    from safety import match_destructive_pattern, match_privacy_zone

    clean_cmd = strip_ansi(command).strip()
    clean_text = strip_ansi(text).strip()
    clean_label = strip_ansi(label).strip()
    clean_title = strip_ansi(title).strip()
    haystack = clean_cmd or clean_text

    # 1. Hard deny (non-overridable even in autonomous mode or allow_apps/allow_commands).
    zone = match_privacy_zone(policy, app=app, title=clean_title)
    if zone is not None:
        return GateDecision("deny", zone)
    if haystack:
        for pat in policy.deny_commands:
            if _matches_cmd_pattern(pat, haystack):
                return GateDecision("deny", f"deny_command:{pat}")

    # 2. Explicit per-command ask (overrides autonomous mode and allow_commands).
    if haystack:
        for pat in policy.ask_commands:
            if _matches_cmd_pattern(pat, haystack):
                return GateDecision("ask", f"ask_command:{pat}")

    # 3. Safe allow_commands check (only when free of wrappers/subshells/redirections).
    if clean_cmd:
        allowed = _all_segments_allowed(clean_cmd, policy.allow_commands)
        if allowed is not None:
            return GateDecision("allow", f"allow_command:{allowed}")

    # 4. Mode dispatch (manual | smart | autonomous).
    mode = normalize_gate_mode(policy.mode)
    if mode == "manual":
        return GateDecision("ask", "mode:manual")
    if mode == "autonomous":
        return GateDecision("allow", "mode:autonomous")

    # smart (default): ask only when destructive pattern matches.
    matched_pat = match_destructive_pattern(
        policy,
        app=app,
        label=clean_label,
        neighbor=neighbor,
        text=clean_text or clean_cmd,
        key=key,
    )
    if matched_pat is not None:
        return GateDecision("ask", f"pattern:{matched_pat}")
    return GateDecision("allow", "mode:smart")
