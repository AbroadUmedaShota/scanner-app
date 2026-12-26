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
