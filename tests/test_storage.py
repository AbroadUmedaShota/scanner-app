"""Fault injection on isolated synthetic storage. No scanner or operator files."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import storage


def face(n=1):
    return dict(n=n, id=storage.key_for(n - 1), bmp_bytes=4,
                bmp_sha256=hashlib.sha256(b"test").hexdigest())


def interrupt(dest, boundary):
    """Exit the test child abruptly. No normal unwinding or shutdown handlers."""
    def die(*args):
        os._exit(73)

    def partial(stream, data):
        stream.write(data[:2])
        die()

    publish = storage._publish

    def after_publish(temp, final):
        publish(temp, final)
        die()

    current = face(2)
    storage.received(dest, current)
    if boundary == "received":
        die()
    if boundary == "writing":
        storage._write = partial
    if boundary == "synced":
        storage._matches = die
    if boundary == "renamed":
        storage._publish = after_publish
    storage.save(dest, current, "raw", b"test")
    if boundary == "recorded":
        die()
    if boundary == "before_summary":
        storage.save(dest, current, "png", b"png")
        for n in range(3, 41):
            current = face(n)
            storage.received(dest, current)
            storage.save(dest, current, "raw", b"test")
            storage.save(dest, current, "png", b"png")
        die()
    raise AssertionError("Boundary was not reached")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"FI_DATA_DIR": str(self.base)}))

    def test_estimate_and_insufficient_or_unknown_space(self):
        expected = storage.capacity("ScanTwenty")
        self.assertEqual(expected["required"] - storage.capacity("Archive")["required"],
                         expected["replay"])
        with patch.object(storage.shutil, "disk_usage") as usage:
            usage.return_value.free = expected["required"] - 4321
            with self.assertRaisesRegex(storage.SpaceError, "4321") as caught:
                storage.create_run("ScanTwenty")
            self.assertIn(self.base.drive, str(caught.exception))
            self.assertNotIn(str(self.base), str(caught.exception))
            usage.side_effect = OSError("unavailable")
            with self.assertRaises(storage.SpaceError):
                storage.create_run("Synthetic")
        self.assertEqual(list(self.base.iterdir()), [])

    def test_refuse_source_repo_sync_and_relative_paths(self):
        repo = self.base / "repo"
        (repo / ".git").mkdir(parents=True)
        sync = self.base / "sync"
        for value in [storage._SOURCE, repo / "runs", sync / "runs", Path("data")]:
            with self.subTest(directory=value.name), patch.dict(
                    os.environ, FI_DATA_DIR=str(value), OneDrive=str(sync)):
                with self.assertRaises(ValueError):
                    storage.root()
        self.assertFalse((repo / "runs").exists())
        self.assertFalse(sync.exists())

    def test_redirected_parent_and_run_subfolder(self):
        def redirect(link, target):
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
            else:
                link.symlink_to(target, target_is_directory=True)

        other = self.base / "other"
        other.mkdir()
        link = self.base / "alias"
        redirect(link, other)
        with patch.dict(os.environ, FI_DATA_DIR=str(link / "case")):
            with self.assertRaises(ValueError):
                storage.root()
        dest = storage.create_run("Synthetic")
        current = face()
        storage.received(dest, current)
        (dest / "raw").rmdir()
        redirect(dest / "raw", other)
        with self.assertRaises(ValueError):
            storage.save(dest, current, "raw", b"test")
        alias = self.base / "sim_20000101_000000_000002"
        redirect(alias, other)
        with self.assertRaises(ValueError):
            storage.atomic_bytes(alias / "side-check.html", b"unsafe")
        self.assertEqual(list(other.iterdir()), [])

    def test_html_exclusive_and_durable_publication(self):
        path = storage.create_run("Synthetic") / "side-check.html"
        storage.atomic_bytes(path, b"original")
        with self.assertRaises(FileExistsError):
            storage.atomic_bytes(path, b"replace")
        self.assertEqual(path.read_bytes(), b"original")

        other = self.base / "other.html"
        other.write_bytes(b"protected")
        for suffix in ("", ".part"):
            with self.subTest(link=suffix):
                path = storage.create_run("Synthetic") / "side-check.html"
                path.with_name(path.name + suffix).hardlink_to(other)
                with self.assertRaises(FileExistsError):
                    storage.atomic_bytes(path, b"replace")
                self.assertEqual(other.read_bytes(), b"protected")

        path = storage.create_run("Synthetic") / "side-check.html"
        with patch.object(os, "fsync", side_effect=OSError("sync")), self.assertRaises(OSError):
            storage.atomic_bytes(path, b"unconfirmed")
        self.assertFalse(path.exists())

    def test_lost_png_retains_only_a_valid_independent_receipt(self):
        dest = storage.create_run("Synthetic")
        current = face()
        storage.received(dest, current)
        storage.save(dest, current, "png", b"png")
        receipt = {k: current["png_" + k] for k in ("sha256", "bytes", "saved")}
        (dest / "png" / "01_front.png").unlink()
        state = storage.inspect_run(dest)
        self.assertEqual(state["png"], [])
        self.assertEqual(state["png_receipts"], {1: receipt})
        self.assertEqual(state["pending"], [1])
        path = dest / "ledger" / "01_front.png.json"
        path.write_bytes(path.read_bytes().replace(b'"bytes":3', b'"bytes":4'))
        self.assertEqual(storage.inspect_run(dest)["png_receipts"], {})

    def test_exclusive_directory_and_existing_file(self):
        with patch.object(storage, "datetime") as timer:
            timer.now.return_value.strftime.return_value = "20000101_000000_000001"
            dest = storage.create_run("Synthetic")
            with self.assertRaises(FileExistsError):
                storage.create_run("Synthetic")
        current = face()
        storage.received(dest, current)
        target = dest / "raw" / "01_front.bmp.zst"
        target.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            storage.save(dest, current, "raw", b"test")
        self.assertEqual(target.read_bytes(), b"keep")
        self.assertEqual(storage.inspect_run(dest)["raw"], [])

    def test_short_write_and_failed_sync_readback_or_access(self):
        with self.assertRaises(OSError):
            storage._write(Mock(write=Mock(return_value=2)), b"test")
        for name, inject in [
            ("short", patch.object(storage, "_write", side_effect=OSError("short"))),
            ("sync", patch.object(os, "fsync", side_effect=OSError("sync"))),
            ("readback", patch.object(storage, "_matches", return_value=False)),
            ("denied", patch.object(Path, "open", side_effect=PermissionError)),
            ("disconnected", patch.object(storage, "_publish", side_effect=OSError)),
            ("low", patch.object(storage.shutil, "disk_usage", return_value=Mock(free=0))),
        ]:
            with self.subTest(failure=name):
                dest = storage.create_run("Synthetic")
                first, second = face(), face(2)
                storage.received(dest, first)
                storage.save(dest, first, "raw", b"test")
                storage.received(dest, second)
                with inject, self.assertRaises((OSError, storage.SpaceError)):
                    storage.save(dest, second, "raw", b"test")
                state = storage.inspect_run(dest)
                self.assertEqual(state["raw"], [1])
                self.assertIn(2, state["pending"])
                self.assertNotIn("raw_saved", second)
                self.assertFalse((dest / "raw" / "01_back.bmp.zst").exists())

    def test_tamper_and_extras_with_broken_summary(self):
        dest = storage.create_run("Synthetic")
        for n in (1, 2, 3, 4):
            current = face(n)
            storage.received(dest, current)
            storage.save(dest, current, "raw", b"test")
        (dest / "run.json").write_bytes(b"{")
        (dest / "raw" / "01_front.bmp.zst").write_bytes(b"tesT")
        (dest / "raw" / "01_back.bmp.zst").unlink()
        (dest / "raw" / "unexpected").write_bytes(b"extra")
        (dest / "ledger" / "02_front.raw.json").write_bytes(
            (dest / "ledger" / "02_back.raw.json").read_bytes())
        state = storage.inspect_run(dest)
        self.assertEqual(state["raw"], [4])
        self.assertEqual(state["invalid_raw"], [1, 2, 3])
        self.assertTrue(state["unexpected_raw"])

    def test_process_interruptions_without_run_summary(self):
        for boundary in ("received", "writing", "synced", "renamed",
                         "recorded", "before_summary"):
            with self.subTest(boundary=boundary):
                dest = storage.create_run("Synthetic")
                first = face()
                storage.received(dest, first)
                storage.save(dest, first, "raw", b"test")
                storage.save(dest, first, "png", b"png")
                proc = subprocess.run(
                    [sys.executable, "-B", "-c",
                     "import sys; sys.path.insert(0, 'tests'); import test_storage as t; "
                     "t.interrupt(t.Path(sys.argv[1]), sys.argv[2])", str(dest), boundary],
                    cwd=storage._SOURCE, timeout=180 if boundary == "before_summary" else 30)
                self.assertEqual(proc.returncode, 73)
                state = storage.inspect_run(dest)
                self.assertFalse((dest / "run.json").exists())
                self.assertEqual((dest / "raw" / "01_front.bmp.zst").read_bytes(), b"test")
                if boundary == "before_summary":
                    self.assertEqual(state["raw"], list(range(1, 41)))
                    self.assertEqual(state["png"], state["raw"])
                    self.assertFalse(state["pending"] or state["missing"])
                    continue
                self.assertEqual(state["received"], [1, 2])
                self.assertEqual(state["raw"], [1, 2] if boundary == "recorded" else [1])
                self.assertEqual(state["pending"], [2])
                self.assertEqual(state["missing"], list(range(3, 41)))
                if boundary in ("writing", "synced"):
                    self.assertTrue(state["unexpected_raw"])
                if boundary == "renamed":
                    self.assertEqual(state["invalid_raw"], [2])


if __name__ == "__main__":
    unittest.main()
