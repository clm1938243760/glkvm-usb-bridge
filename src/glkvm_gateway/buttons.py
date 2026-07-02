from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import ButtonsConfig

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ButtonDevice:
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


class ButtonReader:
    def __init__(self, config: ButtonsConfig) -> None:
        self.config = config
        self._stop = asyncio.Event()
        self._device: ButtonDevice | None = None
        self._last_key = ""
        self._last_key_at = 0.0
        self._error = ""

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "connected": self._device is not None,
            "device": self._device.to_dict() if self._device else None,
            "next_key": self.config.next_key,
            "confirm_key": self.config.confirm_key,
            "last_key": self._last_key,
            "last_key_at": self._last_key_at or None,
            "error": self._error or None,
        }

    def list_candidates(self) -> list[dict[str, Any]]:
        return [candidate.to_dict() for candidate in discover_buttons(self.config)]

    async def run(self, on_button: Callable[[str, ButtonDevice], Awaitable[None]]) -> None:
        if not self.config.enabled:
            LOGGER.info("button reader disabled")
            return

        while not self._stop.is_set():
            try:
                candidates = discover_buttons(self.config)
                if not candidates:
                    self._device = None
                    self._error = "no matching button input device"
                    LOGGER.warning("button input not found; retrying")
                else:
                    self._device = candidates[0]
                    self._error = ""
                    await self._read_loop(self._device, on_button)
            except asyncio.CancelledError:
                raise
            except PermissionError as exc:
                self._error = str(exc)
                LOGGER.error("permission denied reading button input: %s", exc)
            except (FileNotFoundError, OSError) as exc:
                self._error = str(exc)
                LOGGER.warning("button input disconnected: %s", exc)
            except Exception as exc:
                self._error = str(exc)
                LOGGER.exception("button input loop failed")
            finally:
                self._device = None

            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.config.reconnect_seconds)
            except asyncio.TimeoutError:
                pass

    async def _read_loop(
        self,
        button_device: ButtonDevice,
        on_button: Callable[[str, ButtonDevice], Awaitable[None]],
    ) -> None:
        InputDevice, categorize, ecodes = _evdev()
        device = InputDevice(button_device.path)
        if self.config.exclusive_grab:
            device.grab()
        LOGGER.info(
            "button input opened: %s path=%s vid=%04x pid=%04x",
            button_device.name,
            button_device.path,
            button_device.vendor_id,
            button_device.product_id,
        )
        allowed_keys = {self.config.next_key, self.config.confirm_key}
        last_emit: dict[str, float] = {}

        try:
            async for raw_event in device.async_read_loop():
                if self._stop.is_set():
                    break
                if raw_event.type != ecodes.EV_KEY:
                    continue
                event = categorize(raw_event)
                keycode = event.keycode[0] if isinstance(event.keycode, list) else event.keycode
                key = str(keycode)
                if key not in allowed_keys or event.keystate != event.key_down:
                    continue

                now = time.monotonic()
                previous = last_emit.get(key, 0.0)
                if self.config.debounce_ms > 0 and (now - previous) * 1000 < self.config.debounce_ms:
                    continue
                last_emit[key] = now
                self._last_key = key
                self._last_key_at = time.time()
                LOGGER.info("button key received: %s", key)
                await on_button(key, button_device)
        finally:
            if self.config.exclusive_grab:
                try:
                    device.ungrab()
                except OSError:
                    pass
            device.close()


def discover_buttons(config: ButtonsConfig) -> list[ButtonDevice]:
    InputDevice, _, ecodes = _evdev()
    try:
        from evdev import list_devices
    except ImportError:
        return []

    paths = [config.event_device] if config.event_device else list_devices()
    candidates: list[ButtonDevice] = []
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


def _score_device(device: Any, config: ButtonsConfig, ecodes: Any) -> ButtonDevice | None:
    keys = set(device.capabilities().get(ecodes.EV_KEY, []))
    next_code = getattr(ecodes, config.next_key, None)
    confirm_code = getattr(ecodes, config.confirm_key, None)
    if next_code is None or confirm_code is None:
        raise ValueError(f"unknown button key config: {config.next_key}/{config.confirm_key}")
    if next_code not in keys or confirm_code not in keys:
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
    if any(word in haystack for word in ("button", "key", "keyboard", "gpio", "usbkey")):
        score += 30
    if "lckey" in haystack:
        score += 80
    if "usbkey module" in haystack:
        score -= 25
    if any(word in haystack for word in ("mouse", "touch", "consumer control")):
        score -= 50
    return ButtonDevice(device.path, name, phys, vendor_id, product_id, score)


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
