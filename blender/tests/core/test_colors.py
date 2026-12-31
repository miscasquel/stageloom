import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from blender.stageloom.core import colors  # noqa: E402

VECTORS = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "protocol", "color-vectors.json")
)


class ColorVectorTests(unittest.TestCase):
    def test_shared_linear_srgb_vectors(self):
        with open(VECTORS, encoding="utf-8") as stream:
            cases = json.load(stream)
        for case in cases:
            for index, (value, expected) in enumerate(
                zip(case["linear"], case["srgb"])
            ):
                actual = colors.linear_to_srgb(value) if index < 3 else value
                self.assertAlmostEqual(actual, expected, places=9)
            self.assertEqual(
                colors.linear_to_srgb_bytes(case["linear"]), case["bytes"]
            )
            for actual, expected in zip(
                colors.srgb_bytes_to_linear(case["bytes"]),
                case["linear_roundtrip"],
            ):
                self.assertAlmostEqual(actual, expected, places=12)


if __name__ == "__main__":
    unittest.main()
