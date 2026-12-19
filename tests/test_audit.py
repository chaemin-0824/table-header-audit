import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from audit import audit

ROOT = Path(__file__).resolve().parents[1]


def example(name):
    return json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))


class AuditTests(unittest.TestCase):
    def test_inspection_values_keep_their_year_and_measure(self):
        cache = example("inspection.json")
        for element in cache["pages"][0]["elements"]:
            element["category"] = " " + element["category"].upper()
        report = audit(cache, preview=True)
        self.assertEqual(report["counts"], {"aligned": 1})
        entry, = report["tables"]
        self.assertEqual((entry["page"], entry["element_index"]), (12, 1))
        view = entry["preview"]
        self.assertEqual(view["columns"], [
            ("부재",), ("2022년", "등급"), ("2022년", "지수"),
            ("2025년", "등급"), ("2025년", "지수"),
        ])
        self.assertEqual(view["rows"], [
            ["받침", "B", "0.120", "C", "0.305"],
            ["난간", "A", "0.035", "B", "0.104"],
        ])
        self.assertEqual(view["caption"], "표 2. 부재별 점검 결과")
        self.assertEqual(view["following"], "지수는 소수점 셋째 자리까지 표시했다.")

    def test_failed_pages_mismatches_and_duplicate_columns_stay_visible(self):
        report = audit(example("review.json"), preview=True)
        self.assertEqual(report["failed_pages"], [10])
        self.assertEqual(report["counts"], {"review": 2})
        wrong, repeated = report["tables"]
        self.assertEqual(wrong, {
            "page": 8, "element_index": 0, "status": "review",
            "reason": "body_mismatch", "row": 0, "column": 4,
        })
        self.assertEqual(repeated["reason"], "repeated_columns")
        self.assertEqual(repeated["repeated_columns"], [0, 1])
        self.assertEqual(repeated["preview"]["rows"], [["동측", "1층", "003"]])

    def test_context_stops_at_page_break_or_ambiguous_caption(self):
        caption, table, note = example("inspection.json")["pages"][0]["elements"]
        cache = {"pages": [
            {"page": 3, "elements": [caption]},
            {"page": 4, "elements": [table, caption, table]},
            {"page": 5, "elements": [note]},
        ]}
        report = audit(cache, preview=True)
        self.assertEqual([t["element_index"] for t in report["tables"]], [0, 2])
        for entry in report["tables"]:
            self.assertEqual(entry["preview"]["caption"], "")
            self.assertEqual(entry["preview"]["following"], "")

    def test_missing_html_does_not_hide_the_next_table(self):
        cache = example("inspection.json")
        elements = cache["pages"][0]["elements"]
        elements.insert(0, {"category": "table", "content": {"markdown": "private"}})
        report = audit(cache)
        self.assertEqual(report["counts"], {"review": 1, "aligned": 1})
        self.assertEqual(report["tables"][0]["reason"], "missing_html")
        self.assertEqual(report["tables"][1]["element_index"], 2)

    def test_visual_caption_is_not_assigned_to_the_next_table(self):
        cache = example("inspection.json")
        elements = cache["pages"][0]["elements"]
        elements[0]["content"] = {"text": "그림 3. 균열 위치"}
        elements.insert(0, {})
        for category in ("figure", "chart", "image"):
            with self.subTest(category=category):
                elements[0]["category"] = category
                entry, = audit(cache, preview=True)["tables"]
                self.assertEqual(entry["preview"]["caption"], "")

    def test_invalid_cache_is_not_a_successful_empty_audit(self):
        for cache in [
            {}, {"pages": [{"page": True, "elements": []}]},
            {"pages": [{"page": 1, "elements": []}], "failed_pages": [{"page": 1}]},
            {"pages": [{"page": 1, "elements": [{}]}]},
        ]:
            with self.subTest(cache=cache), self.assertRaises(ValueError):
                audit(cache)

    def test_cli_emits_metadata_by_default(self):
        for name, exit_code in [("inspection.json", 0), ("review.json", 1)]:
            proc = subprocess.run(
                [sys.executable, "audit.py", "examples/" + name],
                cwd=ROOT, capture_output=True, encoding="utf-8",
            )
            self.assertEqual(proc.returncode, exit_code, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), audit(example(name)))
            for word in ["preview", "받침", "동측", "0.305", "0.350", "점검 결과", "소수점"]:
                self.assertNotIn(word, proc.stdout + proc.stderr)

    def test_io_error_does_not_report_the_input_filename(self):
        proc = subprocess.run(
            [sys.executable, "audit.py", "private-report-1789.json"],
            cwd=ROOT, capture_output=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("private-report", proc.stderr)

    def assert_invalid_input(self, payload, *options):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private-file.json"
            path.write_text(payload, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "audit.py", str(path), *options],
                cwd=ROOT, capture_output=True, encoding="utf-8",
            )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        for term in ("Traceback", path.name, folder):
            self.assertNotIn(term, proc.stderr)
        return proc.stderr

    def test_duplicate_pages_field_cannot_erase_a_table(self):
        data = json.dumps(example("inspection.json"))
        error = self.assert_invalid_input(data[:-1] + ', "pages": []}')
        self.assertIn("Duplicate JSON field", error)

    def test_nonfinite_numbers_are_rejected_even_in_unused_json_fields(self):
        for value in ("NaN", "Infinity", "-Infinity", "1e999", "-1e999"):
            with self.subTest(value=value):
                error = self.assert_invalid_input('{"pages": [], "confidence": ' + value + '}')
                self.assertIn("Non-finite numbers", error)

    def test_malformed_input_does_not_reveal_paths_or_context(self):
        data = example("inspection.json")
        data["pages"][0]["elements"][0]["content"]["text"] = "private-caption\ud800"
        for payload in (json.dumps(data), "[" * 5000 + "]" * 5000):
            error = self.assert_invalid_input(payload, "--preview")
            self.assertNotIn("private-caption", error)
