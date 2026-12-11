import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from migration_kit import validation as v


class CanonicalisationTests(unittest.TestCase):
    def test_numeric_formats_equal(self):
        self.assertEqual(v.canonical_value(Decimal("95000.00")),
                         v.canonical_value(95000.0))
        self.assertEqual(v.canonical_value(0), v.canonical_value(Decimal("0.00")))

    def test_trailing_spaces_ignored(self):
        self.assertEqual(v.canonical_value("abc   "), v.canonical_value("abc"))

    def test_empty_string_null_opt_in(self):
        self.assertNotEqual(v.canonical_value(""), v.canonical_value(None))
        self.assertEqual(
            v.canonical_value("", empty_string_as_null=True),
            v.canonical_value(None, empty_string_as_null=True))

    def test_bool_is_not_int_rendering(self):
        self.assertEqual(v.canonical_value(True), "1")
        self.assertEqual(v.canonical_value(False), "0")


class CompareTests(unittest.TestCase):
    def test_demo_matching_datasets_match(self):
        source, target, keys = v.demo_datasets(mismatch=False)
        results = v.compare_datasets(source, target, keys=keys)
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual(len(results), 2)

    def test_demo_mismatch_is_reported_per_key(self):
        source, target, keys = v.demo_datasets(mismatch=True)
        results = {r.table: r for r in v.compare_datasets(source, target, keys=keys)}
        self.assertFalse(results["employees"].ok)
        self.assertEqual(results["employees"].missing_keys, [("3",)])
        self.assertEqual(len(results["employees"].differing), 1)
        self.assertIn("salary",
                      results["employees"].differing[0]["columns"])
        self.assertEqual(results["products"].extra_keys, [("SKU-999",)])

    def test_row_order_does_not_matter(self):
        rows = [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}]
        result = v.compare_table("t", rows, list(reversed(rows)),
                                 key_columns=["id"])
        self.assertTrue(result.ok)

    def test_column_case_insensitive(self):
        # Oracle UPPER vs PostgreSQL lower vs SQL Server preserved case.
        result = v.compare_table(
            "t", [{"EMPLOYEE_ID": 1, "FULL_NAME": "Ada"}],
            [{"employee_id": 1, "full_name": "Ada"}],
            key_columns=["employee_id"])
        self.assertTrue(result.ok)

    def test_missing_table_statuses(self):
        results = {r.table: r for r in v.compare_datasets(
            {"a": [{"id": 1}]}, {"b": [{"id": 1}]})}
        self.assertEqual(results["a"].status, "missing-in-target")
        self.assertEqual(results["b"].status, "missing-in-source")

    def test_checksum_changes_with_value(self):
        a = v.table_checksum([{"id": 1, "v": "x"}], ["id", "v"])
        b = v.table_checksum([{"id": 1, "v": "y"}], ["id", "v"])
        self.assertNotEqual(a, b)


class SqliteAdapterTests(unittest.TestCase):
    def test_round_trip_through_sqlite_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, salary in (("src.db", 95000), ("tgt.db", 95000)):
                path = str(Path(tmp) / name)
                conn = sqlite3.connect(path)
                conn.execute("CREATE TABLE employees "
                             "(employee_id INTEGER, salary NUMERIC)")
                conn.execute("INSERT INTO employees VALUES (1, ?)", (salary,))
                conn.commit()
                conn.close()
                paths.append(path)
            source = v.load_sqlite(paths[0])
            target = v.load_sqlite(paths[1])
            results = v.compare_datasets(
                source, target, keys={"employees": ["employee_id"]})
            self.assertTrue(all(r.ok for r in results))


if __name__ == "__main__":
    unittest.main()
