from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SUPPORTED_CLICK_TYPES = {0, 1, 7}

PATIENT_KEYS = [
    "exam_item",
    "his_exam_no",
    "report_no",
    "patient_id",
    "patient_name",
    "name_phonetic",
    "xing",
    "ming",
    "age",
    "nian",
    "yue",
    "ri",
    "birthday",
]

WAIT_KEYS = ("wait_ms", "delay_ms")


def load_form_template(template_path: str | Path) -> dict[str, Any]:
    template = json.loads(Path(template_path).read_text(encoding="utf-8"))
    if not isinstance(template, dict):
        raise ValueError("template root must be a JSON object")
    return template


def save_form_template(template_path: str | Path, template: dict[str, Any]) -> Path:
    path = Path(template_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(template, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def validate_form_template(
    template: Any,
    *,
    screen_width: int = 1920,
    screen_height: int = 1080,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(template, dict):
        return {"ok": False, "errors": ["template root must be a JSON object"], "warnings": [], "event_count": 0}

    events = template.get("eventClassList")
    if not isinstance(events, list):
        return {"ok": False, "errors": ["eventClassList must be a list"], "warnings": [], "event_count": 0}
    if not events:
        warnings.append("eventClassList is empty")

    for idx, raw_event in enumerate(events):
        prefix = f"eventClassList[{idx}]"
        if not isinstance(raw_event, dict):
            errors.append(f"{prefix} must be an object")
            continue

        click_type = _int_or_none(raw_event.get("clickType"))
        if click_type is None:
            errors.append(f"{prefix}.clickType must be an integer")
        elif click_type not in SUPPORTED_CLICK_TYPES:
            errors.append(f"{prefix}.clickType unsupported: {click_type}")

        x = _int_or_none(raw_event.get("x"))
        y = _int_or_none(raw_event.get("y"))
        if x is None:
            errors.append(f"{prefix}.x must be an integer")
        elif not 0 <= x <= screen_width:
            errors.append(f"{prefix}.x out of screen range: {x}")
        if y is None:
            errors.append(f"{prefix}.y must be an integer")
        elif not 0 <= y <= screen_height:
            errors.append(f"{prefix}.y out of screen range: {y}")

        text = raw_event.get("text")
        if click_type in {1, 7} and not str(text or "").strip():
            errors.append(f"{prefix}.text is required for clickType {click_type}")
        if click_type == 1 and str(text or "").strip() not in set(PATIENT_KEYS + ["sex"]):
            warnings.append(f"{prefix}.text is not a known patient field: {text}")
        for wait_key in WAIT_KEYS:
            if wait_key in raw_event:
                wait_ms = _int_or_none(raw_event.get(wait_key))
                if wait_ms is None:
                    errors.append(f"{prefix}.{wait_key} must be an integer")
                elif wait_ms < 0:
                    errors.append(f"{prefix}.{wait_key} must be >= 0")
        if click_type == 7 and ":" not in str(text or ""):
            warnings.append(f"{prefix}.text should look like sex:男 or sex:女")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "event_count": len(events),
        "supported_click_types": sorted(SUPPORTED_CLICK_TYPES),
    }


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def normalized_sex(value: Any) -> str:
    text = str(value or "").strip()
    lowered = text.lower()
    if text in {"\u7537", "\u7537\u6027"} or lowered in {"1", "m", "male", "man"}:
        return "\u7537"
    if text in {"\u5973", "\u5973\u6027"} or lowered in {"2", "f", "female", "woman"}:
        return "\u5973"
    return text


def first_non_empty(record: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = record.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def normalized_birthday(record: dict[str, Any]) -> str:
    birthday = first_non_empty(record, "birthday", "birth_date", "date_of_birth")
    if birthday:
        return birthday
    year = first_non_empty(record, "nian", "year")
    month = first_non_empty(record, "yue", "month")
    day = first_non_empty(record, "ri", "day")
    if year and month and day:
        return f"{year.zfill(4)}-{month.zfill(2)}-{day.zfill(2)}"
    return ""


def normalized_patient(record: dict[str, Any]) -> dict[str, str]:
    patient = {key: str(record.get(key, "") or "") for key in PATIENT_KEYS}
    patient["patient_id"] = first_non_empty(record, "patient_id", "id", "code", "patientCode")
    patient["patient_name"] = first_non_empty(record, "patient_name", "name", "patientName")
    patient["sex"] = normalized_sex(first_non_empty(record, "sex", "gender", "patient_sex", "patient_gender"))
    patient["age"] = first_non_empty(record, "age", "patient_age", "patientAge")
    patient["birthday"] = normalized_birthday(record)
    return patient


def build_form_task(scan: str, record: dict[str, Any], template_path: str) -> dict[str, Any]:
    template = load_form_template(template_path)
    patient = normalized_patient(record)
    events = []

    for raw_event in template.get("eventClassList", []):
        click_type = int(raw_event.get("clickType", -1))
        text = raw_event.get("text")
        event = {
            "index": int(raw_event.get("index", len(events))),
            "clickType": click_type,
            "x": int(raw_event.get("x", 0)),
            "y": int(raw_event.get("y", 0)),
        }
        wait_ms = _event_wait_ms(raw_event)
        if wait_ms is not None:
            event["wait_ms"] = wait_ms
        if click_type == 1 and text:
            field = str(text)
            event["field"] = field
            event["value"] = patient.get(field, "")
        elif click_type == 7 and text:
            raw_text = str(text)
            expected = raw_text.split(":", 1)[1] if ":" in raw_text else raw_text
            event["condition"] = {"field": "sex", "equals": expected}
        elif text:
            event["text"] = str(text)
        events.append(event)

    return {
        "scan_text": scan,
        "patient": patient,
        "title": template.get("title", ""),
        "windowTitleLocation": template.get("windowTitleLocation", ""),
        "eventClassList": events,
    }


def _event_wait_ms(raw_event: dict[str, Any]) -> int | None:
    for key in WAIT_KEYS:
        if key in raw_event:
            value = _int_or_none(raw_event.get(key))
            if value is not None:
                return max(0, value)
    return None
