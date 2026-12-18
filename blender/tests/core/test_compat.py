"""Shared vocabulary for the add-on/plugin version handshake (protocol §8)."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blender.stageloom.core import compat  # noqa: E402

CASES = json.loads((ROOT / "protocol" / "compat-cases.json").read_text(encoding="utf-8"))


class CompatibilityPolicyTests(unittest.TestCase):
    def test_shared_cases_match_both_fields(self):
        for index, case in enumerate(CASES):
            with self.subTest(index=index, case=case):
                result = compat.evaluate(case["local"], case["peer"])
                self.assertEqual(result.outcome, case["outcome"])
                self.assertEqual(result.compatible, case["compatible"])
                self.assertEqual(result.warning, case["warning"])

    def test_floor_version(self):
        self.assertEqual(compat.floor_version("0.9.0"), "0.7.0")
        self.assertEqual(compat.floor_version("1.3.0"), "1.1.0")
        self.assertEqual(compat.floor_version("1.0.0"), "1.0.0")
        self.assertEqual(compat.floor_version("0.1.0"), "0.0.0")

    def test_parse_rejects_noncanonical(self):
        for text in ("", "1", "1.2", "1.2.3.4", "v1.2.3", "01.2.3", "1.2.-3",
                     "1.2.3\n", " 1.2.3", "2147483648.0.0"):
            with self.subTest(text=text):
                self.assertIsNone(compat.parse_version(text))
        for value in (None, 1, ["1.2.3"]):
            self.assertIsNone(compat.parse_version(value))
        self.assertEqual(compat.parse_version("1.2.3"), (1, 2, 3))

    def test_invalid_local_version_is_an_error(self):
        with self.assertRaises(ValueError):
            compat.evaluate("bad", "0.9.0")

    def test_app_version_matches_manifest(self):
        manifest = ROOT / "blender" / "stageloom" / "blender_manifest.toml"
        version = None
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.startswith("version = "):
                version = line.split('"', 2)[1]
                break
        self.assertEqual(compat.APP_VERSION, version)
        self.assertEqual(compat.HANDSHAKE_CAPABILITY, "handshake/1")


if __name__ == "__main__":
    unittest.main()
