"""Offline transfer evidence and synthetic IPC. Never launch a scanner or PowerShell."""
import _winapi
import io
import queue
import struct
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch
import uuid

import channel
from scan_plan import DEFAULT_SHEETS, MAX_FACES, MAX_SHEETS


PYTHON = [sys.executable, "-B", "-S", "-c"]
# Independent sender, with a small counter in place of each transfer. This
# child has no driver, launcher, profile, image or scanner dependencies.
SENDER = """
import _winapi as api, ctypes as c, mmap, os, struct, sys
key, first, total, wait, stall = sys.argv[1:]
kernel = c.WinDLL('kernel32')
kernel.OpenSemaphoreW.argtypes = (c.c_ulong, c.c_int, c.c_wchar_p)
kernel.OpenSemaphoreW.restype = c.c_void_p
kernel.ReleaseSemaphore.argtypes = (c.c_void_p, c.c_long, c.c_void_p)
owner = int(os.environ['FI_RECEIVER_HANDLE'])
stop = api.OpenEventW(api.SYNCHRONIZE, False, key+'Stop')
request = api.OpenEventW(2, False, key+'Request')
permit = api.OpenEventW(api.SYNCHRONIZE, False, key+'Permit')
empty = kernel.OpenSemaphoreW(api.SYNCHRONIZE, False, key+'Empty')
full = kernel.OpenSemaphoreW(2, False, key+'Full')
area = mmap.mmap(-1, 256, tagname=key)
def acquire(handle):
    result = api.WaitForMultipleObjects([stop, owner, handle], False, int(wait))
    if result == 1 and stall == 'owner':
        api.SetEvent(api.OpenEventW(2, False, key+'Done'))
        sys.exit(0)
    if result != 2:
        print({0:'stop', 1:'owner', api.WAIT_TIMEOUT:'timeout'}[result], flush=True)
        sys.exit(2)
for n in range(int(first), int(total)+1):
    acquire(empty)
    api.SetEvent(request)
    print('request '+str(n), flush=True)
    acquire(permit)
    if stall == 'yes':
        print('stall', flush=True)
        acquire(permit)
    print('issued '+str(n), flush=True)
    struct.pack_into('<iiqqq', area, 0, n, 55, 1, 2, 3)
    assert kernel.ReleaseSemaphore(full, 1, None)
"""


def transcript(sheets, total):
    # Include diagnostics to exercise the real reader's allowlist.
    count = -1 if sheets is None else sheets * 2
    output = ["Identity omitted", "Open 0", "cap omitted", f"XferCount {count}",
              "CLOCK 123 1000 simulated", "enable 0"]
    for n in range(1, total + 1):
        remaining = 0 if n == total else 65535 if n % 2 else total - n
        output.extend(["xfer=6", f"TIMING {n} {n-1} {n} {n}",
                       f"EndXfer 0 count={remaining}"])
    output.extend(["disable 0", f"disabled_ms={total + 1}"])
    if sheets is None:
        output.append("FeederLoaded 0")
    output.append("Close 0")
    ring = channel.LocalRing.__new__(channel.LocalRing)
    ring.sheets, ring.last, ring.returncode = sheets, total, 0
    ring.lines = []
    stream = io.BytesIO(("\n".join(output) + "\n").encode("ascii"))
    channel.log(stream, ring.lines)
    return ring


class TransportTests(unittest.TestCase):
    def sender(self, *, first=1, total=4, wait=4000, stall=False):
        self.enterContext(patch.object(channel, "SLOT", 256))
        self.enterContext(patch.object(channel, "BRIDGE_GUARD_NAME", "Local\\test_" + uuid.uuid4().hex))
        ring = channel.LocalRing(None)
        ring.last = first - 1
        ring.proc = channel._start_bridge([*PYTHON, SENDER, ring.key, str(first), str(total),
                                           str(wait), "yes" if stall else "no"])
        messages = queue.Queue()

        def reader():
            with ring.proc.stdout as output:
                for line in output:
                    text = line.decode().strip()
                    ring.lines.append(text)
                    messages.put(text)
        ring.reader = threading.Thread(target=reader, daemon=True)
        ring.reader.start()
        self.addCleanup(ring.close)
        return ring, lambda: messages.get(timeout=5)

    def test_counts_are_validated_before_allocating_or_launching(self):
        with patch.object(channel.mmap, "mmap") as allocate, \
                patch.object(channel.subprocess, "Popen") as launch:
            for value in (True, False, 0, -1, 1.5, "20", MAX_SHEETS + 1):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    channel.LocalRing(value)
            allocate.assert_not_called()
            launch.assert_not_called()

    def test_one_mocked_bridge_request_per_plan(self):
        for args, value in (((), str(DEFAULT_SHEETS)), ((1,), "1"), ((110,), "110"),
                            ((MAX_SHEETS,), str(MAX_SHEETS)), ((None,), "all")):
            with self.subTest(args=args), patch.object(channel.mmap, "mmap"), \
                    patch.object(channel, "_start_bridge") as start, \
                    patch.object(channel.subprocess, "Popen", side_effect=AssertionError) as launch:
                start.return_value.stdout = io.BytesIO()
                ring = channel.LocalRing(*args)
                try:
                    with self.assertRaises(RuntimeError):
                        ring.start("Archive")
                    ring.start("ScanTwenty")
                    with self.assertRaises(RuntimeError):
                        ring.start("ScanTwenty")
                    start.assert_called_once()
                    self.assertEqual(start.call_args.args[0][-4:], ["-Mode", "ScanTwenty", "-Sheets", value])
                finally:
                    ring.close()
                launch.assert_not_called()

    def test_no_prefetch_before_first_get_or_after_consumer_stops(self):
        ring, message = self.sender()
        self.assertEqual(message(), "request 1")
        self.assertEqual(_winapi.WaitForSingleObject(ring.full, 25), _winapi.WAIT_TIMEOUT)
        self.assertEqual(ring.get(0)[1], (1, 2, 3))
        self.assertEqual(message(), "issued 1")
        self.assertEqual(message(), "request 2")
        self.assertEqual(_winapi.WaitForSingleObject(ring.full, 25), _winapi.WAIT_TIMEOUT)
        self.assertEqual(struct.unpack_from("<i", ring.area)[0], 1)
        ring.close()
        self.assertEqual(message(), "stop")
        self.assertNotEqual(ring.returncode, 0)
        self.assertNotIn("issued 2", ring.lines)

    def test_storage_failure_while_waiting_never_grants_the_next_request(self):
        ring, message = self.sender()
        self.assertEqual(message(), "request 1")
        failed = threading.Event()
        reserve = Mock()
        wait = _winapi.WaitForMultipleObjects

        def fail_before_grant(*args):
            signal = wait(*args)
            if signal == 3:
                failed.set()
            return signal

        with patch.object(_winapi, "WaitForMultipleObjects", fail_before_grant):
            with self.assertRaisesRegex(RuntimeError, "Storage stopped"):
                ring.get(0, storage_failed=failed, before_grant=reserve)
        reserve.assert_not_called()
        ring.close()
        self.assertEqual(message(), "stop")
        self.assertNotIn("issued 1", ring.lines)
        self.assertEqual(ring.last, 0)

    def test_write_failure_during_reservation_prevents_permission(self):
        ring, message = self.sender()
        self.assertEqual(message(), "request 1")
        failed = threading.Event()
        with self.assertRaisesRegex(RuntimeError, "Storage stopped"):
            ring.get(0, storage_failed=failed, before_grant=failed.set)
        self.assertTrue(failed.is_set())
        self.assertEqual(message(), "stop")
        self.assertNotIn("issued 1", ring.lines)
        self.assertEqual(_winapi.WaitForSingleObject(ring.permit, 0), _winapi.WAIT_TIMEOUT)

    def test_reservation_exception_stops_first_or_later_face_without_a_permit(self):
        for received in (0, 2):
            with self.subTest(received=received):
                ring, message = self.sender()
                for i in range(received):
                    self.assertEqual(message(), f"request {i+1}")
                    ring.get(i)
                    self.assertEqual(message(), f"issued {i+1}")
                self.assertEqual(message(), f"request {received+1}")
                error = OSError("storage full")
                reserve = Mock(side_effect=error)
                with self.assertRaises(OSError) as raised:
                    ring.get(received, before_grant=reserve)
                self.assertIs(raised.exception, error)
                reserve.assert_called_once_with()
                self.assertEqual(message(), "stop")
                self.assertEqual(ring.last, received)
                self.assertNotIn(f"issued {received+1}", ring.lines)
                self.assertEqual(_winapi.WaitForSingleObject(ring.permit, 0), _winapi.WAIT_TIMEOUT)
                ring.close()
                self.assertIsNone(ring.returncode)

    def test_reservation_time_does_not_shorten_transfer_wait(self):
        ring, message = self.sender()
        self.assertEqual(message(), "request 1")
        clock = Mock(return_value=100)
        wait = _winapi.WaitForMultipleObjects
        def reserve():
            clock.return_value += 24
        with patch.object(channel, "clock", clock), \
                patch.object(_winapi, "WaitForMultipleObjects", wraps=wait) as waits:
            ring.get(0, before_grant=reserve)
        self.assertEqual([item.args[-1] for item in waits.call_args_list], [45000, 45000])
        self.assertEqual(message(), "issued 1")

    def test_sender_timeout_without_permission(self):
        ring, message = self.sender(wait=50)
        self.assertEqual(message(), "request 1")
        self.assertEqual(message(), "timeout")
        self.assertEqual(ring.proc.wait(timeout=5), 2)
        self.assertIsNone(ring.get(0))
        self.assertEqual(_winapi.WaitForSingleObject(ring.permit, 0), _winapi.WAIT_TIMEOUT)
        ring.close()
        self.assertNotEqual(ring.returncode, 0)
        self.assertNotIn("issued 1", ring.lines)

    def test_timeout_aborts_the_session_and_does_not_retry(self):
        ring, message = self.sender(stall=True)
        self.assertEqual(message(), "request 1")
        with patch.object(channel, "TRANSFER_TIMEOUT", .1), self.assertRaises(TimeoutError):
            ring.get(0)
        with self.assertRaisesRegex(RuntimeError, "inactive"):
            ring.get(0)
        self.assertEqual(message(), "stall")
        self.assertEqual(message(), "stop")
        ring.close()
        self.assertIsNone(ring.returncode)

    def test_only_one_request_can_be_in_flight_and_close_wakes_both_sides(self):
        ring, message = self.sender(stall=True)
        self.assertEqual(message(), "request 1")
        result = queue.Queue()
        def receive():
            try:
                ring.get(0)
            except RuntimeError as exc:
                result.put(str(exc))
        worker = threading.Thread(target=receive, daemon=True)
        worker.start()
        self.assertEqual(message(), "stall")
        with self.assertRaisesRegex(RuntimeError, "concurrent"):
            ring.get(0)
        ring.close()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result.get(timeout=1), "transfer stopped")
        self.assertEqual(message(), "stop")
        self.assertNotIn("issued 1", ring.lines)

    def test_one_permission_per_face_and_no_reservation_at_eof_when_storage_is_full(self):
        ring, message = self.sender()
        reserve = Mock()
        for n in range(1, 5):
            self.assertEqual(message(), f"request {n}")
            self.assertEqual(ring.get(n - 1, before_grant=reserve)[1], (1, 2, 3))
            self.assertEqual(reserve.call_count, n)
            self.assertEqual(message(), f"issued {n}")
            self.assertEqual(struct.unpack_from("<i", ring.area)[0], n)
        reserve.side_effect = OSError("no space for another face")
        self.assertIsNone(ring.get(4, before_grant=reserve))
        self.assertEqual(reserve.call_count, 4)
        self.assertEqual(_winapi.WaitForSingleObject(ring.permit, 0), _winapi.WAIT_TIMEOUT)
        ring.close()
        self.assertEqual(ring.returncode, 0)

    def test_parent_exit_wakes_child_without_a_transfer(self):
        # The helper disappears without setting Stop. Keep the local IPC
        # objects alive here, so only the inherited process handle can wake it.
        helper = """
import channel, os, sys
channel.BRIDGE_GUARD_NAME = sys.argv[1]
child = channel._start_bridge(sys.argv[2:])
print(child.pid, child.stdout.readline().decode().strip(), flush=True)
os._exit(0)
"""
        with patch.object(channel, "SLOT", 256):
            ring = channel.LocalRing(None)
        self.addCleanup(ring.close)
        # Use an independent event to observe the child after its stdout closes.
        done = _winapi.CreateEventW(0, True, False, ring.key + "Done")
        self.addCleanup(_winapi.CloseHandle, done)
        result = subprocess.run([*PYTHON, helper, ring.key + "Guard", *PYTHON, SENDER,
                                 ring.key, "1", "1", "4000", "owner"], cwd=channel.HERE,
                                capture_output=True, check=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertIn(b"request 1", result.stdout)
        self.assertEqual(_winapi.WaitForSingleObject(done, 3000), 0)
        self.assertEqual(_winapi.WaitForSingleObject(ring.full, 0), _winapi.WAIT_TIMEOUT)

    def test_eof_drains_last_slot_after_exit_without_an_extra_permit(self):
        for total in (2, MAX_FACES):
            with self.subTest(total=total):
                ring, message = self.sender(first=total, total=total)
                self.assertEqual(message(), f"request {total}")
                signal = _winapi.SetEvent
                def publish_before_wait(handle):
                    signal(handle)
                    if handle == ring.permit:
                        ring.proc.wait(timeout=5)
                with patch.object(_winapi, "SetEvent", publish_before_wait):
                    self.assertEqual(ring.get(total - 1)[1], (1, 2, 3))
                reserve = Mock(side_effect=AssertionError("unexpected reservation"))
                self.assertIsNone(ring.get(total, before_grant=reserve))
                reserve.assert_not_called()
                self.assertEqual(ring.last, total)
                self.assertEqual(_winapi.WaitForSingleObject(ring.permit, 0), _winapi.WAIT_TIMEOUT)
                ring.close()
                self.assertEqual(ring.returncode, 0)

    def test_failed_exit_wait_or_extra_slot_cannot_be_eof(self):
        for signal, error in ((OSError(), OSError), (1, RuntimeError), (3, RuntimeError)):
            with patch.object(channel, "SLOT", 256), \
                    patch.object(_winapi, "WaitForMultipleObjects", side_effect=[signal]):
                ring = channel.LocalRing(None)
                ring.last, ring.proc, ring.reader = MAX_FACES, Mock(), Mock()
                ring.reader.is_alive.return_value = False
                self.addCleanup(ring.close)
                with self.assertRaises(error):
                    ring.get(MAX_FACES)
                self.assertEqual(_winapi.WaitForSingleObject(ring.permit, 0), _winapi.WAIT_TIMEOUT)

    def test_fixed_count_and_empty_feeder_can_finish_duplex(self):
        for sheets, total in ((1, 2), (20, 40), (110, 220), (MAX_SHEETS, MAX_FACES),
                              (None, 2), (None, 222), (None, MAX_FACES)):
            with self.subTest(sheets=sheets, total=total):
                info = transcript(sheets, total).measure(True)
                self.assertIs(info["closed"], True)
                self.assertEqual(info["pending"], 0)
                self.assertEqual(len(info["transfers"]), total)
                if sheets is None:
                    self.assertIs(info["feeder_empty"], True)
                else:
                    self.assertNotIn("feeder_empty", info)

    def test_unconfirmed_or_incomplete_transfers_are_held(self):
        for sheets, total in ((None, 0), (None, 3), (None, MAX_FACES + 2), (3, 4), (1, 4)):
            with self.subTest(sheets=sheets, total=total), self.assertRaises(RuntimeError):
                transcript(sheets, total).measure(True)
        for attr, value in (("last", 2), ("last", 6), ("returncode", None), ("returncode", 1)):
            with self.subTest(attr=attr, value=value), self.assertRaises(RuntimeError):
                ring = transcript(None, 4)
                setattr(ring, attr, value)
                ring.measure(True)
        with self.assertRaises(RuntimeError):
            transcript(None, 4).measure(False)

    def test_unknown_pending_only_in_middle_and_ordered_evidence_required(self):
        for before, after in (
            ("XferCount -1", []),
            ("XferCount -1", ["XferCount 4"]),
            ("XferCount -1", ["XferCount 65535"]),
            ("CLOCK 123 1000 simulated", ["CLOCK 123 0 simulated"]),
            ("xfer=6", ["xfer=1"]),
            ("TIMING 2 1 2 2", ["TIMING 1 1 2 2"]),
            ("TIMING 2 1 2 2", ["TIMING 2 0 2 2"]),
            ("TIMING 2 1 2 2", ["TIMING 2 1 3 2"]),
            ("EndXfer 0 count=65535", ["EndXfer 0 count=0"]),
            ("EndXfer 0 count=65535", ["EndXfer 0 count=65536"]),
            ("EndXfer 0 count=2", ["EndXfer 0 count=3"]),
            ("EndXfer 0 count=0", ["EndXfer 1 count=0"]),
            ("EndXfer 0 count=0", ["EndXfer 0 count=65535"]),
            ("EndXfer 0 count=0", ["EndXfer 0 count=1"]),
            ("disable 0", ["reset 0", "disable 0"]),
            ("disable 0", ["disable 1"]),
            ("disabled_ms=5", ["disabled_ms=3"]),
            ("FeederLoaded 0", []),
            ("FeederLoaded 0", ["FeederLoaded 1"]),
            ("FeederLoaded 0", ["FeederLoaded -999"]),
            ("Close 0", ["Close 1", "Close 0"]),
        ):
            with self.subTest(before=before, after=after), self.assertRaises(RuntimeError):
                ring = transcript(None, 4)
                pos = ring.lines.index(before)
                ring.lines[pos:pos + 1] = after
                ring.measure(True)
        for first, second in (("FeederLoaded 0", "disable 0"), ("FeederLoaded 0", "Close 0"),
                              ("TIMING 2 1 2 2", "EndXfer 0 count=2")):
            with self.subTest(first=first, second=second), self.assertRaises(RuntimeError):
                ring = transcript(None, 4)
                i, j = ring.lines.index(first), ring.lines.index(second)
                ring.lines[i], ring.lines[j] = ring.lines[j], ring.lines[i]
                ring.measure(True)
