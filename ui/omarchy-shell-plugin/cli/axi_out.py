"""AXI Token-Oriented Object Notation (TOON) and JSON stdout formatters."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def _scalar(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    text = str(val)
    if (
        text == ""
        or any(ch in text for ch in (",", ":", "\n", "\r", '"', "{", "}", "[", "]"))
        or text != text.strip()
    ):
        return json.dumps(text)
    return text


def _lines(value: Any, *, key: str | None = None, indent: int = 0) -> list[str]:
    pad = " " * indent
    if isinstance(value, dict):
        out: list[str] = []
        if key is not None:
            if not value:
                return [f"{pad}{key}: {{}}"]
            out.append(f"{pad}{key}:")
            indent += 2
        for k, v in value.items():
            out.extend(_lines(v, key=str(k), indent=indent))
        return out
    if isinstance(value, list):
        name = key or "items"
        if not value:
            return [f"{pad}{name}[0]:"]
        if all(isinstance(item, dict) for item in value):
            cols: list[str] = []
            for item in value:
                for col in item:
                    if col not in cols:
                        cols.append(col)
            out = [f"{pad}{name}[{len(value)}]{{{','.join(cols)}}}:"]
            for item in value:
                row = ",".join(_scalar(item.get(c)) for c in cols)
                out.append(f"{pad}  {row}")
            return out
        out = [f"{pad}{name}[{len(value)}]:"]
        for item in value:
            if isinstance(item, (dict, list)):
                out.extend(_lines(item, indent=indent + 2))
            else:
                out.append(f"{pad}  {_scalar(item)}")
        return out
    return [f"{pad}{key}: {_scalar(value)}" if key is not None else f"{pad}{_scalar(value)}"]


def format_toon(data: dict[str, Any]) -> str:
    return "\n".join(_lines(data))


def _collapse_home(path: Path) -> str:
    try:
        rel = path.resolve().relative_to(Path.home().resolve())
        return f"~/{rel}"
    except ValueError:
        return str(path)


def emit_result(
    data: dict[str, Any],
    *,
    as_json: bool = False,
    helps: list[str] | None = None,
) -> None:
    payload = dict(data)
    if helps:
        payload["help"] = helps
    if as_json:
        print(json.dumps(payload, separators=(",", ":")))
    else:
        print(format_toon(payload))


def emit_home(
    *,
    bin_path: Path,
    description: str,
    data: dict[str, Any],
    as_json: bool = False,
    helps: list[str] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "bin": _collapse_home(bin_path),
        "description": description,
        **data,
    }
    emit_result(payload, as_json=as_json, helps=helps)


def emit_error(
    message: str,
    *,
    as_json: bool = False,
    code: str = "error",
    help_cmd: str | None = None,
) -> None:
    payload: dict[str, Any] = {"error": message, "code": code}
    if help_cmd:
        payload["help"] = help_cmd
    if as_json:
        print(json.dumps(payload, separators=(",", ":")))
    else:
        out = [f"error: {message}"]
        if help_cmd:
            out.append(f"help: {help_cmd}")
        print("\n".join(out), file=sys.stdout)
