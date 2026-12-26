"""Windows process lifetime checks using only isolated, synthetic children."""
import _winapi
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

import channel


PYTHON = [sys.executable, "-B", "-S", "-c"]
POWERSHELL32 = Path(os.environ["WINDIR"]) / "SysWOW64/WindowsPowerShell/v1.0/powershell.exe"


class BridgeGuardTests(unittest.TestCase):
    def setUp(self):
        self.name = "Global\\scanner_test_" + uuid.uuid4().hex
        self.enterContext(patch.object(channel, "BRIDGE_GUARD_NAME", self.name))

    def assert_busy(self):
        with patch.object(subprocess, "Popen") as launch:
            with self.assertRaisesRegex(RuntimeError, "bridge is active"):
                channel._start_bridge([*PYTHON, "pass"])
            launch.assert_not_called()

    def assert_available(self):
        with channel._start_bridge([*PYTHON, "pass"]) as child:
            try:
                self.assertEqual(child.wait(timeout=5), 0)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_close_timeout_keeps_guard_until_child_exits(self):
        # Substitute the command at the process boundary, even if start()
        # accidentally bypasses the guard. Never pass device arguments to Popen.
        popen = subprocess.Popen

        def synthetic_child(args, **kwargs):
            return popen([*PYTHON, "import time; time.sleep(10)"], **kwargs)

        with patch.object(channel, "SLOT", 4096):
            ring = channel.LocalRing()
        try:
            with patch.object(subprocess, "Popen", synthetic_child):
                ring.start("ScanTwenty")
            wait = ring.proc.wait
            with patch.object(ring.proc, "wait", lambda timeout: wait(timeout=0.03)):
                with self.assertRaises(subprocess.TimeoutExpired):
                    ring.close()
            self.assert_busy()
        finally:
            if ring.proc is not None:
                ring.proc.kill()
                ring.proc.wait(timeout=5)
                ring.reader.join(timeout=5)
            if not ring.area.closed:
                ring.close()
        self.assertFalse(ring.reader.is_alive())
        self.assert_available()

    def test_failed_launch_releases_guard(self):
        with self.assertRaises(FileNotFoundError):
            channel._start_bridge([str(channel.HERE / (uuid.uuid4().hex + ".exe"))])
        self.assert_available()

    @unittest.skipUnless(POWERSHELL32.is_file(), "32-bit Windows PowerShell unavailable")
    def test_32bit_child_keeps_guard_after_parent_exit(self):
        # The helper exits immediately. Signal and reap only its synthetic child.
        helper = """
import channel, os, sys
channel.BRIDGE_GUARD_NAME = sys.argv[1]
child = channel._start_bridge(sys.argv[2:])
print(child.pid, flush=True)
os._exit(0)
"""
        ready = _winapi.CreateEventW(0, True, False, self.name + "_ready")
        self.addCleanup(_winapi.CloseHandle, ready)
        stop = _winapi.CreateEventW(0, True, False, self.name + "_stop")
        self.addCleanup(_winapi.CloseHandle, stop)
        command = (
            "if ([IntPtr]::Size -ne 4) { exit 1 }; "
            f"[void][Threading.EventWaitHandle]::OpenExisting('{self.name}_ready').Set(); "
            f"[void][Threading.EventWaitHandle]::OpenExisting('{self.name}_stop').WaitOne(10000)"
        )
        result = subprocess.run(
            [*PYTHON, helper, self.name, str(POWERSHELL32), "-NoProfile", "-NonInteractive",
             "-Sta", "-Command", command], cwd=channel.HERE, capture_output=True,
            check=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        child = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, int(result.stdout))
        self.addCleanup(_winapi.CloseHandle, child)
        try:
            self.assertEqual(_winapi.WaitForSingleObject(ready, 5000), _winapi.WAIT_OBJECT_0)
            self.assert_busy()
        finally:
            _winapi.SetEvent(stop)
            self.assertEqual(_winapi.WaitForSingleObject(child, 5000), _winapi.WAIT_OBJECT_0)
        self.assert_available()
