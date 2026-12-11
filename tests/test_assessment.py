import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from migration_kit.assessment import (Column, SchemaMetadata, SchemaObject,
                                      Sequence, Severity, Table, assess,
                                      build_report, summarise)
from migration_kit.demo_data import demo_metadata


def categories(findings, target=None):
    return {f.category for f in findings
            if target is None or f.target == target}


class DemoAssessmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.both = assess(demo_metadata(), ["postgres", "sqlserver"])
        cls.pg = assess(demo_metadata(), ["postgres"])
        cls.ms = assess(demo_metadata(), ["sqlserver"])

    def test_missing_pk_is_critical_for_both(self):
        crit = [f for f in self.both if f.severity is Severity.CRITICAL]
        self.assertEqual(len(crit), 1)
        self.assertEqual(crit[0].category, "cdc-primary-key")
        self.assertIn("ORDER_EVENTS", crit[0].object_name)
        self.assertEqual(crit[0].target, "both")

    def test_lob_and_unsupported_types_flagged(self):
        cats = categories(self.both, "both")
        self.assertIn("lob", cats)
        self.assertIn("unsupported-type", cats)      # BFILE, UROWID
        self.assertIn("deprecated-type", cats)       # LONG
        self.assertIn("db-link", cats)

    def test_postgres_specific_rules(self):
        cats = categories(self.pg, "postgres")
        self.assertIn("varchar-byte-semantics", cats)
        self.assertIn("sequence", cats)
        self.assertIn("plsql-package", cats)
        self.assertIn("empty-string-null", cats)
        self.assertIn("reserved-word", cats)
        # SQL Server-only categories must not leak into a postgres-only run
        self.assertNotIn("sequence-identity", categories(self.pg))
        self.assertTrue(all(f.target in ("postgres", "both") for f in self.pg))

    def test_sqlserver_specific_rules(self):
        cats = categories(self.ms, "sqlserver")
        self.assertIn("sequence-identity", cats)
        self.assertIn("number-mapping", cats)
        self.assertIn("varchar-byte-semantics", cats)
        self.assertIn("plsql-package", cats)
        self.assertIn("unicode-type", cats)
        self.assertNotIn("sequence", categories(self.ms))
        self.assertTrue(all(f.target in ("sqlserver", "both") for f in self.ms))

    def test_sqlserver_number_precision_edges(self):
        msgs = " ".join(f.message for f in self.ms
                        if f.category == "number-mapping")
        self.assertIn("bigint", msgs)                 # NUMBER(10,0) / (19,0)
        self.assertIn("no safe default", msgs)        # NUMBER, no precision

    def test_findings_sorted_worst_first(self):
        ranks = [f.severity.rank for f in self.both]
        self.assertEqual(ranks, sorted(ranks))

    def test_report_shape_and_summary(self):
        report = build_report(demo_metadata(), ["postgres", "sqlserver"])
        self.assertEqual(report["objects_assessed"]["tables"], 5)
        summary = report["summary"]
        self.assertEqual(summary["total"], len(report["findings"]))
        self.assertEqual(sum(summary["by_severity"].values()), summary["total"])
        self.assertGreater(summary["by_severity"]["CRITICAL"], 0)

    def test_invalid_target_rejected(self):
        with self.assertRaises(ValueError):
            assess(demo_metadata(), ["mysql"])


class CleanSchemaTests(unittest.TestCase):
    def test_clean_table_has_no_critical_or_high(self):
        meta = SchemaMetadata(tables=[Table(
            name="T", primary_key=["ID"],
            columns=[Column("ID", "NUMBER", precision=9, scale=0, nullable=False),
                     Column("NAME", "VARCHAR2", length=50, char_semantics="CHAR")])])
        findings = assess(meta, ["postgres", "sqlserver"])
        bad = [f for f in findings
               if f.severity in (Severity.CRITICAL, Severity.HIGH)]
        self.assertEqual(bad, [])

    def test_package_flagged_per_target(self):
        meta = SchemaMetadata(objects=[SchemaObject("P", "PACKAGE")])
        findings = assess(meta, ["postgres", "sqlserver"])
        self.assertEqual({f.target for f in findings},
                         {"postgres", "sqlserver"})

    def test_sequence_cycle_and_order_notes_for_sqlserver(self):
        meta = SchemaMetadata(sequences=[
            Sequence("S", cache_size=100, cycle=True, order=True)])
        ms = [f for f in assess(meta, ["sqlserver"])
              if f.category == "sequence-identity"]
        self.assertEqual(len(ms), 1)
        self.assertIn("CYCLE", ms[0].message)
        self.assertIn("ORDER", ms[0].message)

    def test_summarise_empty(self):
        s = summarise([])
        self.assertEqual(s["total"], 0)
        self.assertEqual(s["by_severity"]["CRITICAL"], 0)


if __name__ == "__main__":
    unittest.main()
