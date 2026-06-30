from __future__ import annotations

import concurrent.futures
import tempfile
import threading
import time
import unittest
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from glkvm_gateway.config import load_config
from glkvm_gateway.report_upload import ReportUploadWorker, _multipart_body, _response_is_success


class FakeQueue:
    def __init__(self) -> None:
        self.events = []

    def put(self, event) -> None:
        self.events.append(event)


class ReportUploadTests(unittest.IsolatedAsyncioTestCase):
    def test_config_defaults_enable_report_upload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("device:\n  id: test\n", encoding="utf-8")
            if "yaml" not in sys.modules:
                yaml = types.ModuleType("yaml")
                yaml.safe_load = lambda text: {"device": {"id": "test"}}
                sys.modules["yaml"] = yaml

            config = load_config(path)

            self.assertTrue(config.report_pdf.enabled)
            self.assertTrue(config.report_upload.enabled)
            self.assertEqual(config.report_upload.max_attempts, 3)

    def test_multipart_body_uses_expected_field_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "a.pdf"
            xml = Path(tmp) / "ReportInfo.xml"
            pdf.write_bytes(b"%PDF-1.4\n")
            xml.write_text("<ReportInfo />", encoding="utf-8")

            body = _multipart_body(
                "boundary-test",
                (
                    ("Report", pdf, "application/pdf"),
                    ("ReportInfo", xml, "application/xml"),
                ),
            )

            self.assertIn(b'name="Report"; filename="a.pdf"', body)
            self.assertIn(b"name=\"ReportInfo\"; filename=\"ReportInfo.xml\"", body)
            self.assertIn(b"Content-Type: application/pdf", body)
            self.assertIn(b"Content-Type: application/xml", body)

    def test_response_success_parser(self) -> None:
        self.assertEqual(_response_is_success(200, '{"success":true}'), (True, ""))
        ok, error = _response_is_success(200, '{"success":false}')
        self.assertFalse(ok)
        self.assertIn("status=200", error)

    async def test_scan_once_reports_missing_report_info(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            worker = ReportUploadWorker(
                config=SimpleNamespace(
                    enabled=True,
                    endpoint="http://127.0.0.1/upload",
                    report_info_path=str(Path(tmp) / "missing.xml"),
                    state_dir=str(Path(tmp) / "state"),
                    poll_interval_seconds=1,
                    timeout_seconds=1,
                    retry_interval_seconds=1,
                    max_attempts=1,
                    init_baseline=True,
                ),
                report_pdf_config=SimpleNamespace(output_dir=str(Path(tmp) / "reports")),
                queue=FakeQueue(),
                device_id="test",
            )

            result = await worker.scan_once()

            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "ReportInfo.xml missing")

    def test_scan_once_uploads_nested_pdf_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports = root / "reports"
            nested_pdf = reports / "reports" / "nested.pdf"
            top_pdf = reports / "top.pdf"
            report_info = root / "ReportInfo.xml"
            nested_pdf.parent.mkdir(parents=True)
            nested_pdf.write_bytes(b"%PDF-1.4 nested\n")
            top_pdf.write_bytes(b"%PDF-1.4 top\n")
            report_info.write_text("<ReportInfo />", encoding="utf-8")
            worker = ReportUploadWorker(
                config=SimpleNamespace(
                    enabled=True,
                    endpoint="http://127.0.0.1/upload",
                    report_info_path=str(report_info),
                    state_dir=str(root / "state"),
                    poll_interval_seconds=1,
                    timeout_seconds=1,
                    retry_interval_seconds=1,
                    max_attempts=1,
                    init_baseline=False,
                ),
                report_pdf_config=SimpleNamespace(output_dir=str(reports)),
                queue=FakeQueue(),
                device_id="test",
            )
            uploaded = []
            worker._upload = lambda path: uploaded.append(path.relative_to(reports).as_posix()) or (True, "", "ok")

            result = worker.scan_once_sync()

            self.assertTrue(result["ok"])
            self.assertEqual(result["uploaded"], 2)
            self.assertEqual(uploaded, ["reports/nested.pdf", "top.pdf"])
            records = (root / "state" / "uploads.jsonl").read_text(encoding="utf-8")
            self.assertIn('"relative_path":"reports/nested.pdf"', records)

    def test_concurrent_scan_once_uploads_each_pdf_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports = root / "reports"
            pdf = reports / "one.pdf"
            report_info = root / "ReportInfo.xml"
            reports.mkdir(parents=True)
            pdf.write_bytes(b"%PDF-1.4 one\n")
            report_info.write_text("<ReportInfo />", encoding="utf-8")
            queue = FakeQueue()
            worker = ReportUploadWorker(
                config=SimpleNamespace(
                    enabled=True,
                    endpoint="http://127.0.0.1/upload",
                    report_info_path=str(report_info),
                    state_dir=str(root / "state"),
                    poll_interval_seconds=1,
                    timeout_seconds=1,
                    retry_interval_seconds=1,
                    max_attempts=1,
                    init_baseline=False,
                ),
                report_pdf_config=SimpleNamespace(output_dir=str(reports)),
                queue=queue,
                device_id="test",
            )
            start = threading.Barrier(2)
            uploaded = []
            uploaded_lock = threading.Lock()

            def fake_upload(path: Path) -> tuple[bool, str, str]:
                with uploaded_lock:
                    uploaded.append(path.name)
                time.sleep(0.1)
                return True, "", "ok"

            def scan() -> dict[str, object]:
                start.wait(timeout=5)
                return worker.scan_once_sync()

            worker._upload = fake_upload
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(scan), pool.submit(scan)]
                results = [future.result(timeout=5) for future in futures]

            self.assertEqual(uploaded, ["one.pdf"])
            self.assertEqual(sum(int(result["uploaded"]) for result in results), 1)
            self.assertEqual(sum(int(result["skipped"]) for result in results), 1)
            self.assertEqual([event.type for event in queue.events], ["report.uploaded"])
            records = (root / "state" / "uploads.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(records), 1)


if __name__ == "__main__":
    unittest.main()
