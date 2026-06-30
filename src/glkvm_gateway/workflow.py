from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from .config import AppConfig
from .events import GatewayEvent
from .form import build_form_task
from .queue import JsonlEventQueue

if TYPE_CHECKING:
    from .hid import HidController

LOGGER = logging.getLogger(__name__)

STATUS_QUERYING_TITLE = "正在查询"
STATUS_QUERYING_DETAIL = "正在获取患者信息"
STATUS_NOT_FOUND_TITLE = "未找到患者申请单"
STATUS_NOT_FOUND_DETAIL = "请核对条码后重试"
STATUS_PROJECT_MISMATCH_TITLE = "未找到匹配项目"
STATUS_PROJECT_MISMATCH_DETAIL = "申请单项目与当前配置不匹配"
STATUS_SELECT_TITLE = "选择检查项目"
STATUS_SELECT_HINT = "扫码 1/2/3 选择"
STATUS_PROCESSING_TITLE = "正在自动录入"
STATUS_COMPLETE_TITLE = "录入完成"
STATUS_COMPLETE_DETAIL = "患者信息已处理"
STATUS_FAILED_TITLE = "录入失败"
STATUS_FAILED_DETAIL = "请检查设备连接"
STATUS_WAITING_TITLE = "等待患者报到"
STATUS_WAITING_DETAIL = "请扫描患者条码"

EXAM_ITEM_KEYS = ("exam_item", "exam_item_name", "examItemName", "examItem")
DEFAULT_PROFILE_ALIASES = {
    "bodypass": (
        "\u4eba\u4f53\u6210\u5206\u68c0\u67e5",
        "\u4eba\u4f53\u6210\u4efd\u68c0\u67e5",
        "\u4eba\u4f53\u6210\u5206",
    )
}


@dataclass(frozen=True)
class ProjectChoice:
    index: int
    record: dict[str, Any]
    profile: Any
    exam_item: str

    def to_public(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "number": self.index + 1,
            "profile_id": str(getattr(self.profile, "id", "")),
            "profile_name": str(getattr(self.profile, "display_name", "")),
            "exam_item": self.exam_item,
            "patient": _record_item(self.record),
            "template_path": str(getattr(self.profile, "template_path", "")),
        }


class GatewayWorkflow:
    def __init__(
        self,
        config: AppConfig,
        queue: JsonlEventQueue,
        hid: "HidController",
        status_callback: Callable[[str, str, str], Awaitable[None]] | None = None,
        patient_api: Any | None = None,
    ) -> None:
        self.config = config
        self.queue = queue
        self.hid = hid
        if patient_api is None:
            from .patient_api import PatientApiClient

            patient_api = PatientApiClient(config.patient_api)
        self.patient_api = patient_api
        self.status_callback = status_callback
        self._active_task: asyncio.Task | None = None
        self._hid_input_active = False
        self._selection_event: asyncio.Event | None = None
        self._selection_choices: list[ProjectChoice] = []
        self._selection_scan = ""
        self._selected_index: int | None = None
        self._state: dict[str, Any] = {
            "key": "waiting",
            "title": STATUS_WAITING_TITLE,
            "detail": STATUS_WAITING_DETAIL,
            "scan": "",
            "choices": [],
        }

    def start_scan(self, code: str) -> asyncio.Task | None:
        scan = _normalize_scan(code)
        if self._consume_selection_scan(scan):
            return None
        if self._hid_input_active:
            LOGGER.info("ignore scan during hid input code=%s", scan)
            self.queue.put(GatewayEvent("barcode.ignored", {"code": scan, "reason": "hid_input_active"}, self.config.device.id))
            return None
        if self._active_task and not self._active_task.done():
            self._active_task.cancel()
        self._active_task = asyncio.create_task(self.handle_scan(scan))
        return self._active_task

    def status(self) -> dict[str, Any]:
        return {
            "hid_input_active": self._hid_input_active,
            "awaiting_selection": self._awaiting_selection(),
            "selection_scan": self._selection_scan or None,
            "selection_count": len(self._selection_choices),
            "state": dict(self._state),
            "active_profile": self.active_profile_id(),
        }

    def active_profile_id(self) -> str:
        profiles = self._profiles()
        active = str(getattr(getattr(self.config, "profiles", None), "active", "") or "")
        if active and any(str(getattr(profile, "id", "")) == active for profile in profiles):
            return active
        return str(getattr(profiles[0], "id", "default")) if profiles else "default"

    async def preview_scan(self, code: str) -> dict[str, Any]:
        prepared = await self._prepare_scan(code, update_status=False, emit_events=False)
        return _public_scan_result(prepared)

    async def handle_scan(self, code: str) -> dict[str, Any]:
        scan = _normalize_scan(code)
        if self._consume_selection_scan(scan):
            return {"ok": True, "selection_submitted": True, "code": scan}
        if len(scan) < self._patient_code_min_length():
            await self._status("waiting", STATUS_WAITING_TITLE, STATUS_WAITING_DETAIL)
            return {"ok": False, "error": "invalid scan code", "code": scan}

        try:
            prepared = await self._prepare_scan(scan, update_status=True, emit_events=True)
            if not prepared.get("ok"):
                return prepared

            choices = prepared["choices"]
            if prepared.get("needs_selection"):
                selected_index = await self._wait_for_project_selection(scan, choices)
                if selected_index is None:
                    await self._status("error", STATUS_FAILED_TITLE, "项目选择超时，请重新扫码")
                    return {"ok": False, "error": "project selection timeout", "code": scan, "choices": prepared["choice_list"]}
                choice = choices[selected_index]
            else:
                choice = choices[0]

            task = self._build_task(scan, choice)
            patient = task.get("patient", {})
            detail = _processing_detail(patient, choice)
            await self._status("processing", STATUS_PROCESSING_TITLE, detail)
            self.queue.put(GatewayEvent("patient.project_selected", {"code": scan, "choice": choice.to_public()}, self.config.device.id))
            self.queue.put(GatewayEvent("hid.form_task", {"code": scan, "task": task}, self.config.device.id))

            self._hid_input_active = True
            try:
                await self.hid.execute_form(task)
            finally:
                self._hid_input_active = False

            self.queue.put(GatewayEvent("hid.form_done", {"code": scan, "patient": patient}, self.config.device.id))
            await self._status("complete", STATUS_COMPLETE_TITLE, STATUS_COMPLETE_DETAIL)
            return {
                "ok": True,
                "code": scan,
                "patient": patient,
                "selected_project": choice.to_public(),
            }
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._status("error", STATUS_FAILED_TITLE, STATUS_FAILED_DETAIL)
            raise

    def is_hid_input_active(self) -> bool:
        return self._hid_input_active

    async def _prepare_scan(self, code: str, *, update_status: bool, emit_events: bool) -> dict[str, Any]:
        scan = _normalize_scan(code)
        if len(scan) < self._patient_code_min_length():
            return {"ok": False, "error": "invalid scan code", "code": scan}

        if update_status:
            await self._status("querying", STATUS_QUERYING_TITLE, f"{STATUS_QUERYING_DETAIL}\n{scan}")
        if emit_events:
            self.queue.put(GatewayEvent("barcode.scan", {"code": scan}, self.config.device.id))

        records = await self.patient_api.query_records(scan)
        grouped_records = _group_records_by_exam_item(records)
        if not grouped_records:
            if emit_events:
                self.queue.put(GatewayEvent("patient.query_failed", {"code": scan}, self.config.device.id))
            if update_status:
                await self._status("error", STATUS_NOT_FOUND_TITLE, STATUS_NOT_FOUND_DETAIL)
            return {"ok": False, "error": "patient not found", "code": scan, "record_count": 0}

        choices = self._matching_choices(grouped_records)
        choice_list = [choice.to_public() for choice in choices]
        if emit_events:
            self.queue.put(
                GatewayEvent(
                    "patient.project_choices",
                    {
                        "code": scan,
                        "record_count": len(records),
                        "grouped_count": len(grouped_records),
                        "choices": choice_list,
                        "profiles": [str(getattr(profile, "id", "")) for profile in self._profiles()],
                    },
                    self.config.device.id,
                )
            )
        if not choices:
            exam_items = _exam_item_names(grouped_records)
            detail = f"{STATUS_PROJECT_MISMATCH_DETAIL}\n{_short_join(exam_items) or scan}"
            if update_status:
                await self._status("error", STATUS_PROJECT_MISMATCH_TITLE, detail)
            return {
                "ok": False,
                "error": "no matching project",
                "code": scan,
                "record_count": len(records),
                "grouped_count": len(grouped_records),
                "exam_items": exam_items,
                "profiles": [str(getattr(profile, "id", "")) for profile in self._profiles()],
            }

        selected_record = choices[0].record
        result = {
            "ok": True,
            "code": scan,
            "record_count": len(records),
            "grouped_count": len(grouped_records),
            "choices": choices,
            "choice_list": choice_list,
            "needs_selection": len(choices) > 1,
            "selected_record": _safe_record(selected_record),
            "patient": _record_item(selected_record),
        }
        if len(choices) == 1:
            task = self._build_task(scan, choices[0])
            result["task"] = task
            result["patient"] = task.get("patient", result["patient"])
        return result

    async def _status(self, key: str, title: str, detail: str) -> None:
        self._state = {"key": key, "title": title, "detail": detail, "scan": self._selection_scan, "choices": [c.to_public() for c in self._selection_choices]}
        if self.status_callback:
            await self.status_callback(key, title, detail)

    def _schedule_status(self, key: str, title: str, detail: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._status(key, title, detail))

    def _build_task(self, scan: str, choice: ProjectChoice) -> dict[str, Any]:
        template_path = str(getattr(choice.profile, "template_path", "")) or self.config.hid.template_path
        task = build_form_task(scan, choice.record, template_path)
        task["profile"] = {
            "id": str(getattr(choice.profile, "id", "")),
            "display_name": str(getattr(choice.profile, "display_name", "")),
            "template_path": template_path,
        }
        task["exam_item"] = choice.exam_item
        return task

    async def _wait_for_project_selection(self, scan: str, choices: list[ProjectChoice]) -> int | None:
        self._selection_event = asyncio.Event()
        self._selection_choices = choices
        self._selection_scan = scan
        self._selected_index = None
        detail = _selection_detail(scan, choices)
        await self._status("select_item", STATUS_SELECT_TITLE, detail)
        timeout = self._selection_timeout_seconds()
        try:
            if timeout > 0:
                await asyncio.wait_for(self._selection_event.wait(), timeout=timeout)
            else:
                await self._selection_event.wait()
        except asyncio.TimeoutError:
            return None
        finally:
            event = self._selection_event
            self._selection_event = None
            self._selection_choices = []
            self._selection_scan = ""
            if event and not event.is_set():
                event.set()
        return self._selected_index

    def _consume_selection_scan(self, scan: str) -> bool:
        if not self._awaiting_selection():
            return False
        if scan.isdigit():
            number = int(scan)
            if 1 <= number <= len(self._selection_choices):
                self._selected_index = number - 1
                self.queue.put(
                    GatewayEvent(
                        "patient.project_selection_scan",
                        {"code": self._selection_scan, "selection": number},
                        self.config.device.id,
                    )
                )
                if self._selection_event:
                    self._selection_event.set()
                return True
            self.queue.put(
                GatewayEvent(
                    "patient.project_selection_invalid",
                    {"code": self._selection_scan, "selection": scan, "choices": len(self._selection_choices)},
                    self.config.device.id,
                )
            )
            self._schedule_status("select_item", "选择无效", _selection_detail(self._selection_scan, self._selection_choices))
            return True
        if len(scan) < self._patient_code_min_length():
            self._schedule_status("select_item", STATUS_SELECT_TITLE, _selection_detail(self._selection_scan, self._selection_choices))
            return True
        return False

    def _awaiting_selection(self) -> bool:
        return self._selection_event is not None and not self._selection_event.is_set()

    def _matching_choices(self, records: list[dict[str, Any]]) -> list[ProjectChoice]:
        choices: list[ProjectChoice] = []
        profiles = self._profiles()
        seen: set[tuple[str, str, str]] = set()
        for record in records:
            exam_item = _exam_item_name(record)
            for profile in profiles:
                if not _profile_matches_exam_item(profile, exam_item):
                    continue
                key = (
                    str(getattr(profile, "id", "")),
                    exam_item,
                    str(record.get("report_no", "") or record.get("his_exam_no", "") or record.get("patient_id", "")),
                )
                if key in seen:
                    continue
                seen.add(key)
                choices.append(ProjectChoice(index=len(choices), record=record, profile=profile, exam_item=exam_item))
        return choices

    def _profiles(self) -> list[Any]:
        profiles_config = getattr(self.config, "profiles", None)
        enabled = bool(getattr(profiles_config, "enabled", False))
        items = list(getattr(profiles_config, "items", []) or []) if enabled else []
        enabled_items = [profile for profile in items if bool(getattr(profile, "enabled", True))]
        if enabled_items:
            return enabled_items
        device_type = str(getattr(getattr(self.config, "device", None), "type", "") or "")
        template_path = str(getattr(getattr(self.config, "hid", None), "template_path", "") or "")
        return [
            SimpleNamespace(
                id="default",
                display_name=device_type or "Default",
                device_type_aliases=[device_type] if device_type else [],
                template_path=template_path,
                enabled=True,
            )
        ]

    def _patient_code_min_length(self) -> int:
        workflow = getattr(self.config, "workflow", None)
        return max(1, int(getattr(workflow, "patient_code_min_length", 8)))

    def _selection_timeout_seconds(self) -> int:
        workflow = getattr(self.config, "workflow", None)
        return int(getattr(workflow, "selection_timeout_seconds", 60))


def _normalize_scan(code: str) -> str:
    return str(code or "").strip().upper()


def _safe_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        str(key): value
        for key, value in record.items()
        if isinstance(value, (str, int, float, bool)) or value is None
    }


def _public_scan_result(result: dict[str, Any]) -> dict[str, Any]:
    public = dict(result)
    if "choices" in public:
        public["choices"] = list(public.get("choice_list", []))
    return public


def _record_item(record: dict[str, Any]) -> dict[str, str]:
    return {
        "exam_item": _exam_item_name(record) or "unnamed item",
        "patient_name": str(record.get("patient_name", "") or record.get("name", "") or record.get("patientName", "") or ""),
        "patient_id": str(record.get("patient_id", "") or record.get("id", "") or record.get("patientCode", "") or ""),
        "sex": str(record.get("sex", "") or record.get("gender", "") or record.get("patient_sex", "") or ""),
        "age": str(record.get("age", "") or record.get("patient_age", "") or record.get("patientAge", "") or ""),
        "report_no": str(record.get("report_no", "") or ""),
    }


def _exam_item_name(record: dict[str, Any]) -> str:
    for key in EXAM_ITEM_KEYS:
        value = str(record.get(key, "") or "").strip()
        if value:
            return value
    return ""


def _exam_item_names(records: list[dict[str, Any]]) -> list[str]:
    names = []
    for record in records:
        name = _exam_item_name(record)
        if name:
            names.append(name)
    return names


def _group_records_by_exam_item(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = set()
    result = []
    for record in records:
        items = _split_exam_items(_exam_item_name(record))
        if not items:
            items = [""]
        multi_item_record = len(items) > 1
        for item in items:
            key_parts = [
                item,
                record.get("patient_id", "") or record.get("id", ""),
                record.get("his_exam_no", ""),
            ]
            if not multi_item_record:
                key_parts.append(record.get("report_no", ""))
            key = "|".join(str(part) for part in key_parts)
            if key in seen:
                continue
            seen.add(key)
            grouped = dict(record)
            if item:
                grouped["exam_item"] = item
            result.append(grouped)
    return result


def _split_exam_items(value: str) -> list[str]:
    normalized = value
    for separator in ("；", "、", "，", ";", "\n", "\r", "\t", "|", "｜", "/", "／", "\\", "+", "＋"):
        normalized = normalized.replace(separator, ",")
    return [part.strip() for part in normalized.split(",") if part.strip()]


def _profile_matches_exam_item(profile: Any, exam_item: str) -> bool:
    candidate = _normalize_exam_item(exam_item)
    if not candidate:
        return False
    aliases = list(getattr(profile, "device_type_aliases", []) or [])
    profile_id = str(getattr(profile, "id", "") or "")
    display_name = str(getattr(profile, "display_name", "") or "")
    aliases.extend([display_name, profile_id])
    aliases.extend(DEFAULT_PROFILE_ALIASES.get(profile_id.casefold(), ()))
    aliases.extend(DEFAULT_PROFILE_ALIASES.get(display_name.casefold(), ()))
    for alias in aliases:
        target = _normalize_exam_item(str(alias))
        if target and (candidate == target or target in candidate or candidate in target):
            return True
    return False


def _normalize_exam_item(value: str) -> str:
    return "".join(str(value or "").split()).casefold()


def _selection_detail(scan: str, choices: list[ProjectChoice]) -> str:
    patient = _record_item(choices[0].record) if choices else {}
    header = " ".join(part for part in (patient.get("patient_name", ""), patient.get("patient_id", "")) if part)
    lines = [header or scan]
    for choice in choices[:6]:
        item = choice.exam_item or str(getattr(choice.profile, "display_name", ""))
        lines.append(f"{choice.index + 1}. {item}")
    lines.append(STATUS_SELECT_HINT)
    return "\n".join(lines)


def _processing_detail(patient: dict[str, Any], choice: ProjectChoice) -> str:
    patient_line = " ".join(
        str(value)
        for value in (patient.get("patient_name", ""), patient.get("patient_id", ""))
        if value
    )
    profile = str(getattr(choice.profile, "display_name", "") or choice.exam_item)
    return "\n".join(part for part in (patient_line, profile, "请勿操作键盘鼠标") if part)


def _short_join(values: list[str], limit: int = 3) -> str:
    visible = [value for value in values if value][:limit]
    suffix = "..." if len(values) > limit else ""
    return " / ".join(visible) + suffix
