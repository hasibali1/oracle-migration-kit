# Oracle Migration Kit — Oracle → PostgreSQL / SQL Server on AWS

A pre-migration assessment tool, AWS DMS task templates, a validation
harness, and a cutover runbook for moving Oracle schemas to Amazon RDS for
PostgreSQL or Amazon RDS for SQL Server with full-load + CDC replication.

I built this from patterns I have used running database platforms at scale:
a 350+ instance hybrid estate, observability across 100+ RDS instances,
EC2→RDS and Oracle/PostgreSQL→RDS PostgreSQL migrations via AWS DMS, and
roughly $1.2M in annualised savings from platform modernisation work. This
repository is a clean-room distillation of that experience — the checks,
templates, and gates I reach for first — with synthetic demo data so
everything runs offline in seconds. No employer code, configuration, or
data is included.

## The problem

Oracle migrations rarely fail on the happy path. They fail on the table
with no primary key whose CDC updates silently cannot be applied, the
`NUMBER` column with no pinned precision that lands as `decimal(38,10)`,
the `VARCHAR2(4000 BYTE)` that changes meaning under a different character
set, the PL/SQL package whose session state nobody inventoried, and the
cutover window where "CDC lag looks fine" substitutes for a gate with a
number on it.

Schema-conversion tooling and DMS handle the mechanical middle of a
migration well. What they do not give you is (1) a severity-ranked,
target-aware list of what will hurt, *before* you build the task;
(2) task definitions you can review, diff, and re-render per environment;
(3) independent validation that does not trust the replication tool to
grade its own homework; and (4) a cutover runbook with explicit lag gates
and rollback decision points. That is the gap this kit fills.

## Architecture

```mermaid
flowchart LR
    subgraph Source
        ORA[(Oracle<br/>source schema)]
    end
    subgraph Kit["This kit"]
        ASSESS["scripts/assess.py<br/>target-aware assessment"]
        RENDER["scripts/render_templates.py<br/>parameterised DMS JSON"]
        VALIDATE["scripts/validate.py<br/>row counts + checksums"]
        RUNBOOK["docs/cutover-runbook.md<br/>lag gates + rollback points"]
    end
    subgraph AWS["AWS"]
        DMS["AWS DMS<br/>full-load + CDC task"]
        PG[(RDS PostgreSQL<br/>Multi-AZ)]
        MS[(RDS SQL Server<br/>Always On AG)]
    end
    ORA -->|metadata: tables, columns,<br/>PKs, sequences, packages| ASSESS
    ASSESS -->|CRITICAL/HIGH findings<br/>closed or waived| RENDER
    RENDER -->|table mappings +<br/>task settings JSON| DMS
    ORA -->|full load, then CDC<br/>(LogMiner / redo)| DMS
    DMS --> PG
    DMS --> MS
    PG -.->|independent check| VALIDATE
    MS -.->|independent check| VALIDATE
    ORA -.->|source extract| VALIDATE
    RUNBOOK -.->|governs window| DMS
```

The flow is deliberately linear: **assess → render → replicate → validate →
cut over**. Each stage produces an artefact a reviewer can inspect (a
findings report, rendered JSON, a validation result, a signed gate), which
is what makes the process auditable rather than vibes-based.

## What's in the box

| Path | What it is |
|---|---|
| `scripts/assess.py` | Pre-migration assessment CLI (`--target postgres\|sqlserver\|both`) |
| `migration_kit/assessment.py` | The rule engine: severity-ranked, target-specific findings |
| `migration_kit/demo_data.py` | Synthetic Oracle schema that exercises both rule sets |
| `migration_kit/collectors.py` | Optional live metadata collection from Oracle (`oracledb`) |
| `templates/oracle-to-postgres/` | DMS table mappings + task settings, parameterised |
| `templates/oracle-to-sqlserver/` | Same, for the SQL Server target |
| `templates/examples/rendered/` | Example rendered output for both targets |
| `scripts/render_templates.py` | Renders templates; fails on unresolved placeholders |
| `scripts/validate.py` | Row-count + checksum validation CLI (CI-friendly exit codes) |
| `migration_kit/validation.py` | Canonicalisation, checksums, per-key diffs, adapters |
| `docs/cutover-runbook.md` | Timeline, CDC lag gates, validation battery, rollback points |
| `tests/` | Stdlib `unittest` suite, fully offline |

### Assessment rules (selection)

Both targets: missing primary keys (**CRITICAL** for CDC), LOB columns and
DMS LOB-mode implications, `LONG`/`LONG RAW`, `BFILE`/`UROWID` and other
unsupported types, Oracle `DATE`-carries-a-time semantics, partitioned
tables, triggers, database links, synonyms, views, PL/SQL code inventory,
very large tables.

PostgreSQL-specific: `VARCHAR2 … BYTE` vs character semantics, `NUMBER`
without precision, `XMLTYPE` → `xml`/`jsonb` decision, `SDO_GEOMETRY` →
PostGIS, interval and `TIMESTAMP WITH LOCAL TIME ZONE` mapping, sequence
reseeding (DMS does not sync sequence state during CDC), reserved words,
empty-string-vs-NULL behaviour.

SQL Server-specific: `NUMBER` precision mapping (`int` vs `bigint` vs
`decimal`, the 38-digit ceiling, negative scale), sequence-vs-`IDENTITY`
decisions including `CACHE`/`CYCLE`/`ORDER` semantics, `VARCHAR2` byte/char
semantics against `varchar`/`nvarchar` and collation choice, `NVARCHAR2`
storage implications, no interval type, reserved words.

### Validation

`validate.py` compares row counts and order-independent SHA-256 checksums
of canonicalised values. Canonicalisation is where cross-engine validation
is won or lost, so each choice is explicit in code: `95000.00` equals
`95000.0`, trailing CHAR padding is ignored, column-name case is folded
(Oracle upper, PostgreSQL lower, SQL Server preserved), and
empty-string-equals-NULL is an opt-in flag because it is a semantic
decision, not a formatting one. Mismatches are reported per key — missing
rows, extra rows, and the exact columns that differ. Exit code `0` means
every table matched, `1` means mismatch (use it as a CI/cutover gate),
`2` means the check itself could not run.

## Choosing a target: PostgreSQL vs SQL Server

Both are legitimate Oracle landing zones; the right answer is mostly about
licensing, application gravity, and the team that will operate it at 3 a.m.

| Dimension | RDS PostgreSQL | RDS SQL Server |
|---|---|---|
| Licensing | Open source; no per-core licence cost, no licence audit exposure. The single biggest TCO lever when exiting Oracle. | Microsoft licensing applies (RDS licence-included pricing or BYOL where eligible); still usually cheaper than Oracle, but model it per-core at target instance size. |
| Application compatibility | PL/pgSQL conversion; strong for standard SQL, JSON, and extension-driven features (PostGIS). Oracle packages/session state must be redesigned either way. | T-SQL conversion; closer fit if the estate already has .NET/SQL Server gravity, SSRS/SSIS dependencies, or vendor apps that certify SQL Server only. |
| Team skills | Best if the platform team is building open-source database depth; hiring pool is broad and growing. | Best if the team already operates SQL Server well (I have 20+ years across SQL Server, AWS RDS, and PostgreSQL — the honest answer is to staff for the target you pick, not the one you wish you had). |
| HA model | Multi-AZ: synchronous standby, automatic failover, standby not readable (read replicas are separate, asynchronous). Simple, managed, predictable. | Always On Availability Groups on RDS: synchronous secondaries, readable secondaries in supported configurations, more knobs — and more ways to misconfigure quorum/AG health. |
| Type/semantics fit | `numeric` is a comfortable `NUMBER` landing zone; intervals exist; case-folding to lower-case identifiers is the adjustment. | `decimal(38)` ceiling and no interval type require explicit remodelling; collation choice is effectively permanent. |
| When I pick it | Default for Oracle exit programmes where licensing cost and long-term platform freedom dominate. | When application/vendor compatibility or existing SQL Server operational depth dominates. |

## How to run

No third-party packages are needed for demo mode, tests, template
rendering, or SQLite validation. Python 3.10+.

```bash
# 1. Assessment against synthetic metadata (both targets)
python3 scripts/assess.py --demo --target both

#    One target, with a JSON report and a CI gate on CRITICAL findings
python3 scripts/assess.py --demo --target postgres \
    --json report.json --fail-on CRITICAL

#    Live Oracle collection (driver optional; credentials via environment)
pip install oracledb
ORACLE_DSN=host:1521/service ORACLE_USER=... ORACLE_PASSWORD=... \
    python3 scripts/assess.py --schema HR_APP --target sqlserver

# 2. Render DMS task JSON for an environment
python3 scripts/render_templates.py --target postgres \
    --set SOURCE_SCHEMA=HR_APP --set TARGET_SCHEMA=hr_app \
    --out rendered/postgres
#    (equivalently: SOURCE_SCHEMA=HR_APP TARGET_SCHEMA=hr_app envsubst
#     < templates/oracle-to-postgres/table-mappings.json — the render
#     script additionally validates JSON and unresolved placeholders)

# 3. Validation: demo match, demo mismatch, and SQLite extracts
python3 scripts/validate.py --demo
python3 scripts/validate.py --demo-mismatch   # exit code 1, per-key diffs
python3 scripts/validate.py --source-sqlite src.db --target-sqlite tgt.db \
    --key employees=employee_id --key products=sku

#    Live targets (optional drivers; connection strings via environment)
pip install 'psycopg[binary]'   # or: pip install pyodbc (+ ODBC driver)
TARGET_DSN=...  python3 scripts/validate.py --source-sqlite src.db \
    --target-postgres  --tables employees,products
TARGET_CONN=... python3 scripts/validate.py --source-sqlite src.db \
    --target-sqlserver --tables employees,products

# 4. Tests
python3 -m unittest discover -s tests -v
```

Demo assessment output (abridged):

```text
Oracle migration pre-assessment
Source: demo (synthetic metadata, no database contacted)   Targets: postgres, sqlserver
Tables: 5  Sequences: 2  Other objects: 5

Summary by severity: CRITICAL=1  HIGH=17  MEDIUM=32  LOW=4  INFO=16
Summary by target:   both=15  postgres=24  sqlserver=31

[CRITICAL] (both) HR_APP.ORDER_EVENTS — cdc-primary-key
           Table has no primary key. DMS full-load works, but CDC UPDATE/DELETE
           rows cannot be applied reliably without a key to locate the target row.
           -> Add a primary key ... before enabling CDC, or exclude the table
              from CDC and reconcile it separately.
```

## Design decisions and trade-offs

- **Rules over metadata, not over a live connection.** The assessment
  engine consumes plain dataclasses; Oracle collection is one adapter,
  demo data is another. That makes every rule unit-testable offline and
  lets a team assess from an exported metadata snapshot when production
  access is (rightly) restricted. Trade-off: the collector covers the
  metadata the rules need, not the entire data dictionary.
- **Severity means "what breaks", not "what is untidy".** CRITICAL is
  reserved for findings that break or silently corrupt CDC. If everything
  is critical, nothing is.
- **Templates are valid JSON before and after rendering.** Placeholders
  live inside JSON strings, so templates can be linted in CI as-is, and
  the renderer refuses unresolved placeholders — a half-rendered task
  definition should never reach the AWS CLI. I deliberately did not build
  a templating language; `${VAR}` plus validation is enough.
- **DMS settings encode opinions, stated here so they can be argued with:**
  limited-LOB mode with a 1 MB cap as the starting point (size your LOBs;
  full-LOB mode is a throughput decision), row-level DMS validation on,
  `DROP_AND_CREATE` target prep (the converted schema is deployed by the
  schema pipeline, and DMS recreating tables is acceptable only because
  that pipeline owns the final DDL — if your process differs, change this
  first), and error policies that suspend a table rather than silently
  skipping rows. Silent data loss is the one unforgivable migration bug.
- **Independent validation, not DMS validation alone.** DMS validation is
  enabled in the templates *and* this kit ships its own checker, because
  the two catch different failure classes and because a cutover gate
  should not depend solely on the system being gated.
- **Demo mode is a first-class path, not a stub.** Every script does real
  work on synthetic data with zero setup, including the failure paths
  (`--demo-mismatch`, `--fail-on`). A reviewer should be able to verify
  the claims in this README in under a minute.
- **No AWS calls from this kit.** Rendering produces JSON; applying it is
  the operator's explicit act (`aws dms create-replication-task ...`).
  Tools that assess and validate should not also mutate production.

## What I'd do at scale

- **Fleet assessment, not schema assessment.** Run the rule engine across
  every schema in the estate on a schedule, trend findings over time, and
  treat new CRITICALs as regressions — the same observability posture I
  applied across 100+ RDS instances. Migration readiness becomes a
  dashboard, not a project-phase discovery.
- **Data profiling behind the metadata rules.** Several findings say
  "profile actual values" (NUMBER precision, LOB sizes, multi-byte
  content). At scale I would automate that profiling with sampled queries
  and feed real distributions back into severity — a `NUMBER` column whose
  observed max is 999 is a different conversation from one holding 10^30.
- **Rehearsal automation.** Ephemeral target + DMS task per rehearsal,
  timed end-to-end, with lag-gate and validation results recorded against
  the runbook thresholds. Cutover estimates should come from the last
  rehearsal's measurements, automatically.
- **AI-assisted DBOps, with guardrails.** I have experience with
  AI-assisted database operations agents; the useful pattern here is an
  agent that triages assessment findings and validation diffs, drafts the
  remediation SQL, and summarises CDC lag behaviour — with a human
  approving anything that writes. Assessment and explanation automate
  well; irreversible actions stay gated.
- **Reverse-replication decision, made early.** For the highest-risk
  cutovers, standing up target→Oracle replication for a defined rollback
  window changes the risk calculus entirely. It is expensive and often
  unnecessary — but it should be a priced decision, not an afterthought.
- **Decommission as a tracked programme.** Licence savings only land when
  Oracle instances actually switch off. Track source decommissioning with
  the same rigour as the migration itself; that is where the ~$1.2M-scale
  annualised savings I have seen actually come from.

## Limitations (honest list)

- The assessment is metadata-driven; it does not parse PL/SQL bodies,
  application SQL, or query plans. Package *existence* is flagged;
  package *complexity* still needs human review.
- Reserved-word lists are illustrative subsets, not exhaustive dictionaries.
- Validation loads tables into memory; for very large tables, validate
  sampled extracts or push checksum aggregation into SQL per engine.
- DMS template values (LOB limits, commit rates, validation threads) are
  defensible starting points, not universal optima. Rehearse and tune.

## Licence

MIT — see [LICENSE](LICENSE).

— Hasib Ahmed, Senior Cloud Database Architect
