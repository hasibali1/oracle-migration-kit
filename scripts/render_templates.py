#!/usr/bin/env python3
"""Render DMS task JSON templates for one target.

Examples:
    python3 scripts/render_templates.py --target postgres \
        --set SOURCE_SCHEMA=HR_APP --set TARGET_SCHEMA=hr_app \
        --out rendered/postgres
    python3 scripts/render_templates.py --target sqlserver \
        --set SOURCE_SCHEMA=HR_APP --set TARGET_SCHEMA=hr_app \
        --out rendered/sqlserver

Values may also come from the environment (SOURCE_SCHEMA etc.); --set wins.
Rendering fails on unresolved placeholders or invalid JSON. The rendered
files are inputs to `aws dms create-replication-task --table-mappings
file://... --replication-task-settings file://...` — this script never
calls AWS itself.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from migration_kit.render import RenderError, render_file

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", choices=["postgres", "sqlserver"], required=True)
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--out", required=True, metavar="DIR")
    args = p.parse_args(argv)

    values = {k: v for k, v in os.environ.items() if k.isupper()}
    for item in args.set:
        key, sep, value = item.partition("=")
        if not sep:
            print(f"error: --set expects KEY=VALUE, got {item!r}", file=sys.stderr)
            return 2
        values[key] = value

    template_dir = ROOT / "templates" / f"oracle-to-{args.target}"
    out_dir = Path(args.out)
    try:
        for template in sorted(template_dir.glob("*.json")):
            out_path = out_dir / template.name
            render_file(template, values, out_path)
            print(f"rendered {template.name} -> {out_path}")
    except (RenderError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
