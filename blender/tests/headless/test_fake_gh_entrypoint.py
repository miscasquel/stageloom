"""The fake_gh CLI entry point must propagate main()'s exit code."""

import os
import socket
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
FAKE_GH = os.path.join(ROOT, "tools", "fake_gh", "fake_gh.py")


def _closed_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeGhEntryPointTests(unittest.TestCase):
    def test_connect_failure_exits_nonzero(self):
        result = subprocess.run(
            [
                sys.executable,
                FAKE_GH,
                "--port",
                str(_closed_port()),
                "--stage",
                "exit-test",
                "--connect-attempts",
                "1",
            ],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("could not connect", result.stdout)


if __name__ == "__main__":
    unittest.main()
