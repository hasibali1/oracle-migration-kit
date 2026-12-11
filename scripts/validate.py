#!/usr/bin/env python3
"""Source-vs-target validation CLI (row counts + checksums).

Examples:
    python3 scripts/validate.py --demo
    python3 scripts/validate.py --demo-mismatch        # shows the failure path
    python3 scripts/validate.py --source-sqlite src.db --target-sqlite tgt.db \
        --key employees=employee_id --key products=sku
    # Live targets (optional drivers; connection strings via environment):
    TARGET_DSN=... python3 scripts/validate.py --source-sqlite src.db \
        --target-postgres --tables employees,products
    TARGET_CONN=... python3 scripts/validate.py --source-sqlite src.db \
        --target-sqlserver --tables employees,products

Exit codes: 0 = every table matches; 1 = at least one mismatch (CI gate);
2 = usage/connection error.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from migration_kit import validation as v


def _parse_keys(items):
    keys = {}
    for item in items or []:
        table, _, cols = item.partition("=")
        if not cols:
            raise ValueError(f"--key expects TABLE=COL[,COL...], got {item!r}")
        keys[table] = cols.split(",")
    return keys


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--demo", action="store_true", help="synthetic matching datasets")
    p.add_argument("--demo-mismatch", action="store_true",
                   help="synthetic datasets with injected mismatches")
    p.add_argument("--source-sqlite", metavar="PATH")
    p.add_argument("--target-sqlite", metavar="PATH")
    p.add_argument("--target-postgres", action="store_true",
                   help="target from TARGET_DSN env var (needs psycopg)")
    p.add_argument("--target-sqlserver", action="store_true",
                   help="target from TARGET_CONN env var (needs pyodbc)")
    p.add_argument("--tables", help="comma-separated table list (live targets)")
    p.add_argument("--schema", default=None, help="target schema (default public/dbo)")
    p.add_argument("--key", action="append", metavar="TABLE=COLS",
                   help="key column(s) for per-row diffs; repeatable")
    p.add_argument("--empty-string-as-null", action="store_true",
                   help="treat '' and NULL as equal (Oracle semantics)")
    p.add_argument("--json", metavar="PATH", help="also write results as JSON")
    args = p.parse_args(argv)

    try:
        keys = _parse_keys(args.key)
        if args.demo or args.demo_mismatch:
            source, target, demo_keys = v.demo_datasets(mismatch=args.demo_mismatch)
            keys = {**demo_keys, **keys}
        elif args.source_sqlite:
            source = v.load_sqlite(args.source_sqlite)
            tables = args.tables.split(",") if args.tables else sorted(source)
            if args.target_sqlite:
                target = v.load_sqlite(args.target_sqlite, tables)
            elif args.target_postgres:
                dsn = os.environ.get("TARGET_DSN")
                if not dsn:
                    raise ValueError("TARGET_DSN environment variable is not set")
                target = v.load_postgres(dsn, tables, schema=args.schema or "public")
            elif args.target_sqlserver:
                conn = os.environ.get("TARGET_CONN")
                if not conn:
                    raise ValueError("TARGET_CONN environment variable is not set")
                target = v.load_sqlserver(conn, tables, schema=args.schema or "dbo")
            else:
                p.error("choose a target: --target-sqlite, --target-postgres, "
                        "or --target-sqlserver")
        else:
            p.error("choose --demo, --demo-mismatch, or --source-sqlite")
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    results = v.compare_datasets(
        source, target, keys=keys,
        empty_string_as_null=args.empty_string_as_null)
    print(v.format_results(results))
    if args.json:
        Path(args.json).write_text(
            json.dumps([r.to_dict() for r in results], indent=2) + "\n",
            encoding="utf-8")
        print(f"\nJSON results written to {args.json}")
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
