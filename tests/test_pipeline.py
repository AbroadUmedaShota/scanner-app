"""Small synthetic integration cases. No scanner, captured pages or network."""
from compression import zstd
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

import cv2 as cv
import numpy as np

import fast_batch
import side_check
import storage
import verify_fast
from channel import LocalRing, key_for


def images(marker):
    """Asymmetric face marks, except for two consecutive identical blank faces."""
    pages = []
    for n in range(1, 41):
        pixels = np.full((24, 32, 3), 255, np.uint8)
        if n not in (5, 6):
            x = 3 if n % 2 else 21
            pixels[2:10, x:x + 6] = (n, n // 2, 0)
        if n == 1:
            pixels[15, :, 0] = np.frombuffer(marker.encode("ascii"), np.uint8)
        pages.append(cv.imencode(".bmp", pixels)[1].tobytes())
    return pages


def tiny_correction(bmp):
    # Replace the fixed scanner geometry, keeping encoding and persistence real.
    pixels = cv.imdecode(np.frombuffer(bmp, np.uint8), cv.IMREAD_COLOR)
    return pixels, dict(source_dims=[32, 24], matrix=[[1, 0, 0], [0, 1, 0]],
                        angle=0, scale=1, outside=0, angle_review=False)


class SyntheticSource:
    def __init__(self, pages, *, events=None, closed=True, pending=0, fault=None):
        self.pages = pages
        self.events = list(range(1, len(pages) + 1)) if events is None else events
        self.closed = closed
        self.pending = pending
        self.fault = fault
        self.starts = self.closes = 0
        self.lines = []

    def start(self, mode):
        self.starts += 1
        if mode != "Synthetic" or self.starts != 1:
            raise AssertionError("Unexpected acquisition")
        self.started = time.perf_counter()

    def get(self, index):
        if self.fault and index == 29:
            raise self.fault
        if index >= len(self.events):
            return None
        event = self.events[index]
        return self.pages[index % len(self.pages)], (1, 2, 3), event

    def close(self):
        self.closes += 1

    def measure(self, live):
        if live or self.closes != 1:
            raise AssertionError("Invalid close")
        return dict(start=self.started, hz=10**9, closed=self.closed, pending=self.pending,
                    physical_scan=False, last_transfer_sec=0, disabled_sec=0,
                    transfers=[[n, 0, 0, 0] for n in self.events])


class BufferedSource(SyntheticSource):
    """A second transport materializes each payload from a buffered stream."""
    def get(self, index):
        packet = super().get(index)
        if packet is not None:
            bmp, ticks, event = packet
            return io.BytesIO(bmp).read(), ticks, event


def manifest(folder):
    return json.loads((folder / "run.json").read_text(encoding="utf8"))


def snapshot(folder):
    return {file.relative_to(folder): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in folder.rglob("*") if file.is_file()}


def short_deadline_for(stalled):
    """Exercise the actual timeout without shortening deadlines on unrelated disk I/O."""
    bounded = fast_batch._bounded

    def limit_one(operation, *args, **kwargs):
        if operation is stalled:
            kwargs["limit"] = 1
        return bounded(operation, *args, **kwargs)

    return patch.object(fast_batch, "_bounded", limit_one)


class TransferEvidenceTests(unittest.TestCase):
    def test_only_a_complete_ordered_lifecycle_confirms_closure(self):
        # Construct just the log parser. Never initialize the device transport.
        ring = LocalRing.__new__(LocalRing)
        ring.returncode = 0
        ring.sheets, ring.last = 20, 40
        valid = ["Open 0", "XferCount 40", "CLOCK 10 1000 simulated", "enable 0"]
        for n in range(1, 41):
            valid.extend(["xfer=6", f"TIMING {n} {n-1} {n-1} {n}",
                          f"EndXfer 0 count={40 - n}"])
        valid.extend(["disable 0", "disabled_ms=41", "Close 0"])
        ring.lines = valid
        timing = ring.measure(True)
        self.assertIs(timing["closed"], True)
        self.assertEqual(timing["pending"], 0)
        for case, old, replacement in (
            ("no end", "EndXfer 0 count=0", []),
            ("early zero", "EndXfer 0 count=3", ["EndXfer 0 count=0"]),
            ("missing count", "EndXfer 0 count=0", ["EndXfer 0"]),
            ("still pending", "EndXfer 0 count=0", ["EndXfer 0 count=1"]),
            ("transfer failed", "xfer=6", ["xfer=1"]),
            ("disable missing", "disable 0", []),
            ("disabled early", "enable 0", ["disable 0", "enable 0"]),
            ("missing close", "Close 0", []),
            ("failure and retry", "Close 0", ["Close 1", "Close 0"]),
        ):
            with self.subTest(case=case):
                pos = valid.index(old)
                ring.lines = valid[:pos] + replacement + valid[pos + 1:]
                with self.assertRaises(RuntimeError):
                    ring.measure(True)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.marker = uuid.uuid4().hex
        self.pages = images(self.marker)
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())) / self.marker
        self.enterContext(patch.dict(os.environ, FI_DATA_DIR=str(self.data)))
        self.console = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(self.console))
        self.enterContext(patch.object(fast_batch, "correct", tiny_correction))
        self.enterContext(patch.object(side_check, "extract", lambda _: dict(valid=False)))
        for obj, attr in ((fast_batch, "LocalRing"), (socket.socket, "connect")):
            guard = self.enterContext(patch.object(obj, attr, side_effect=AssertionError(attr)))
            self.addCleanup(guard.assert_not_called)

    def acquire(self, source):
        dest = fast_batch.run("Synthetic", source=source)
        self.assertEqual((source.starts, source.closes), (1, 1))
        self.assertEqual(dest.parent.resolve(), self.data.resolve())
        self.assertEqual(manifest(dest)["mode"], "Synthetic")
        return dest

    def held(self, dest):
        before = snapshot(dest)
        self.assertFalse(verify_fast.status(dest)["replay_allowed"])
        with self.assertRaises(ValueError):
            verify_fast.verify(dest)
        with self.assertRaises(ValueError):
            fast_batch.run("Archive", dest.name)
        self.assertEqual(snapshot(dest), before)

    def assert_complete(self, dest):
        verify_fast.verify(dest)
        batch = manifest(dest)
        self.assertTrue(batch["transfer_and_write_complete"])
        self.assertTrue(batch["source_closed_ok"])
        self.assertTrue(batch["raw_complete"])
        self.assertEqual(len(batch["faces"]), 40)
        report = (dest / "side-check.html").read_text(encoding="utf8")
        for i, row in enumerate(batch["faces"]):
            key = key_for(i)
            self.assertEqual((row["n"], row["id"]), (i + 1, key))
            raw = (dest / "raw" / (key + ".bmp.zst")).read_bytes()
            png = (dest / "png" / (key + ".png")).read_bytes()
            self.assertEqual(zstd.decompress(raw), self.pages[i])
            self.assertEqual(hashlib.sha256(raw).hexdigest(), row["raw_sha256"])
            self.assertEqual(hashlib.sha256(png).hexdigest(), row["png_sha256"])
            self.assertIn("png/" + key + ".png", report)
        return [row["png_sha256"] for row in batch["faces"]]

    def test_two_transports_and_replay_preserve_order_and_duplicate_blanks(self):
        first = self.acquire(SyntheticSource(self.pages))
        baseline = self.assert_complete(first)
        self.assertEqual(baseline[4], baseline[5])
        self.assertIn([5, 6], manifest(first)["duplicate_content"])
        self.assertTrue(manifest(first)["side_check"]["review_required"])
        before = snapshot(first)
        second = self.acquire(BufferedSource(self.pages))
        self.assertEqual(self.assert_complete(second), baseline)
        replay = fast_batch.run("Archive", first.name)
        self.assertEqual(self.assert_complete(replay), baseline)
        self.assertEqual(len({first, second, replay}), 3)
        self.assertEqual(snapshot(first), before)

    def test_ambiguous_sequence_or_unconfirmed_close(self):
        for case, options in {
            "short": dict(events=list(range(1, 40))),
            "extra": dict(events=list(range(1, 42))),
            "repeated": dict(events=[1, 1, *range(3, 41)]),
            "gap": dict(events=[1, 3, *range(4, 42)]),
            "no close": dict(closed=False),
            "unknown remaining": dict(pending=None),
        }.items():
            with self.subTest(case=case):
                dest = self.acquire(SyntheticSource(self.pages, **options))
                batch = manifest(dest)
                self.assertFalse(batch["transfer_and_write_complete"])
                if case in ("repeated", "gap"):
                    self.assertEqual(len(batch["faces"]), 1)
                self.held(dest)

    def test_interrupt_after_sheet_15_front(self):
        for fault in (OSError("double feed"), EOFError("empty"), ConnectionError(), TimeoutError()):
            with self.subTest(fault=type(fault).__name__):
                dest = self.acquire(SyntheticSource(self.pages, fault=fault, closed=False))
                status = verify_fast.status(dest)
                self.assertEqual(status["raw"], list(range(1, 30)))
                self.assertEqual(status["missing"], list(range(30, 41)))
                self.held(dest)
                if isinstance(fault, EOFError):
                    before = snapshot(dest)
                    new = SyntheticSource(self.pages)
                    child = fast_batch.run("Synthetic", source=new, resume_from=dest.name)
                    self.assertEqual(new.starts, 1)
                    self.assertNotEqual(child.name, dest.name)
                    self.assertEqual(manifest(child)["resume_from"], dest.name)
                    self.assert_complete(child)
                    self.assertEqual(snapshot(dest), before)

    def test_silent_close_is_bounded_and_on_hold(self):
        # Isolate the timeout from full-batch disk latency. A separate 40-face
        # case returns an explicit negative closure acknowledgment.
        source = SyntheticSource(self.pages[:1])
        release = threading.Event()
        timed_out = threading.Event()
        close = source.close

        def stalled_close():
            close()
            if not release.wait(30):
                timed_out.set()

        source.close = stalled_close
        try:
            with short_deadline_for(stalled_close):
                dest = self.acquire(source)
        finally:
            release.set()
        self.assertFalse(timed_out.is_set(), "Caller failed to bound close()")
        self.assertFalse(manifest(dest)["source_closed_ok"])
        self.held(dest)

    def test_unresponsive_first_receipt_never_publishes_a_summary(self):
        source = SyntheticSource(self.pages)
        release = threading.Event()
        timed_out = threading.Event()
        entered = threading.Event()

        def stalled_receipt(dest, row):
            entered.set()
            if not release.wait(30):
                timed_out.set()

        try:
            with short_deadline_for(stalled_receipt), \
                    patch.object(storage, "received", stalled_receipt):
                dest = fast_batch.run("Synthetic", source=source)
        finally:
            release.set()
        self.assertTrue(entered.is_set())
        self.assertFalse(timed_out.is_set(), "Caller failed to bound received()")
        self.assertEqual((source.starts, source.closes), (1, 1))
        self.assertFalse((dest / "run.json").exists())
        self.held(dest)

    def test_capacity_preflight_never_starts_acquisition(self):
        for usage in (storage.shutil.disk_usage(self.data.parent)._replace(free=0), OSError()):
            source = SyntheticSource(self.pages)
            with self.subTest(usage=type(usage).__name__), \
                    patch.object(storage.shutil, "disk_usage", side_effect=[usage]):
                with self.assertRaises(storage.SpaceError):
                    fast_batch.run("Synthetic", source=source)
                self.assertEqual(source.starts, 0)

    def test_slow_storage_does_not_finish_on_receipt(self):
        save = storage.save
        progress = fast_batch.progress
        received_all = threading.Event()
        states = []

        def observe(dest, batch):
            count = len(batch["faces"])
            if count == 40:
                received_all.set()
            states.append((count, sum("raw_saved" in f for f in batch["faces"]),
                           batch.get("transfer_and_write_complete", False)))
            return progress(dest, batch)

        def slow(dest, row, kind, blob):
            if kind == "raw" and row["n"] == 38:
                if not received_all.wait(60):
                    raise TimeoutError("Expected all input before final writes")
                # Check durable state before writing the last three originals.
                state = storage.inspect_run(dest)
                states.append((len(state["received"]), len(state["raw"]),
                               (dest / "run.json").exists()))
            return save(dest, row, kind, blob)

        with patch.object(fast_batch, "progress", observe), patch.object(storage, "save", slow):
            dest = self.acquire(SyntheticSource(self.pages))
        self.assertIn((40, 37, False), states)
        self.assertFalse(any(done and raw != 40 for _, raw, done in states))
        self.assert_complete(dest)

    def test_missing_raw_after_disk_failure_never_replays(self):
        save = storage.save

        def fail(dest, row, kind, blob):
            if kind == "raw" and row["n"] == 40:
                raise OSError(28, "No space")
            return save(dest, row, kind, blob)

        with patch.object(storage, "save", fail):
            dest = self.acquire(SyntheticSource(self.pages))
        self.assertEqual(len(verify_fast.status(dest)["raw"]), 39)
        self.assertFalse(manifest(dest)["raw_complete"])
        self.held(dest)

    def test_repair_missing_correction_without_exposing_diagnostics(self):
        def fail(bmp):
            if bmp == self.pages[14]:
                raise ValueError(str(self.data))
            return tiny_correction(bmp)

        source = SyntheticSource(self.pages)
        source.lines.append("private setting " + self.marker)
        with patch.object(fast_batch, "correct", fail):
            dest = self.acquire(source)
        batch = manifest(dest)
        self.assertFalse(batch["transfer_and_write_complete"])
        self.assertTrue(batch["raw_complete"])
        status = verify_fast.status(dest)
        self.assertTrue(status["replay_allowed"])
        self.assertEqual(len(status["raw"]), 40)
        self.assertEqual(len(status["png"]), 39)
        before = snapshot(dest)
        replay = fast_batch.run("Archive", dest.name)
        self.assert_complete(replay)
        self.assertEqual(manifest(replay)["recorded_source"], dest.name)
        self.assertEqual(snapshot(dest), before)
        self.assertNotIn(self.marker, self.console.getvalue())
        for file in self.data.rglob("*"):
            if file.is_file() and file.suffix not in (".png", ".zst"):
                self.assertNotIn(self.marker.encode(), file.read_bytes(), file.name)

    def test_changed_evidence_blocks_replay(self):
        dest = self.acquire(SyntheticSource(self.pages))
        path = dest / "run.json"
        original = path.read_bytes()
        for case in ("changed profile", "reordered", "truncated", "missing close", "unsynced",
                     "repeated event", "boolean pending"):
            with self.subTest(case=case):
                data = json.loads(original)
                if case == "changed profile":
                    data["profile_after"] = {"changed": True}
                if case == "reordered":
                    data["faces"][:2] = data["faces"][:2][::-1]
                if case == "missing close":
                    data.pop("source_closed_ok")
                if case == "unsynced":
                    data["faces"][0].pop("raw_saved")
                if case == "repeated event":
                    data["faces"][1]["event_id"] = data["faces"][0]["event_id"]
                if case == "boolean pending":
                    data["source"]["pending"] = False
                payload = original[:40] if case == "truncated" else json.dumps(data).encode()
                path.write_bytes(payload)
                self.held(dest)
        path.write_bytes(original)
        for kind in ("raw", "png"):
            file = next((dest / kind).iterdir())
            blob = file.read_bytes()
            with self.subTest(kind=kind):
                file.write_bytes(bytes([blob[0] ^ 1]) + blob[1:])
                self.held(dest)
                file.write_bytes(blob)
        extra = dest / "raw" / "extra.bmp.zst"
        extra.write_bytes(b"unexpected")
        self.held(dest)
        extra.unlink()
        next((dest / "raw").iterdir()).unlink()
        self.held(dest)

    def test_missing_derivative_replays_only_with_intact_evidence(self):
        # Change only the BMP horizontal resolution on the second white page.
        white = self.pages[4]
        self.pages[5] = white[:38] + (11811).to_bytes(4, "little") + white[42:]
        self.assertNotEqual(white, self.pages[5])
        dest = self.acquire(SyntheticSource(self.pages))
        baseline = self.assert_complete(dest)
        self.assertIn([5, 6], manifest(dest)["duplicate_content"])
        self.assertTrue(manifest(dest)["review_required"])
        (dest / "png" / "01_front.png").unlink()
        state = verify_fast.status(dest)
        self.assertFalse(state["complete"])
        self.assertTrue(state["replay_allowed"])
        before = snapshot(dest)
        replay = fast_batch.run("Archive", dest.name)
        self.assertEqual(self.assert_complete(replay), baseline)
        self.assertEqual(snapshot(dest), before)
        receipt = dest / "ledger" / "01_front.png.json"
        receipt.write_bytes(receipt.read_bytes()[:8])
        self.held(dest)
