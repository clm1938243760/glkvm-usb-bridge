from __future__ import annotations

import asyncio
import json
import logging
import ssl
from urllib.parse import urlsplit, urlunsplit

from aiohttp import ClientSession, ClientTimeout, TCPConnector, WSMsgType

from .config import GlkvmApiConfig

LOGGER = logging.getLogger(__name__)


class GlkvmWsMouse:
    def __init__(self, config: GlkvmApiConfig, screen_width: int, screen_height: int) -> None:
        self.config = config
        self.screen_width = max(1, screen_width)
        self.screen_height = max(1, screen_height)
        self._session: ClientSession | None = None
        self._token: str | None = None
        self._ws = None
        self._reader_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()
        self._mouse_output_set = False

    async def click(self, x: int, y: int) -> None:
        async with self._send_lock:
            for attempt in range(2):
                try:
                    ws = await self._ensure_ws()
                    packet, ax, ay = self._move_packet(x, y)
                    LOGGER.info("glkvm ws mouse click pixel=(%d,%d) mapped=(%d,%d)", x, y, ax, ay)
                    await ws.send_bytes(packet)
                    await asyncio.sleep(0.06)
                    await ws.send_bytes(self._button_packet("left", True))
                    await asyncio.sleep(0.08)
                    await ws.send_bytes(self._button_packet("left", False))
                    return
                except Exception:
                    await self._reset_ws()
                    if attempt:
                        raise

    async def _ensure_ws(self):
        async with self._connect_lock:
            if not self.config.enabled:
                raise RuntimeError("glkvm api disabled")
            if not self.config.password:
                raise RuntimeError("glkvm api password is empty")
            if self._session is None or self._session.closed:
                timeout = ClientTimeout(total=self.config.timeout_seconds)
                self._session = ClientSession(timeout=timeout, connector=TCPConnector(ssl=self._ssl_context()))
                self._token = None
                self._mouse_output_set = False
            if not self._token:
                self._token = await self._login()
            if not self._mouse_output_set:
                await self._set_mouse_output()
                self._mouse_output_set = True
            if self._ws is None or self._ws.closed:
                self._ws = await self._session.ws_connect(self._ws_url(), headers=self._auth_headers(), ssl=self._ssl_context())
                self._reader_task = asyncio.create_task(self._reader_loop())
                self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
            return self._ws

    async def _login(self) -> str:
        assert self._session is not None
        url = f"{self.config.base_url}/api/auth/login"
        async with self._session.post(url, data={"user": self.config.username, "passwd": self.config.password}) as resp:
            text = await resp.text()
            if not 200 <= resp.status < 300:
                raise RuntimeError(f"glkvm login HTTP {resp.status}: {text[:200]}")
        try:
            token = json.loads(text)["result"]["token"]
        except Exception as exc:
            raise RuntimeError(f"glkvm login response has no token: {text[:200]}") from exc
        LOGGER.info("glkvm login ok token_len=%d", len(token))
        return str(token)

    async def _set_mouse_output(self) -> None:
        assert self._session is not None
        url = f"{self.config.base_url}/api/hid/set_params"
        async with self._session.post(url, params={"mouse_output": self.config.mouse_output}, headers=self._auth_headers()) as resp:
            text = await resp.text()
            if not 200 <= resp.status < 300:
                raise RuntimeError(f"glkvm set mouse output HTTP {resp.status}: {text[:200]}")
        LOGGER.info("glkvm mouse_output=%s", self.config.mouse_output)

    async def _reader_loop(self) -> None:
        try:
            while self._ws is not None and not self._ws.closed:
                msg = await self._ws.receive()
                if msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                    return
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except json.JSONDecodeError:
                        continue
                    if data.get("event_type") == "hid":
                        mouse = (data.get("event") or {}).get("mouse")
                        LOGGER.debug("glkvm hid state mouse=%s", mouse)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.debug("glkvm ws reader stopped", exc_info=True)

    async def _heartbeat_loop(self) -> None:
        try:
            while self._ws is not None and not self._ws.closed:
                await asyncio.sleep(2.0)
                await self._ws.send_str(json.dumps({"event_type": "ping", "event": {}}))
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.debug("glkvm ws heartbeat stopped", exc_info=True)

    async def _reset_ws(self) -> None:
        for task in (self._reader_task, self._heartbeat_task):
            if task is not None:
                task.cancel()
        self._reader_task = None
        self._heartbeat_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
        self._ws = None

    async def close(self) -> None:
        await self._reset_ws()
        if self._session is not None:
            await self._session.close()
        self._session = None

    def _auth_headers(self) -> dict[str, str]:
        return {"Cookie": f"auth_token={self._token}"}

    def _ssl_context(self):
        if self.config.base_url.startswith("https://") and not self.config.verify_tls:
            return ssl._create_unverified_context()
        return None

    def _ws_url(self) -> str:
        parts = urlsplit(self.config.base_url)
        scheme = "wss" if parts.scheme == "https" else "ws"
        return urlunsplit((scheme, parts.netloc, "/api/ws", "", ""))

    def _move_packet(self, x: int, y: int) -> tuple[bytes, int, int]:
        ax = self._pixel_to_s16(x, self.screen_width)
        ay = self._pixel_to_s16(y, self.screen_height)
        return bytes([3]) + self._s16be(ax) + self._s16be(ay), ax, ay

    @staticmethod
    def _button_packet(name: str, down: bool) -> bytes:
        return bytes([2, 1 if down else 0]) + name.encode("ascii")

    @staticmethod
    def _pixel_to_s16(value: int, size: int) -> int:
        mapped = round(value / size * 65535 - 32768)
        return max(-32768, min(32767, mapped))

    @staticmethod
    def _s16be(value: int) -> bytes:
        unsigned = value & 0xFFFF
        return bytes([(unsigned >> 8) & 0xFF, unsigned & 0xFF])
