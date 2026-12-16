"""Zero-dependency AXI (TOON + JSON) stdout formatter and home-card renderer."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from version import VERSION
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

DEFAULT_MAX_ROWS = 50
DEFAULT_MAX_CHARS = 4000
DEFAULT_VALUE_CHARS = 500

_NEEDS_QUOTE_CHARS = set(',:"\\#[]{}\n\r\t')


def collapse_home(path: str | Path) -> str:
    """Replace the user's home directory prefix with ``~``."""
    s = str(path)
    home = os.path.expanduser("~")
    if home and (s == home or s.startswith(home + "/")):
        return "~" + s[len(home):]
    return s


def _needs_quote(text: str) -> bool:
    if text == "" or text[0].isspace() or text[-1].isspace():
        return True
    if any(ch in _NEEDS_QUOTE_CHARS for ch in text):
        return True
    if text in ("true", "false", "null") or text.startswith("- "):
        return True
    return False


def format_scalar(value: Any, max_len: int = DEFAULT_VALUE_CHARS) -> str:
    """Serialize a scalar JSON value in TOON form with bounded length."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if max_len > 0 and len(text) > max_len:
        total = len(text)
        text = f"{text[:max_len]}... (truncated, {total} chars total)"
    if _needs_quote(text):
        escaped = (
            text.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
        )
        return f'"{escaped}"'
    return text


def project_fields(item: dict[str, Any], fields: list[str] | None) -> dict[str, Any]:
    """Filter dictionary keys to ``fields`` when requested."""
    if not fields:
        return item
    return {k: item[k] for k in fields if k in item}


def _collect_columns(rows: list[dict[str, Any]], fields: list[str] | None) -> list[str]:
    if fields:
        return list(fields)
    cols: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                cols.append(key)
    return cols


def _render_list(
    name: str,
    rows: list[Any],
    indent: int,
    fields: list[str] | None,
    total_count: int | None,
    empty_message: str | None,
    max_rows: int,
) -> list[str]:
    pad = " " * indent
    total = total_count if total_count is not None else len(rows)
    if not rows:
        msg = empty_message or f"0 {name} found"
        return [f"{pad}{name}: {msg}"]

    shown = rows[:max_rows]
    lines: list[str] = []
    if total > len(shown) or total_count is not None:
        suffix = " total" if total_count is not None else ""
        lines.append(f"{pad}count: {len(shown)} of {total}{suffix}")

    if all(isinstance(r, dict) for r in shown):
        cols = _collect_columns(shown, fields)
        lines.append(f"{pad}{name}[{len(shown)}]{{{','.join(cols)}}}:")
        row_pad = " " * (indent + 2)
        for row in shown:
            vals = [format_scalar(row.get(c)) for c in cols]
            lines.append(f"{row_pad}{','.join(vals)}")
    else:
        lines.append(f"{pad}{name}[{len(shown)}]:")
        row_pad = " " * (indent + 2)
        for item in shown:
            lines.append(f"{row_pad}{format_scalar(item)}")

    if len(rows) > len(shown) or total > len(shown):
        lines.append(f"{pad}# truncated: showing {len(shown)} of {total}")
    return lines


def _render_dict(
    data: dict[str, Any],
    indent: int,
    fields: list[str] | None,
    max_rows: int,
) -> list[str]:
    pad = " " * indent
    lines: list[str] = []
    projected = project_fields(data, fields)
    for key, val in projected.items():
        if isinstance(val, dict):
            if not val:
                lines.append(f"{pad}{key}: {{}}")
            else:
                lines.append(f"{pad}{key}:")
                lines.extend(_render_dict(val, indent + 2, None, max_rows))
        elif isinstance(val, list):
            lines.extend(_render_list(key, val, indent, None, None, None, max_rows))
        else:
            lines.append(f"{pad}{key}: {format_scalar(val)}")
    return lines


def to_toon(
    data: Any,
    root_name: str = "items",
    fields: list[str] | None = None,
    total_count: int | None = None,
    empty_message: str | None = None,
    helps: list[str] | None = None,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Serialize any structured response into bounded TOON text."""
    lines: list[str] = []
    if isinstance(data, list):
        lines.extend(
            _render_list(root_name, data, 0, fields, total_count, empty_message, max_rows)
        )
    elif isinstance(data, dict):
        lines.extend(_render_dict(data, 0, fields, max_rows))
    else:
        lines.append(f"{root_name}: {format_scalar(data)}")

    if helps:
        lines.append(f"help[{len(helps)}]:")
        for h in helps:
            lines.append(f"  {h}")

    out = "\n".join(lines)
    if max_chars > 0 and len(out) > max_chars:
        cut = out[:max_chars].rsplit("\n", 1)[0]
        note = f"\n# output truncated at {len(cut)} of {len(out)} chars; narrow filters or use --fields/--json"
        out = cut + note
    return out


def emit_result(
    data: Any,
    *,
    root_name: str = "result",
    as_json: bool = False,
    fields: list[str] | None = None,
    total_count: int | None = None,
    empty_message: str | None = None,
    helps: list[str] | None = None,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> None:
    """Write ``data`` cleanly to stdout in ``--json`` or TOON form."""
    if as_json:
        payload = data
        if fields:
            if isinstance(data, list):
                payload = [project_fields(x, fields) if isinstance(x, dict) else x for x in data[:max_rows]]
            elif isinstance(data, dict):
                payload = project_fields(data, fields)
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(
            to_toon(
                data,
                root_name=root_name,
                fields=fields,
                total_count=total_count,
                empty_message=empty_message,
                helps=helps,
                max_rows=max_rows,
                max_chars=max_chars,
            )
            + "\n"
        )
    sys.stdout.flush()


def emit_error(
    message: str,
    *,
    help_cmd: str | None = None,
    help_block: str | None = None,
    code: str | None = None,
    as_json: bool = False,
) -> None:
    """Write a structured error to stdout per AXI §6."""
    if as_json:
        err: dict[str, Any] = {"ok": False, "error": {"message": message}}
        if code:
            err["error"]["code"] = code
        if help_cmd:
            err["help"] = help_cmd
        if help_block:
            err["usage"] = help_block
        sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
    else:
        if code:
            sys.stdout.write(f"error ({code}): {message}\n")
        else:
            sys.stdout.write(f"error: {message}\n")
        if help_cmd:
            sys.stdout.write(f"help: {help_cmd}\n")
        if help_block:
            sys.stdout.write(f"{help_block.rstrip()}\n")
    sys.stdout.flush()


def emit_home_view(
    bin_path: str | Path,
    description: str,
    status: dict[str, Any],
    helps: list[str],
    *,
    as_json: bool = False,
) -> None:
    """Render the AXI §10 bare invocation home card on stdout."""
    payload: dict[str, Any] = {
        "bin": collapse_home(bin_path),
        "description": description,
        "version": VERSION,
        **status,
    }
    emit_result(payload, root_name="linux-automation", as_json=as_json, helps=helps)
