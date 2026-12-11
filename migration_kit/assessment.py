"""Pre-migration assessment for Oracle -> PostgreSQL / SQL Server via AWS DMS.

The rule engine operates on plain metadata dataclasses, so it is fully
testable offline. Live collection from Oracle is an optional adapter
(`collect_from_oracle`) that imports ``oracledb`` lazily; demo mode uses
synthetic metadata and needs no database at all.

Severity model
--------------
CRITICAL  Will break or silently corrupt a DMS full-load + CDC migration
          (e.g. a table with no primary key: DMS cannot apply UPDATE/DELETE
          reliably during CDC).
HIGH      Needs a design decision before the task is built (LOB handling,
          unsupported types, PL/SQL packages).
MEDIUM    Type/semantics mapping that must be verified, not assumed.
LOW       Worth knowing; usually handled by defaults.
INFO      Behavioural difference to brief application teams on.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Iterable, Optional


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"

    @property
    def rank(self) -> int:
        return list(Severity).index(self)


TARGETS = ("postgres", "sqlserver")


@dataclass
class Column:
    name: str
    data_type: str                      # Oracle type, upper-case
    precision: Optional[int] = None
    scale: Optional[int] = None
    length: Optional[int] = None        # declared length for char/binary types
    char_semantics: Optional[str] = None  # "BYTE" or "CHAR" for VARCHAR2/CHAR
    nullable: bool = True


@dataclass
class Table:
    name: str
    schema: str = "APP"
    columns: list[Column] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    row_estimate: int = 0
    has_triggers: bool = False
    partitioned: bool = False


@dataclass
class Sequence:
    name: str
    schema: str = "APP"
    increment_by: int = 1
    cache_size: int = 20
    cycle: bool = False
    order: bool = False


@dataclass
class SchemaObject:
    """Non-table objects: packages, procedures, views, synonyms, DB links."""

    name: str
    object_type: str  # PACKAGE, PROCEDURE, FUNCTION, TRIGGER, VIEW, SYNONYM, DATABASE LINK
    schema: str = "APP"


@dataclass
class SchemaMetadata:
    tables: list[Table] = field(default_factory=list)
    sequences: list[Sequence] = field(default_factory=list)
    objects: list[SchemaObject] = field(default_factory=list)
    source_label: str = "demo"


@dataclass
class Finding:
    severity: Severity
    target: str          # "postgres", "sqlserver", or "both"
    category: str
    object_name: str
    message: str
    recommendation: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


# --------------------------------------------------------------------------
# Rule tables
# --------------------------------------------------------------------------

LOB_TYPES = {"CLOB", "NCLOB", "BLOB", "BFILE", "LONG", "LONG RAW"}

# Types with no direct equivalent on either target.
UNSUPPORTED_BOTH = {
    "BFILE": "external file pointer; DMS does not migrate the file contents",
    "UROWID": "physical row address; meaningless outside Oracle",
    "ROWID": "physical row address; meaningless outside Oracle",
    "ANYDATA": "self-describing type with no target equivalent",
    "ANYTYPE": "self-describing type with no target equivalent",
    "MLSLABEL": "trusted-Oracle label type with no target equivalent",
}

POSTGRES_SPECIAL = {
    "XMLTYPE": ("HIGH", "map to xml or jsonb deliberately; DMS lands it as CLOB/XML "
                        "depending on task settings, and XPath/XQuery code must be rewritten"),
    "SDO_GEOMETRY": ("HIGH", "requires PostGIS geometry/geography; plan the extension, "
                             "SRID handling, and spatial index rebuild explicitly"),
    "INTERVAL YEAR TO MONTH": ("MEDIUM", "maps to interval, but year/month arithmetic "
                                         "semantics differ; verify extract() usage"),
    "INTERVAL DAY TO SECOND": ("MEDIUM", "maps to interval; fractional-second precision "
                                         "is capped at microseconds in PostgreSQL"),
    "TIMESTAMP WITH LOCAL TIME ZONE": ("MEDIUM", "maps to timestamptz; session-timezone "
                                                 "normalisation behaviour differs"),
    "BINARY_FLOAT": ("LOW", "maps to real; check for Oracle-specific NaN/Infinity handling"),
    "BINARY_DOUBLE": ("LOW", "maps to double precision; check NaN/Infinity handling"),
}

SQLSERVER_SPECIAL = {
    "XMLTYPE": ("MEDIUM", "maps to the xml type; XQuery dialect differs from Oracle's, "
                          "and DMS full-load of large XML needs LOB settings reviewed"),
    "SDO_GEOMETRY": ("HIGH", "map to geometry/geography deliberately; axis order and "
                             "SRID conventions differ from Oracle Spatial"),
    "INTERVAL YEAR TO MONTH": ("HIGH", "no interval type in SQL Server; remodel as "
                                       "separate columns or total-months integer"),
    "INTERVAL DAY TO SECOND": ("HIGH", "no interval type in SQL Server; remodel as "
                                       "bigint ticks/seconds or time, by use case"),
    "TIMESTAMP WITH LOCAL TIME ZONE": ("MEDIUM", "maps to datetimeoffset; session-timezone "
                                                 "normalisation behaviour differs"),
    "BINARY_FLOAT": ("LOW", "maps to real; check NaN/Infinity handling"),
    "BINARY_DOUBLE": ("LOW", "maps to float(53); check NaN/Infinity handling"),
}

# Identifiers that collide with target reserved words (illustrative subset —
# extend per estate; the point is the check, not an exhaustive dictionary).
POSTGRES_RESERVED = {"USER", "ORDER", "GROUP", "TABLE", "COLUMN", "CHECK",
                     "PRIMARY", "REFERENCES", "SESSION_USER", "CURRENT_DATE"}
SQLSERVER_RESERVED = {"USER", "ORDER", "GROUP", "TABLE", "COLUMN", "CHECK",
                      "PRIMARY", "REFERENCES", "TRANSACTION", "PLAN", "PERCENT"}


def _f(sev, target, cat, obj, msg, rec) -> Finding:
    return Finding(Severity(sev), target, cat, obj, msg, rec)


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------

def _table_rules(table: Table, targets: Iterable[str]) -> list[Finding]:
    out: list[Finding] = []
    qname = f"{table.schema}.{table.name}"
    targets = list(targets)

    if not table.primary_key:
        out.append(_f(
            "CRITICAL", "both", "cdc-primary-key", qname,
            "Table has no primary key. DMS full-load works, but CDC UPDATE/DELETE "
            "rows cannot be applied reliably without a key to locate the target row.",
            "Add a primary key (or a unique, non-nullable key DMS can use) before "
            "enabling CDC, or exclude the table from CDC and reconcile it separately."))
    if table.partitioned:
        out.append(_f(
            "MEDIUM", "both", "partitioning", qname,
            "Partitioned table: DMS migrates it as a single logical table.",
            "Decide the target partitioning strategy up front (PostgreSQL declarative "
            "partitioning / SQL Server partition function) and rebuild it post-load; "
            "do not expect DMS to recreate the partition scheme."))
    if table.has_triggers:
        out.append(_f(
            "MEDIUM", "both", "triggers", qname,
            "Table has triggers. DMS does not migrate trigger logic, and target-side "
            "triggers firing during full-load/CDC can double-apply business rules.",
            "Inventory trigger logic for rewrite; keep target triggers disabled during "
            "load and CDC catch-up, enable them as a cutover step."))
    if table.row_estimate >= 100_000_000:
        out.append(_f(
            "HIGH", "both", "table-size", qname,
            f"~{table.row_estimate:,} rows estimated. Full-load duration and CDC "
            "catch-up, not schema conversion, will dominate the cutover window.",
            "Benchmark full-load throughput on a restored copy, consider parallel-load "
            "table settings, and pre-create target indexes after load where safe."))

    for col in table.columns:
        out.extend(_column_rules(table, col, targets))
    return out


def _column_rules(table: Table, col: Column, targets: list[str]) -> list[Finding]:
    out: list[Finding] = []
    qname = f"{table.schema}.{table.name}.{col.name}"
    dtype = col.data_type.upper()

    # --- both targets ------------------------------------------------------
    if dtype in UNSUPPORTED_BOTH:
        out.append(_f(
            "HIGH", "both", "unsupported-type", qname,
            f"{dtype}: {UNSUPPORTED_BOTH[dtype]}.",
            "Remodel before migration (e.g. move BFILE contents to object storage and "
            "store the key); exclude or transform the column in DMS table mappings."))
    if dtype in ("LONG", "LONG RAW"):
        out.append(_f(
            "HIGH", "both", "deprecated-type", qname,
            f"{dtype} is deprecated in Oracle and poorly supported by DMS "
            "(full-load only in many configurations, no CDC).",
            "Convert to CLOB/BLOB in Oracle first, then migrate; verify CDC support "
            "for the converted type in a rehearsal."))
    elif dtype in ("CLOB", "NCLOB", "BLOB"):
        out.append(_f(
            "HIGH", "both", "lob", qname,
            f"{dtype} column: LOB handling drives DMS task settings and throughput "
            "(limited-LOB vs full-LOB mode, chunk size, inline vs out-of-row storage).",
            "Size the LOBs (avg/p99/max). Use limited-LOB mode with a truncation-safe "
            "limit if p99 allows; otherwise full-LOB and accept slower CDC. Validate "
            "LOB checksums on a sample at cutover."))
    if dtype == "DATE":
        out.append(_f(
            "MEDIUM", "both", "date-semantics", qname,
            "Oracle DATE carries a time-of-day; it is not a calendar date.",
            "Map to timestamp/datetime2, never to a bare date type, unless profiling "
            "proves every value is midnight. Audit TRUNC()/date-arithmetic in app code."))
    if dtype.startswith("TIMESTAMP") and col.precision is not None and col.precision > 6:
        for t in targets:
            cap = "microseconds (6 digits)" if t == "postgres" else "100ns (7 digits)"
            if t == "postgres" or col.precision > 7:
                out.append(_f(
                    "MEDIUM", t, "timestamp-precision", qname,
                    f"TIMESTAMP({col.precision}) exceeds {t} fractional-second "
                    f"resolution of {cap}; values will be rounded/truncated.",
                    "Confirm nothing depends on sub-microsecond ordering; if it does, "
                    "carry a separate sequence/tiebreaker column."))
    if dtype == "CHAR" and (col.length or 0) > 1:
        out.append(_f(
            "LOW", "both", "char-padding", qname,
            "CHAR is blank-padded in Oracle; comparison and length semantics differ "
            "on both targets.",
            "Prefer varchar/nvarchar on the target unless fixed-width is contractual; "
            "check for trailing-space-sensitive comparisons."))

    # --- PostgreSQL --------------------------------------------------------
    if "postgres" in targets:
        if dtype in POSTGRES_SPECIAL:
            sev, note = POSTGRES_SPECIAL[dtype]
            out.append(_f(sev, "postgres", "type-mapping", qname,
                          f"{dtype}: {note}.",
                          "Record the chosen mapping in the conversion design and "
                          "cover it with validation queries."))
        if dtype == "NUMBER" and col.precision is None:
            out.append(_f(
                "MEDIUM", "postgres", "number-mapping", qname,
                "NUMBER with no precision/scale: DMS maps to numeric(38,10)-style "
                "defaults that may not match application expectations.",
                "Profile actual precision/scale and pin an explicit numeric(p,s) "
                "(or bigint/double) mapping per column."))
        if dtype in ("VARCHAR2", "CHAR") and col.char_semantics == "BYTE":
            out.append(_f(
                "MEDIUM", "postgres", "varchar-byte-semantics", qname,
                f"{dtype}({col.length} BYTE): byte-length semantics. PostgreSQL "
                "varchar(n) counts characters, so multi-byte data changes effective capacity.",
                "Convert to character semantics deliberately: size varchar(n) for the "
                "character count the application means, and test with multi-byte data."))
        if dtype in ("VARCHAR2", "NVARCHAR2") and col.nullable:
            out.append(_f(
                "INFO", "postgres", "empty-string-null", qname,
                "Oracle treats '' as NULL; PostgreSQL does not. Migrated NULLs stay "
                "NULL, but post-cutover writes of '' will behave differently.",
                "Brief application teams; add CHECK constraints only where the "
                "empty-string-as-null rule is genuinely load-bearing."))

    # --- SQL Server --------------------------------------------------------
    if "sqlserver" in targets:
        if dtype in SQLSERVER_SPECIAL:
            sev, note = SQLSERVER_SPECIAL[dtype]
            out.append(_f(sev, "sqlserver", "type-mapping", qname,
                          f"{dtype}: {note}.",
                          "Record the chosen mapping in the conversion design and "
                          "cover it with validation queries."))
        if dtype == "NUMBER":
            p, s = col.precision, col.scale
            if p is None:
                out.append(_f(
                    "HIGH", "sqlserver", "number-mapping", qname,
                    "NUMBER with no precision/scale has no safe default SQL Server "
                    "mapping (decimal(38,10) wastes storage and breaks index keys).",
                    "Profile actual values and pin int/bigint/decimal(p,s) per column "
                    "before building the DMS task."))
            elif (s or 0) == 0 and p <= 9:
                out.append(_f(
                    "LOW", "sqlserver", "number-mapping", qname,
                    f"NUMBER({p},0) maps cleanly to int; confirm no negative-sentinel "
                    "or boolean-in-disguise usage.",
                    "Map to int (or bit for NUMBER(1) flags after profiling values)."))
            elif (s or 0) == 0 and p <= 18:
                out.append(_f(
                    "MEDIUM", "sqlserver", "number-mapping", qname,
                    f"NUMBER({p},0) needs bigint on SQL Server, not int.",
                    "Map to bigint and check application/ORM integer widths."))
            elif (s or 0) == 0 and p <= 38:
                out.append(_f(
                    "HIGH", "sqlserver", "number-mapping", qname,
                    f"NUMBER({p},0) exceeds bigint (max 19 digits, and only part of "
                    "that range); it must land as decimal on SQL Server.",
                    "Map to decimal(p,0) explicitly and check application integer "
                    "types — code expecting a 64-bit integer will overflow silently "
                    "in some drivers."))
            elif p > 38:
                out.append(_f(
                    "HIGH", "sqlserver", "number-mapping", qname,
                    f"NUMBER({p},{s}) exceeds SQL Server decimal's 38-digit precision.",
                    "Remodel (split, rescale, or store as string) — values will not "
                    "round-trip through decimal."))
            elif (s or 0) < 0:
                out.append(_f(
                    "MEDIUM", "sqlserver", "number-mapping", qname,
                    f"NUMBER({p},{s}) has negative scale (rounds left of the decimal "
                    "point); SQL Server decimal cannot express that.",
                    "Map to a wider decimal/bigint and enforce rounding with a CHECK "
                    "constraint or application logic."))
        if dtype in ("VARCHAR2", "CHAR"):
            if col.char_semantics == "BYTE":
                out.append(_f(
                    "MEDIUM", "sqlserver", "varchar-byte-semantics", qname,
                    f"{dtype}({col.length} BYTE): byte semantics. SQL Server varchar(n) "
                    "is byte-ish under single-byte collations but nvarchar(n) counts "
                    "UTF-16 code units — capacity changes either way for multi-byte data.",
                    "Decide varchar vs nvarchar per column from the data (any non-ASCII?), "
                    "pick the collation explicitly, and test with multi-byte values."))
            if (col.length or 0) > 4000:
                out.append(_f(
                    "MEDIUM", "sqlserver", "varchar-length", qname,
                    f"{dtype}({col.length}) exceeds the 4000-char nvarchar limit / "
                    "8000-byte varchar row limit; it will land as (max) type.",
                    "Accept varchar(max)/nvarchar(max) consciously: it affects indexing, "
                    "row-size, and DMS LOB settings."))
        if dtype in ("NVARCHAR2", "NCHAR"):
            out.append(_f(
                "LOW", "sqlserver", "unicode-type", qname,
                f"{dtype} maps to nvarchar/nchar; storage doubles vs varchar.",
                "Keep nvarchar where Unicode is real; do not downgrade to varchar "
                "under a non-Unicode collation without profiling the data."))
        if dtype in ("VARCHAR2", "NVARCHAR2") and col.nullable:
            out.append(_f(
                "INFO", "sqlserver", "empty-string-null", qname,
                "Oracle treats '' as NULL; SQL Server stores '' as a real value.",
                "Brief application teams; decide whether '' writes post-cutover are "
                "allowed or normalised to NULL."))

    # --- reserved words ----------------------------------------------------
    for t, words in (("postgres", POSTGRES_RESERVED), ("sqlserver", SQLSERVER_RESERVED)):
        if t in targets and col.name.upper() in words:
            out.append(_f(
                "MEDIUM", t, "reserved-word", qname,
                f"Column name {col.name} is reserved on {t}.",
                "Rename during conversion (DMS transformation rule) rather than "
                "quoting it forever in application SQL."))
    return out


def _sequence_rules(seq: Sequence, targets: list[str]) -> list[Finding]:
    out: list[Finding] = []
    qname = f"{seq.schema}.{seq.name}"
    if "postgres" in targets:
        out.append(_f(
            "MEDIUM", "postgres", "sequence", qname,
            f"Sequence (increment {seq.increment_by}, cache {seq.cache_size}): DMS does "
            "not keep sequence values in sync during CDC.",
            "At cutover, set each PostgreSQL sequence to MAX(pk)+increment (or the "
            "Oracle LAST_NUMBER if gaps are acceptable) as an explicit runbook step; "
            "consider GENERATED ... AS IDENTITY for new tables."))
    if "sqlserver" in targets:
        notes = []
        if seq.cache_size and seq.cache_size > 1:
            notes.append(f"CACHE {seq.cache_size} means gaps on restart — SQL Server "
                         "SEQUENCE ... CACHE behaves similarly but gap sizes differ")
        if seq.cycle:
            notes.append("CYCLE sequences can collide with existing keys after wrap")
        if seq.order:
            notes.append("ORDER guarantee has no direct SQL Server equivalent")
        detail = ("; ".join(notes) + ". ") if notes else ""
        out.append(_f(
            "MEDIUM", "sqlserver", "sequence-identity", qname,
            f"Sequence (increment {seq.increment_by}): {detail}Decide SEQUENCE object "
            "vs IDENTITY column per table — they are not interchangeable for "
            "application code that calls NEXTVAL explicitly.",
            "Keep a SEQUENCE where code fetches values independently; use IDENTITY "
            "only where inserts rely on defaults. Reseed at cutover from MAX(pk); "
            "DMS does not sync sequence state during CDC."))
    return out


def _object_rules(obj: SchemaObject, targets: list[str]) -> list[Finding]:
    out: list[Finding] = []
    qname = f"{obj.schema}.{obj.name}"
    otype = obj.object_type.upper()
    if otype == "PACKAGE":
        if "postgres" in targets:
            out.append(_f(
                "HIGH", "postgres", "plsql-package", qname,
                "PL/SQL package: PostgreSQL has no packages or package state.",
                "Rewrite as a schema of functions/procedures; move package-level state "
                "to tables or session settings. Budget this as code conversion, not "
                "schema conversion — DMS does not move it."))
        if "sqlserver" in targets:
            out.append(_f(
                "HIGH", "sqlserver", "plsql-package", qname,
                "PL/SQL package: SQL Server has no packages or package state.",
                "Rewrite as a schema of stored procedures/functions; package variables "
                "become tables or session context. Budget as code conversion — DMS "
                "does not move it."))
    elif otype in ("PROCEDURE", "FUNCTION"):
        out.append(_f(
            "MEDIUM", "both", "plsql-code", qname,
            f"{otype.title()} body is PL/SQL and must be converted "
            "(PL/pgSQL or T-SQL); DMS migrates data, not code.",
            "Convert with SCT/schema-conversion tooling as a starting point, then "
            "review manually; cover with equivalence tests before cutover."))
    elif otype == "DATABASE LINK":
        out.append(_f(
            "HIGH", "both", "db-link", qname,
            "Database link: cross-database dependencies do not migrate with the schema.",
            "Inventory every query through this link; replace with replication, an "
            "API, or a foreign-data-wrapper/linked-server design decision."))
    elif otype == "SYNONYM":
        out.append(_f(
            "LOW", "both", "synonym", qname,
            "Synonym: no direct equivalent workflow on either target.",
            "Replace with views or schema-qualified names; grep application SQL for "
            "the synonym name."))
    elif otype == "VIEW":
        out.append(_f(
            "LOW", "both", "view", qname,
            "View definition must be converted and re-validated (Oracle functions, "
            "CONNECT BY, (+) joins do not port literally).",
            "Convert and diff view output row-for-row against Oracle before cutover."))
    return out


def assess(metadata: SchemaMetadata, targets: Iterable[str] = TARGETS) -> list[Finding]:
    """Run all rules for the requested targets. ``both`` findings are emitted
    once when either target is selected."""
    targets = [t for t in targets if t in TARGETS]
    if not targets:
        raise ValueError(f"targets must be a subset of {TARGETS}")
    findings: list[Finding] = []
    for table in metadata.tables:
        findings.extend(_table_rules(table, targets))
    for seq in metadata.sequences:
        findings.extend(_sequence_rules(seq, targets))
    for obj in metadata.objects:
        findings.extend(_object_rules(obj, targets))
    # A "both" finding is only meaningful if it applies to a selected target;
    # it always does (both targets share it), so keep as-is. Sort worst-first.
    findings.sort(key=lambda f: (f.severity.rank, f.target, f.object_name, f.category))
    return findings


def summarise(findings: list[Finding]) -> dict:
    by_severity = {s.value: 0 for s in Severity}
    by_target: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for f in findings:
        by_severity[f.severity.value] += 1
        by_target[f.target] = by_target.get(f.target, 0) + 1
        by_category[f.category] = by_category.get(f.category, 0) + 1
    return {"total": len(findings), "by_severity": by_severity,
            "by_target": by_target, "by_category": dict(sorted(by_category.items()))}


def build_report(metadata: SchemaMetadata, targets: Iterable[str]) -> dict:
    targets = list(targets)
    findings = assess(metadata, targets)
    return {
        "source": metadata.source_label,
        "targets": targets,
        "objects_assessed": {
            "tables": len(metadata.tables),
            "sequences": len(metadata.sequences),
            "other_objects": len(metadata.objects),
        },
        "summary": summarise(findings),
        "findings": [f.to_dict() for f in findings],
    }


def format_text_report(report: dict) -> str:
    lines = [
        "Oracle migration pre-assessment",
        f"Source: {report['source']}   Targets: {', '.join(report['targets'])}",
        f"Tables: {report['objects_assessed']['tables']}  "
        f"Sequences: {report['objects_assessed']['sequences']}  "
        f"Other objects: {report['objects_assessed']['other_objects']}",
        "",
        "Summary by severity: " + "  ".join(
            f"{k}={v}" for k, v in report["summary"]["by_severity"].items()),
        "Summary by target:   " + "  ".join(
            f"{k}={v}" for k, v in sorted(report["summary"]["by_target"].items())),
        "",
    ]
    for f in report["findings"]:
        lines.append(f"[{f['severity']:<8}] ({f['target']}) {f['object_name']} "
                     f"— {f['category']}")
        lines.append(f"           {f['message']}")
        lines.append(f"           -> {f['recommendation']}")
    if not report["findings"]:
        lines.append("No findings. (Suspicious for a real Oracle estate — "
                     "check that metadata collection actually ran.)")
    return "\n".join(lines)
