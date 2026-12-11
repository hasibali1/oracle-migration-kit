import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from migration_kit.render import RenderError, find_placeholders, render_text

ROOT = Path(__file__).resolve().parent.parent
VALUES = {"SOURCE_SCHEMA": "HR_APP", "TARGET_SCHEMA": "hr_app"}


class RenderTests(unittest.TestCase):
    def test_substitution_and_json_validity(self):
        out = render_text('{"schema": "${SOURCE_SCHEMA}"}', VALUES)
        self.assertEqual(json.loads(out), {"schema": "HR_APP"})

    def test_unresolved_placeholder_fails_loudly(self):
        with self.assertRaises(RenderError):
            render_text('{"schema": "${MISSING}"}', VALUES)

    def test_find_placeholders(self):
        self.assertEqual(find_placeholders("${A} ${B_1} ${A}"), {"A", "B_1"})

    def test_all_shipped_templates_are_valid_and_renderable(self):
        templates = sorted((ROOT / "templates").glob("oracle-to-*/*.json"))
        self.assertEqual(len(templates), 4)  # 2 targets x mappings+settings
        for path in templates:
            text = path.read_text(encoding="utf-8")
            json.loads(text)  # valid before rendering
            rendered = render_text(text, VALUES)
            json.loads(rendered)  # valid after rendering
            self.assertNotIn("${", rendered)

    def test_example_rendered_outputs_exist_and_parse(self):
        examples = sorted(
            (ROOT / "templates" / "examples" / "rendered").glob("*/*.json"))
        self.assertEqual(len(examples), 4)
        for path in examples:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("${", path.read_text(encoding="utf-8"))
            self.assertTrue(data)


if __name__ == "__main__":
    unittest.main()
