from __future__ import annotations

import asyncio
import json
import ssl
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, TCPConnector

from .config import GlkvmApiConfig, ScreenshotConfig


class GlkvmClient:
    def __init__(self, config: ScreenshotConfig, api_config: GlkvmApiConfig) -> None:
        self.config = config
        self.api_config = api_config
        self._session: ClientSession | None = None
        self._token: str | None = None
        self._lock = asyncio.Lock()
        Path(config.output_dir).mkdir(parents=True, exist_ok=True)

    async def snapshot(self) -> bytes:
        if not self.config.enabled:
            raise RuntimeError("screenshot disabled")
        async with self._lock:
            for attempt in range(2):
                session = await self._ensure_session()
                if not self._token:
                    self._token = await self._login(session)
                async with session.get(self.config.endpoint, headers=self._auth_headers()) as resp:
                    data = await resp.read()
                    if resp.status == 401 and attempt == 0:
                        self._token = None
                        continue
                    if not 200 <= resp.status < 300:
                        raise RuntimeError(f"snapshot HTTP {resp.status}: {data[:200]!r}")
                break
        if not data.startswith(b"\xff\xd8"):
            raise RuntimeError(f"snapshot is not jpeg: {data[:32]!r}")
        return data

    async def save_snapshot(self, name: str = "latest.jpg") -> Path:
        path = Path(self.config.output_dir) / name
        path.write_bytes(await self.snapshot())
        return path

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
        self._session = None
        self._token = None

    async def _ensure_session(self) -> ClientSession:
        if not self.api_config.enabled:
            raise RuntimeError("glkvm api disabled")
        if not self.api_config.password:
            raise RuntimeError("glkvm api password is empty")
        if self._session is None or self._session.closed:
            timeout = ClientTimeout(total=self.config.timeout_seconds)
            self._session = ClientSession(timeout=timeout, connector=TCPConnector(ssl=self._ssl_context()))
            self._token = None
        return self._session

    async def _login(self, session: ClientSession) -> str:
        url = f"{self.api_config.base_url}/api/auth/login"
        async with session.post(
            url,
            data={"user": self.api_config.username, "passwd": self.api_config.password},
        ) as resp:
            text = await resp.text()
            if not 200 <= resp.status < 300:
                raise RuntimeError(f"glkvm login HTTP {resp.status}: {text[:200]}")
        try:
            return str(json.loads(text)["result"]["token"])
        except Exception as exc:
            raise RuntimeError(f"glkvm login response has no token: {text[:200]}") from exc

    def _auth_headers(self) -> dict[str, str]:
        return {"Cookie": f"auth_token={self._token}"}

    def _ssl_context(self):
        endpoint = self.config.endpoint
        if endpoint.startswith("https://") and not self.config.verify_tls:
            return ssl._create_unverified_context()
        return None
