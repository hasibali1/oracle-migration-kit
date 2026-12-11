"""Render DMS JSON templates with ${PLACEHOLDER} substitution.

Placeholders live inside JSON strings, so templates are valid JSON before
*and* after rendering. Rendering fails loudly on any unresolved placeholder
— a half-rendered DMS task definition must never reach the AWS CLI.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")


class RenderError(ValueError):
    pass


def find_placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER.findall(text))


def render_text(text: str, values: dict[str, str]) -> str:
    missing = sorted(find_placeholders(text) - set(values))
    if missing:
        raise RenderError(
            "Unresolved placeholder(s): " + ", ".join("${%s}" % m for m in missing))
    rendered = _PLACEHOLDER.sub(lambda m: values[m.group(1)], text)
    json.loads(rendered)  # raises if substitution broke the JSON
    return rendered


def render_file(template_path: str | Path, values: dict[str, str],
                out_path: str | Path | None = None) -> str:
    text = Path(template_path).read_text(encoding="utf-8")
    json.loads(text)  # template itself must be valid JSON
    rendered = render_text(text, values)
    if out_path is not None:
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered, encoding="utf-8")
    return rendered
