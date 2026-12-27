"""Local run directories and append-only per-face receipts, independent of run.json."""
import ctypes
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
from time import perf_counter, time_ns

from channel import key_for
from scan_plan import DEFAULT_SHEETS, MAX_FACES, plan_from, target_faces

_MIB = 1 << 20
_LIMIT = {"raw": 68 * _MIB, "png": 16 * _MIB}
# Generated 24-bit frames are at most 1.9 million pixels before correction.
# Never use this smaller allowance for an acquisition or a physical replay.
_DEMO_LIMIT = {"raw": 8 * _MIB, "png": 6 * _MIB}
_EXT = {"raw": ".bmp.zst", "png": ".png"}
_PREFIX = {"ScanTwenty": "scan", "Archive": "replay", "Synthetic": "sim"}
_SOURCE = Path(__file__).resolve().parent


class SpaceError(RuntimeError):
    """Safe to display without exposing the path."""


def capacity(mode, sheets=DEFAULT_SHEETS, *, practice=False):
    # Unknown-length acquisitions start with a short window and grow as we read.
    if mode not in _PREFIX or practice and mode == "ScanTwenty":
        raise ValueError("Invalid run mode")
    count = target_faces(sheets) or 2 * DEFAULT_SHEETS
    limits = _DEMO_LIMIT if mode == "Synthetic" or practice else _LIMIT
    plan = {k: v * count for k, v in limits.items()}
    plan["ledger"] = max(8 * _MIB, count * 32768)
    plan["replay"] = 0 if mode == "Archive" else sum(plan.values())
    plan["working"] = sum(limits.values())
    plan["reserve"] = 1024 * _MIB
    plan["required"] = sum(plan.values())
    return plan


def check_window(dest, faces):
    """Reserve outstanding writes, a transfer margin and a full separate replay."""
    # Allow a margin of six sheets, rounded up to whole sheets. Files
    # already committed count against current free space, not against future writes.
    count = min(MAX_FACES, max(2 * DEFAULT_SHEETS, 2 * ((len(faces) + 1) // 2) + 12))
    demo = dest.name.startswith("sim_")
    limits = _DEMO_LIMIT if demo else _LIMIT
    required = capacity("Synthetic" if demo else "ScanTwenty", count // 2)["required"]
    for face in faces:
        for kind, limit in limits.items():
            if kind + "_saved" in face:
                required -= limit
    _require(dest, required)


def _require(path, required):
    drive = path.drive or "/"
    try:
        free = shutil.disk_usage(path).free
    except OSError:
        raise SpaceError(f"{drive} 空き容量不明") from None
    if type(free) is not int or free < 0:
        raise SpaceError(f"{drive} 空き容量不明")
    if free < required:
        raise SpaceError(f"{drive} 不足 {required - free} bytes")


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _check_tree(path):
    if not path.is_absolute() or ".." in path.parts or path == path.parent:
        raise ValueError("Specify a dedicated absolute local data directory")
    if os.name == "nt":
        if (not re.fullmatch("[a-zA-Z]:", path.drive)
                or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3
                or any(os.path.isreserved(p) for p in path.parts[1:])):
            raise ValueError("Use a local fixed drive")
    for part in (*reversed(path.parents), path):
        if part.is_relative_to(_SOURCE) or part.name.casefold().startswith(
                ("onedrive", "dropbox", "google drive", "icloud drive", "iclouddrive")):
            raise ValueError("Source and sync directories are not allowed")
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if _linked(info) or not stat.S_ISDIR(info.st_mode) or (part / ".git").exists():
            raise ValueError("Linked or repository paths are not allowed")
    actual = path.resolve()
    if actual.is_relative_to(_SOURCE) or _SOURCE.is_relative_to(actual):
        raise ValueError("Keep data separate from source")
    for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if os.getenv(key) and actual.is_relative_to(Path(os.environ[key]).resolve()):
            raise ValueError("Synced data directory")


def _root_path():
    value = os.environ.get("FI_DATA_DIR")
    if value is None:
        value = Path(os.environ["LOCALAPPDATA"]) / "ScannerApp" / "runs"
    path = Path(value)
    _check_tree(path)
    return path


def root():
    path = _root_path()
    path.mkdir(parents=True, exist_ok=True)
    _check_tree(path)
    return path


def _directory(path):
    info = path.lstat()
    if _linked(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Invalid run directory")


def _run(dest):
    base = _root_path()
    if dest.parent != base or not re.fullmatch(r"(scan|replay|sim)_\d{8}_\d{6}_\d{6}", dest.name):
        raise ValueError("Not a local run")
    _directory(dest)


def create_run(mode, sheets=DEFAULT_SHEETS, *, practice=False):
    required = capacity(mode, sheets, practice=practice)["required"]
    base = root()
    _require(base, required)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dest = base / f"{_PREFIX[mode]}_{stamp}"
    dest.mkdir()
    for name in (*_EXT, "ledger"):
        (dest / name).mkdir()
    return dest


def _regular(path):
    info = path.lstat()
    if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Expected a private regular file")
    return info.st_size


def _matches(path, size, digest):
    if _regular(path) != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def _publish(temp, final):
    # Windows rename fails if the target exists. POSIX rename would replace it.
    if os.name == "nt":
        temp.rename(final)
    else:
        os.link(temp, final)
        temp.unlink()


def _write(stream, data):
    if stream.write(data) != len(data):
        raise OSError("Short write")


def _commit(path, data):
    _directory(path.parent)
    digest = hashlib.sha256(data).hexdigest()
    temp = path.with_name(path.name + ".part")
    start = perf_counter()
    with temp.open("xb", buffering=0) as stream:
        _write(stream, data)
        written = perf_counter()
        os.fsync(stream.fileno())
    if not _matches(temp, len(data), digest):
        raise OSError("Readback mismatch")
    _publish(temp, path)
    return dict(sha256=digest, bytes=len(data), write_start=start,
                written=written, flush_start=written, saved=perf_counter())


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(",", ":")).encode("utf8")


def atomic_bytes(path, data):
    """Publish a new run-level artifact without following or replacing a target."""
    _run(path.parent)
    if os.name == "nt" and os.path.isreserved(path.name):
        raise ValueError("Invalid artifact name")
    try:
        path.lstat()
    except FileNotFoundError:
        return _commit(path, data)
    raise FileExistsError("Run artifact already exists")


def atomic_json(path, obj):
    atomic_bytes(path, _json(obj))


def _identity(r):
    n = r["n"]
    if (type(n) is not int or not 1 <= n <= MAX_FACES or r["id"] != key_for(n - 1)
            or type(r["bmp_bytes"]) is not int or not 0 < r["bmp_bytes"] <= _LIMIT["raw"]
            or not re.fullmatch("[0-9a-f]{64}", r["bmp_sha256"])):
        raise ValueError("Invalid face identity")
    return {k: r[k] for k in ("n", "id", "bmp_bytes", "bmp_sha256")}


def _record(dest, face, kind, **fields):
    body = dict(face, run=dest.name, kind=kind, utc_ns=time_ns(), **fields)
    body["receipt_sha256"] = hashlib.sha256(_json(body)).hexdigest()
    _commit(dest / "ledger" / f"{face['id']}.{kind}.json", _json(body))


def received(dest, r):
    _run(dest)
    face = _identity(r)
    start = _optional_record(dest / "start.json", 65536) or {}
    limit = target_faces(plan_from(start))
    if limit is None:
        limit = start.get("total_faces") if start.get("mode") == "Archive" else MAX_FACES
    if type(limit) is not int or not face["n"] <= limit <= MAX_FACES:
        raise ValueError("Face outside the reserved run")
    _record(dest, face, "received")


def _read(path, dest, n, kind):
    if _regular(path) > 4096:
        raise ValueError("Oversize receipt")
    obj = json.loads(path.read_bytes())
    if not isinstance(obj, dict):
        raise ValueError("Bad receipt")
    digest = obj.pop("receipt_sha256")
    if (digest != hashlib.sha256(_json(obj)).hexdigest() or obj["run"] != dest.name
            or obj["n"] != n or obj["kind"] != kind):
        raise ValueError("Receipt mismatch")
    return obj


def save(dest, r, kind, blob):
    _run(dest)
    face = _identity(r)
    if not 0 < len(blob) <= _LIMIT[kind]:
        raise ValueError("Unexpected image size")
    _directory(dest / "ledger")
    receipt = dest / "ledger" / f"{face['id']}.received.json"
    if _identity(_read(receipt, dest, face["n"], "received")) != face:
        raise ValueError("Received face changed")
    _require(dest, len(blob) + 1024 * _MIB)
    path = dest / kind / (face["id"] + _EXT[kind])
    values = _commit(path, blob)
    _record(dest, face, kind, **values)
    r.update({kind + "_" + k: v for k, v in values.items()})


def _optional_record(path, limit):
    try:
        if _regular(path) > limit:
            raise ValueError("Oversize scan record")
    except FileNotFoundError:
        return None
    obj = json.loads(path.read_bytes())
    if not isinstance(obj, dict):
        raise ValueError("Invalid scan record")
    return obj


def run_shape(dest):
    """Return the request and display range. This never authorizes completion."""
    _run(dest)
    start = _optional_record(dest / "start.json", 65536)
    job = _optional_record(dest / "job.json", 65536)
    sheets = plan_from(start if start is not None else job or {})
    if sheets is not None:
        return sheets, target_faces(sheets)
    # A replay knows its source length before it starts. A live read may lose
    # its final summary to a crash. In that case, show the highest observed
    # sheet including a missing back, without guessing where the feeder ended.
    total = (start or {}).get("total_faces")
    if total is None:
        try:
            total = (_optional_record(dest / "run.json", 4 << 20) or {}).get("total_faces")
        except (OSError, ValueError):
            total = None
    if type(total) is not int or not 0 <= total <= MAX_FACES:
        total = 0
        for name in ("ledger", *_EXT):
            folder = dest / name
            _directory(folder)
            for path in folder.iterdir():
                match = re.match(r"([0-9]{2,3})_(front|back)\.", path.name)
                if match:
                    n = int(match[1]) * 2 - (match[2] == "front")
                    if 0 < n <= MAX_FACES and path.name.startswith(key_for(n - 1) + "."):
                        total = max(total, n)
    return None, total + total % 2


def inspect_run(dest, *, on_progress=None):
    """Rebuild image state read-only. A receipt and its file must both validate."""
    sheets, total = run_shape(dest)
    result = dict(received=[], raw=[], png=[], missing=[], pending=[], faces=[],
                  png_receipts={}, sheets=sheets, total_faces=total)
    keys = [key_for(i) for i in range(total)]
    expected = {k: {key + ext for key in keys} for k, ext in _EXT.items()}
    expected["ledger"] = {f"{key}.{k}.json" for key in keys for k in ("received", *_EXT)}
    present = {}
    for name, allowed in expected.items():
        folder = dest / name
        _directory(folder)
        present[name] = {p.name for p in folder.iterdir()}
        result["unexpected_" + name] = bool(present[name] - allowed)
        result["invalid_" + name] = []
    result["unexpected"] = any(result["unexpected_" + name] for name in expected)
    seen = {file.partition(".")[0] for names in present.values() for file in names}
    for n, key in enumerate(keys, 1):
        if on_progress is not None:
            on_progress()
        prefix = key + "."
        if key not in seen:
            result["missing"].append(n)
            continue
        try:
            face = _identity(_read(dest / "ledger" / (prefix + "received.json"),
                                   dest, n, "received"))
        except (KeyError, OSError, TypeError, ValueError):
            result["invalid_ledger"].append(n)
            result["pending"].append(n)
            continue
        result["received"].append(n)
        result["faces"].append(face)
        for kind, ext in _EXT.items():
            record = prefix + kind + ".json"
            if record not in present["ledger"] and key + ext not in present[kind]:
                continue
            try:
                obj = _read(dest / "ledger" / record, dest, n, kind)
                times = [obj[field] for field in ("write_start", "written", "flush_start", "saved")]
                if (_identity(obj) != _identity(face)
                        or type(obj["bytes"]) is not int or not 0 < obj["bytes"] <= _LIMIT[kind]
                        or not re.fullmatch("[0-9a-f]{64}", obj["sha256"])
                        or not all(type(t) in (int, float) and math.isfinite(t) for t in times)
                        or times != sorted(times)):
                    raise ValueError("Unverified receipt")
                # For recovery, keep independent evidence of the expected PNG
                # even when only the image was lost. Never count it as saved.
                if kind == "png":
                    result["png_receipts"][n] = {k: obj[k] for k in ("sha256", "bytes", "saved")}
                if not _matches(dest / kind / (key + ext), obj["bytes"], obj["sha256"]):
                    raise ValueError("Unverified image")
            except (KeyError, OSError, TypeError, ValueError, OverflowError):
                result["invalid_" + kind].append(n)
                continue
            result[kind].append(n)
            for field in ("bytes", "sha256", "saved"):
                face[kind + "_" + field] = obj[field]
        if n not in result["raw"] or n not in result["png"]:
            result["pending"].append(n)
    return result
