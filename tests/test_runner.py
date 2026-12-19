"""Test foreground launch arguments without running a real scanner bridge."""
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "run-local.sh"


class RunnerTest(unittest.TestCase):
    def test_uses_scoped_loopback_and_preserves_path_spaces(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "scan config"
            config.mkdir()
            (config / "pixma.conf").touch()
            bridge = root / "fake bridge"
            bridge.write_text(
                "#!/bin/bash\nprintf '%s\\n' \"$SANE_CONFIG_DIR\" \"$@\"\n"
            )
            bridge.chmod(0o700)
            result = subprocess.run(["/bin/bash", str(SCRIPT), str(config), str(bridge)],
                                    text=True, capture_output=True, check=True)
            self.assertEqual(result.stdout.splitlines(), [
                str(config.resolve()), "--interface=lo0", "--listen-port=18612",
                "--web-interface=false", "--hotplug=false", "--network-hotplug=true",
                "--job-timeout=600", "--disclose-version=false",
            ])

    def test_missing_config_fails_before_start(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(["/bin/bash", str(SCRIPT), directory],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("pixma.conf", result.stderr)

    def test_missing_executable_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pixma.conf").touch()
            result = subprocess.run(["/bin/bash", str(SCRIPT), directory, str(root / "missing")],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("not executable", result.stderr)


if __name__ == "__main__":
    unittest.main()
