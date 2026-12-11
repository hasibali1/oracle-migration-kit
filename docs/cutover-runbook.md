# Cutover Runbook — Oracle → RDS PostgreSQL / RDS SQL Server via AWS DMS

This is the runbook I use as a template for full-load + CDC cutovers. It is
written to be copied, filled in with real names/times/owners, and rehearsed
at least once before the production window. Thresholds below are starting
points I have found defensible; tighten them from rehearsal measurements,
never loosen them in the window to make a red gate turn green.

**Roles (name a person for each before T-7d):** cutover lead (owns go/no-go),
source DBA, target DBA, application lead, comms owner. One voice on the
bridge: the cutover lead.

**Golden rules**

1. No gate is waived verbally. A waived gate is written down with the risk
   accepted and the name of who accepted it.
2. Rollback is a decision point with a deadline, not a feeling. After the
   point of no return (first production write on the target that cannot be
   replayed to Oracle), the only direction is forward-fix.
3. The rehearsal *is* the estimate. If a step has no rehearsal timing, it
   has no timing.

---

## Phase 0 — Preconditions (T-14d to T-2d)

- [ ] Assessment (`scripts/assess.py --target <postgres|sqlserver>`) run
      against the production schema; every CRITICAL finding closed, every
      HIGH finding closed or waived in writing.
- [ ] Every CDC table has a primary key (or a documented unique non-null key).
- [ ] Supplemental logging / LogMiner prerequisites verified on Oracle;
      archived redo retention covers the longest planned CDC pause **plus**
      the rollback window.
- [ ] DMS replication instance sized from rehearsal throughput, not from
      table size alone; storage headroom ≥ 2× observed peak in rehearsal.
- [ ] Target parameter group / instance options reviewed:
      - PostgreSQL: `rds.logical_replication` only if logical decoding is
        actually used downstream; autovacuum tuned for bulk load; extensions
        (e.g. PostGIS) installed and version-pinned.
      - SQL Server: collation chosen explicitly (it is effectively immutable
        after creation); contained-database / Always On settings as designed;
        `max degree of parallelism` and cost threshold reviewed for the
        validation workload.
- [ ] Converted schema (tables, indexes, constraints, views, converted
      PL/SQL → PL/pgSQL or T-SQL) deployed to target; DMS is **not** the
      schema-conversion tool of record.
- [ ] Application build that speaks to the target is deployed dark
      (feature-flagged / connection-string switch rehearsed).
- [ ] Backups: fresh source backup verified restorable; target snapshot
      taken immediately before cutover window opens.
- [ ] Rollback rehearsed end-to-end at least once, timed.

## Phase 1 — Full load + CDC catch-up (T-2d to T-0, or earlier)

- [ ] Start DMS task (full-load + CDC) from the rendered templates
      (`templates/oracle-to-<target>/`, rendered via
      `scripts/render_templates.py`).
- [ ] Monitor per-table load state; investigate any table in `Error` /
      `Table error` before it becomes the long pole. Suspended tables are
      a stop condition, not a warning.
- [ ] **CDC lag gates** (CloudWatch DMS metrics `CDCLatencySource` /
      `CDCLatencyTarget`, plus task-level `CDCIncomingChanges` trend):

      | Gate | Threshold | Action if breached |
      |---|---|---|
      | Steady-state catch-up | both latencies < 300 s and falling | investigate apply throughput / LOB mode |
      | Pre-cutover readiness (T-2h) | both latencies < 60 s for 30 continuous minutes | delay window start; do not compress validation |
      | Final drain (writes quiesced) | both latencies < 10 s, then 0 incoming changes for 5 minutes | hold; a non-draining queue means a writer is still active — find it |
      | Any latency > 900 s | — | escalate to cutover lead; consider abort before quiesce |

- [ ] DMS validation (task `ValidationSettings`) clean, or every validation
      failure explained row-by-row. "Mostly validated" is not a state.
- [ ] Independent validation rehearsal: `scripts/validate.py` against a
      source extract and the target for the top-N tables by row count and
      by business criticality. (DMS validation and independent validation
      catch different failure classes; I want both.)

## Phase 2 — Cutover window (T-0)

Timeline assumes a 4-hour window; scale from rehearsal timings.

| Time | Step | Owner | Gate / exit criteria |
|---|---|---|---|
| T+0:00 | Open bridge, confirm roles, confirm rollback deadline | Cutover lead | all owners present |
| T+0:10 | Quiesce application writes to Oracle (maintenance mode) | App lead | write rate = 0 confirmed on source |
| T+0:15 | Final CDC drain | Source DBA | lag gates above: < 10 s, then 0 incoming for 5 min |
| T+0:30 | **Decision point 1 — proceed or abort.** Abort here is cheap: restart app on Oracle, nothing lost. | Cutover lead | drain complete + no suspended tables |
| T+0:30 | Stop DMS task (do not delete it — it is evidence and, briefly, a fallback) | Target DBA | task stopped cleanly |
| T+0:35 | Sequence/identity reseed: set every target sequence to `MAX(pk) + increment` (PostgreSQL `setval`, SQL Server `ALTER SEQUENCE ... RESTART WITH` / `DBCC CHECKIDENT` for IDENTITY) | Target DBA | reseed script output reviewed table-by-table |
| T+0:45 | Enable target triggers/constraints deferred during load; rebuild any indexes deferred for load speed; refresh planner statistics (`ANALYZE` / `UPDATE STATISTICS`) | Target DBA | no invalid/disabled objects remain unintentionally |
| T+1:00 | Validation battery (below) | Target + source DBA | all gates green |
| T+1:45 | **Decision point 2 — go/no-go for application switch.** Last cheap rollback: app has not written to target yet. | Cutover lead | validation green or waivers signed |
| T+1:45 | Switch application to target (connection string / flag), smoke tests | App lead | smoke suite green |
| T+2:15 | Open to production traffic in stages (canary → full) | App lead | error rate / latency within agreed envelope |
| T+2:30 | **Point of no return** declared once production writes land on target that cannot be replayed back | Cutover lead | declared explicitly on the bridge and in the log |
| T+4:00 | Window closes; hypercare begins | All | monitoring dashboards staffed |

### Validation battery (T+1:00)

Row counts alone are necessary and nowhere near sufficient. Minimum set:

1. **Row counts, every table** — exact match, no tolerance:
   ```sql
   -- Oracle
   SELECT COUNT(*) FROM hr_app.employees;
   -- PostgreSQL
   SELECT COUNT(*) FROM hr_app.employees;
   -- SQL Server
   SELECT COUNT(*) FROM hr_app.employees;
   ```
2. **Checksum sampling** — deterministic sample (e.g. `WHERE MOD(employee_id, 97) = 0`
   on Oracle, same predicate on target) compared with
   `scripts/validate.py` semantics: canonicalised values, order-independent
   hash. 100% checksum on small/critical tables; sampled on the giants,
   with the sample rate recorded.
3. **Aggregate invariants** — `SUM`, `MIN`, `MAX` on money/quantity columns;
   `COUNT(DISTINCT pk)` = `COUNT(*)`; NULL counts per critical column.
4. **LOB spot-checks** — length distribution (`DBMS_LOB.GETLENGTH` vs
   `octet_length` / `DATALENGTH`) and content hash on a sample; LOB
   truncation is silent and this is where it shows up.
5. **Sequence headroom** — next value > max existing key on every table.
6. **Referential integrity** — FK validation state clean
   (PostgreSQL: constraints validated; SQL Server: `is_not_trusted = 0`
   in `sys.foreign_keys` for constraints that must be trusted).
7. **Application smoke suite** against the target with production-like data.

Target-specific notes:

- **PostgreSQL:** check for tables missing primary keys that DMS created
  without them; confirm `wal_level`/replication slots are not left holding
  WAL after the task stops; verify collation/ICU version on the target
  matches the design (sort-order differences surface as "wrong" query
  results, not errors).
- **SQL Server:** verify IDENTITY columns reseeded (`DBCC CHECKIDENT`),
  trusted FK/check constraints, and that the database compatibility level
  and collation are the designed values; if Always On Availability Groups
  are the HA model, confirm the secondary is synchronised and readable
  *before* opening traffic — a cutover that lands on a single node with a
  lagging secondary has quietly downgraded HA.

## Phase 3 — Rollback decision points

| Point | Trigger examples | Rollback action | Cost |
|---|---|---|---|
| Before quiesce | CDC lag gate breached at T-2h; suspended tables | Do not open the window. Fix and reschedule. | A meeting |
| Decision point 1 (post-drain) | Drain never reaches zero; validation failures unexplained | Restart application on Oracle; leave DMS task running for the next attempt | The window |
| Decision point 2 (post-validation) | Checksum mismatches on critical tables; smoke failures | Application stays on Oracle; target becomes a debugging artefact | The window + analysis |
| After point of no return | Application defects, performance regressions | **Forward-fix only.** Rollback now means data loss or a reverse-migration project; escalate to leadership before anyone touches it | Potentially the programme |

Pre-agree, in writing, who can call each rollback and what evidence they
need. In the window is the wrong time to negotiate authority.

## Phase 4 — Hypercare (T+4h to T+7d)

- [ ] Dashboards: target CPU/IO/connections, replication lag (Multi-AZ
      standby / AG secondary), application error rate, top-SQL by elapsed
      time vs the Oracle baseline captured pre-cutover.
- [ ] Daily validation re-run (`scripts/validate.py`) on critical tables
      for the first week — cheap insurance against slow-burn divergence.
- [ ] Oracle source kept read-only and untouched until the agreed
      decommission date; DMS task and logs retained for audit.
- [ ] Post-cutover review within 5 business days: what the rehearsal got
      wrong, which gates earned their keep, what goes into the template.
