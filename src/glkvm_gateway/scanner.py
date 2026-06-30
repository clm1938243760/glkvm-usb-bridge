from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import ScannerConfig

LOGGER = logging.getLogger(__name__)

KEY_MAP = {
    **{f"KEY_{number}": number for number in "0123456789"},
    **{f"KEY_{letter}": letter.lower() for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
    "KEY_MINUS": "-",
    "KEY_EQUAL": "=",
    "KEY_DOT": ".",
    "KEY_SLASH": "/",
    "KEY_SPACE": " ",
}

SHIFT_KEY_MAP = {
    "KEY_1": "!",
    "KEY_2": "@",
    "KEY_3": "#",
    "KEY_4": "$",
    "KEY_5": "%",
    "KEY_6": "^",
    "KEY_7": "&",
    "KEY_8": "*",
    "KEY_9": "(",
    "KEY_0": ")",
    "KEY_MINUS": "_",
    "KEY_EQUAL": "+",
    "KEY_DOT": ">",
    "KEY_SLASH": "?",
}


@dataclass(frozen=True)
class ScannerDevice:
    path: str
    name: str
    phys: str
    vendor_id: int
    product_id: int
    score: int

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["vendor_hex"] = f"{self.vendor_id:04x}"
        data["product_hex"] = f"{self.product_id:04x}"
        return data


class ScannerReader:
    def __init__(self, config: ScannerConfig) -> None:
        self.config = config
        self._stop = asyncio.Event()
        self._device: ScannerDevice | None = None
        self._last_code = ""
        self._last_scan_at = 0.0
        self._error = ""

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "connected": self._device is not None,
            "device": self._device.to_dict() if self._device else None,
            "last_code": self._last_code,
            "last_scan_at": self._last_scan_at or None,
            "error": self._error or None,
        }

    def list_candidates(self) -> list[dict[str, Any]]:
        return [candidate.to_dict() for candidate in discover_scanners(self.config)]

    async def run(self, on_scan: Callable[[str, ScannerDevice], Awaitable[None]]) -> None:
        if not self.config.enabled:
            LOGGER.info("scanner disabled")
            return

        while not self._stop.is_set():
            try:
                candidates = discover_scanners(self.config)
                if not candidates:
                    self._device = None
                    self._error = "no matching scanner input device"
                    LOGGER.warning("scanner not found; retrying")
                else:
                    self._device = candidates[0]
                    self._error = ""
                    await self._read_loop(self._device, on_scan)
            except asyncio.CancelledError:
                raise
            except PermissionError as exc:
                self._error = str(exc)
                LOGGER.error("permission denied reading scanner: %s", exc)
            except (FileNotFoundError, OSError) as exc:
                self._error = str(exc)
                LOGGER.warning("scanner disconnected: %s", exc)
            except Exception as exc:
                self._error = str(exc)
                LOGGER.exception("scanner loop failed")
            finally:
                self._device = None

            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.config.reconnect_seconds)
            except asyncio.TimeoutError:
                pass

    async def _read_loop(
        self,
        scanner: ScannerDevice,
        on_scan: Callable[[str, ScannerDevice], Awaitable[None]],
    ) -> None:
        InputDevice, categorize, ecodes = _evdev()
        device = InputDevice(scanner.path)
        if self.config.exclusive_grab:
            device.grab()
        LOGGER.info(
            "scanner opened: %s path=%s vid=%04x pid=%04x",
            scanner.name,
            scanner.path,
            scanner.vendor_id,
            scanner.product_id,
        )
        buffer: list[str] = []
        shift = False
        last_key_at = 0.0

        try:
            async for raw_event in device.async_read_loop():
                if self._stop.is_set():
                    break
                if raw_event.type != ecodes.EV_KEY:
                    continue
                event = categorize(raw_event)
                keycode = event.keycode[0] if isinstance(event.keycode, list) else event.keycode

                if keycode in ("KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"):
                    shift = event.keystate == event.key_down
                    continue
                if event.keystate != event.key_down:
                    continue

                now = time.monotonic()
                if (
                    buffer
                    and self.config.max_inter_key_ms > 0
                    and (now - last_key_at) * 1000 > self.config.max_inter_key_ms
                ):
                    LOGGER.debug("scanner buffer expired after %d characters", len(buffer))
                    buffer.clear()
                last_key_at = now

                if keycode in self.config.terminator_keys:
                    code = "".join(buffer).strip()
                    buffer.clear()
                    if len(code) >= self.config.min_length:
                        self._last_code = code
                        self._last_scan_at = time.time()
                        LOGGER.info("scanner code received: %s", code)
                        await on_scan(code, scanner)
                    elif code:
                        LOGGER.warning("ignore short scanner code=%s length=%d", code, len(code))
                    continue

                char = SHIFT_KEY_MAP.get(keycode) if shift else KEY_MAP.get(keycode)
                if char:
                    buffer.append(char.upper() if shift and len(char) == 1 and char.isalpha() else char)
        finally:
            if self.config.exclusive_grab:
                try:
                    device.ungrab()
                except OSError:
                    pass
            device.close()


def discover_scanners(config: ScannerConfig) -> list[ScannerDevice]:
    InputDevice, _, ecodes = _evdev()
    try:
        from evdev import list_devices
    except ImportError:
        return []

    paths = [config.event_device] if config.event_device else list_devices()
    candidates: list[ScannerDevice] = []
    for path in paths:
        device = None
        try:
            device = InputDevice(path)
            candidate = _score_device(device, config, ecodes)
        except (FileNotFoundError, OSError, PermissionError, UnicodeDecodeError):
            continue
        finally:
            if device is not None:
                device.close()
        if candidate:
            candidates.append(candidate)
    return sorted(candidates, key=lambda item: (-item.score, item.path))


def _score_device(device: Any, config: ScannerConfig, ecodes: Any) -> ScannerDevice | None:
    keys = set(device.capabilities().get(ecodes.EV_KEY, []))
    required = {ecodes.KEY_ENTER, ecodes.KEY_0, ecodes.KEY_1, ecodes.KEY_A, ecodes.KEY_Z}
    if not required.issubset(keys):
        return None

    name = _safe_device_text(device, "name")
    phys = _safe_device_text(device, "phys")
    vendor_id = int(device.info.vendor or 0)
    product_id = int(device.info.product or 0)
    if config.name_contains and config.name_contains.casefold() not in name.casefold():
        return None
    if config.vendor_id is not None and vendor_id != config.vendor_id:
        return None
    if config.product_id is not None and product_id != config.product_id:
        return None

    haystack = f"{name} {phys}".casefold()
    score = 10
    if config.event_device:
        score += 100
    if config.name_contains:
        score += 80
    if config.vendor_id is not None or config.product_id is not None:
        score += 80
    if "usb" in haystack:
        score += 20
    if any(word in haystack for word in ("scanner", "barcode", "usbkey", "symbol", "honeywell")):
        score += 40
    if any(word in haystack for word in ("gpio", "button", "power", "remote", "consumer control")):
        score -= 100
    return ScannerDevice(device.path, name, phys, vendor_id, product_id, score)


def _safe_device_text(device: Any, attr: str) -> str:
    try:
        value = getattr(device, attr, "")
    except UnicodeDecodeError:
        LOGGER.warning("ignore non-utf8 input device %s for %s", attr, getattr(device, "path", "unknown"))
        return ""
    return str(value or "")


def _evdev() -> tuple[Any, Any, Any]:
    from evdev import InputDevice, categorize, ecodes

    return InputDevice, categorize, ecodes
