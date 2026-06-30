from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .events import GatewayEvent


class JsonlEventQueue:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)

    def put(self, event: GatewayEvent) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n")

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        result = []
        for line in reversed(lines[-limit * 2:]):
            try:
                result.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if len(result) >= limit:
                break
        return result

    def count(self) -> int:
        with self.path.open("r", encoding="utf-8", errors="replace") as handle:
            return sum(1 for _ in handle)
