from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, ClientTimeout

from .config import PatientApiConfig

LOGGER = logging.getLogger(__name__)
EXAM_ITEM_KEYS = ("exam_item", "exam_item_name", "examItemName", "examItem")


def build_patient_sql(scan: str) -> str:
    kw = scan.replace("'", "''")
    return f"""select
  t.exam_item as exam_item,
  t.his_exam_no,
  z.report_no,
  t.patient_id,
  t.patient_name,
  q.name_phonetic,
  substr(t.patient_name, 0, 2) as xing,
  substr(t.patient_name, 2, 8) as ming,
  t.sex,
  t.age,
  to_char(t.birthday,'yyyy') as nian,
  to_char(t.birthday,'mm') as yue,
  to_char(t.birthday,'dd') as ri,
  t.birthday
from exam_master t
left join exam_item z on t.his_exam_no=z.his_exam_no
left join patient_info q on t.patient_id=q.patient_id
where
  (
    z.report_no like '%{kw}%'
    or t.patient_id like '%{kw}%'
    or t.patient_name like '%{kw}%'
  )
  and z.exam_state in ('10', '20', '30', '40')
  and t.req_date>= CURRENT_DATE - INTERVAL '180 days'
order by t.req_date desc
limit 20"""


def records_from_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return [_normalize_record(item) for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            return [_normalize_record(data)]
        if payload.get("patient_id") or payload.get("patient_name"):
            return [_normalize_record(payload)]
    if isinstance(payload, list):
        return [_normalize_record(item) for item in payload if isinstance(item, dict)]
    return []


def _normalize_record(record: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(record)
    if str(normalized.get("exam_item", "") or "").strip():
        return normalized
    for key in EXAM_ITEM_KEYS:
        value = normalized.get(key)
        if str(value or "").strip():
            normalized["exam_item"] = str(value).strip()
            break
    return normalized


class PatientApiClient:
    def __init__(self, config: PatientApiConfig) -> None:
        self.config = config
        self.raw_dir = Path(config.raw_dir)
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    async def query_records(self, scan: str) -> list[dict[str, Any]]:
        if not self.config.enabled:
            return []
        if not self.config.endpoint:
            LOGGER.warning("patient api endpoint is empty")
            return []

        sql = build_patient_sql(scan)
        body = {"sqlStr": base64.b64encode(sql.encode("utf-8")).decode("ascii")}
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "Accept": "application/json",
            "User-Agent": self.config.user_agent,
        }
        timeout = ClientTimeout(total=self.config.timeout_seconds)
        try:
            async with ClientSession(timeout=timeout, headers=headers) as session:
                async with session.post(self.config.endpoint, json=body) as resp:
                    text = await resp.text()
                    self._save_raw(scan, resp.status, text)
                    if not 200 <= resp.status < 300:
                        LOGGER.warning("patient api http %s: %.300s", resp.status, text)
                        return []
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("patient api request failed scan=%s endpoint=%s", scan, self.config.endpoint)
            return []

        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            LOGGER.warning("patient api returned non-json: %.300s", text)
            return []
        return records_from_payload(payload)

    def _save_raw(self, scan: str, status: int, text: str) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        safe_scan = "".join(ch if ch.isalnum() else "_" for ch in scan)[:80]
        path = self.raw_dir / f"api_{stamp}_{status}_{safe_scan}.json"
        path.write_text(text, encoding="utf-8")
        return path
