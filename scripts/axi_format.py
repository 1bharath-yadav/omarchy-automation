"""Small dependency-free JSON and TOON output helpers for the CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _scalar(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if not text or text.strip() != text or any(char in text for char in ',:"\\#[]{}\n\r\t'):
        return json.dumps(text, ensure_ascii=False)
    return text


def to_toon(data: Any, root_name: str = "data") -> str:
    if isinstance(data, dict):
        lines: list[str] = []
        for key, value in data.items():
            if isinstance(value, list) and not value:
                lines.append(f"{key}: []")
            elif isinstance(value, list) and all(isinstance(row, dict) for row in value):
                fields = list(dict.fromkeys(k for row in value for k in row))
                lines.append(f"{key}[{len(value)}]{{{','.join(fields)}}}:")
                for row in value:
                    lines.append("  " + ",".join(_scalar(row.get(field)) for field in fields))
            elif isinstance(value, list):
                lines.append(f"{key}[{len(value)}]:")
                lines.extend(f"  - {_scalar(item)}" for item in value)
            elif isinstance(value, dict):
                lines.append(f"{key}:")
                lines.extend(f"  {child}: {_scalar(item)}" for child, item in value.items())
            elif isinstance(value, str) and "\n" in value:
                lines.append(f"{key}: |")
                lines.extend(f"  {line}" for line in value.splitlines())
            else:
                lines.append(f"{key}: {_scalar(value)}")
        return "\n".join(lines)
    return f"{root_name}: {_scalar(data)}"


def emit_result(data: Any, *, root_name: str = "data", as_json: bool = False, helps: list[str] | None = None) -> None:
    if as_json:
        payload = dict(data) if isinstance(data, dict) else {root_name: data}
        if helps:
            payload["help"] = helps
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        return
    rendered = to_toon(data, root_name)
    if helps:
        rendered += "\nhelp[" + str(len(helps)) + "]:\n" + "\n".join(f"  - {_scalar(line)}" for line in helps)
    print(rendered)


def emit_error(message: str, *, as_json: bool = False, help_cmd: str | None = None, code: str = "error") -> None:
    payload: dict[str, Any] = {"error": message, "code": code}
    if help_cmd:
        payload["help"] = help_cmd
    emit_result(payload, root_name="error", as_json=as_json)


def emit_home(
    *,
    bin_path: str | Path,
    description: str,
    data: dict[str, Any],
    as_json: bool = False,
    helps: list[str] | None = None,
) -> None:
    path = str(bin_path)
    home = str(Path.home())
    if path == home or path.startswith(home + "/"):
        path = "~" + path[len(home):]
    payload = {"bin": path, "description": description, **data}
    emit_result(payload, as_json=as_json, helps=helps)
