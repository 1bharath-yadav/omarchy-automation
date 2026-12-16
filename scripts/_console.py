"""Zero-dependency console logger routing human diagnostics strictly to stderr."""

from __future__ import annotations

import json
import re
import sys

_MARKUP_RE = re.compile(r"\[/?[a-zA-Z0-9_ ]+\]")


def _strip_markup(text: str) -> str:
    return _MARKUP_RE.sub("", text)


class _StderrConsole:
    """Keep stdout free for pure TOON and ``--json`` machine outputs."""

    def print(self, *args, **_kwargs) -> None:
        text = " ".join(_strip_markup(str(a)) for a in args)
        sys.stderr.write(text + "\n")
        sys.stderr.flush()

    def print_json(self, data=None, **_kwargs) -> None:
        sys.stdout.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        sys.stdout.flush()


console = _StderrConsole()
