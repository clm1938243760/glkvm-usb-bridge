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

        font_title = _fit_font(
            ImageFont,
            self.config.font_medium,
            state.title,
            width - (98 if width >= 300 else 18),
            35 if large_font else 31,
            20,
        )
        font_detail = ImageFont.truetype(self.config.font_regular, 18 if large_font else 15)
        font_small = ImageFont.truetype(self.config.font_regular, 12 if large_font else 11)
        ip_address = self.config.ip_address or _local_ipv4()
        footer_ip = ip_address if show_ip else ""

        panel_rect = (5, 5, width - 5, height - 5)
        draw.rounded_rectangle(panel_rect, radius=7, fill=panel, outline=accent, width=2)

        if state.key == "select_item":
            _draw_selection_state(
                draw,
                ImageFont,
                state,
                panel_rect,
                self.config.font_regular,
                self.config.font_medium,
                accent,
                white,
                secondary,
                muted,
                large_font,
                footer_ip,
            )
        else:
            compact = width < 260
            icon_x = width // 2 if compact else 49
            icon_y = 56 if compact else 68
            draw.ellipse((icon_x - 25, icon_y - 25, icon_x + 25, icon_y + 25), outline=accent, width=4)
            if state.key == "complete":
                draw.line((icon_x - 12, icon_y, icon_x - 3, icon_y + 10), fill=accent, width=4)
                draw.line((icon_x - 3, icon_y + 10, icon_x + 15, icon_y - 12), fill=accent, width=4)
            elif state.key == "error":
                draw.line((icon_x - 12, icon_y - 12, icon_x + 12, icon_y + 12), fill=accent, width=4)
                draw.line((icon_x + 12, icon_y - 12, icon_x - 12, icon_y + 12), fill=accent, width=4)
            else:
                draw.ellipse((icon_x - 6, icon_y - 6, icon_x + 6, icon_y + 6), fill=accent)

            if compact:
                title_y = icon_y + 36
                _draw_centered(draw, state.title, font_title, width // 2, title_y, white)
                detail_lines = _wrap_lines(draw, state.detail, font_detail, width - 22, max_lines=6)
                _draw_lines(draw, detail_lines, 12, title_y + 38, font_detail, secondary, line_height=22 if large_font else 19)
            else:
                text_x = 86
                draw.text((text_x, 22), state.title, font=font_title, fill=white)
                detail_lines = _wrap_lines(draw, state.detail, font_detail, width - text_x - 14, max_lines=5)
                _draw_lines(draw, detail_lines, text_x + 1, 68, font_detail, secondary, line_height=23 if large_font else 19)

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
        if state.key != "select_item":
            footer_x = 12
            draw.ellipse((footer_x, height - 23, footer_x + 8, height - 15), fill=accent)
            draw.text((footer_x + 15, height - 27), state_label, font=font_small, fill=secondary)
            _draw_footer_ip(draw, footer_ip, font_small, width, height, muted)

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


def _draw_selection_state(
    draw: Any,
    image_font: Any,
    state: DisplayState,
    panel_rect: tuple[int, int, int, int],
    regular_font_path: str,
    medium_font_path: str,
    accent: tuple[int, int, int],
    white: tuple[int, int, int],
    secondary: tuple[int, int, int],
    muted: tuple[int, int, int],
    large_font: bool,
    footer_text: str = "",
) -> None:
    left, top, right, bottom = panel_rect
    width = right - left
    height = bottom - top
    compact = height <= 150
    content_left = left + (8 if compact else 10)
    content_right = right - (8 if compact else 10)
    content_width = max(40, content_right - content_left)
    header, choices, hint = _parse_selection_detail(state.detail)

    title_font = _fit_font(image_font, medium_font_path, state.title, content_width, 25 if large_font else 22, 16)
    patient_font = image_font.truetype(regular_font_path, 15 if compact else 16)
    hint_font = image_font.truetype(medium_font_path, 13 if compact else 14)
    small_font = image_font.truetype(regular_font_path, 11)

    y = top + (5 if compact else 9)
    draw.text((content_left, y), state.title, font=title_font, fill=white)
    y += _font_height(draw, title_font, state.title) + (3 if compact else 4)

    patient_lines = _wrap_lines(draw, header, patient_font, content_width, max_lines=1 if compact else 2)
    _draw_lines(draw, patient_lines, content_left, y, patient_font, secondary, line_height=17)
    y += max(1, len(patient_lines)) * 17 + (3 if compact else 5)

    hint_text = hint or "上键切换 / 右键确定"
    hint_height = _font_height(draw, hint_font, hint_text)
    footer_width = draw.textbbox((0, 0), footer_text, font=small_font)[2] if footer_text else 0
    footer_reserved = footer_width + 18 if footer_text and width >= 300 else 0
    hint_y = bottom - hint_height - (8 if compact else 10)
    if footer_text and width < 300:
        hint_y -= 15
    list_bottom = hint_y - (5 if compact else 8)
    available = max(18, list_bottom - y)

    if choices:
        row_gap = 4 if compact else 6
        min_row_height = 22 if compact else 32
        preferred_row_height = 30 if compact else 48
        max_visible = max(1, (available + row_gap) // (min_row_height + row_gap))
        selected_pos = next((index for index, choice in enumerate(choices) if choice[0]), 0)
        visible_count = min(len(choices), max_visible)
        start = max(0, min(selected_pos, len(choices) - visible_count))
        visible_choices = choices[start : start + visible_count]
        row_height = min(
            preferred_row_height,
            max(min_row_height, (available - row_gap * max(len(visible_choices) - 1, 0)) // max(len(visible_choices), 1)),
        )
        choice_font_size = max(13, min(21 if not compact else 17, row_height - 8))
        choice_font = image_font.truetype(medium_font_path, choice_font_size)
        number_font = image_font.truetype(medium_font_path, max(11, choice_font_size - 1))
        more_font = image_font.truetype(regular_font_path, 10)

        if start > 0:
            draw.text((content_right - 18, y - 2), "...", font=more_font, fill=muted)
        for selected, number, label in visible_choices:
            row_fill = _mix_color(accent, (16, 19, 22), 0.34) if selected else (34, 40, 45)
            outline = accent if selected else (45, 52, 58)
            text_fill = white if selected else secondary
            number_fill = white if selected else accent
            row_rect = (content_left, y, content_right, y + row_height)
            draw.rounded_rectangle(row_rect, radius=5, fill=row_fill, outline=outline, width=1)
            number_text = f"{number}."
            number_y = y + max(1, (row_height - _font_height(draw, number_font, number_text)) // 2 - 1)
            draw.text((content_left + 7, number_y), number_text, font=number_font, fill=number_fill)
            label_x = content_left + (34 if compact else 42)
            label_width = max(20, content_right - label_x - 7)
            label_font = _fit_font(image_font, medium_font_path, label, label_width, choice_font_size, 11)
            label_text = _ellipsize_text(draw, label, label_font, label_width)
            label_y = y + max(1, (row_height - _font_height(draw, label_font, label_text)) // 2 - 1)
            draw.text((label_x, label_y), label_text, font=label_font, fill=text_fill)
            y += row_height + row_gap
        if start + visible_count < len(choices):
            draw.text((content_right - 18, max(top + 2, list_bottom - 12)), "...", font=more_font, fill=muted)
    else:
        draw.text((content_left, y), "未找到可选项目", font=patient_font, fill=secondary)

    hint_box = draw.textbbox((0, 0), hint_text, font=hint_font)
    hint_width = hint_box[2] - hint_box[0]
    hint_right = max(content_left + 90, content_right - footer_reserved)
    hint_bottom = bottom - 7 if width >= 300 else hint_y + hint_height + 6
    hint_rect = (content_left, hint_y - 4, hint_right, hint_bottom)
    draw.rounded_rectangle(hint_rect, radius=5, fill=(36, 39, 36), outline=_mix_color(accent, (16, 19, 22), 0.55), width=1)
    hint_area_width = hint_right - content_left
    draw.text((content_left + max(6, (hint_area_width - hint_width) // 2), hint_y), hint_text, font=hint_font, fill=accent)
    _draw_footer_ip(draw, footer_text, small_font, right + 5, bottom + 5, muted)


def _parse_selection_detail(detail: str) -> tuple[str, list[tuple[bool, str, str]], str]:
    lines = [line.rstrip() for line in str(detail or "").splitlines() if line.strip()]
    if not lines:
        return "", [], "上键切换 / 右键确定"
    header = lines[0].strip()
    hint = lines[-1].strip() if len(lines) > 1 else "上键切换 / 右键确定"
    choice_lines = lines[1:-1] if len(lines) > 2 else []
    choices: list[tuple[bool, str, str]] = []
    for fallback_number, raw in enumerate(choice_lines, start=1):
        text = raw.strip()
        selected = text.startswith(">")
        if selected:
            text = text[1:].strip()
        number, label = _split_choice_label(text, fallback_number)
        choices.append((selected, number, label))
    return header, choices, hint


def _split_choice_label(text: str, fallback_number: int) -> tuple[str, str]:
    stripped = text.strip()
    prefix = ""
    rest = stripped
    if "." in stripped:
        maybe_number, maybe_rest = stripped.split(".", 1)
        if maybe_number.strip().isdigit():
            prefix = maybe_number.strip()
            rest = maybe_rest.strip()
    if not prefix:
        prefix = str(fallback_number)
    return prefix, rest or stripped


def _font_height(draw: Any, font: Any, sample: str = "Ag") -> int:
    box = draw.textbbox((0, 0), sample or "Ag", font=font)
    return max(1, box[3] - box[1])


def _mix_color(a: tuple[int, int, int], b: tuple[int, int, int], amount_a: float) -> tuple[int, int, int]:
    amount_b = 1.0 - amount_a
    return tuple(max(0, min(255, int(a[index] * amount_a + b[index] * amount_b))) for index in range(3))


def _ellipsize_text(draw: Any, text: str, font: Any, max_width: int) -> str:
    if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
        return text
    shortened = text
    while shortened and draw.textbbox((0, 0), shortened + "...", font=font)[2] > max_width:
        shortened = shortened[:-1]
    return (shortened + "...") if shortened else "..."


def _draw_footer_ip(draw: Any, text: str, font: Any, width: int, height: int, fill: Any) -> None:
    if not text:
        return
    box = draw.textbbox((0, 0), text, font=font)
    text_width = box[2] - box[0]
    draw.text((width - 12 - text_width, height - 27), text, font=font, fill=fill)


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
