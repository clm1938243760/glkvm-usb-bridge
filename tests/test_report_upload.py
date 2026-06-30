from __future__ import annotations

import tempfile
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


if __name__ == "__main__":
    unittest.main()
