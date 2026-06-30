from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import logging
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .config import ReportPdfConfig, ReportUploadConfig
from .events import GatewayEvent
from .queue import JsonlEventQueue

LOGGER = logging.getLogger(__name__)


class ReportUploadWorker:
    def __init__(
        self,
        config: ReportUploadConfig,
        report_pdf_config: ReportPdfConfig,
        queue: JsonlEventQueue,
        device_id: str,
    ) -> None:
        self.config = config
        self.report_pdf_config = report_pdf_config
        self.queue = queue
        self.device_id = device_id
        self.watch_dir = Path(report_pdf_config.output_dir)
        self.state_dir = Path(config.state_dir)
        self.records_file = self.state_dir / "uploads.jsonl"
        self._stop = asyncio.Event()
        self._scan_lock = threading.Lock()

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "endpoint": self.config.endpoint,
            "watch_dir": str(self.watch_dir),
            "report_info_path": self.config.report_info_path,
            "state_dir": str(self.state_dir),
            "pdf_count": len(self._pdf_files()),
            "records_file": str(self.records_file),
            "records_count": self._records_count(),
        }

    async def run(self) -> None:
        if not self.config.enabled:
            LOGGER.info("report upload disabled")
            return
        if not self.config.endpoint:
            LOGGER.warning("report upload endpoint is empty")
            return

        self._prepare_dirs()
        LOGGER.info("report upload worker watching: %s", self.watch_dir)

        await asyncio.to_thread(self._init_baseline_if_needed)
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self.scan_once_sync)
            except (asyncio.CancelledError, concurrent.futures.CancelledError):
                return
            except Exception:
                LOGGER.exception("report upload scan failed")
            await asyncio.sleep(self.config.poll_interval_seconds)

    async def scan_once(self) -> dict[str, object]:
        return await asyncio.to_thread(self.scan_once_sync)

    def scan_once_sync(self) -> dict[str, object]:
        if not self.config.enabled:
            return {"ok": False, "error": "report upload disabled"}
        if not self.config.endpoint:
            return {"ok": False, "error": "report upload endpoint is empty"}
        self._prepare_dirs()
        with self._scan_lock:
            return self._scan_once()

    def _prepare_dirs(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.records_file.touch(exist_ok=True)
        self.watch_dir.mkdir(parents=True, exist_ok=True)

    def _init_baseline_if_needed(self) -> None:
        if not self.config.init_baseline:
            return
        if self.records_file.stat().st_size > 0:
            return
        files = self._pdf_files()
        if not files:
            return
        LOGGER.info("report upload baseline existing pdf count=%d", len(files))
        for path in files:
            try:
                info = self._file_info(path)
                self._append_record(info, "baseline", 0, "", "")
            except Exception:
                LOGGER.exception("report upload baseline failed: %s", path)

    def _scan_once(self) -> dict[str, object]:
        report_info = Path(self.config.report_info_path)
        if not report_info.exists():
            LOGGER.warning("report upload ReportInfo.xml missing: %s", self.config.report_info_path)
            return {"ok": False, "error": "ReportInfo.xml missing", "report_info_path": str(report_info)}

        records = self._load_records()
        uploaded = 0
        failed = 0
        skipped = 0
        now = time.time()

        for path in self._pdf_files():
            info = self._file_info(path)
            signature = str(info["signature"])
            record = records.get(signature)
            status = str(record.get("status", "")) if record else ""
            if status in ("uploaded", "baseline"):
                skipped += 1
                continue

            attempts = int(record.get("attempts", 0)) if record else 0
            last_attempt_at = float(record.get("attempt_at", 0) or 0) if record else 0.0
            if attempts >= self.config.max_attempts:
                skipped += 1
                continue
            if attempts and now - last_attempt_at < self.config.retry_interval_seconds:
                skipped += 1
                continue

            ok, error, response_text = self._upload(path)
            attempts += 1
            upload_status = "uploaded" if ok else "failed"
            self._append_record(info, upload_status, attempts, error, response_text)
            records[signature] = {
                "status": upload_status,
                "attempts": attempts,
                "attempt_at": time.time(),
            }
            self.queue.put(
                GatewayEvent(
                    type="report.uploaded" if ok else "report.upload_failed",
                    device_id=self.device_id,
                    payload={
                        "path": str(path),
                        "signature": signature,
                        "attempts": attempts,
                        "error": error,
                    },
                )
            )
            if ok:
                uploaded += 1
            else:
                failed += 1

        return {
            "ok": failed == 0,
            "uploaded": uploaded,
            "failed": failed,
            "skipped": skipped,
            "watch_dir": str(self.watch_dir),
            "records_file": str(self.records_file),
        }

    def _upload(self, pdf_path: Path) -> tuple[bool, str, str]:
        boundary = "----glkvm-gateway-%s" % uuid.uuid4().hex
        report_info = Path(self.config.report_info_path)
        body = _multipart_body(
            boundary,
            (
                ("Report", pdf_path, "application/pdf"),
                ("ReportInfo", report_info, "application/xml"),
            ),
        )
        request = urllib.request.Request(
            self.config.endpoint,
            data=body,
            headers={
                "Content-Type": "multipart/form-data; boundary=%s" % boundary,
                "Content-Length": str(len(body)),
                "User-Agent": "GLKVM-Gateway",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                status = int(getattr(response, "status", response.getcode()))
                text = response.read().decode("utf-8", errors="replace")
            if 200 <= status < 300:
                ok, error = _response_is_success(status, text)
                if ok:
                    LOGGER.info("report upload submitted path=%s status=%s response=%s", pdf_path, status, text[:500])
                    return True, "", text
                LOGGER.error("report upload rejected path=%s %s", pdf_path, error)
                return False, error, text
            error = "status=%s response=%s" % (status, text[:500])
            LOGGER.error("report upload failed path=%s %s", pdf_path, error)
            return False, error, text
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            error = "status=%s response=%s" % (exc.code, detail[:500])
            LOGGER.error("report upload http error path=%s %s", pdf_path, error)
            return False, error, detail
        except Exception as exc:
            error = str(exc)
            LOGGER.exception("report upload exception path=%s", pdf_path)
            return False, error, ""

    def _pdf_files(self) -> list[Path]:
        if not self.watch_dir.exists():
            return []
        return sorted(path for path in self.watch_dir.rglob("*.pdf") if path.is_file())

    def _file_info(self, path: Path) -> dict[str, object]:
        stat = path.stat()
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        sha256 = digest.hexdigest()
        try:
            relative_path = path.relative_to(self.watch_dir).as_posix()
        except ValueError:
            relative_path = path.name
        signature = "%s|%s|%s" % (relative_path, stat.st_size, sha256)
        return {
            "path": str(path),
            "name": path.name,
            "relative_path": relative_path,
            "size": stat.st_size,
            "sha256": sha256,
            "signature": signature,
        }

    def _load_records(self) -> dict[str, dict[str, object]]:
        records: dict[str, dict[str, object]] = {}
        try:
            lines = self.records_file.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return records
        for line in lines:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            signature = str(item.get("signature", "")).strip()
            if signature:
                records[signature] = item
        return records

    def _append_record(
        self,
        info: dict[str, object],
        status: str,
        attempts: int,
        error: str,
        response_text: str,
    ) -> None:
        record = dict(info)
        record.update(
            {
                "status": status,
                "attempts": attempts,
                "error": error[:500],
                "response": response_text[:1000],
                "attempt_at": time.time(),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
        )
        with self.records_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def _records_count(self) -> int:
        try:
            with self.records_file.open("r", encoding="utf-8", errors="replace") as handle:
                return sum(1 for _ in handle)
        except FileNotFoundError:
            return 0


def _multipart_body(boundary: str, files: Iterable[tuple[str, Path, str]]) -> bytes:
    chunks = []
    boundary_bytes = boundary.encode("ascii")
    for field_name, path, content_type in files:
        chunks.extend(
            [
                b"--" + boundary_bytes + b"\r\n",
                (
                    'Content-Disposition: form-data; name="%s"; filename="%s"\r\n'
                    % (field_name, path.name)
                ).encode("utf-8"),
                ("Content-Type: %s\r\n\r\n" % content_type).encode("ascii"),
                path.read_bytes(),
                b"\r\n",
            ]
        )
    chunks.append(b"--" + boundary_bytes + b"--\r\n")
    return b"".join(chunks)


def _response_is_success(status: int, text: str) -> tuple[bool, str]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return True, ""

    if not isinstance(payload, dict):
        return True, ""

    success = payload.get("success")
    code = str(payload.get("code", "")).upper()
    if success is False or code in ("FAIL", "FAILED", "ERROR"):
        return False, "status=%s response=%s" % (status, text[:500])

    if code and code != "SUCCESS":
        return False, "status=%s response=%s" % (status, text[:500])

    data = payload.get("data")
    if isinstance(data, dict) and "code" in data:
        data_code = str(data.get("code", "")).upper()
        if data_code in ("100", "SUCCESS"):
            return True, ""
        if data_code in ("201", "202", "203", "204", "205", "FAIL", "FAILED", "ERROR"):
            return False, "status=%s response=%s" % (status, text[:500])

    if success is True or code == "SUCCESS":
        return True, ""

    return True, ""
