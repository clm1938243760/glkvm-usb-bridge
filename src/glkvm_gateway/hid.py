from __future__ import annotations

import asyncio
import errno
import logging
import os
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .config import GlkvmApiConfig, HidConfig
from .glkvm_ws_mouse import GlkvmWsMouse

LOGGER = logging.getLogger(__name__)

KEY_HOLD_SECONDS = 0.02
KEY_RELEASE_SECONDS = 0.02
CHAR_DELAY_SECONDS = 0.025
MOUSE_SETTLE_SECONDS = 0.06
MOUSE_HOLD_SECONDS = 0.08
CAPS_LOCK_KEY_CODE = 0x39
SCROLL_LOCK_KEY_CODE = 0x47
CAPS_LOCK_LED_MASK = 0x02
LED_REPORT_POLL_SECONDS = 0.05

KEY: dict[str, tuple[int, int]] = {
    "\n": (0, 0x28),
    "\t": (0, 0x2B),
    " ": (0, 0x2C),
    "-": (0, 0x2D),
    "=": (0, 0x2E),
    "[": (0, 0x2F),
    "]": (0, 0x30),
    "\\": (0, 0x31),
    ";": (0, 0x33),
    "'": (0, 0x34),
    "`": (0, 0x35),
    ",": (0, 0x36),
    ".": (0, 0x37),
    "/": (0, 0x38),
    "!": (0x02, 0x1E),
    "@": (0x02, 0x1F),
    "#": (0x02, 0x20),
    "$": (0x02, 0x21),
    "%": (0x02, 0x22),
    "^": (0x02, 0x23),
    "&": (0x02, 0x24),
    "*": (0x02, 0x25),
    "(": (0x02, 0x26),
    ")": (0x02, 0x27),
    "_": (0x02, 0x2D),
    "+": (0x02, 0x2E),
    "{": (0x02, 0x2F),
    "}": (0x02, 0x30),
    "|": (0x02, 0x31),
    ":": (0x02, 0x33),
    '"': (0x02, 0x34),
    "~": (0x02, 0x35),
    "<": (0x02, 0x36),
    ">": (0x02, 0x37),
    "?": (0x02, 0x38),
}

for i in range(10):
    KEY[str(i)] = (0, 0x27 if i == 0 else 0x1D + i)
for i, ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
    KEY[ch] = (0, 0x04 + i)
    KEY[ch.upper()] = (0x02, 0x04 + i)


class HidController:
    def __init__(self, config: HidConfig, glkvm_api: GlkvmApiConfig | None = None) -> None:
        self.config = config
        self._keyboard_fd: int | None = None
        self._mouse_fd: int | None = None
        self._glkvm_mouse = GlkvmWsMouse(glkvm_api, config.screen_width, config.screen_height) if glkvm_api else None
        self._pause_event = threading.Event()
        self._pause_reason = ""
        self._caps_lock_assumed_on = False
        self._keyboard_led_state: int | None = None

    async def execute_form(
        self,
        task: dict[str, Any],
        after_event: Callable[[dict[str, Any], dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        if not self.config.enabled:
            LOGGER.info("hid disabled")
            return
        await self._wait_if_paused()
        if self.config.ensure_caps_lock:
            await self.ensure_caps_lock_on_windows()
        await asyncio.sleep(self.config.start_delay_ms / 1000)
        patient = task.get("patient", {})
        for event in task.get("eventClassList", []):
            await self._wait_if_paused()
            click_type = int(event.get("clickType", -1))
            x = int(event.get("x", 0))
            y = int(event.get("y", 0))
            if click_type == 0:
                await self.click(x, y)
            elif click_type == 1:
                if self.config.ensure_caps_lock and str(event.get("field", "")) == "patient_id":
                    await self.ensure_caps_lock_on_windows()
                await self.input_text(str(event.get("value", "")), x, y)
            elif click_type == 7:
                condition = event.get("condition") or {}
                if str(patient.get(str(condition.get("field", "")), "")) == str(condition.get("equals", "")):
                    await self.click(x, y)
            else:
                LOGGER.warning("unknown clickType=%s event=%s", click_type, event)
            wait_ms = int(event.get("wait_ms", self.config.action_delay_ms))
            await asyncio.sleep(max(0, wait_ms) / 1000)
            if after_event is not None:
                await after_event(event, task)

    async def input_text(self, text: str, x: int, y: int) -> None:
        await self._wait_if_paused()
        if not text:
            return
        if all(ch in KEY for ch in text):
            await self.click(x, y)
            await asyncio.sleep(0.03)
            await self.select_all()
            await self.type_ascii(text, caps_lock_on=self._caps_lock_assumed_on)
            return
        if self.config.non_ascii_mode == "powershell":
            await self.paste_text_windows(text, x, y)
            return
        LOGGER.warning("skip non-ascii text: %s", text)

    async def type_ascii(self, text: str, *, caps_lock_on: bool = False) -> None:
        await self._wait_if_paused()
        for ch in text:
            mod, code = _key_for_char(ch, caps_lock_on=caps_lock_on)
            await self.press_key(mod, code)
            await asyncio.sleep(CHAR_DELAY_SECONDS)

    async def paste_text_windows(self, text: str, x: int, y: int) -> None:
        command = self._powershell_clipboard_command(text)
        await self.press_key(0x08, 0x15)  # Win+R
        await asyncio.sleep(0.35)
        await self.select_all()
        await self.type_ascii(command, caps_lock_on=self._caps_lock_assumed_on)
        await self.press_key(0, 0x28)  # Enter
        await asyncio.sleep(self.config.powershell_wait_ms / 1000)
        clicks = max(1, self.config.non_ascii_focus_clicks)
        interval = max(0, self.config.non_ascii_focus_click_interval_ms) / 1000
        for _ in range(clicks):
            await self.click(x, y)
            await asyncio.sleep(interval)
        await self.select_all()
        await self.press_key(0x01, 0x19)  # Ctrl+V

    def _powershell_clipboard_command(self, text: str) -> str:
        parts = "+".join(f"[char]{ord(ch)}" for ch in text)
        return f"powershell -sta -nop -w hidden -c \"Set-Clipboard -Value ({parts})\""

    async def ensure_caps_lock_on_windows(self) -> None:
        LOGGER.info("ensure CapsLock is enabled by HID LED report")
        state = await self._read_keyboard_led_state()
        if state is None:
            state = await self._refresh_keyboard_led_state()
        if state is not None:
            self._caps_lock_assumed_on = _caps_lock_led_on(state)
            if self._caps_lock_assumed_on:
                return

        for attempt in range(2):
            await self.press_key(0, CAPS_LOCK_KEY_CODE)
            state = await self._wait_keyboard_led_report(max(0, self.config.caps_lock_wait_ms) / 1000)
            if state is None:
                state = await self._refresh_keyboard_led_state()
            if state is None:
                LOGGER.warning("CapsLock LED report unavailable after toggle attempt %d", attempt + 1)
                continue
            self._caps_lock_assumed_on = _caps_lock_led_on(state)
            if self._caps_lock_assumed_on:
                return
            LOGGER.warning("CapsLock LED report is still off after toggle attempt %d", attempt + 1)
        LOGGER.warning("CapsLock could not be confirmed enabled")

    async def select_all(self) -> None:
        await self.press_key(0x01, 0x04)
        await asyncio.sleep(0.05)

    async def press_key(self, mod: int, code: int) -> None:
        await self._write_keyboard(bytes([mod, 0, code, 0, 0, 0, 0, 0]))
        try:
            await asyncio.sleep(KEY_HOLD_SECONDS)
        finally:
            await self._write_keyboard(bytes(8))
        await asyncio.sleep(KEY_RELEASE_SECONDS)

    async def click(self, x: int, y: int) -> None:
        await self._wait_if_paused()
        LOGGER.info("mouse click x=%d y=%d mode=%s", x, y, self.config.mouse_mode)
        if self.config.mouse_mode == "glkvm_ws":
            if self._glkvm_mouse is None:
                raise RuntimeError("glkvm ws mouse is not configured")
            await self._glkvm_mouse.click(x, y)
            return
        if self.config.mouse_mode == "absolute_16":
            ax = max(0, min(32767, int(x * 32767 / max(self.config.screen_width - 1, 1))))
            ay = max(0, min(32767, int(y * 32767 / max(self.config.screen_height - 1, 1))))
            release = bytes([0, ax & 0xFF, (ax >> 8) & 0xFF, ay & 0xFF, (ay >> 8) & 0xFF, 0, 0])
            press = bytes([1, ax & 0xFF, (ax >> 8) & 0xFF, ay & 0xFF, (ay >> 8) & 0xFF, 0, 0])
            await self._write_mouse(release)
            await asyncio.sleep(MOUSE_SETTLE_SECONDS)
            await self._write_mouse(press)
            await asyncio.sleep(MOUSE_HOLD_SECONDS)
            await self._write_mouse(release)
            return
        if self.config.mouse_mode == "relative_5":
            await self._write_mouse(bytes([1, 0, 0, 0, 0]))
            await asyncio.sleep(MOUSE_HOLD_SECONDS)
            await self._write_mouse(bytes(5))
            return
        raise ValueError(f"unsupported mouse_mode: {self.config.mouse_mode}")

    async def _write_keyboard(self, report: bytes) -> None:
        await asyncio.to_thread(self._write_keyboard_sync, report)

    def _write_keyboard_sync(self, report: bytes) -> None:
        fd = self._ensure_keyboard_fd_sync()
        os.write(fd, report)

    async def _read_keyboard_led_state(self) -> int | None:
        return await asyncio.to_thread(self._drain_keyboard_led_reports_sync)

    async def _refresh_keyboard_led_state(self) -> int | None:
        # ScrollLock is harmless for this workflow and makes Windows send a fresh LED output report.
        LOGGER.info("refresh keyboard LED output report via ScrollLock")
        latest: int | None = None
        timeout_seconds = max(0, self.config.caps_lock_wait_ms) / 1000
        for _ in range(2):
            await self.press_key(0, SCROLL_LOCK_KEY_CODE)
            state = await self._wait_keyboard_led_report(timeout_seconds)
            if state is not None:
                latest = state
        return latest

    async def _wait_keyboard_led_report(self, timeout_seconds: float) -> int | None:
        deadline = time.monotonic() + timeout_seconds
        while True:
            state = await asyncio.to_thread(self._drain_keyboard_led_reports_sync)
            if state is not None:
                return state
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(LED_REPORT_POLL_SECONDS)

    def _ensure_keyboard_fd_sync(self) -> int:
        if self._keyboard_fd is None:
            self._wait_path(self.config.keyboard_device)
            self._keyboard_fd = os.open(self.config.keyboard_device, os.O_RDWR | getattr(os, "O_NONBLOCK", 0))
        return self._keyboard_fd

    def _drain_keyboard_led_reports_sync(self) -> int | None:
        fd = self._ensure_keyboard_fd_sync()
        latest: int | None = None
        while True:
            try:
                data = os.read(fd, 8)
            except BlockingIOError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                raise
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                LOGGER.warning("failed to read keyboard LED output report: %s", exc)
                break
            if not data:
                break
            latest = data[0]
        if latest is not None:
            self._keyboard_led_state = latest
            LOGGER.info("keyboard LED output report=0x%02x caps_lock=%s", latest, _caps_lock_led_on(latest))
        return latest

    async def _write_mouse(self, report: bytes) -> None:
        await asyncio.to_thread(self._write_mouse_sync, report)

    def _write_mouse_sync(self, report: bytes) -> None:
        if self._mouse_fd is None:
            self._wait_path(self.config.mouse_device)
            self._mouse_fd = os.open(self.config.mouse_device, os.O_WRONLY | getattr(os, "O_NONBLOCK", 0))
        deadline = time.monotonic() + 3.0
        while True:
            try:
                os.write(self._mouse_fd, report)
                return
            except BlockingIOError as exc:
                if exc.errno != errno.EAGAIN or time.monotonic() >= deadline:
                    raise
                time.sleep(0.03)

    def _wait_path(self, path: str) -> None:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if Path(path).exists():
                return
            time.sleep(0.2)
        raise FileNotFoundError(path)

    async def _wait_if_paused(self) -> None:
        while self._pause_event.is_set():
            await asyncio.sleep(0.1)

    def pause(self, reason: str = "") -> None:
        self._pause_reason = reason
        self._pause_event.set()
        self.close()
        LOGGER.info("hid paused: %s", reason or "unspecified")

    def resume(self) -> None:
        if self._pause_event.is_set():
            LOGGER.info("hid resumed: %s", self._pause_reason or "unspecified")
        self._pause_reason = ""
        self._pause_event.clear()

    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def status(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "keyboard": Path(self.config.keyboard_device).exists(),
            "mouse": Path(self.config.mouse_device).exists(),
            "mouse_mode": self.config.mouse_mode,
            "paused": self.is_paused(),
            "pause_reason": self._pause_reason or None,
        }

    async def aclose(self) -> None:
        self.close()
        if self._glkvm_mouse is not None:
            await self._glkvm_mouse.close()

    def close(self) -> None:
        for fd in (self._keyboard_fd, self._mouse_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self._keyboard_fd = None
        self._mouse_fd = None
        self._keyboard_led_state = None


def _key_for_char(ch: str, *, caps_lock_on: bool = False) -> tuple[int, int]:
    if not caps_lock_on or not ch.isalpha() or len(ch) != 1:
        return KEY[ch]
    _, code = KEY[ch.lower()]
    if ch.isupper():
        return 0, code
    return 0x02, code


def _caps_lock_led_on(state: int) -> bool:
    return bool(state & CAPS_LOCK_LED_MASK)
