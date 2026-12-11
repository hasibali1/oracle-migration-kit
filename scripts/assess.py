#!/usr/bin/env python3
"""Pre-migration assessment CLI.

Examples:
    python3 scripts/assess.py --demo --target both
    python3 scripts/assess.py --demo --target postgres --json report.json
    ORACLE_DSN=... ORACLE_USER=... ORACLE_PASSWORD=... \
        python3 scripts/assess.py --schema HR_APP --target sqlserver

Exit codes: 0 = report produced (and, with --fail-on, threshold not hit);
1 = --fail-on threshold hit; 2 = usage/collection error.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from migration_kit.assessment import Severity, build_report, format_text_report
from migration_kit.demo_data import demo_metadata


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--demo", action="store_true",
                   help="use synthetic metadata (default when no --schema given)")
    p.add_argument("--schema", help="Oracle schema to collect live metadata from")
    p.add_argument("--target", choices=["postgres", "sqlserver", "both"],
                   default="both")
    p.add_argument("--json", metavar="PATH", help="also write the JSON report here")
    p.add_argument("--fail-on", choices=[s.value for s in Severity],
                   help="exit 1 if any finding is at or above this severity")
    args = p.parse_args(argv)

    targets = ["postgres", "sqlserver"] if args.target == "both" else [args.target]

    if args.schema and not args.demo:
        from migration_kit.collectors import collect_from_oracle
        try:
            metadata = collect_from_oracle(args.schema)
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    else:
        metadata = demo_metadata()

    report = build_report(metadata, targets)
    print(format_text_report(report))
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2) + "\n",
                                   encoding="utf-8")
        print(f"\nJSON report written to {args.json}")

    if args.fail_on:
        threshold = Severity(args.fail_on).rank
        if any(Severity(f["severity"]).rank <= threshold
               for f in report["findings"]):
            print(f"\nFAIL: findings at or above {args.fail_on} present.",
                  file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
