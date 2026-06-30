from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from glkvm_gateway.form import (
    build_form_task,
    load_form_template,
    normalized_patient,
    normalized_sex,
    save_form_template,
    validate_form_template,
)


class FormTaskTests(unittest.TestCase):
    def test_normalized_sex_accepts_common_values(self) -> None:
        self.assertEqual(normalized_sex("1"), "\u7537")
        self.assertEqual(normalized_sex("male"), "\u7537")
        self.assertEqual(normalized_sex("\u7537\u6027"), "\u7537")
        self.assertEqual(normalized_sex("2"), "\u5973")
        self.assertEqual(normalized_sex("female"), "\u5973")
        self.assertEqual(normalized_sex("\u5973\u6027"), "\u5973")

    def test_normalized_patient_uses_aliases_and_birthday_parts(self) -> None:
        patient = normalized_patient(
            {
                "id": "P001",
                "name": "\u674e\u7fd4",
                "gender": "M",
                "patientAge": 31,
                "nian": "1995",
                "yue": "6",
                "ri": "9",
            }
        )
        self.assertEqual(patient["patient_id"], "P001")
        self.assertEqual(patient["patient_name"], "\u674e\u7fd4")
        self.assertEqual(patient["sex"], "\u7537")
        self.assertEqual(patient["age"], "31")
        self.assertEqual(patient["birthday"], "1995-06-09")

    def test_build_form_task_maps_json_fields_and_sex_condition(self) -> None:
        template = {
            "title": "minimal",
                "eventClassList": [
                    {"index": 0, "clickType": 1, "x": 10, "y": 20, "text": "patient_id", "wait_ms": 300},
                    {"index": 1, "clickType": 7, "x": 30, "y": 40, "text": "sex:\u7537"},
                ],
            }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "template.json"
            path.write_text(json.dumps(template, ensure_ascii=False), encoding="utf-8")
            task = build_form_task("P001", {"patient_id": "P001", "sex": "1"}, str(path))

        self.assertEqual(task["eventClassList"][0]["value"], "P001")
        self.assertEqual(task["eventClassList"][0]["wait_ms"], 300)
        self.assertEqual(task["eventClassList"][1]["condition"], {"field": "sex", "equals": "\u7537"})

    def test_validate_form_template_accepts_supported_events(self) -> None:
        result = validate_form_template(
            {
                "eventClassList": [
                    {"index": 0, "clickType": 0, "x": 10, "y": 20},
                    {"index": 1, "clickType": 1, "x": 30, "y": 40, "text": "patient_name", "wait_ms": 200},
                    {"index": 2, "clickType": 7, "x": 50, "y": 60, "text": "sex:\u5973"},
                ]
            },
            screen_width=100,
            screen_height=100,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["event_count"], 3)

    def test_validate_form_template_rejects_bad_wait_ms(self) -> None:
        result = validate_form_template(
            {"eventClassList": [{"index": 0, "clickType": 0, "x": 10, "y": 20, "wait_ms": -1}]},
            screen_width=100,
            screen_height=100,
        )
        self.assertFalse(result["ok"])
        self.assertIn("eventClassList[0].wait_ms must be >= 0", result["errors"])

    def test_validate_form_template_rejects_bad_coordinates(self) -> None:
        result = validate_form_template(
            {"eventClassList": [{"index": 0, "clickType": 1, "x": 101, "y": 20, "text": "patient_name"}]},
            screen_width=100,
            screen_height=100,
        )
        self.assertFalse(result["ok"])
        self.assertIn("eventClassList[0].x out of screen range: 101", result["errors"])

    def test_save_and_load_form_template(self) -> None:
        template = {"eventClassList": [{"index": 0, "clickType": 1, "x": 10, "y": 20, "text": "patient_id"}]}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "template.json"
            save_form_template(path, template)
            self.assertEqual(load_form_template(path), template)


if __name__ == "__main__":
    unittest.main()
