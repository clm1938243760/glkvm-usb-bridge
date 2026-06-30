from __future__ import annotations

import unittest
import sys
import types
from types import SimpleNamespace

if "aiohttp" not in sys.modules:
    aiohttp = types.ModuleType("aiohttp")
    aiohttp.ClientSession = object
    aiohttp.ClientTimeout = object
    aiohttp.TCPConnector = object
    aiohttp.WSMsgType = SimpleNamespace(CLOSED="closed", ERROR="error")
    sys.modules["aiohttp"] = aiohttp

from glkvm_gateway.hid import HidController


def hid_config(**overrides):
    values = {
        "enabled": True,
        "keyboard_device": "/dev/hidg0",
        "mouse_device": "/dev/hidg1",
        "mouse_mode": "glkvm_ws",
        "screen_width": 1920,
        "screen_height": 1080,
        "action_delay_ms": 0,
        "start_delay_ms": 0,
        "non_ascii_mode": "powershell",
        "powershell_wait_ms": 0,
        "non_ascii_focus_clicks": 1,
        "non_ascii_focus_click_interval_ms": 0,
        "ensure_caps_lock": False,
        "caps_lock_wait_ms": 0,
        "template_path": "unused.json",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class FakeHidController(HidController):
    def __init__(self, config):
        super().__init__(config)
        self.calls = []

    async def ensure_caps_lock_on_windows(self) -> None:
        self.calls.append(("caps",))

    async def click(self, x: int, y: int) -> None:
        self.calls.append(("click", x, y))

    async def input_text(self, text: str, x: int, y: int) -> None:
        self.calls.append(("input", text, x, y))


class HidControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_execute_form_enables_caps_lock_before_events(self) -> None:
        hid = FakeHidController(hid_config(ensure_caps_lock=True))

        await hid.execute_form({"eventClassList": [{"clickType": 0, "x": 10, "y": 20}]})

        self.assertEqual(hid.calls, [("caps",), ("click", 10, 20)])

    async def test_execute_form_skips_caps_lock_when_disabled(self) -> None:
        hid = FakeHidController(hid_config(ensure_caps_lock=False))

        await hid.execute_form({"eventClassList": [{"clickType": 0, "x": 10, "y": 20}]})

        self.assertEqual(hid.calls, [("click", 10, 20)])

    async def test_patient_id_field_enables_caps_lock_again(self) -> None:
        hid = FakeHidController(hid_config(ensure_caps_lock=True))

        await hid.execute_form(
            {
                "eventClassList": [
                    {"clickType": 1, "field": "patient_id", "value": "P001", "x": 10, "y": 20}
                ]
            }
        )

        self.assertEqual(hid.calls, [("caps",), ("caps",), ("input", "P001", 10, 20)])


if __name__ == "__main__":
    unittest.main()
