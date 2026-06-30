from __future__ import annotations

import tempfile
import unittest
import sys
import types
from pathlib import Path

from glkvm_gateway.config import load_config


class ConfigProfileTests(unittest.TestCase):
    def test_loads_bodypass_profile_and_workflow_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text(
                """
device:
  id: test
  type: BodyPass
hid:
  template_path: /tmp/bodypass.json
workflow:
  patient_code_min_length: 8
  selection_timeout_seconds: 45
profiles:
  enabled: true
  active: bodypass
  items:
    - id: bodypass
      display_name: BodyPass
      device_type_aliases: [BodyPass, 人体成分检查]
      template_path: /tmp/bodypass.json
msc:
  detach_before_read: true
  read_method: fat_image
""",
                encoding="utf-8",
            )
            original_yaml = sys.modules.get("yaml")
            yaml = types.ModuleType("yaml")
            yaml.safe_load = lambda text: {
                "device": {"id": "test", "type": "BodyPass"},
                "hid": {"template_path": "/tmp/bodypass.json"},
                "workflow": {"patient_code_min_length": 8, "selection_timeout_seconds": 45},
                "profiles": {
                    "enabled": True,
                    "active": "bodypass",
                    "items": [
                        {
                            "id": "bodypass",
                            "display_name": "BodyPass",
                            "device_type_aliases": ["BodyPass", "人体成分检查"],
                            "template_path": "/tmp/bodypass.json",
                        }
                    ],
                },
                "msc": {"detach_before_read": True, "read_method": "fat_image"},
            }
            sys.modules["yaml"] = yaml
            try:
                config = load_config(path)
            finally:
                if original_yaml is None:
                    sys.modules.pop("yaml", None)
                else:
                    sys.modules["yaml"] = original_yaml

            self.assertEqual(config.workflow.patient_code_min_length, 8)
            self.assertEqual(config.workflow.selection_timeout_seconds, 45)
            self.assertEqual(config.profiles.active, "bodypass")
            self.assertEqual(config.profiles.items[0].display_name, "BodyPass")
            self.assertIn("人体成分检查", config.profiles.items[0].device_type_aliases)
            self.assertTrue(config.msc.detach_before_read)
            self.assertEqual(config.msc.read_method, "fat_image")


if __name__ == "__main__":
    unittest.main()
