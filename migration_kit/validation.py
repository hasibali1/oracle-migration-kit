"""Source-vs-target validation: row counts + content checksums.

Works for either target (PostgreSQL or SQL Server) because it compares
*values*, not engine internals. The comparison core takes plain datasets
(``dict[table, list[dict]]``) so it is testable offline; adapters load from
SQLite (demo / rehearsal extracts) or, optionally, live PostgreSQL
(``psycopg``) and SQL Server (``pyodbc``) connections.

Canonicalisation is the whole game. Oracle, PostgreSQL, and SQL Server
disagree about trailing spaces, numeric formatting (``1.0`` vs ``1.00``),
timestamp precision, and empty-string-vs-NULL. ``canonical_value`` normalises
those deliberately and documents each choice; anything it does not normalise
is a real mismatch and should be investigated, not papered over.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import sqlite3
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Optional

Dataset = dict[str, list[dict[str, Any]]]


# --------------------------------------------------------------------------
# Canonicalisation + checksums
# --------------------------------------------------------------------------

def canonical_value(value: Any, *, empty_string_as_null: bool = False) -> str:
    """Render one value canonically for hashing/comparison."""
    if value is None:
        return "\x00NULL"
    if isinstance(value, bool):  # before int: bool is an int subclass
        return "1" if value else "0"
    if isinstance(value, (int, float, Decimal)):
        try:
            d = Decimal(str(value))
        except InvalidOperation:
            return str(value)
        # 1.0 == 1.00 == 1 across engines; normalise trailing zeros.
        return format(d.normalize(), "f") if d != 0 else "0"
    if isinstance(value, (_dt.datetime, _dt.date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex()
    text = str(value)
    if empty_string_as_null and text == "":
        return "\x00NULL"
    # CHAR padding / trailing-space differences are not data differences.
    return text.rstrip()


def row_checksum(row: dict[str, Any], columns: Iterable[str],
                 **canon_kwargs: Any) -> str:
    parts = [f"{c}={canonical_value(row.get(c), **canon_kwargs)}"
             for c in sorted(columns)]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def table_checksum(rows: list[dict[str, Any]], columns: Iterable[str],
                   **canon_kwargs: Any) -> str:
    """Order-independent checksum: hash of the sorted per-row hashes."""
    digests = sorted(row_checksum(r, columns, **canon_kwargs) for r in rows)
    return hashlib.sha256("\n".join(digests).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Comparison
# --------------------------------------------------------------------------

@dataclass
class TableResult:
    table: str
    source_rows: int
    target_rows: int
    source_checksum: str
    target_checksum: str
    status: str  # "match" | "mismatch" | "missing-in-target" | "missing-in-source"
    missing_keys: list[Any] = field(default_factory=list)   # in source, not target
    extra_keys: list[Any] = field(default_factory=list)     # in target, not source
    differing: list[dict[str, Any]] = field(default_factory=list)  # per-key diffs

    @property
    def ok(self) -> bool:
        return self.status == "match"

    def to_dict(self) -> dict:
        return {
            "table": self.table, "status": self.status,
            "source_rows": self.source_rows, "target_rows": self.target_rows,
            "source_checksum": self.source_checksum,
            "target_checksum": self.target_checksum,
            "missing_keys": [str(k) for k in self.missing_keys],
            "extra_keys": [str(k) for k in self.extra_keys],
            "differing": self.differing,
        }


def _columns_for(rows: list[dict[str, Any]]) -> list[str]:
    cols: set[str] = set()
    for r in rows:
        cols.update(r.keys())
    return sorted(cols)


def compare_table(table: str, source_rows: list[dict[str, Any]],
                  target_rows: list[dict[str, Any]],
                  key_columns: Optional[list[str]] = None,
                  max_diffs: int = 20,
                  **canon_kwargs: Any) -> TableResult:
    columns = sorted(set(_columns_for(source_rows)) | set(_columns_for(target_rows)))
    # Case-insensitive column matching: Oracle folds to UPPER, PostgreSQL to
    # lower, SQL Server preserves. Normalise keys to lower-case up front.
    def norm(rows):
        return [{str(k).lower(): v for k, v in r.items()} for r in rows]

    src, tgt = norm(source_rows), norm(target_rows)
    columns = [c.lower() for c in columns]
    src_sum = table_checksum(src, columns, **canon_kwargs)
    tgt_sum = table_checksum(tgt, columns, **canon_kwargs)
    result = TableResult(
        table=table, source_rows=len(src), target_rows=len(tgt),
        source_checksum=src_sum, target_checksum=tgt_sum,
        status="match" if (len(src) == len(tgt) and src_sum == tgt_sum)
        else "mismatch")

    if result.ok or not key_columns:
        return result

    keys = [k.lower() for k in key_columns]

    def key_of(row):
        return tuple(canonical_value(row.get(k), **canon_kwargs) for k in keys)

    src_by_key = {key_of(r): r for r in src}
    tgt_by_key = {key_of(r): r for r in tgt}
    result.missing_keys = sorted(set(src_by_key) - set(tgt_by_key))[:max_diffs]
    result.extra_keys = sorted(set(tgt_by_key) - set(src_by_key))[:max_diffs]
    for key in sorted(set(src_by_key) & set(tgt_by_key)):
        if len(result.differing) >= max_diffs:
            break
        s_row, t_row = src_by_key[key], tgt_by_key[key]
        diffs = {}
        for c in columns:
            sv = canonical_value(s_row.get(c), **canon_kwargs)
            tv = canonical_value(t_row.get(c), **canon_kwargs)
            if sv != tv:
                diffs[c] = {"source": sv, "target": tv}
        if diffs:
            result.differing.append({"key": list(key), "columns": diffs})
    return result


def compare_datasets(source: Dataset, target: Dataset,
                     keys: Optional[dict[str, list[str]]] = None,
                     **canon_kwargs: Any) -> list[TableResult]:
    keys = keys or {}
    results: list[TableResult] = []
    for table in sorted(set(source) | set(target)):
        if table not in target:
            rows = source[table]
            results.append(TableResult(
                table, len(rows), 0,
                table_checksum(rows, _columns_for(rows), **canon_kwargs), "",
                "missing-in-target"))
        elif table not in source:
            rows = target[table]
            results.append(TableResult(
                table, 0, len(rows), "",
                table_checksum(rows, _columns_for(rows), **canon_kwargs),
                "missing-in-source"))
        else:
            results.append(compare_table(table, source[table], target[table],
                                         key_columns=keys.get(table),
                                         **canon_kwargs))
    return results


def format_results(results: list[TableResult]) -> str:
    lines = []
    for r in results:
        mark = "OK  " if r.ok else "FAIL"
        lines.append(
            f"[{mark}] {r.table}: source_rows={r.source_rows} "
            f"target_rows={r.target_rows} status={r.status}")
        lines.append(f"       source_checksum={r.source_checksum[:16]}… "
                     f"target_checksum={r.target_checksum[:16]}…")
        for k in r.missing_keys:
            lines.append(f"       missing in target: key={k}")
        for k in r.extra_keys:
            lines.append(f"       extra in target:   key={k}")
        for d in r.differing:
            cols = ", ".join(
                f"{c}: {v['source']!r} != {v['target']!r}"
                for c, v in d["columns"].items())
            lines.append(f"       differs key={d['key']}: {cols}")
    passed = sum(1 for r in results if r.ok)
    lines.append(f"\n{passed}/{len(results)} tables match.")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Adapters
# --------------------------------------------------------------------------

def load_sqlite(path: str, tables: Optional[list[str]] = None) -> Dataset:
    """Load tables from a SQLite file (demo mode / rehearsal extracts)."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if tables is None:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {t: [dict(r) for r in conn.execute(f'SELECT * FROM "{t}"')]
                for t in tables}
    finally:
        conn.close()


def load_postgres(dsn: str, tables: list[str], schema: str = "public") -> Dataset:
    """Load tables from PostgreSQL. Requires ``psycopg`` (optional)."""
    try:
        import psycopg  # type: ignore
        from psycopg.rows import dict_row  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("psycopg is not installed (pip install 'psycopg[binary]').") from exc
    out: Dataset = {}
    with psycopg.connect(dsn, row_factory=dict_row) as conn:  # pragma: no cover
        with conn.cursor() as cur:
            for t in tables:
                cur.execute(f'SELECT * FROM "{schema}"."{t}"')
                out[t] = cur.fetchall()
    return out


def load_sqlserver(connection_string: str, tables: list[str],
                   schema: str = "dbo") -> Dataset:
    """Load tables from SQL Server. Requires ``pyodbc`` + an ODBC driver."""
    try:
        import pyodbc  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("pyodbc is not installed (pip install pyodbc) and a "
                           "Microsoft ODBC driver must be present on the host.") from exc
    out: Dataset = {}
    with pyodbc.connect(connection_string) as conn:  # pragma: no cover
        cur = conn.cursor()
        for t in tables:
            cur.execute(f"SELECT * FROM [{schema}].[{t}]")
            cols = [d[0] for d in cur.description]
            out[t] = [dict(zip(cols, row)) for row in cur.fetchall()]
    return out


# --------------------------------------------------------------------------
# Demo datasets
# --------------------------------------------------------------------------

def demo_datasets(mismatch: bool = False) -> tuple[Dataset, Dataset, dict]:
    """Synthetic source/target pair. ``mismatch=True`` injects one missing
    row, one extra row, and one changed value so the failure path is visible."""
    employees = [
        {"employee_id": 1, "full_name": "Ada Lovelace", "salary": Decimal("95000.00")},
        {"employee_id": 2, "full_name": "Grace Hopper", "salary": Decimal("102500.50")},
        {"employee_id": 3, "full_name": "Edsger Dijkstra", "salary": Decimal("88000.00")},
    ]
    products = [
        {"sku": "SKU-001", "description": "Widget", "unit_price": Decimal("19.99")},
        {"sku": "SKU-002", "description": "Gadget", "unit_price": Decimal("49.50")},
    ]
    source: Dataset = {"employees": [dict(r) for r in employees],
                       "products": [dict(r) for r in products]}
    # Target renders numerics slightly differently (95000.0 vs 95000.00) —
    # canonicalisation must treat those as equal.
    target: Dataset = {
        "employees": [dict(r, salary=float(r["salary"])) for r in employees],
        "products": [dict(r) for r in products],
    }
    if mismatch:
        target["employees"] = target["employees"][:2]               # row 3 missing
        target["employees"][0]["salary"] = 95001.0                  # value changed
        target["products"].append(                                  # extra row
            {"sku": "SKU-999", "description": "Ghost", "unit_price": Decimal("0.01")})
    keys = {"employees": ["employee_id"], "products": ["sku"]}
    return source, target, keys
