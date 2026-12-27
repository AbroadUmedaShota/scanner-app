"""Exercise the read-only CLI against isolated synthetic runs."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

import fast_batch
import side_check
import verify_fast

if __package__:
    from . import test_pipeline as pipeline
else:
    import test_pipeline as pipeline


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.marker = uuid.uuid4().hex
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())) / self.marker
        self.enterContext(patch.dict(os.environ, FI_DATA_DIR=str(self.data)))

    def acquire(self, **options):
        source = pipeline.SyntheticSource(pipeline.images(self.marker), **options)
        with patch.object(fast_batch, "correct", pipeline.tiny_correction), \
                patch.object(side_check, "extract", lambda _: dict(valid=False)), \
                redirect_stdout(io.StringIO()):
            return fast_batch.run("Synthetic", source=source)

    def replay(self, folder):
        with patch.object(fast_batch, "correct", pipeline.tiny_correction), \
                patch.object(side_check, "extract", lambda _: dict(valid=False)), \
                redirect_stdout(io.StringIO()):
            return fast_batch.run("Archive", folder.name)

    def cli(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", verify_fast.__file__, *args],
            capture_output=True, encoding="utf8", timeout=30)
        self.assertNotIn(self.marker, result.stdout + result.stderr)
        self.assertEqual(result.returncode, code, result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def assert_held(self, row):
        self.assertIs(row["complete"], False)
        self.assertIs(row["replay_allowed"], False)
        self.assertIs(row["review_required"], True)

    def test_one_decode_per_face_and_no_reuse_across_checks(self):
        folder = self.acquire()
        events = []

        def observe(n):
            events.append((n, decode.call_count))
            if n == 7:
                raise RuntimeError("Display disconnected")

        with patch.object(verify_fast, "decode", wraps=verify_fast.decode) as decode:
            row = verify_fast.status(folder, on_verified=observe)
            self.assertTrue(row["complete"] and row["replay_allowed"])
            self.assertEqual(events, [(n, n) for n in range(1, 41)])
            self.assertEqual(decode.call_count, 40)
            self.assertEqual(verify_fast.status(folder), row)
            self.assertEqual(decode.call_count, 80)
            verify_fast.recovery_record(folder)
            self.assertEqual(decode.call_count, 120)
        self.assertEqual(self.cli("--status", folder.name), [row])

    def test_changes_during_inspection_hold_both_decisions(self):
        folder = self.acquire()
        for name in ("run.json", "start.json", "ledger/01_front.raw.json",
                     "png/01_front.png", "raw/01_front.bmp.zst"):
            path = folder / name
            original = path.read_bytes()
            stamp = path.stat()

            def change(n):
                if n == 40:
                    if name.endswith(".json"):
                        # The same JSON values with different bytes must also hold.
                        reordered = dict(reversed(json.loads(original).items()))
                        path.write_bytes(json.dumps(reordered, ensure_ascii=False,
                                                    separators=(",", ":")).encode())
                    else:
                        path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
                    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

            with self.subTest(name=name):
                row = verify_fast.status(folder, on_verified=change)
                self.assertNotEqual(path.read_bytes(), original)
                self.assertEqual(path.stat().st_size, len(original))
                self.assert_held(row)
            path.write_bytes(original)
        (folder / "raw/01_front.bmp.zst").unlink()
        row = verify_fast.status(folder)
        self.assert_held(row)
        self.assertEqual(row["raw_unconfirmed"], [1])

    def test_lost_correction_replays_only_from_intact_closed_originals(self):
        folder = self.acquire()
        (folder / "png/01_front.png").unlink()
        seen = []
        row = verify_fast.status(folder, on_verified=seen.append)
        self.assertEqual(seen, list(range(1, 41)))
        self.assertFalse(row["complete"])
        self.assertTrue(row["replay_allowed"])
        self.assertEqual(row["png_unconfirmed"], [1])
        replay = self.replay(folder)
        seen.clear()
        with patch.object(verify_fast, "decode", wraps=verify_fast.decode) as decode:
            row = verify_fast.status(replay, on_verified=seen.append)
        self.assertTrue(row["complete"])
        self.assertFalse(row["replay_allowed"])
        self.assertEqual(seen, list(range(1, 41)))
        self.assertEqual(decode.call_count, 80)  # Archive and independent reference.
        run = pipeline.manifest(folder)
        run["source"]["closed"] = False
        (folder / "run.json").write_text(json.dumps(run), encoding="utf8")
        self.assert_held(verify_fast.status(folder))
        self.assert_held(verify_fast.status(replay))
        with self.assertRaises(ValueError):
            verify_fast.recovery_record(folder)

    def test_source_changes_after_last_decode_hold_recovery_and_archive(self):
        folder = self.acquire()
        replay = self.replay(folder)
        first = folder / "raw/01_front.bmp.zst"
        manifest = folder / "run.json"
        raw, record = first.read_bytes(), manifest.read_bytes()
        unclosed = json.loads(record)
        unclosed["source"]["closed"] = False
        decode = verify_fast.decode

        def change_after_decode(path, face):
            bmp = decode(path, face)
            if path.parent.parent == folder and face["n"] == 40:
                if missing:
                    first.unlink()
                else:
                    manifest.write_text(json.dumps(unclosed), encoding="utf8")
            return bmp

        for missing in (True, False):
            for direct in (True, False):
                with self.subTest(missing=missing, direct=direct), \
                        patch.object(verify_fast, "decode", side_effect=change_after_decode) as calls:
                    if direct:
                        with self.assertRaises(ValueError):
                            verify_fast.recovery_record(folder)
                    else:
                        self.assert_held(verify_fast.status(replay))
                    self.assertEqual(calls.call_count, 40 if direct else 80)
                    self.assertTrue(not first.exists() if missing else manifest.read_bytes() != record)
                first.write_bytes(raw)
                manifest.write_bytes(record)

    def test_issues_must_be_a_list_even_when_empty(self):
        folder = self.acquire()
        for target in (self.replay(folder), folder):
            record = pipeline.manifest(target)
            record["issues"] = {}
            with self.subTest(mode=record["mode"]):
                (target / "run.json").write_text(json.dumps(record), encoding="utf8")
                with self.assertRaises(ValueError):
                    verify_fast.verify(target)
                self.assert_held(verify_fast.status(target))

    def test_list_continues_after_broken_directory(self):
        good = self.acquire()
        broken = self.data / "sim_20000101_000000_000000"
        broken.mkdir()
        first, second = self.cli("--list")
        self.assertEqual([first["run"], second["run"]], [broken.name, good.name])
        self.assert_held(first)
        self.assertIs(second["complete"], True)

    def test_invalid_argument_does_not_echo_private_text(self):
        self.assertEqual(self.cli("--private-" + self.marker, code=2), [])

    def test_interrupted_after_face_29_includes_sheet_15(self):
        folder = self.acquire(fault=EOFError(), closed=False)
        row, = self.cli("--status", folder.name)
        self.assert_held(row)
        self.assertEqual(row["last_raw"], 29)
        self.assertEqual(row["raw_unconfirmed"], list(range(30, 41)))
        self.assertEqual(row["check_sheets"], list(range(15, 21)))

    def test_invalid_review_flag_is_held_and_never_echoed(self):
        folder = self.acquire()
        record = pipeline.manifest(folder)
        record["side_check"]["review_required"] = self.marker
        (folder / "run.json").write_text(json.dumps(record), encoding="utf8")
        for args in [("--status", folder.name), ("--list",)]:
            with self.subTest(args=args):
                row, = self.cli(*args)
                self.assert_held(row)
