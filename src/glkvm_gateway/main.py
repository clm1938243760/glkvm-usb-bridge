from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from pathlib import Path

from aiohttp import web

from .buttons import ButtonDevice, ButtonReader
from .config import AppConfig, load_config
from .display import FramebufferDisplay
from .events import GatewayEvent
from .form import load_form_template, save_form_template, validate_form_template
from .glkvm_client import GlkvmClient
from .hid import HidController
from .msc_monitor import MscMonitor
from .queue import JsonlEventQueue
from .report_upload import ReportUploadWorker
from .scanner import ScannerDevice, ScannerReader
from .workflow import GatewayWorkflow

WAITING_TITLE = "\u7b49\u5f85\u60a3\u8005\u62a5\u5230"
WAITING_DETAIL = "\u8bf7\u626b\u63cf\u60a3\u8005\u6761\u7801"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="GLKVM gateway service")
    parser.add_argument("--config", default="config.yaml")
    return parser.parse_args()


class LocalApi:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.queue = JsonlEventQueue(config.storage.event_log_path)
        self.hid = HidController(config.hid, config.glkvm_api)
        self.glkvm = GlkvmClient(config.screenshot, config.glkvm_api)
        self.display = FramebufferDisplay(config.display)
        self.workflow = GatewayWorkflow(config, self.queue, self.hid, self._workflow_status)
        self.report_upload = ReportUploadWorker(config.report_upload, config.report_pdf, self.queue, config.device.id)
        self.msc_monitor = MscMonitor(
            config.msc,
            self.queue,
            config.device.id,
            defer_reads=self.workflow.is_hid_input_active,
            before_host_detach=self._before_msc_host_detach,
            after_host_reattach=self._after_msc_host_reattach,
            after_copy=self._after_msc_copy,
        )
        self.scanner = ScannerReader(config.scanner)
        self.buttons = ButtonReader(config.buttons)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.scanner_task: asyncio.Task | None = None
        self.button_task: asyncio.Task | None = None
        self.msc_monitor_task: asyncio.Task | None = None
        self.report_upload_task: asyncio.Task | None = None
        self.workflow_tasks: set[asyncio.Task] = set()
        self.display_reset_task: asyncio.Task | None = None
        self.app = web.Application()
        self.app.add_routes(
            [
                web.get("/health", self.health),
                web.get("/status", self.status),
                web.get("/events", self.events),
                web.get("/scanner/devices", self.scanner_devices),
                web.get("/buttons/devices", self.button_devices),
                web.get("/template", self.template_get),
                web.post("/template", self.template_set),
                web.post("/template/validate", self.template_validate),
                web.post("/display/state", self.display_state),
                web.get("/msc/status", self.msc_status),
                web.post("/msc/create", self.msc_create),
                web.post("/msc/scan", self.msc_scan),
                web.get("/reports/status", self.reports_status),
                web.post("/reports/scan", self.reports_scan),
                web.post("/scan", self.scan),
                web.post("/scan/preview", self.scan_preview),
                web.post("/hid/type", self.hid_type),
                web.post("/hid/click", self.hid_click),
                web.get("/snapshot.jpg", self.snapshot),
            ]
        )
        self.runner: web.AppRunner | None = None

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, self.config.local_api.host, self.config.local_api.port)
        await site.start()
        logging.getLogger(__name__).info(
            "local api listening on %s:%s",
            self.config.local_api.host,
            self.config.local_api.port,
        )
        await self.display.start()
        connected_detail = "HID 正常 | U盘监听"
        if self.config.display.show_profile:
            connected_detail = f"Profile: {self.workflow.active_profile_id()}\n{connected_detail}"
        await self._workflow_status(
            "connected",
            "智能体已连接",
            connected_detail,
        )
        self._schedule_display_waiting(self.config.display.startup_seconds)
        self.scanner_task = asyncio.create_task(self.scanner.run(self._scanner_code))
        self.button_task = asyncio.create_task(self.buttons.run(self._button_key))
        self.msc_monitor_task = asyncio.create_task(self.msc_monitor.run())
        self.report_upload_task = asyncio.create_task(self.report_upload.run())

    async def stop(self) -> None:
        self.report_upload.stop()
        self.msc_monitor.stop()
        self.scanner.stop()
        self.buttons.stop()
        if self.scanner_task:
            self.scanner_task.cancel()
            await asyncio.gather(self.scanner_task, return_exceptions=True)
        if self.button_task:
            self.button_task.cancel()
            await asyncio.gather(self.button_task, return_exceptions=True)
        if self.report_upload_task:
            self.report_upload_task.cancel()
            await asyncio.gather(self.report_upload_task, return_exceptions=True)
        if self.msc_monitor_task:
            self.msc_monitor_task.cancel()
            await asyncio.gather(self.msc_monitor_task, return_exceptions=True)
        for task in self.workflow_tasks:
            task.cancel()
        if self.workflow_tasks:
            await asyncio.gather(*self.workflow_tasks, return_exceptions=True)
        if self.display_reset_task:
            self.display_reset_task.cancel()
            await asyncio.gather(self.display_reset_task, return_exceptions=True)
        await self.hid.aclose()
        await self.glkvm.close()
        await self.display.stop()
        if self.runner:
            await self.runner.cleanup()

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "device_id": self.config.device.id,
                "queued_events": self.queue.count(),
                "hid": {
                    **self.hid.status(),
                    "glkvm_api": self.config.glkvm_api.enabled,
                },
                "profile": {
                    "active": self.workflow.active_profile_id(),
                    "configured": [profile.id for profile in self.config.profiles.items],
                },
                "workflow": self.workflow.status(),
                "scanner": self.scanner.status(),
                "buttons": self.buttons.status(),
                "display": self.display.status(),
                "msc": self.msc_monitor.status(),
                "report_upload": self.report_upload.status(),
            }
        )

    async def status(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "device": {
                    "id": self.config.device.id,
                    "location": self.config.device.location,
                "type": self.config.device.type,
            },
            "profile": {
                "active": self.workflow.active_profile_id(),
                "configured": [profile.id for profile in self.config.profiles.items],
            },
            "workflow": self.workflow.status(),
            "queued_events": self.queue.count(),
                "scanner": self.scanner.status(),
                "buttons": self.buttons.status(),
                "display": self.display.status(),
                "msc": self.msc_monitor.status(),
                "report_upload": self.report_upload.status(),
                "events": self.queue.list_recent(6),
            }
        )

    async def scanner_devices(self, request: web.Request) -> web.Response:
        try:
            devices = await asyncio.to_thread(self.scanner.list_candidates)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response({"ok": True, "devices": devices})

    async def button_devices(self, request: web.Request) -> web.Response:
        try:
            devices = await asyncio.to_thread(self.buttons.list_candidates)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response({"ok": True, "devices": devices})

    async def template_get(self, request: web.Request) -> web.Response:
        path = self.config.hid.template_path
        try:
            template = await asyncio.to_thread(load_form_template, path)
        except Exception as exc:
            return web.json_response({"ok": False, "template_path": path, "error": str(exc)}, status=500)
        validation = validate_form_template(
            template,
            screen_width=self.config.hid.screen_width,
            screen_height=self.config.hid.screen_height,
        )
        return web.json_response({"ok": validation["ok"], "template_path": path, "validation": validation, "template": template})

    async def template_validate(self, request: web.Request) -> web.Response:
        payload, error = await self._json_payload(request)
        if error:
            return error
        template = payload.get("template", payload)
        validation = validate_form_template(
            template,
            screen_width=self.config.hid.screen_width,
            screen_height=self.config.hid.screen_height,
        )
        return web.json_response({"ok": validation["ok"], "validation": validation})

    async def template_set(self, request: web.Request) -> web.Response:
        payload, error = await self._json_payload(request)
        if error:
            return error
        template = payload.get("template", payload)
        validation = validate_form_template(
            template,
            screen_width=self.config.hid.screen_width,
            screen_height=self.config.hid.screen_height,
        )
        if not validation["ok"]:
            return web.json_response({"ok": False, "validation": validation}, status=400)
        path = self.config.hid.template_path
        try:
            await asyncio.to_thread(save_form_template, path, template)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response({"ok": True, "template_path": path, "validation": validation})

    async def display_state(self, request: web.Request) -> web.Response:
        payload, error = await self._json_payload(request)
        if error:
            return error
        key = str(payload.get("state", "waiting"))
        title = str(payload.get("title", WAITING_TITLE))
        detail = str(payload.get("detail", WAITING_DETAIL))
        await self._workflow_status(key, title, detail)
        return web.json_response({"ok": True, "display": self.display.status()})

    async def msc_status(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "msc": self.msc_monitor.status()})

    async def msc_create(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            return web.json_response({"ok": False, "error": "json body must be an object"}, status=400)
        force = bool(payload.get("force", False))
        try:
            result = await self.msc_monitor.ensure_image(force=force)
        except Exception as exc:
            logging.getLogger(__name__).exception("manual msc image creation failed")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        result["status"] = self.msc_monitor.status()
        return web.json_response(result)

    async def msc_scan(self, request: web.Request) -> web.Response:
        try:
            result = await self.msc_monitor.scan_once()
        except Exception as exc:
            logging.getLogger(__name__).exception("manual msc scan failed")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response(result)

    async def reports_status(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "report_upload": self.report_upload.status()})

    async def reports_scan(self, request: web.Request) -> web.Response:
        try:
            result = await self.report_upload.scan_once()
        except Exception as exc:
            logging.getLogger(__name__).exception("manual report upload scan failed")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response(result)

    async def _workflow_status(self, key: str, title: str, detail: str) -> None:
        if self.display_reset_task:
            self.display_reset_task.cancel()
            self.display_reset_task = None
        self.queue.put(
            GatewayEvent(
                "display.state_changed",
                {"state": key, "title": title, "detail": detail},
                self.config.device.id,
            )
        )
        await self.display.set_state(key, title, detail)
        if key in {"complete", "error"}:
            self._schedule_display_waiting(self.config.display.result_seconds)

    def _schedule_display_waiting(self, delay: float) -> None:
        if not self.config.display.enabled:
            return
        if self.display_reset_task:
            self.display_reset_task.cancel()
        self.display_reset_task = asyncio.create_task(self._display_waiting_after(delay))

    async def _display_waiting_after(self, delay: float) -> None:
        try:
            await asyncio.sleep(max(0.0, delay))
            await self.display.set_state("waiting", WAITING_TITLE, WAITING_DETAIL)
        except asyncio.CancelledError:
            return

    async def _scanner_code(self, code: str, device: ScannerDevice) -> None:
        logging.getLogger(__name__).info("scanner input code=%s source=%s", code, device.path)
        task = self.workflow.start_scan(code)
        if task is None:
            return
        self.workflow_tasks.add(task)
        task.add_done_callback(self._workflow_done)

    async def _button_key(self, key: str, device: ButtonDevice) -> None:
        logging.getLogger(__name__).info("button input key=%s source=%s", key, device.path)
        self.queue.put(GatewayEvent("button.press", {"key": key, "source": device.to_dict()}, self.config.device.id))
        self.workflow.handle_button(key)

    def _before_msc_host_detach(self) -> bool:
        if self.workflow.is_hid_input_active():
            return False
        self.hid.pause("msc critical section")
        self.queue.put(GatewayEvent("hid.paused", {"reason": "msc critical section"}, self.config.device.id))
        self._set_display_from_thread("usb_processing", "正在处理U盘报告", "正在断开U盘\n请勿拔插")
        return True

    def _after_msc_copy(self) -> None:
        self._set_display_from_thread("usb_processing", "正在上传报告", "正在提交PDF报告\n请勿拔插")
        result = self.report_upload.scan_once_sync()
        uploaded = int(result.get("uploaded", 0) or 0)
        failed = int(result.get("failed", 0) or 0)
        if uploaded:
            self._set_display_from_thread("complete", "报告上传成功", f"已上传 {uploaded} 个PDF")
        elif failed:
            self._set_display_from_thread("error", "报告上传失败", str(result.get("error", "请查看日志"))[:48])

    def _after_msc_host_reattach(self) -> None:
        self.hid.resume()
        self.queue.put(GatewayEvent("hid.resumed", {"reason": "msc critical section"}, self.config.device.id))

    def _set_display_from_thread(self, key: str, title: str, detail: str) -> None:
        if self.loop is None:
            return
        self.loop.call_soon_threadsafe(lambda: asyncio.create_task(self._workflow_status(key, title, detail)))

    def _workflow_done(self, task: asyncio.Task) -> None:
        self.workflow_tasks.discard(task)
        if task.cancelled():
            return
        try:
            task.result()
        except Exception:
            logging.getLogger(__name__).exception("scanner workflow failed")

    async def events(self, request: web.Request) -> web.Response:
        limit = min(int(request.query.get("limit", "20")), 100)
        return web.json_response({"events": self.queue.list_recent(limit)})

    async def scan(self, request: web.Request) -> web.Response:
        payload, error = await self._json_payload(request)
        if error:
            return error
        code = str(payload.get("code", "")).strip()
        if not code:
            return web.json_response({"ok": False, "error": "missing code"}, status=400)
        if bool(payload.get("dry_run", False)):
            return await self._scan_preview_response(code)
        try:
            result = await self.workflow.handle_scan(code)
        except Exception as exc:
            logging.getLogger(__name__).exception("scan failed")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response(result)

    async def scan_preview(self, request: web.Request) -> web.Response:
        payload, error = await self._json_payload(request)
        if error:
            return error
        code = str(payload.get("code", "")).strip()
        if not code:
            return web.json_response({"ok": False, "error": "missing code"}, status=400)
        return await self._scan_preview_response(code)

    async def _scan_preview_response(self, code: str) -> web.Response:
        try:
            result = await self.workflow.preview_scan(code)
        except Exception as exc:
            logging.getLogger(__name__).exception("scan preview failed")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        result["dry_run"] = True
        return web.json_response(result)

    async def hid_type(self, request: web.Request) -> web.Response:
        payload, error = await self._json_payload(request)
        if error:
            return error
        text = str(payload.get("text", ""))
        await self.hid.type_ascii(text)
        return web.json_response({"ok": True, "typed": text})

    async def hid_click(self, request: web.Request) -> web.Response:
        payload, error = await self._json_payload(request)
        if error:
            return error
        x = int(payload.get("x", self.config.hid.screen_width // 2))
        y = int(payload.get("y", self.config.hid.screen_height // 2))
        await self.hid.click(x, y)
        return web.json_response({"ok": True, "x": x, "y": y, "mode": self.config.hid.mouse_mode})

    async def _json_payload(self, request: web.Request) -> tuple[dict, web.Response | None]:
        try:
            payload = await request.json()
        except Exception:
            return {}, web.json_response({"ok": False, "error": "invalid json"}, status=400)
        if not isinstance(payload, dict):
            return {}, web.json_response({"ok": False, "error": "json body must be an object"}, status=400)
        return payload, None

    async def snapshot(self, request: web.Request) -> web.Response:
        try:
            data = await self.glkvm.snapshot()
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.Response(body=data, content_type="image/jpeg")


async def main_async() -> None:
    args = parse_args()
    config = load_config(args.config)
    logging.basicConfig(
        level=getattr(logging, config.logging.level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    api = LocalApi(config)
    await api.start()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass
    try:
        await stop_event.wait()
    finally:
        await api.stop()


def main() -> None:
    asyncio.run(main_async())
