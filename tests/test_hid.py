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

from glkvm_gateway.hid import CAPS_LOCK_KEY_CODE, SCROLL_LOCK_KEY_CODE, HidController, _caps_lock_led_on, _key_for_char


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

    async def test_patient_id_field_confirms_caps_lock_again(self) -> None:
        hid = FakeHidController(hid_config(ensure_caps_lock=True))

        await hid.execute_form(
            {
                "eventClassList": [
                    {"clickType": 1, "field": "patient_id", "value": "P001", "x": 10, "y": 20}
                ]
            }
        )

        self.assertEqual(hid.calls, [("caps",), ("caps",), ("input", "P001", 10, 20)])

    async def test_execute_form_calls_after_event_after_each_action(self) -> None:
        hid = FakeHidController(hid_config(action_delay_ms=0))
        seen = []

        async def after_event(event, task):
            seen.append((event["index"], task["title"]))

        await hid.execute_form(
            {
                "title": "bodypass",
                "eventClassList": [
                    {"index": 6, "clickType": 0, "x": 10, "y": 20, "wait_ms": 0},
                ],
            },
            after_event=after_event,
        )

        self.assertEqual(seen, [(6, "bodypass")])

    def test_caps_lock_key_mapping_does_not_shift_uppercase_letters(self) -> None:
        self.assertEqual(_key_for_char("P", caps_lock_on=False), (0x02, 0x13))
        self.assertEqual(_key_for_char("P", caps_lock_on=True), (0, 0x13))
        self.assertEqual(_key_for_char("p", caps_lock_on=True), (0x02, 0x13))
        self.assertEqual(_key_for_char("2", caps_lock_on=True), (0, 0x1F))

    def test_caps_lock_led_bit(self) -> None:
        self.assertFalse(_caps_lock_led_on(0x00))
        self.assertTrue(_caps_lock_led_on(0x02))
        self.assertTrue(_caps_lock_led_on(0x03))


class LedHidController(HidController):
    def __init__(self, read_states=(), wait_states=(), refresh_states=()):
        super().__init__(hid_config(ensure_caps_lock=True, caps_lock_wait_ms=0))
        self.read_states = list(read_states)
        self.wait_states = list(wait_states)
        self.refresh_states = list(refresh_states)
        self.pressed = []
        self.refreshed = 0

    async def _read_keyboard_led_state(self):
        if self.read_states:
            return self.read_states.pop(0)
        return None

    async def _wait_keyboard_led_report(self, timeout_seconds: float):
        if self.wait_states:
            return self.wait_states.pop(0)
        return None

    async def _refresh_keyboard_led_state(self):
        self.refreshed += 1
        if self.refresh_states:
            return self.refresh_states.pop(0)
        return None

    async def press_key(self, mod: int, code: int) -> None:
        self.pressed.append((mod, code))


class CapsLockLedTests(unittest.IsolatedAsyncioTestCase):
    async def test_caps_lock_led_on_does_not_press_key(self) -> None:
        hid = LedHidController(read_states=[0x02])

        await hid.ensure_caps_lock_on_windows()

        self.assertEqual(hid.pressed, [])
        self.assertEqual(hid.refreshed, 0)
        self.assertTrue(hid._caps_lock_assumed_on)

    async def test_caps_lock_led_off_presses_caps_lock_once(self) -> None:
        hid = LedHidController(read_states=[0x00], wait_states=[0x02])

        await hid.ensure_caps_lock_on_windows()

        self.assertEqual(hid.pressed, [(0, CAPS_LOCK_KEY_CODE)])
        self.assertTrue(hid._caps_lock_assumed_on)

    async def test_stale_cached_led_state_is_not_trusted(self) -> None:
        hid = LedHidController(read_states=[None], refresh_states=[0x00], wait_states=[0x02])
        hid._keyboard_led_state = 0x02

        await hid.ensure_caps_lock_on_windows()

        self.assertEqual(hid.refreshed, 1)
        self.assertEqual(hid.pressed, [(0, CAPS_LOCK_KEY_CODE)])
        self.assertTrue(hid._caps_lock_assumed_on)

    async def test_unknown_led_refreshes_after_toggle(self) -> None:
        hid = LedHidController(read_states=[None], refresh_states=[0x00, 0x02], wait_states=[None])

        await hid.ensure_caps_lock_on_windows()

        self.assertEqual(hid.refreshed, 2)
        self.assertEqual(hid.pressed, [(0, CAPS_LOCK_KEY_CODE)])
        self.assertTrue(hid._caps_lock_assumed_on)


class ScrollRefreshHidController(HidController):
    def __init__(self, states):
        super().__init__(hid_config(ensure_caps_lock=True, caps_lock_wait_ms=0))
        self.states = list(states)
        self.pressed = []

    async def _wait_keyboard_led_report(self, timeout_seconds: float):
        if self.states:
            return self.states.pop(0)
        return None

    async def press_key(self, mod: int, code: int) -> None:
        self.pressed.append((mod, code))


class ScrollLockRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_toggles_scroll_lock_twice_and_returns_latest_led(self) -> None:
        hid = ScrollRefreshHidController([0x06, 0x02])

        state = await hid._refresh_keyboard_led_state()

        self.assertEqual(state, 0x02)
        self.assertEqual(hid.pressed, [(0, SCROLL_LOCK_KEY_CODE), (0, SCROLL_LOCK_KEY_CODE)])


if __name__ == "__main__":
    unittest.main()
