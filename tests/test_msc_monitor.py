from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from glkvm_gateway.msc_monitor import FatImageReader, ImageFile, MscMonitor


class FakeQueue:
    def __init__(self) -> None:
        self.events = []

    def put(self, event) -> None:
        self.events.append(event)


def msc_config(tmp: str):
    root = Path(tmp)
    return SimpleNamespace(
        enabled=True,
        gadget_dir=str(root / "gadget"),
        functions=["mass_storage.0", "mass_storage.1"],
        function="mass_storage.1",
        image_path=str(root / "msc" / "ums_shared.img"),
        image_size_mb=8,
        label="RKREPORT",
        mount_dir=str(root / "mnt"),
        output_dir=str(root / "reports"),
        state_dir=str(root / "state"),
        poll_interval_seconds=1,
        stable_seconds=0,
        quiet_seconds=0,
        init_baseline=True,
        copy_recursive=True,
        ignore_names=["System Volume Information", "$RECYCLE.BIN"],
        detach_before_read=False,
        manage_backing_file=True,
        read_method="fat_image",
        upload_before_reattach=False,
    )


class MscMonitorTests(unittest.TestCase):
    def test_copy_new_files_only_copies_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = msc_config(tmp)
            monitor = MscMonitor(config, FakeQueue(), "test")
            monitor._prepare_dirs()
            monitor._iter_image_pdf_files = lambda: [
                ImageFile(
                    rel="report.pdf",
                    data=b"%PDF-1.4\n",
                    size=9,
                    sha256="a" * 64,
                )
            ]

            copied = monitor._copy_new_files()

            self.assertEqual([path.name for path in copied], ["report.pdf"])
            self.assertTrue((Path(config.output_dir) / "report.pdf").exists())
            self.assertFalse((Path(config.output_dir) / "note.txt").exists())

    def test_image_file_sorting_handles_multiple_pdfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = msc_config(tmp)
            monitor = MscMonitor(config, FakeQueue(), "test")

            class FakeFatReader:
                def __init__(self, image_path: Path) -> None:
                    self.image_path = image_path

                def iter_files(self):
                    return [("b.pdf", b"b"), ("a.pdf", b"a")]

            with patch("glkvm_gateway.msc_monitor.FatImageReader", FakeFatReader):
                self.assertEqual([item.rel for item in monitor._iter_image_pdf_files()], ["a.pdf", "b.pdf"])

    def test_ensure_backing_file_attaches_empty_lun(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = msc_config(tmp)
            monitor = MscMonitor(config, FakeQueue(), "test")
            attr = (
                Path(config.gadget_dir)
                / "functions"
                / config.function
                / "lun.0"
                / "file"
            )
            attr.parent.mkdir(parents=True)
            attr.write_text("", encoding="utf-8")

            monitor._ensure_backing_file()

            self.assertEqual(attr.read_text(encoding="utf-8"), config.image_path)

    def test_ensure_image_creates_fat16_image_without_mkfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = msc_config(tmp)
            queue = FakeQueue()
            monitor = MscMonitor(config, queue, "test")

            with patch("glkvm_gateway.msc_monitor.shutil.which", return_value=None):
                result = monitor._ensure_image_sync(force=False)

            image = Path(config.image_path)
            self.assertTrue(result["ok"])
            self.assertTrue(result["created"])
            self.assertTrue(image.exists())
            self.assertEqual(image.stat().st_size, config.image_size_mb * 1024 * 1024)
            self.assertEqual(FatImageReader(image).iter_files(), [])
            self.assertIn("msc.image_created", [event.type for event in queue.events])

    def test_force_ensure_image_detaches_and_reattaches_backing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = msc_config(tmp)
            calls = []
            queue = FakeQueue()
            monitor = MscMonitor(
                config,
                queue,
                "test",
                before_host_detach=lambda: calls.append("before") or True,
                after_host_reattach=lambda: calls.append("after"),
            )
            monitor._prepare_dirs()
            Path(config.image_path).write_bytes(b"old image")
            attr = (
                Path(config.gadget_dir)
                / "functions"
                / config.function
                / "lun.0"
                / "file"
            )
            attr.parent.mkdir(parents=True)
            attr.write_text(config.image_path, encoding="utf-8")

            with patch("glkvm_gateway.msc_monitor.shutil.which", return_value=None):
                result = monitor._ensure_image_sync(force=True)

            self.assertTrue(result["ok"])
            self.assertTrue(result["created"])
            self.assertEqual(attr.read_text(encoding="utf-8"), config.image_path)
            self.assertEqual(calls, ["before", "after"])
            self.assertEqual(
                [event.type for event in queue.events],
                ["msc.host_detached", "msc.image_created", "msc.host_reattached"],
            )

    def test_detach_before_read_reattaches_lun_before_upload_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = msc_config(tmp)
            config.detach_before_read = True
            queue = FakeQueue()
            calls = []
            monitor = MscMonitor(
                config,
                queue,
                "test",
                before_host_detach=lambda: calls.append("before") or True,
                after_host_reattach=lambda: calls.append("after"),
                after_copy=lambda: calls.append("upload"),
            )
            monitor._prepare_dirs()
            attr = (
                Path(config.gadget_dir)
                / "functions"
                / config.function
                / "lun.0"
                / "file"
            )
            attr.parent.mkdir(parents=True)
            attr.write_text(config.image_path, encoding="utf-8")
            monitor._iter_image_pdf_files = lambda: [
                ImageFile(
                    rel="report.pdf",
                    data=b"%PDF-1.4\n",
                    size=9,
                    sha256="a" * 64,
                )
            ]

            copied = monitor._copy_new_files()

            self.assertEqual([path.name for path in copied], ["report.pdf"])
            self.assertEqual(attr.read_text(encoding="utf-8"), config.image_path)
            self.assertEqual(calls, ["before", "after", "upload"])
            self.assertIn("msc.host_detached", [event.type for event in queue.events])
            self.assertIn("msc.host_reattached", [event.type for event in queue.events])

    def test_detach_before_read_skips_detach_when_no_unseen_pdf_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = msc_config(tmp)
            config.detach_before_read = True
            queue = FakeQueue()
            calls = []
            monitor = MscMonitor(
                config,
                queue,
                "test",
                before_host_detach=lambda: calls.append("before") or True,
                after_host_reattach=lambda: calls.append("after"),
                after_copy=lambda: calls.append("upload"),
            )
            monitor._prepare_dirs()
            image_file = ImageFile(
                rel="report.pdf",
                data=b"%PDF-1.4\n",
                size=9,
                sha256="a" * 64,
            )
            monitor._iter_image_pdf_files = lambda: [image_file]
            monitor.seen_db.write_text(image_file.signature + "\n", encoding="utf-8")

            copied = monitor._copy_new_files()

            self.assertEqual(copied, [])
            self.assertEqual(calls, [])
            self.assertNotIn("msc.host_detached", [event.type for event in queue.events])

    def test_detach_before_read_can_upload_before_reattach(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = msc_config(tmp)
            config.detach_before_read = True
            config.upload_before_reattach = True
            calls = []
            monitor = MscMonitor(
                config,
                FakeQueue(),
                "test",
                before_host_detach=lambda: calls.append("before") or True,
                after_host_reattach=lambda: calls.append("after"),
                after_copy=lambda: calls.append("upload"),
            )
            monitor._prepare_dirs()
            attr = (
                Path(config.gadget_dir)
                / "functions"
                / config.function
                / "lun.0"
                / "file"
            )
            attr.parent.mkdir(parents=True)
            attr.write_text(config.image_path, encoding="utf-8")
            monitor._iter_image_pdf_files = lambda: [
                ImageFile(
                    rel="report.pdf",
                    data=b"%PDF-1.4\n",
                    size=9,
                    sha256="a" * 64,
                )
            ]

            monitor._copy_new_files()

            self.assertEqual(calls, ["before", "upload", "after"])


if __name__ == "__main__":
    unittest.main()
