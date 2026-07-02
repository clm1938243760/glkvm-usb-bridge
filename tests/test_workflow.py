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
        self.clicks = []

    async def execute_form(self, task, after_event=None) -> None:
        self.tasks.append(task)
        for event in task.get("eventClassList", []):
            if after_event is not None:
                await after_event(event, task)

    async def click(self, x, y) -> None:
        self.clicks.append((x, y))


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
        workflow=SimpleNamespace(patient_code_min_length=3, selection_timeout_seconds=1),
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
                    post_save_confirm=SimpleNamespace(enabled=False),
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


def dual_profile_config(bodypass_template: str, esophageal_template: str):
    return SimpleNamespace(
        device=SimpleNamespace(id="glkvm-test", type="BodyPass"),
        hid=SimpleNamespace(template_path=bodypass_template),
        workflow=SimpleNamespace(patient_code_min_length=3, selection_timeout_seconds=1),
        profiles=SimpleNamespace(
            enabled=True,
            active="esophageal_motility",
            items=[
                SimpleNamespace(
                    id="bodypass",
                    display_name="BodyPass",
                    device_type_aliases=["BodyPass", "人体成分检查"],
                    template_path=bodypass_template,
                    enabled=True,
                    post_save_confirm=SimpleNamespace(enabled=False),
                ),
                SimpleNamespace(
                    id="esophageal_motility",
                    display_name="食道动力",
                    device_type_aliases=["食道动力"],
                    template_path=esophageal_template,
                    enabled=True,
                    post_save_confirm=SimpleNamespace(enabled=False),
                ),
            ],
        ),
        patient_api=SimpleNamespace(
            enabled=True,
            endpoint="",
            timeout_seconds=1,
            user_agent="test",
            raw_dir=tempfile.gettempdir(),
        ),
        buttons=SimpleNamespace(next_key="KEY_UP", confirm_key="KEY_DOWN"),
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
        self.esophageal_template_path = Path(self.tmp.name) / "esophageal.json"
        self.esophageal_template_path.write_text(
            json.dumps(
                {
                    "eventClassList": [
                        {"index": 0, "clickType": 0, "x": 40, "y": 63, "text": "new_patient"},
                        {"index": 1, "clickType": 1, "x": 703, "y": 354, "text": "xing"},
                        {"index": 2, "clickType": 1, "x": 702, "y": 418, "text": "ming"},
                        {"index": 3, "clickType": 1, "x": 702, "y": 446, "text": "patient_id"},
                        {"index": 4, "clickType": 1, "x": 703, "y": 473, "text": "age"},
                        {"index": 5, "clickType": 0, "x": 702, "y": 506, "text": "sex_dropdown"},
                        {"index": 6, "clickType": 7, "x": 702, "y": 524, "text": "sex:男"},
                        {"index": 7, "clickType": 7, "x": 702, "y": 536, "text": "sex:女"},
                        {"index": 8, "clickType": 0, "x": 616, "y": 555, "text": "confirm_patient"},
                        {"index": 9, "clickType": 0, "x": 1880, "y": 214, "text": "start_first", "wait_ms": 700},
                        {"index": 10, "clickType": 0, "x": 1880, "y": 214, "text": "start_second", "wait_ms": 700},
                        {"index": 11, "clickType": 0, "x": 1880, "y": 289, "text": "end"},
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

    async def test_esophageal_motility_matches_project_and_uses_split_name_fields(self) -> None:
        workflow = GatewayWorkflow(
            dual_profile_config(str(self.template_path), str(self.esophageal_template_path)),
            FakeQueue(),
            FakeHid(),
            patient_api=FakePatientApi(
                [
                    {
                        "exam_item": "食道动力",
                        "patient_id": "P2606090006",
                        "patient_name": "李倩",
                        "xing": "李",
                        "ming": "倩",
                        "sex": "女",
                        "age": 18,
                    }
                ]
            ),
        )

        result = await workflow.preview_scan("P2606090006")

        self.assertTrue(result["ok"])
        self.assertFalse(result["needs_selection"])
        self.assertEqual(result["selected_record"]["exam_item"], "食道动力")
        self.assertEqual(result["task"]["profile"]["id"], "esophageal_motility")
        self.assertEqual(result["task"]["eventClassList"][1]["value"], "李")
        self.assertEqual(result["task"]["eventClassList"][2]["value"], "倩")
        self.assertEqual(result["task"]["eventClassList"][3]["value"], "P2606090006")
        self.assertEqual(result["task"]["eventClassList"][4]["value"], "18")
        self.assertEqual(result["task"]["eventClassList"][6]["condition"], {"field": "sex", "equals": "男"})
        self.assertEqual(result["task"]["eventClassList"][7]["condition"], {"field": "sex", "equals": "女"})

    async def test_multiple_configured_projects_require_button_selection(self) -> None:
        queue = FakeQueue()
        hid = FakeHid()
        workflow = GatewayWorkflow(
            dual_profile_config(str(self.template_path), str(self.esophageal_template_path)),
            queue,
            hid,
            patient_api=FakePatientApi(
                [
                    {"exam_item": "人体成分检查", "patient_id": "P001", "patient_name": "A", "report_no": "1"},
                    {"exam_item": "食道动力", "patient_id": "P001", "patient_name": "A", "report_no": "2"},
                ]
            ),
        )

        task = workflow.start_scan("P001")
        await asyncio.sleep(0.05)

        self.assertTrue(workflow.status()["awaiting_selection"])
        self.assertEqual(workflow.status()["selection_count"], 2)
        self.assertTrue(workflow.handle_button("KEY_UP"))
        self.assertEqual(workflow.status()["selection_selected"], 2)
        self.assertTrue(workflow.handle_button("KEY_DOWN"))
        result = await task

        self.assertTrue(result["ok"])
        self.assertEqual(result["selected_project"]["profile_id"], "esophageal_motility")

    async def test_esophageal_motility_waits_after_start_second_until_key_down(self) -> None:
        config = dual_profile_config(str(self.template_path), str(self.esophageal_template_path))
        config.profiles.items[1].post_save_confirm = SimpleNamespace(
            enabled=True,
            after_event_index=10,
            after_event_text="start_second",
            click_x=0,
            click_y=0,
            click_wait_ms=0,
            wait_key="KEY_DOWN",
            display_state="profile_wait",
            display_title="等待检查完成",
            display_detail="检查完成后请按下右键",
        )
        workflow = GatewayWorkflow(
            config,
            FakeQueue(),
            FakeHid(),
            patient_api=FakePatientApi(
                [
                    {
                        "exam_item": "食道动力",
                        "patient_id": "P001",
                        "patient_name": "李倩",
                        "xing": "李",
                        "ming": "倩",
                        "sex": "女",
                        "age": 18,
                    }
                ]
            ),
        )

        task = workflow.start_scan("P001")
        await asyncio.sleep(0.05)

        self.assertTrue(workflow.status()["awaiting_profile_wait"])
        self.assertEqual(workflow.status()["profile_wait_key"], "KEY_DOWN")
        self.assertEqual(workflow.status()["state"]["detail"], "检查完成后请按下右键")
        self.assertFalse(task.done())
        self.assertTrue(workflow.handle_button("KEY_DOWN"))
        result = await asyncio.wait_for(task, timeout=1)

        self.assertTrue(result["ok"])
        self.assertEqual(result["selected_project"]["profile_id"], "esophageal_motility")

    async def test_multiple_matching_projects_uses_buttons_for_selection(self) -> None:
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
        await asyncio.sleep(0.01)
        self.assertTrue(workflow.status()["awaiting_selection"])
        self.assertTrue(workflow.handle_button("KEY_UP"))
        self.assertEqual(workflow.status()["selection_selected"], 2)
        self.assertTrue(workflow.handle_button("KEY_DOWN"))
        result = await task

        self.assertTrue(result["ok"])
        self.assertEqual(result["selected_project"]["number"], 2)
        self.assertEqual(len(hid.tasks), 1)

    async def test_new_patient_scan_cancels_project_selection(self) -> None:
        queue = FakeQueue()
        hid = FakeHid()
        api = FakePatientApi(
            [
                {"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "A", "report_no": "1"},
                {"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "A", "report_no": "2"},
            ]
        )
        workflow = GatewayWorkflow(app_config(str(self.template_path)), queue, hid, patient_api=api)

        first = workflow.start_scan("P001")
        await asyncio.sleep(0.05)
        self.assertTrue(workflow.status()["awaiting_selection"])
        second = workflow.start_scan("P002")
        await asyncio.sleep(0.05)

        self.assertTrue(first.cancelled() or first.done())
        self.assertIsNotNone(second)
        self.assertEqual(api.scans[-1], "P002")
        if second:
            second.cancel()
            await asyncio.gather(second, return_exceptions=True)

    async def test_profile_post_save_confirm_is_added_to_task(self) -> None:
        config = app_config(str(self.template_path))
        config.profiles.items[0].post_save_confirm = SimpleNamespace(
            enabled=True,
            after_event_index=6,
            after_event_text="save",
            click_x=1300,
            click_y=263,
            click_wait_ms=700,
            wait_key="KEY_DOWN",
            display_state="profile_wait",
            display_title="等待数据传输",
            display_detail="数据传输完成后请按下右键",
        )
        workflow = GatewayWorkflow(
            config,
            FakeQueue(),
            FakeHid(),
            patient_api=FakePatientApi(
                [{"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "A"}]
            ),
        )

        result = await workflow.preview_scan("P001")

        confirm = result["task"]["profile"]["post_save_confirm"]
        self.assertEqual(confirm["click_x"], 1300)
        self.assertEqual(confirm["click_y"], 263)
        self.assertEqual(confirm["wait_key"], "KEY_DOWN")
        self.assertEqual(confirm["display_detail"], "数据传输完成后请按下右键")

    async def test_profile_post_save_confirm_waits_until_key_down(self) -> None:
        self.template_path.write_text(
            json.dumps(
                {
                    "eventClassList": [
                        {"index": 6, "clickType": 0, "x": 742, "y": 570, "text": "save", "wait_ms": 1},
                        {"index": 7, "clickType": 0, "x": 1039, "y": 257, "text": "next", "wait_ms": 1},
                    ]
                }
            ),
            encoding="utf-8",
        )
        config = app_config(str(self.template_path))
        config.profiles.items[0].post_save_confirm = SimpleNamespace(
            enabled=True,
            after_event_index=6,
            after_event_text="save",
            click_x=1300,
            click_y=263,
            click_wait_ms=1,
            wait_key="KEY_DOWN",
            display_state="profile_wait",
            display_title="等待数据传输",
            display_detail="数据传输完成后请按下右键",
        )
        hid = FakeHid()
        workflow = GatewayWorkflow(
            config,
            FakeQueue(),
            hid,
            patient_api=FakePatientApi(
                [{"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "A"}]
            ),
        )

        task = workflow.start_scan("P001")
        await asyncio.sleep(0.05)

        self.assertTrue(workflow.status()["awaiting_profile_wait"])
        self.assertEqual(workflow.status()["profile_wait_key"], "KEY_DOWN")
        self.assertEqual(hid.clicks, [(1300, 263)])
        self.assertTrue(workflow.handle_button("KEY_UP"))
        await asyncio.sleep(0.02)
        self.assertTrue(workflow.status()["awaiting_profile_wait"])
        self.assertFalse(task.done())
        self.assertTrue(workflow.handle_button("KEY_DOWN"))
        result = await asyncio.wait_for(task, timeout=1)

        self.assertTrue(result["ok"])
        self.assertFalse(workflow.status()["awaiting_profile_wait"])

    async def test_new_patient_scan_cancels_profile_wait(self) -> None:
        self.template_path.write_text(
            json.dumps(
                {
                    "eventClassList": [
                        {"index": 6, "clickType": 0, "x": 742, "y": 570, "text": "save", "wait_ms": 1},
                    ]
                }
            ),
            encoding="utf-8",
        )
        config = app_config(str(self.template_path))
        config.profiles.items[0].post_save_confirm = SimpleNamespace(
            enabled=True,
            after_event_index=6,
            after_event_text="save",
            click_x=1300,
            click_y=263,
            click_wait_ms=1,
            wait_key="KEY_DOWN",
            display_state="profile_wait",
            display_title="等待数据传输",
            display_detail="数据传输完成后请按下右键",
        )
        api = FakePatientApi(
            [{"exam_item": "BodyPass", "patient_id": "P001", "patient_name": "A"}]
        )
        workflow = GatewayWorkflow(config, FakeQueue(), FakeHid(), patient_api=api)

        first = workflow.start_scan("P001")
        await asyncio.sleep(0.05)
        self.assertTrue(workflow.status()["awaiting_profile_wait"])
        second = workflow.start_scan("P002")
        await asyncio.sleep(0.05)

        self.assertTrue(first.cancelled() or first.done())
        self.assertIsNotNone(second)
        self.assertEqual(api.scans[-1], "P002")
        if second:
            second.cancel()
            await asyncio.gather(second, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
