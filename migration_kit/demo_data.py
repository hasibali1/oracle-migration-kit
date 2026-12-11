"""Synthetic Oracle schema metadata for demo mode.

Deliberately exercises both target rule sets: a clean table, a table with no
primary key (the classic DMS CDC blocker), LOBs, byte-semantics VARCHAR2,
NUMBER precision edges, a PL/SQL package, a database link, and friends.
No real schema, employer, or customer data — invented names throughout.
"""

from .assessment import Column, SchemaMetadata, SchemaObject, Sequence, Table


def demo_metadata() -> SchemaMetadata:
    return SchemaMetadata(
        source_label="demo (synthetic metadata, no database contacted)",
        tables=[
            Table(
                name="EMPLOYEES", schema="HR_APP", primary_key=["EMPLOYEE_ID"],
                row_estimate=48_000,
                columns=[
                    Column("EMPLOYEE_ID", "NUMBER", precision=10, scale=0, nullable=False),
                    Column("FULL_NAME", "VARCHAR2", length=100, char_semantics="CHAR"),
                    Column("EMAIL", "VARCHAR2", length=255, char_semantics="BYTE"),
                    Column("SALARY", "NUMBER", precision=12, scale=2),
                    Column("HIRE_DATE", "DATE"),
                    Column("MANAGER_ID", "NUMBER", precision=10, scale=0),
                ],
            ),
            Table(
                # No primary key: full-load fine, CDC broken. The #1 finding
                # in every real assessment I have run.
                name="ORDER_EVENTS", schema="HR_APP", primary_key=[],
                row_estimate=210_000_000, partitioned=True,
                columns=[
                    Column("ORDER_ID", "NUMBER", precision=19, scale=0),
                    Column("EVENT_TYPE", "VARCHAR2", length=30, char_semantics="BYTE"),
                    Column("PAYLOAD", "CLOB"),
                    Column("CREATED_AT", "TIMESTAMP", precision=9),
                ],
            ),
            Table(
                name="DOCUMENTS", schema="HR_APP", primary_key=["DOC_ID"],
                row_estimate=1_200_000, has_triggers=True,
                columns=[
                    Column("DOC_ID", "NUMBER", precision=10, scale=0, nullable=False),
                    Column("TITLE", "NVARCHAR2", length=500),
                    Column("BODY", "CLOB"),
                    Column("ATTACHMENT", "BLOB"),
                    Column("SOURCE_FILE", "BFILE"),
                    Column("METADATA_XML", "XMLTYPE"),
                    Column("LEGACY_NOTES", "LONG"),
                ],
            ),
            Table(
                name="PRODUCTS", schema="HR_APP", primary_key=["SKU"],
                row_estimate=85_000,
                columns=[
                    Column("SKU", "VARCHAR2", length=40, char_semantics="BYTE", nullable=False),
                    Column("DESCRIPTION", "VARCHAR2", length=4000, char_semantics="BYTE"),
                    Column("UNIT_PRICE", "NUMBER"),  # no precision/scale pinned
                    Column("WEIGHT_KG", "NUMBER", precision=8, scale=3),
                    Column("IS_ACTIVE", "NUMBER", precision=1, scale=0),
                    Column("WAREHOUSE_LOC", "SDO_GEOMETRY"),
                    Column("REORDER_INTERVAL", "INTERVAL DAY TO SECOND"),
                    Column("USER", "VARCHAR2", length=30, char_semantics="CHAR"),
                ],
            ),
            Table(
                name="AUDIT_LOG", schema="HR_APP", primary_key=["AUDIT_ID"],
                row_estimate=60_000_000,
                columns=[
                    Column("AUDIT_ID", "NUMBER", precision=19, scale=0, nullable=False),
                    Column("ACTOR", "VARCHAR2", length=64, char_semantics="BYTE"),
                    Column("ACTION", "VARCHAR2", length=64, char_semantics="BYTE"),
                    Column("OCCURRED_AT", "TIMESTAMP WITH LOCAL TIME ZONE", precision=6),
                    Column("LEGACY_REF", "UROWID"),
                ],
            ),
        ],
        sequences=[
            Sequence("EMPLOYEES_SEQ", schema="HR_APP", increment_by=1, cache_size=100),
            Sequence("AUDIT_SEQ", schema="HR_APP", increment_by=1, cache_size=1000,
                     order=True),
        ],
        objects=[
            SchemaObject("PAYROLL_PKG", "PACKAGE", schema="HR_APP"),
            SchemaObject("CALC_BONUS", "FUNCTION", schema="HR_APP"),
            SchemaObject("EMP_SUMMARY_V", "VIEW", schema="HR_APP"),
            SchemaObject("EMPLOYEES_SYN", "SYNONYM", schema="HR_APP"),
            SchemaObject("LEGACY_ERP_LINK", "DATABASE LINK", schema="HR_APP"),
        ],
    )
