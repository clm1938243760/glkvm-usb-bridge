from __future__ import annotations

import json
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from glkvm_gateway.workflow import GatewayWorkflow


class FakeQueue:
    def __init__(self) -> None:
        self.events = []

    def put(self, event) -> None:
        self.events.append(event)


class FakeHid:
    def __init__(self) -> None:
        self.tasks = []

    async def execute_form(self, task) -> None:
        self.tasks.append(task)


class FakePatientApi:
    def __init__(self, records) -> None:
        self.records = records
        self.scans = []

    async def query_records(self, scan: str):
        self.scans.append(scan)
        return self.records


def app_config(template_path: str, aliases=None):
    if aliases is None:
        aliases = ["BodyPass", "人体成分检查"]
    return SimpleNamespace(
        device=SimpleNamespace(id="glkvm-test", type="BodyPass"),
        hid=SimpleNamespace(template_path=template_path),
        workflow=SimpleNamespace(patient_code_min_length=1, selection_timeout_seconds=1),
        profiles=SimpleNamespace(
            enabled=True,
            active="bodypass",
            items=[
                SimpleNamespace(
                    id="bodypass",
                    display_name="BodyPass",
                    device_type_aliases=aliases,
                    template_path=template_path,
                    enabled=True,
                )
            ],
        ),
        patient_api=SimpleNamespace(
            enabled=True,
            endpoint="",
            timeout_seconds=1,
            user_agent="test",
            raw_dir=tempfile.gettempdir(),
        ),
    )


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.template_path = Path(self.tmp.name) / "template.json"
        self.template_path.write_text(
            json.dumps(
                {
                    "eventClassList": [
                        {"index": 0, "clickType": 1, "x": 10, "y": 20, "text": "patient_id"},
                        {"index": 1, "clickType": 1, "x": 30, "y": 40, "text": "patient_name"},
                    ]
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def test_preview_scan_builds_task_without_hid_or_events(self) -> None:
        queue = FakeQueue()
        hid = FakeHid()
        workflow = GatewayWorkflow(
            app_config(str(self.template_path)),
            queue,
            hid,
            patient_api=FakePatientApi(
                [{"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "\u674e\u7fd4"}]
            ),
        )

        result = await workflow.preview_scan(" p001 ")

        self.assertTrue(result["ok"])
        self.assertEqual(result["code"], "P001")
        self.assertEqual(result["patient"]["patient_name"], "\u674e\u7fd4")
        self.assertEqual(result["task"]["eventClassList"][0]["value"], "P001")
        self.assertEqual(hid.tasks, [])
        self.assertEqual(queue.events, [])

    async def test_handle_scan_executes_hid_task(self) -> None:
        queue = FakeQueue()
        hid = FakeHid()
        workflow = GatewayWorkflow(
            app_config(str(self.template_path)),
            queue,
            hid,
            patient_api=FakePatientApi(
                [{"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "\u674e\u7fd4"}]
            ),
        )

        result = await workflow.handle_scan("P001")

        self.assertTrue(result["ok"])
        self.assertEqual(len(hid.tasks), 1)
        self.assertGreaterEqual(len(queue.events), 4)

    async def test_bodypass_matches_human_body_composition_project_by_default(self) -> None:
        queue = FakeQueue()
        hid = FakeHid()
        workflow = GatewayWorkflow(
            app_config(str(self.template_path), aliases=["BodyPass", "??????"]),
            queue,
            hid,
            patient_api=FakePatientApi(
                [{"exam_item": "人体成分检查", "patient_id": "P001", "patient_name": "A"}]
            ),
        )

        result = await workflow.preview_scan("P001")

        self.assertTrue(result["ok"])
        self.assertEqual(result["choice_list"][0]["exam_item"], "人体成分检查")
        self.assertEqual(result["task"]["exam_item"], "人体成分检查")
        json.dumps(result, ensure_ascii=False)

    async def test_multiple_matching_projects_waits_for_scanner_selection(self) -> None:
        queue = FakeQueue()
        hid = FakeHid()
        workflow = GatewayWorkflow(
            app_config(str(self.template_path)),
            queue,
            hid,
            patient_api=FakePatientApi(
                [
                    {"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "A", "report_no": "1"},
                    {"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "A", "report_no": "2"},
                ]
            ),
        )

        task = workflow.start_scan("P001")
        await asyncio.sleep(0.05)
        self.assertTrue(workflow.status()["awaiting_selection"])
        self.assertIsNone(workflow.start_scan("2"))
        result = await task

        self.assertTrue(result["ok"])
        self.assertEqual(result["selected_project"]["number"], 2)
        self.assertEqual(len(hid.tasks), 1)


if __name__ == "__main__":
    unittest.main()
