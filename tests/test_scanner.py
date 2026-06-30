from __future__ import annotations

import unittest
from types import SimpleNamespace

from glkvm_gateway.scanner import _score_device


class FakeEcodes:
    EV_KEY = 1
    KEY_ENTER = 28
    KEY_0 = 11
    KEY_1 = 2
    KEY_A = 30
    KEY_Z = 44


class FakeDevice:
    def __init__(self, name: str, phys: str, vendor: int, product: int, keys: set[int]) -> None:
        self.path = "/dev/input/event7"
        self.name = name
        self.phys = phys
        self.info = SimpleNamespace(vendor=vendor, product=product)
        self._keys = keys

    def capabilities(self):
        return {FakeEcodes.EV_KEY: list(self._keys)}


class BrokenNameDevice:
    def __init__(self, keys: set[int]) -> None:
        self.path = "/dev/input/event8"
        self.phys = "usb-ff540000.usb-1/input0"
        self.info = SimpleNamespace(vendor=0x1234, product=0x5678)
        self._keys = keys

    @property
    def name(self) -> str:
        raise UnicodeDecodeError("utf-8", b"\xe8", 0, 1, "invalid continuation byte")

    def capabilities(self):
        return {FakeEcodes.EV_KEY: list(self._keys)}


def scanner_config(**overrides):
    values = {
        "enabled": True,
        "event_device": "",
        "min_length": 8,
        "terminator_keys": ["KEY_ENTER"],
        "name_contains": "",
        "vendor_id": None,
        "product_id": None,
        "reconnect_seconds": 2.0,
        "max_inter_key_ms": 300,
        "exclusive_grab": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class ScannerDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.keyboard_keys = {
            FakeEcodes.KEY_ENTER,
            FakeEcodes.KEY_0,
            FakeEcodes.KEY_1,
            FakeEcodes.KEY_A,
            FakeEcodes.KEY_Z,
        }

    def test_usbkey_scanner_is_preferred(self) -> None:
        device = FakeDevice("USBKey Module", "usb-ff540000.usb-1/input0", 0x1234, 0x5678, self.keyboard_keys)
        result = _score_device(device, scanner_config(), FakeEcodes)
        self.assertIsNotNone(result)
        self.assertGreaterEqual(result.score, 70)

    def test_vendor_and_product_filter(self) -> None:
        device = FakeDevice("Barcode Scanner", "usb-1/input0", 0x1234, 0x5678, self.keyboard_keys)
        self.assertIsNone(_score_device(device, scanner_config(vendor_id=0x9999), FakeEcodes))
        self.assertIsNotNone(
            _score_device(device, scanner_config(vendor_id=0x1234, product_id=0x5678), FakeEcodes)
        )

    def test_non_keyboard_is_rejected(self) -> None:
        device = FakeDevice("GPIO Buttons", "gpio-keys/input0", 0, 0, {FakeEcodes.KEY_ENTER})
        self.assertIsNone(_score_device(device, scanner_config(), FakeEcodes))

    def test_non_utf8_device_name_does_not_break_scoring(self) -> None:
        device = BrokenNameDevice(self.keyboard_keys)
        result = _score_device(device, scanner_config(), FakeEcodes)
        self.assertIsNotNone(result)
        self.assertEqual(result.name, "")


if __name__ == "__main__":
    unittest.main()
