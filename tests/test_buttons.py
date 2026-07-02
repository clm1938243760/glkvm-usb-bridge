from __future__ import annotations

import unittest
from types import SimpleNamespace

from glkvm_gateway.buttons import _score_device


class FakeEcodes:
    EV_KEY = 1
    KEY_UP = 103
    KEY_DOWN = 108
    KEY_ENTER = 28


class FakeDevice:
    def __init__(self, name: str, phys: str, vendor: int, product: int, keys: set[int]) -> None:
        self.path = "/dev/input/event9"
        self.name = name
        self.phys = phys
        self.info = SimpleNamespace(vendor=vendor, product=product)
        self._keys = keys

    def capabilities(self):
        return {FakeEcodes.EV_KEY: list(self._keys)}


def button_config(**overrides):
    values = {
        "enabled": True,
        "event_device": "",
        "name_contains": "",
        "vendor_id": None,
        "product_id": None,
        "next_key": "KEY_UP",
        "confirm_key": "KEY_DOWN",
        "reconnect_seconds": 2.0,
        "debounce_ms": 150,
        "exclusive_grab": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class ButtonDiscoveryTests(unittest.TestCase):
    def test_device_with_up_and_down_keys_is_candidate(self) -> None:
        device = FakeDevice("USB Button Keyboard", "usb-1/input0", 0x1234, 0x5678, {FakeEcodes.KEY_UP, FakeEcodes.KEY_DOWN})

        result = _score_device(device, button_config(), FakeEcodes)

        self.assertIsNotNone(result)
        self.assertGreaterEqual(result.score, 60)

    def test_device_missing_confirm_key_is_rejected(self) -> None:
        device = FakeDevice("USB Button Keyboard", "usb-1/input0", 0x1234, 0x5678, {FakeEcodes.KEY_UP})

        self.assertIsNone(_score_device(device, button_config(), FakeEcodes))

    def test_vendor_filter(self) -> None:
        device = FakeDevice("USB Button Keyboard", "usb-1/input0", 0x1234, 0x5678, {FakeEcodes.KEY_UP, FakeEcodes.KEY_DOWN})

        self.assertIsNone(_score_device(device, button_config(vendor_id=0x9999), FakeEcodes))
        self.assertIsNotNone(_score_device(device, button_config(vendor_id=0x1234), FakeEcodes))

    def test_dedicated_lckey_scores_above_scanner_keyboard(self) -> None:
        lckey = FakeDevice("LCTECH LCKEY", "usb-1.4/input0", 0x1189, 0x8890, {FakeEcodes.KEY_UP, FakeEcodes.KEY_DOWN})
        scanner = FakeDevice("USBKey Chip USBKey Module", "usb-1.3/input0", 0x2F50, 0x0301, {FakeEcodes.KEY_UP, FakeEcodes.KEY_DOWN})

        lckey_score = _score_device(lckey, button_config(), FakeEcodes)
        scanner_score = _score_device(scanner, button_config(), FakeEcodes)

        self.assertIsNotNone(lckey_score)
        self.assertIsNotNone(scanner_score)
        self.assertGreater(lckey_score.score, scanner_score.score)


if __name__ == "__main__":
    unittest.main()
