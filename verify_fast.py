"""Read-only validation and recovery decisions for one local acquisition."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from compression import zstd

import storage
from channel import key_for
from scan_plan import checked_total, plan_from, target_faces


def check(valid, message):
    if not valid:
        raise ValueError(message)


def load(folder, filename):
    check(folder.parent == storage.root() and not folder.is_symlink() and not folder.is_junction(),
          "Outside local storage")
    path = folder / filename
    check(storage._regular(path) <= (4 << 20 if filename == "run.json" else 65536),
          "Invalid record")
    return json.loads(path.read_text(encoding="utf8"))


def original(name):
    check(re.fullmatch(r"(scan|sim)_\d{8}_\d{6}_\d{6}", name), "Invalid acquisition ID")
    folder = storage.root() / name
    check(not folder.is_symlink() and not folder.is_junction() and folder.is_dir(),
          "Invalid acquisition folder")
    return folder


def decode(path, face):
    """Limit expansion to the recorded transfer size, including on replay."""
    size = face["bmp_bytes"]
    check(0 < size <= 64 * 1024**2, "Invalid transfer size")
    check(not path.is_symlink() and path.stat().st_size == face["raw_bytes"] <= 70_000_000,
          "Invalid archive size")
    packed = path.read_bytes()
    check(hashlib.sha256(packed).hexdigest() == face["raw_sha256"], "Archive changed")
    decoder = zstd.ZstdDecompressor()
    data = decoder.decompress(packed, max_length=size + 1)
    check(decoder.eof and not decoder.unused_data and len(data) == size and
          hashlib.sha256(data).hexdigest() == face["bmp_sha256"], "Invalid archived BMP")
    return data


def validate(folder, run, raw_only=False, *, on_progress=None):
    """Before publication, compare actual files and independent receipts to the batch."""
    _validate(folder, run, raw_only, on_progress=on_progress)


def _validate(folder, run, raw_only, *, state=None, on_verified=None, on_progress=None):
    mode = run["mode"]
    check(isinstance(run["issues"], list), "Invalid issue list")
    check(type(run["side_check"]["review_required"]) is bool, "Invalid review status")
    start = load(folder, "start.json")
    total = checked_total(run)
    sheets = plan_from(run)
    check(("sheets" in start) == ("sheets" in run) and plan_from(start) == sheets,
          "Scan plan mismatch")
    if "sheets" in run:
        requested = total if mode == "Archive" else target_faces(sheets)
        check("total_faces" in run and "total_faces" in start and
              type(start["total_faces"]) is type(requested) and start["total_faces"] == requested,
              "Scan length mismatch")
    job = storage._optional_record(folder / "job.json", 65536)
    if job is not None:
        check(plan_from(job) == sheets, "Job plan mismatch")
    check(mode in ("ScanTwenty", "Synthetic", "Archive") and
          start["mode"] == mode and start["run"] == run["directory"] == folder.name,
          "Wrong batch")
    check(all(start.get(k) == run.get(k) for k in ("resume_from", "resume_strategy")),
          "Parent record mismatch")
    check(isinstance(run["profile_before"], dict) and run["profile_before"] and
          start["profile_before"] == run["profile_before"] == run["profile_after"],
          "Unconfirmed settings")
    source = run["source"]
    check(run["source_closed_ok"] is True and source["closed"] is True and
          type(source["pending"]) is int and source["pending"] == 0, "Unconfirmed end of transfer")
    expected = list(range(1, total + 1))
    check(len(source["transfers"]) == total and all(
        len(row) == 4 and row[0] == i and all(type(v) is int and v >= 0 for v in row)
        for i, row in enumerate(source["transfers"], 1)), "Transfer order mismatch")
    check(source["physical_scan"] is (mode == "ScanTwenty"), "Source mismatch")
    check(len(run["faces"]) == total, "Incomplete acquisition")
    if state is None:
        state = storage.inspect_run(folder, on_progress=on_progress)
    check(state["sheets"] == sheets and state["total_faces"] == total,
          "Receipt count mismatch")
    check(state["raw"] == expected and not state["unexpected_raw"] and
          not state["unexpected_ledger"], "Incomplete originals or invalid receipts")
    if not raw_only:
        check(not run["issues"] and state["png"] == expected and not state["unexpected"],
              "Incomplete output")
    for n, (face, receipt) in enumerate(zip(run["faces"], state["faces"], strict=True), 1):
        key = key_for(n - 1)
        check(type(face["event_id"]) is int and face["event_id"] == n and
              face["n"] == n and face["id"] == key, "Invalid face order")
        fields = ["n", "id", "bmp_bytes", "bmp_sha256"]
        for kind in ("raw",) if raw_only else ("raw", "png"):
            fields.extend(kind + suffix for suffix in ("_bytes", "_sha256", "_saved"))
            check(face[kind + "_write_start"] <= face[kind + "_written"]
                  <= face[kind + "_flush_start"] <= face[kind + "_saved"] <= run["workers_done"],
                  "Unconfirmed save")
        check(all(face[k] == receipt[k] for k in fields), "Receipt mismatch")
        if mode == "ScanTwenty":
            check(face["bmp_bytes"] == 60023862, "Unexpected scanner frame")
        decode(folder / "raw" / (key + ".bmp.zst"), face)
        if on_progress is not None:
            on_progress()
        if on_verified is not None:
            on_verified(n)
    if mode == "Archive" and not raw_only:
        prior = recovery_record(original(run["recorded_source"]), on_progress=on_progress)
        check(plan_from(prior) == sheets and checked_total(prior) == total,
              "Different acquisition plan")
        check(prior["profile_before"] == run["profile_before"], "Different acquisition settings")
        for old, new in zip(prior["faces"], run["faces"], strict=True):
            check(old["bmp_sha256"] == new["bmp_sha256"], "Different original")
            if "png_sha256" in old:
                check(old["png_sha256"] == new["png_sha256"], "Different correction")


def _recovery_header(run):
    check(run["mode"] in ("ScanTwenty", "Synthetic") and run["raw_complete"] is True,
          "Not a verified acquisition")
    check(isinstance(run["issues"], list) and
          run["transfer_and_write_complete"] is (not run["issues"]),
          "Inconsistent completion record")
    check(all(i["stage"] in ("correct", "missing durable png") for i in run["issues"]),
          "Unresolved acquisition or storage failure")


def _recovery_corrections(folder, run, state, on_progress=None):
    check(not state["unexpected_png"], "Unexpected correction files")
    for face in run["faces"]:
        if on_progress is not None:
            on_progress()
        path = folder / "png" / (face["id"] + ".png")
        receipt = state["png_receipts"].get(face["n"])
        if "png_sha256" in face:
            check(receipt and all(receipt[k] == face["png_" + k]
                                  for k in ("sha256", "bytes", "saved")),
                  "Correction receipt mismatch")
        else:
            check(not receipt and face["n"] not in state["invalid_png"] and
                  any(e["stage"] == "correct" and e["face"] == face["id"] for e in run["issues"]),
                  "Missing correction evidence")
        if path.exists() or path.is_symlink():
            check(face["n"] in state["png"] and
                  face["png_sha256"] == state["faces"][face["n"] - 1]["png_sha256"],
                  "Damaged correction")


def recovery_record(folder, *, on_progress=None):
    """Recheck the acquisition independently before replay or comparison."""
    return _recovery_record(folder, on_progress=on_progress)


def _recovery_record(folder, on_verified=None, on_progress=None):
    try:
        before = _evidence(folder, on_progress)
        run = load(folder, "run.json")
        _recovery_header(run)
        initial = storage.inspect_run(folder, on_progress=on_progress)
        _validate(folder, run, raw_only=True, state=initial, on_verified=on_verified,
                  on_progress=on_progress)
        state = storage.inspect_run(folder, on_progress=on_progress)
        _recovery_corrections(folder, run, state, on_progress)
        _check_unchanged(folder, before, initial, state, on_progress)
        return run
    except Exception as exc:
        raise ValueError("Recovery on hold. Check originals, settings and closure.") from exc


def verify(folder, reference=None):
    _verify(folder, reference)


def _verify(folder, reference, *, state=None, on_verified=None):
    try:
        run = load(folder, "run.json")
        check(run["transfer_and_write_complete"] is True and run["raw_complete"] is True,
              "Unconfirmed completion")
        _validate(folder, run, raw_only=False, state=state, on_verified=on_verified)
        report = folder / "side-check.html"
        check(run["report_saved"] is True and not report.is_symlink()
              and report.is_file() and report.stat().st_size > 0, "Report unavailable")
        if reference is not None:
            prior = recovery_record(reference)
            check(prior["profile_before"] == run["profile_before"], "Different profiles")
            if run["mode"] == "Archive":
                check(reference.resolve() == original(run["recorded_source"]).resolve(),
                      "Wrong reference")
        return run
    except Exception as exc:
        raise ValueError("Batch not verified") from exc


def _evidence(folder, on_progress=None):
    """Detect edits and replacements around verification, without expanding images."""
    storage._run(folder)
    evidence = {}
    for directory in (folder, folder / "ledger", folder / "raw", folder / "png"):
        storage._directory(directory)
        for path in directory.iterdir():
            if on_progress is not None and len(evidence) % 8 == 0:
                on_progress()
            info = path.lstat()
            digest = None
            # inspect_run rehashes the image bytes. Also bind the exact records,
            # including receipt fields that aren't part of its returned summary.
            if directory.name == "ledger":
                check(storage._regular(path) <= 4096, "Oversize receipt")
                digest = hashlib.sha256(path.read_bytes()).digest()
            elif directory == folder and path.name.casefold() in {
                    "run.json", "start.json", "job.json", "side-check.html"}:
                storage._regular(path)
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").digest()
            evidence[path.relative_to(folder).as_posix()] = (
                info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest)
    return evidence


def _check_unchanged(folder, before, initial, state, on_progress=None):
    check(state == initial and before == _evidence(folder, on_progress),
          "Acquisition changed during verification")


def _decisions(folder, state, notify):
    try:
        run = _verify(folder, None, state=state, on_verified=notify)
    except ValueError:
        # Incomplete output needs its own full original and PNG checks.
        check(original(folder.name) == folder.absolute(), "Wrong acquisition")
        _recovery_record(folder, notify)
        return dict(complete=False, replay_allowed=True, review_required=True)
    acquisition = run["mode"] != "Archive"
    if acquisition:
        check(original(folder.name) == folder.absolute(), "Wrong acquisition")
        # Full validation includes every raw-only check. Reuse it only here,
        # for this exact run and its independently read receipts.
        _recovery_header(run)
        _recovery_corrections(folder, run, state)
    return dict(complete=True, replay_allowed=acquisition,
                review_required=run["side_check"]["review_required"])


def status(folder, *, on_verified=None, on_total=None):
    """Report verified faces in order. Only the returned flags authorize further work."""
    last = 0

    def notify(n):
        nonlocal last
        if on_verified is not None and n > last:
            last = n
            try:
                on_verified(n)
            except Exception:
                pass  # A disconnected display cannot decide acquisition safety.

    try:
        before = _evidence(folder)
    except (OSError, ValueError):
        before = None
    state = storage.inspect_run(folder)
    if on_total is not None:
        try:
            on_total(state["total_faces"])
        except Exception:
            pass
    try:
        check(before is not None, "Unavailable acquisition evidence")
        decisions = _decisions(folder, state, notify)
        initial = state
        state = storage.inspect_run(folder)
        _check_unchanged(folder, before, initial, state)
    except (OSError, ValueError):
        decisions = dict(complete=False, replay_allowed=False, review_required=True)
    result = {key: state[key] for key in ("raw", "png", "received", "pending", "missing",
                                          "unexpected", "sheets", "total_faces")}
    result["last_raw"] = max(state["raw"], default=None)
    expected = set(range(1, state["total_faces"] + 1))
    result["raw_unconfirmed"] = sorted(expected - set(state["raw"]))
    result["png_unconfirmed"] = sorted(expected - set(state["png"]))
    result["check_sheets"] = sorted({(n + 1) // 2 for n in result["raw_unconfirmed"]})
    result.update(decisions)
    result["action"] = ("別出力へ再補正可能" if result["replay_allowed"] else
                        "保存済み" if result["complete"] else
                        "保留。排紙・未確定面と機器終了を確認し、自動再給紙しないでください")
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("Invalid arguments. See --help.")


def list_runs():
    for p in sorted(storage.root().iterdir()):
        if re.fullmatch(r"(scan|sim|replay)_[0-9]{8}_[0-9]{6}_[0-9]{6}", p.name):
            try:
                info = status(p)
            except Exception:
                info = dict(complete=False, replay_allowed=False, review_required=True,
                            action="保留。記録と保存先を確認してください")
            yield dict(run=p.name, **info)


if __name__ == "__main__":
    parser = Parser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--reference", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true")
    group.add_argument("--list", action="store_true")
    args = parser.parse_args()
    try:
        if args.folder and not args.folder.is_absolute():
            args.folder = storage.root() / args.folder
        if args.list:
            for info in list_runs():
                print(json.dumps(info))
        elif not args.folder:
            parser.error("Specify a run directory")
        elif args.status:
            print(json.dumps(status(args.folder)))
        else:
            verify(args.folder, args.reference)
            print('{"complete":true}')
    except Exception:
        print('{"complete":false,"review_required":true}')
        raise SystemExit(2)
