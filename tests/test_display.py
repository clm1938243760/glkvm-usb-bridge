from __future__ import annotations

import unittest
from types import SimpleNamespace

from glkvm_gateway.display import DisplayState, FramebufferDisplay


class DisplayRenderTests(unittest.TestCase):
    def test_all_states_render_exact_framebuffer_size(self) -> None:
        config = SimpleNamespace(
            enabled=True,
            framebuffer="/dev/fb0",
            width=180,
            height=456,
            rotation=90,
            ip_address="192.168.20.253",
            font_regular="C:/Windows/Fonts/arial.ttf",
            font_medium="C:/Windows/Fonts/arial.ttf",
            vendor_service="/etc/init.d/S39gl-kvm-gui",
            vendor_pidfile="/var/run/gl_kvm_gui.pid",
            startup_seconds=1.8,
            result_seconds=3.0,
        )
        display = FramebufferDisplay(config)
        for key, title in (
            ("connected", "Agent connected"),
            ("waiting", "Waiting for patient"),
            ("querying", "Querying"),
            ("processing", "Processing"),
            ("complete", "Complete"),
            ("error", "Failed"),
        ):
            with self.subTest(key=key):
                data = display._render(DisplayState(key, title, "Status detail"))
                self.assertEqual(len(data), 180 * 456 * 4)


if __name__ == "__main__":
    unittest.main()
