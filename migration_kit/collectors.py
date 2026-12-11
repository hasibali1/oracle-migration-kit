"""Optional live metadata collection from Oracle.

Imports ``oracledb`` lazily so demo mode and tests need no driver. The DSN
and credentials come from the caller's environment — never hard-code them,
and never commit a rendered connection string.
"""

from __future__ import annotations

import os

from .assessment import Column, SchemaMetadata, SchemaObject, Sequence, Table

_TABLES_SQL = """
SELECT owner, table_name, num_rows FROM all_tables
WHERE owner = :schema ORDER BY table_name
"""
_COLUMNS_SQL = """
SELECT table_name, column_name, data_type, data_precision, data_scale,
       data_length, char_length, char_used, nullable
FROM all_tab_columns WHERE owner = :schema
ORDER BY table_name, column_id
"""
_PK_SQL = """
SELECT c.table_name, cc.column_name
FROM all_constraints c
JOIN all_cons_columns cc
  ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
WHERE c.owner = :schema AND c.constraint_type = 'P'
ORDER BY c.table_name, cc.position
"""
_SEQUENCES_SQL = """
SELECT sequence_name, increment_by, cache_size, cycle_flag, order_flag
FROM all_sequences WHERE sequence_owner = :schema ORDER BY sequence_name
"""
_OBJECTS_SQL = """
SELECT object_name, object_type FROM all_objects
WHERE owner = :schema
  AND object_type IN ('PACKAGE','PROCEDURE','FUNCTION','VIEW','SYNONYM',
                      'DATABASE LINK','TRIGGER')
ORDER BY object_type, object_name
"""
_PARTITIONED_SQL = """
SELECT table_name FROM all_part_tables WHERE owner = :schema
"""


def collect_from_oracle(schema: str, dsn: str | None = None,
                        user: str | None = None,
                        password: str | None = None) -> SchemaMetadata:
    """Collect assessment metadata for one Oracle schema.

    Connection parameters default to ORACLE_DSN / ORACLE_USER /
    ORACLE_PASSWORD environment variables.
    """
    try:
        import oracledb  # type: ignore
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RuntimeError(
            "oracledb is not installed. Install it (pip install oracledb) "
            "or run with --demo.") from exc

    dsn = dsn or os.environ.get("ORACLE_DSN")
    user = user or os.environ.get("ORACLE_USER")
    password = password or os.environ.get("ORACLE_PASSWORD")
    if not (dsn and user and password):
        raise RuntimeError(
            "Set ORACLE_DSN, ORACLE_USER and ORACLE_PASSWORD in the environment "
            "(never in code or in a committed file).")

    schema = schema.upper()
    tables: dict[str, Table] = {}
    with oracledb.connect(user=user, password=password, dsn=dsn) as conn:
        cur = conn.cursor()
        cur.execute(_TABLES_SQL, schema=schema)
        for owner, name, num_rows in cur:
            tables[name] = Table(name=name, schema=owner,
                                 row_estimate=int(num_rows or 0))
        cur.execute(_COLUMNS_SQL, schema=schema)
        for (tname, cname, dtype, precision, scale,
             data_length, char_length, char_used, nullable) in cur:
            if tname not in tables:
                continue
            semantics = {"B": "BYTE", "C": "CHAR"}.get(char_used)
            length = char_length if semantics == "CHAR" else data_length
            tables[tname].columns.append(Column(
                name=cname, data_type=dtype, precision=precision, scale=scale,
                length=length, char_semantics=semantics,
                nullable=(nullable == "Y")))
        cur.execute(_PK_SQL, schema=schema)
        for tname, cname in cur:
            if tname in tables:
                tables[tname].primary_key.append(cname)
        cur.execute(_PARTITIONED_SQL, schema=schema)
        for (tname,) in cur:
            if tname in tables:
                tables[tname].partitioned = True
        sequences = []
        cur.execute(_SEQUENCES_SQL, schema=schema)
        for name, increment, cache, cycle, order in cur:
            sequences.append(Sequence(
                name=name, schema=schema, increment_by=int(increment or 1),
                cache_size=int(cache or 0), cycle=(cycle == "Y"),
                order=(order == "Y")))
        objects = []
        cur.execute(_OBJECTS_SQL, schema=schema)
        for name, otype in cur:
            if otype == "TRIGGER":
                continue  # surfaced per-table in a fuller collector; see README
            objects.append(SchemaObject(name=name, object_type=otype, schema=schema))

    return SchemaMetadata(tables=list(tables.values()), sequences=sequences,
                          objects=objects,
                          source_label=f"Oracle schema {schema} (live collection)")
