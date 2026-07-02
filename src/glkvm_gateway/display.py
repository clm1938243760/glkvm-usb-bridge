from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import struct
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import DisplayConfig

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class DisplayState:
    key: str
    title: str
    detail: str


PALETTE = {
    "connected": (58, 201, 132),
    "waiting": (70, 180, 170),
    "querying": (235, 174, 71),
    "select_item": (235, 174, 71),
    "processing": (79, 143, 240),
    "profile_wait": (235, 174, 71),
    "usb_processing": (150, 126, 230),
    "complete": (58, 201, 132),
    "error": (235, 91, 99),
}


class FramebufferDisplay:
    def __init__(self, config: DisplayConfig) -> None:
        self.config = config
        self._state = DisplayState("disabled", "", "")
        self._vendor_pid: int | None = None
        self._taken_over = False
        self._error = ""
        self._lock = asyncio.Lock()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "taken_over": self._taken_over,
            "vendor_pid": self._vendor_pid,
            "rotation": self.config.rotation,
            "ip_address": self.config.ip_address or _local_ipv4(),
            "state": asdict(self._state),
            "error": self._error or None,
        }

    async def start(self) -> None:
        if not self.config.enabled:
            LOGGER.info("framebuffer display disabled")
            return
        try:
            await asyncio.to_thread(self._take_over)
            self._taken_over = True
            self._error = ""
            await self.set_state(
                "connected",
                "\u667a\u80fd\u4f53\u5df2\u8fde\u63a5",
                "\u7f51\u5173\u670d\u52a1\u8fd0\u884c\u6b63\u5e38",
            )
        except Exception as exc:
            self._error = str(exc)
            LOGGER.exception("framebuffer display takeover failed")

    async def stop(self) -> None:
        if not self._taken_over:
            return
        try:
            await asyncio.to_thread(self._restore_vendor_gui)
        except Exception as exc:
            self._error = str(exc)
            LOGGER.exception("failed to restore vendor display")
        finally:
            self._taken_over = False

    async def set_state(self, key: str, title: str, detail: str = "") -> None:
        self._state = DisplayState(key, title, detail)
        if not self.config.enabled or not self._taken_over:
            return
        async with self._lock:
            try:
                data = await asyncio.to_thread(self._render, self._state)
                await asyncio.to_thread(self._write_framebuffer, data)
                self._error = ""
            except Exception as exc:
                self._error = str(exc)
                LOGGER.exception("framebuffer render failed state=%s", key)

    def _take_over(self) -> None:
        framebuffer = Path(self.config.framebuffer)
        if not framebuffer.exists():
            raise FileNotFoundError(f"framebuffer not found: {framebuffer}")

        pid = self._read_vendor_pid()
        if pid is None:
            subprocess.run([self.config.vendor_service, "start"], check=False, timeout=10)
            time.sleep(1)
            pid = self._read_vendor_pid()
        if pid is None:
            raise RuntimeError("vendor GUI is not running; DRM scanout cannot be preserved")

        os.kill(pid, signal.SIGSTOP)
        self._vendor_pid = pid
        LOGGER.info("vendor GUI paused pid=%d", pid)

    def _restore_vendor_gui(self) -> None:
        if self._vendor_pid and _process_exists(self._vendor_pid):
            os.kill(self._vendor_pid, signal.SIGCONT)
        subprocess.run([self.config.vendor_service, "restart"], check=False, timeout=45)
        LOGGER.info("vendor GUI restored")
        self._vendor_pid = None

    def _read_vendor_pid(self) -> int | None:
        try:
            pid = int(Path(self.config.vendor_pidfile).read_text().strip())
        except (FileNotFoundError, ValueError):
            return None
        return pid if _process_exists(pid) else None

    def _render(self, state: DisplayState) -> bytes:
        from PIL import Image, ImageDraw, ImageFont

        rotation = self.config.rotation % 360
        if rotation not in {0, 90, 180, 270}:
            raise ValueError(f"unsupported display rotation: {self.config.rotation}")
        if rotation in {90, 270}:
            width, height = self.config.height, self.config.width
        else:
            width, height = self.config.width, self.config.height
        image = Image.new("RGB", (width, height), (16, 19, 22))
        draw = ImageDraw.Draw(image)
        accent = PALETTE.get(state.key, (156, 166, 175))
        white = (244, 247, 249)
        secondary = (174, 184, 191)
        muted = (106, 118, 127)
        panel = (27, 32, 36)
        large_font = bool(getattr(self.config, "large_font", True))
        show_ip = bool(getattr(self.config, "show_ip", True))

        font_header = ImageFont.truetype(self.config.font_medium, 18 if large_font else 17)
        font_ip_label = ImageFont.truetype(self.config.font_regular, 10)
        font_ip = ImageFont.truetype(self.config.font_medium, 15)
        font_title = _fit_font(ImageFont, self.config.font_medium, state.title, width - 128, 31 if large_font else 29, 20)
        font_detail = ImageFont.truetype(self.config.font_regular, 18 if large_font else 15)
        font_small = ImageFont.truetype(self.config.font_regular, 12 if large_font else 11)

        draw.rectangle((0, 0, width, 42), fill=(31, 37, 42))
        draw.ellipse((14, 16, 25, 27), fill=accent)
        draw.text((33, 9), "医疗智能网关", font=font_header, fill=white)

        if show_ip:
            ip_address = self.config.ip_address or _local_ipv4()
            draw.text((width - 176, 6), "设备 IP", font=font_ip_label, fill=muted)
            ip_box = draw.textbbox((0, 0), ip_address, font=font_ip)
            draw.text((width - 14 - (ip_box[2] - ip_box[0]), 18), ip_address, font=font_ip, fill=white)

        draw.rounded_rectangle((10, 52, width - 10, height - 10), radius=7, fill=panel, outline=accent, width=2)
        icon_x = 54
        icon_y = 100
        draw.ellipse((icon_x - 25, icon_y - 25, icon_x + 25, icon_y + 25), outline=accent, width=4)
        if state.key == "complete":
            draw.line((icon_x - 12, icon_y, icon_x - 3, icon_y + 10), fill=accent, width=4)
            draw.line((icon_x - 3, icon_y + 10, icon_x + 15, icon_y - 12), fill=accent, width=4)
        elif state.key == "error":
            draw.line((icon_x - 12, icon_y - 12, icon_x + 12, icon_y + 12), fill=accent, width=4)
            draw.line((icon_x + 12, icon_y - 12, icon_x - 12, icon_y + 12), fill=accent, width=4)
        elif state.key == "select_item":
            draw.text((icon_x - 8, icon_y - 16), "?", font=font_title, fill=accent)
        else:
            draw.ellipse((icon_x - 6, icon_y - 6, icon_x + 6, icon_y + 6), fill=accent)

        text_x = 92
        draw.text((text_x, 63), state.title, font=font_title, fill=white)
        detail_lines = _wrap_lines(draw, state.detail, font_detail, width - text_x - 20, max_lines=4)
        _draw_lines(draw, detail_lines, text_x + 1, 103, font_detail, secondary, line_height=21 if large_font else 18)

        state_label = {
            "connected": "服务启动完成",
            "waiting": "请扫描患者条码",
            "querying": "正在获取患者信息",
            "select_item": "等待按键选择项目",
            "processing": "请勿操作设备",
            "profile_wait": "等待右键确认",
            "usb_processing": "U盘处理中，请勿拔插",
            "complete": "本次任务已完成",
            "error": "请核对后重新扫码",
        }.get(state.key, "设备运行中")
        draw.ellipse((text_x + 1, height - 32, text_x + 9, height - 24), fill=accent)
        draw.text((text_x + 16, height - 36), state_label, font=font_small, fill=secondary)
        footer = "GLKVM Gateway"
        footer_box = draw.textbbox((0, 0), footer, font=font_small)
        draw.text((width - 18 - (footer_box[2] - footer_box[0]), height - 36), footer, font=font_small, fill=muted)

        if rotation:
            image = image.rotate(rotation, expand=True)
        if image.size != (self.config.width, self.config.height):
            raise ValueError(
                f"rotated frame size mismatch: {image.size} != "
                f"{(self.config.width, self.config.height)}"
            )
        return image.tobytes("raw", "BGRX")

    def _write_framebuffer(self, data: bytes) -> None:
        expected = self.config.width * self.config.height * 4
        if len(data) != expected:
            raise ValueError(f"invalid frame size: {len(data)} != {expected}")
        fd = os.open(self.config.framebuffer, os.O_WRONLY)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("framebuffer write returned zero bytes")
                view = view[written:]
        finally:
            os.close(fd)


def _draw_centered(draw: Any, text: str, font: Any, center_x: int, y: int, fill: Any) -> None:
    if not text:
        return
    box = draw.textbbox((0, 0), text, font=font)
    width = box[2] - box[0]
    draw.text((center_x - width // 2, y), text, font=font, fill=fill)


def _draw_lines(draw: Any, lines: list[str], x: int, y: int, font: Any, fill: Any, line_height: int) -> None:
    for index, line in enumerate(lines):
        draw.text((x, y + index * line_height), line, font=font, fill=fill)


def _wrap_lines(draw: Any, text: str, font: Any, max_width: int, max_lines: int) -> list[str]:
    result: list[str] = []
    for raw_line in str(text or "").splitlines() or [""]:
        current = ""
        for char in raw_line:
            candidate = current + char
            box = draw.textbbox((0, 0), candidate, font=font)
            if current and box[2] - box[0] > max_width:
                result.append(current)
                current = char
                if len(result) >= max_lines:
                    return _ellipsize_last(result, draw, font, max_width)
            else:
                current = candidate
        if current or raw_line == "":
            result.append(current)
        if len(result) >= max_lines:
            return _ellipsize_last(result, draw, font, max_width)
    return result[:max_lines]


def _ellipsize_last(lines: list[str], draw: Any, font: Any, max_width: int) -> list[str]:
    if not lines:
        return lines
    text = lines[-1]
    while text and draw.textbbox((0, 0), text + "...", font=font)[2] > max_width:
        text = text[:-1]
    lines[-1] = (text + "...") if text else "..."
    return lines


def _fit_font(image_font: Any, path: str, text: str, max_width: int, start: int, minimum: int) -> Any:
    size = start
    while size > minimum:
        font = image_font.truetype(path, size)
        if font.getlength(text) <= max_width:
            return font
        size -= 1
    return image_font.truetype(path, minimum)


def _process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _local_ipv4() -> str:
    try:
        import fcntl

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for interface in sorted(Path("/sys/class/net").iterdir()):
                if interface.name == "lo":
                    continue
                request = struct.pack("256s", interface.name.encode("ascii")[:15])
                try:
                    result = fcntl.ioctl(sock.fileno(), 0x8915, request)
                except OSError:
                    continue
                address = socket.inet_ntoa(result[20:24])
                if not address.startswith("127."):
                    return address
        finally:
            sock.close()
    except (ImportError, OSError):
        pass

    try:
        address = socket.gethostbyname(socket.gethostname())
        if not address.startswith("127."):
            return address
    except OSError:
        pass
    return "\u7f51\u7edc\u672a\u8fde\u63a5"
