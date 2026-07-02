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

    def test_selection_state_renders_without_overflow_for_common_rotations(self) -> None:
        detail = "\n".join(
            [
                "王大壮 P2607020002",
                "  1. 人体成分检查",
                "> 2. 食道动力检查项目",
                "  3. 备用超长项目名称用于验证不会重叠",
                "上键切换 / 右键确定",
            ]
        )
        for rotation in (90, 180):
            with self.subTest(rotation=rotation):
                config = SimpleNamespace(
                    enabled=True,
                    framebuffer="/dev/fb0",
                    width=180,
                    height=456,
                    rotation=rotation,
                    ip_address="192.168.20.253",
                    font_regular="C:/Windows/Fonts/arial.ttf",
                    font_medium="C:/Windows/Fonts/arial.ttf",
                    vendor_service="/etc/init.d/S39gl-kvm-gui",
                    vendor_pidfile="/var/run/gl_kvm_gui.pid",
                    startup_seconds=1.8,
                    result_seconds=3.0,
                    large_font=True,
                    show_ip=True,
                    show_profile=True,
                )
                display = FramebufferDisplay(config)
                data = display._render(DisplayState("select_item", "选择检查项目", detail))
                self.assertEqual(len(data), 180 * 456 * 4)


if __name__ == "__main__":
    unittest.main()
