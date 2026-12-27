"""Local review service shared by the desktop and CLI. Never starts acquisition."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
import unicodedata
from uuid import uuid4

from channel import key_for
from scan_plan import DEFAULT_SHEETS, MAX_FACES, plan_from
from gui_scope import guard_run
import storage
import verify_fast


STATES = {"pending": "未確認", "confirmed": "確認済み", "hold": "保留", "rescan": "要再取込"}
REASONS = {
    "storage": ("保存異常", "原画と補正の保存数を確認し、欠落面は保留してください。"),
    "crop": ("欠け疑い", "原画と比較して四辺や文字の欠けを確認してください。"),
    "angle": ("角度", "原画と補正後の文字や罫線の傾きを比べてください。"),
    "duplicate": ("同一内容", "前後と見比べ、白紙も別の面として残してください。"),
    "blank": ("白紙候補", "薄い文字や裏写りを確認し、白紙も残してください。"),
    "side": ("表裏・順序", "表裏の印刷番号と原稿の向きを確認してください。"),
    "feed": ("重送疑い", "再給紙せず、排紙と原稿の順序を確認してください。"),
    "unknown": ("判定不能", "原画の四辺、向き、文字の傾きを目視で確認してください。"),
    "manual": ("保留・要再取込", "記録された理由を確認してください。"),
}


def run_folder(run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"(scan|sim|replay)_[0-9]{8}_[0-9]{6}_[0-9]{6}", run_id):
        raise ValueError("Invalid run")
    path = storage.root() / run_id
    storage._run(path)
    guard_run(path)
    return path


def _read_json(path, limit=4096):
    if not 0 < storage._regular(path) <= limit:
        raise ValueError("Invalid record length")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("Invalid record")
    return value


def _optional(path):
    try:
        return _read_json(path, 4 * 1024**2)
    except FileNotFoundError:
        return {}


def _digest(value):
    return hashlib.sha256(storage._json(value)).hexdigest()


def _face_number(n, limit=MAX_FACES):
    if type(n) is not int or not 1 <= n <= limit:
        raise ValueError("Invalid face")
    return n


def _check_decision(n, state, operator, reason):
    _face_number(n)
    if (state not in STATES or not 1 <= len(operator) <= 64 or len(reason) > 240
            or state in ("hold", "rescan") and not reason
            or operator != operator.strip() or reason != reason.strip()
            or any(unicodedata.category(c).startswith("C") for c in operator + reason)):
        raise ValueError("Invalid review details")


def _journal(folder, create=False):
    # Sibling of the acquisitions. Even reviewing a replay never touches its source.
    path = folder.parent
    for part in ("reviews", folder.name):
        path = path / part
        if create:
            path.mkdir(exist_ok=True)
        try:
            storage._directory(path)
        except FileNotFoundError:
            return None
    return path


class _PendingDecision(ValueError):
    """Unpublished review data must not leave a previous approval in effect."""


def _history_files(directory):
    files = []
    for path in directory.iterdir():
        name = path.name.casefold()
        if name.endswith(".json.part"):
            raise _PendingDecision("Decision not yet published")
        if name.endswith(".json") and name != "cursor.json":
            files.append(path)
    return sorted(files)


def remember_face(run_id, face, expected_revision=None):
    """Only the navigation cursor is replaceable. Decisions are append-only."""
    folder = run_folder(run_id)
    _face_number(face, storage.run_shape(folder)[1])
    directory = _journal(folder, create=True)
    cursor = directory / "cursor.json"
    temp = directory / (uuid4().hex + ".cursor")
    # A later decision supersedes the cursor without a second write at save time.
    revision = len(_history_files(directory))
    if expected_revision is not None and revision != expected_revision:
        raise ValueError("Review changed before saving position")
    storage._commit(temp, storage._json(dict(run=run_id, n=face, revision=revision)))
    try:
        if cursor.exists():
            storage._regular(cursor)
        if revision != len(_history_files(directory)):
            raise ValueError("Review changed while saving position")
        temp.replace(cursor)
    finally:
        temp.unlink(missing_ok=True)
    return revision == len(_history_files(directory))


def _read_history(folder, manifest, total):
    directory = _journal(folder)
    decisions, last, revision = {}, 1, 0
    if not directory:
        return decisions, last, revision, False
    files = _history_files(directory)
    for path in files:
        revision += 1
        entry = _read_json(path)
        checksum = entry.pop("sha256")
        if (path.name != f"{revision:08d}.json" or entry["revision"] != revision
                or entry["run"] != folder.name or entry["manifest"] != manifest
                or _digest(entry) != checksum or datetime.fromisoformat(entry["at"]).tzinfo is None):
            raise ValueError("Invalid review history")
        _check_decision(entry["n"], entry["state"], entry["operator"], entry["reason"])
        last = _face_number(entry["n"], total)
        decisions[last] = {k: entry[k] for k in ("state", "operator", "reason", "at")}
    cursor = _optional(directory / "cursor.json")
    has_cursor = (cursor.get("run") == folder.name and type(cursor.get("revision")) is int
                  and cursor["revision"] == revision)
    if has_cursor:
        last = _face_number(cursor["n"], total)
    if files != _history_files(directory):
        raise _PendingDecision("Review history changed during inspection")
    return decisions, last, revision, has_cursor


def read_image(run_id, n, kind, expected=None):
    """Read just one independently verified receipt, also for interrupted runs."""
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImageReader

    folder = run_folder(run_id)
    key = key_for(_face_number(n, storage.run_shape(folder)[1]) - 1)
    if kind not in ("raw", "png"):
        raise ValueError("Invalid image type")
    for part in ("ledger", kind):
        storage._directory(folder / part)
    receipt = storage._read(folder / "ledger" / f"{key}.{kind}.json", folder, n, kind)
    received = storage._read(folder / "ledger" / f"{key}.received.json", folder, n, "received")
    path = folder / kind / (key + storage._EXT[kind])
    if (storage._identity(receipt) != storage._identity(received)
            or type(receipt["bytes"]) is not int
            or not 0 < storage._regular(path) == receipt["bytes"] <= storage._LIMIT[kind]):
        raise ValueError("Invalid image receipt")
    if expected is not None and (storage._identity(receipt) != storage._identity(expected)
                                 or any(receipt[k] != expected[kind + "_" + k]
                                        for k in ("sha256", "bytes", "saved"))):
        raise ValueError("Receipt does not match the reviewed manifest")
    if kind == "raw":
        data = verify_fast.decode(path, dict(received, raw_bytes=receipt["bytes"],
                                             raw_sha256=receipt["sha256"]))
    else:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != receipt["sha256"]:
            raise ValueError("Image changed")
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer, b"BMP" if kind == "raw" else b"PNG")
    reader.setAutoDetectImageFormat(False)
    size = reader.size()
    if size.isEmpty() or max(size.width(), size.height()) > 6000 or size.width() * size.height() > 21_000_000:
        raise ValueError("Unexpected image dimensions")
    image = reader.read()
    if image.isNull() or image.size() != size:
        raise ValueError("Unreadable image")
    return image


def _warnings(run, status):
    sides = run.get("side_check", {})
    pairs = {p["sheet"]: p["status"] for p in sides.get("pairs", [])}
    failures = {e.get("face") for e in sides.get("failures", [])}
    duplicates = {n for group in run.get("duplicate_content", []) for n in group}
    entries = {r["n"]: r for r in run.get("faces", [])}
    issues = {(e.get("stage"), e.get("face")) for e in run.get("issues", [])}
    result = []
    for n in range(1, status.get("total_faces", 2 * DEFAULT_SHEETS) + 1):
        face, pair = entries.get(n, {}), pairs.get((n + 1) // 2)
        raw, png = n in status["raw"], n in status["png"]
        flags = {}
        if not raw or not png:
            flags["storage"] = ("原画・補正" if not raw and not png else "補正" if raw else "原画") + "未確定"
        if n in status["received"]:
            if pair in ("suspected_flip", "order_review", "conflict"):
                flags["side"] = "表裏または転送順に疑い"
            elif pair != "consistent":
                flags["unknown"] = "表裏の判定不能"
            if n in failures or None in failures:
                flags["unknown"] = "表裏の解析失敗"
            if face.get("angle_review") or n in run.get("angle_review_faces", []):
                flags["angle"] = "傾きを要確認"
            if face.get("outside") or face.get("crop_review"):
                flags["crop"] = "輪郭の欠け疑い"
            if face.get("blank_candidate"):
                flags["blank"] = "白紙候補"
            if n in duplicates:
                flags["duplicate"] = "別の面と同じ内容"
            if ("correct", key_for(n - 1)) in issues:
                flags["unknown"] = "補正失敗・四辺と角度の判定不能"
        if ("double feed", n) in issues or ("double feed", key_for(n - 1)) in issues:
            flags["feed"] = "重送疑い"
        if ("pair dimensions", n if n % 2 else n - 1) in issues:
            flags["crop"] = "表裏の寸法差"
        # Bind any subsequent preview to this inspection. A partial run without
        # a manifest can still display an independently verified receipt.
        fields = ("n", "id", "bmp_bytes", "bmp_sha256", "raw_bytes", "raw_sha256",
                  "raw_saved", "png_bytes", "png_sha256", "png_saved")
        expected = {k: face[k] for k in fields if k in face} if face else None
        result.append(dict(n=n, raw=raw, png=png, flags=flags, state="pending",
                           operator="", reason="", at="", expected=expected))
    if sides.get("review_required") and not any(f["flags"] for f in result):
        for face in result:
            face["flags"]["unknown"] = "指摘箇所の特定不能"
    return result


def _summarize(status):
    faces = status["faces"]
    for face in faces:
        face["flags"].pop("manual", None)
        if face["state"] in ("hold", "rescan"):
            face["flags"]["manual"] = STATES[face["state"]]
    for state in STATES:
        status["pending_count" if state == "pending" else state] = sum(f["state"] == state for f in faces)
    status["flagged"] = [f["n"] for f in faces if f["flags"]]
    status["unassessed"] = [f["n"] for f in faces if "unknown" in f["flags"]]
    status["review_complete"] = (status["records_ok"] and bool(faces) and not len(faces) % 2
                                 and status["confirmed"] == len(faces))
    status["handoff_allowed"] = (status["review_complete"] and status["complete"]
                                 and status["closed"] and not status["synthetic"])
    return status


def review_status(run_id, *, on_verified=None, on_total=None):
    folder = run_folder(run_id)
    run = _optional(folder / "run.json")
    job = _optional(folder / "job.json")
    if (run and run.get("directory") != run_id) or (job and job.get("run") != run_id):
        raise ValueError("Wrong review target")
    _optional(folder / "start.json")
    try:
        storage._regular(folder / "side-check.html")
    except FileNotFoundError:
        pass
    status = verify_fast.status(folder, on_verified=on_verified, on_total=on_total)
    if (run != _optional(folder / "run.json") or job != _optional(folder / "job.json")):
        raise ValueError("Run changed during review")
    source = run.get("source", {})
    closed = (run.get("source_closed_ok") is True and source.get("closed") is True
              and type(source.get("pending")) is int and source["pending"] == 0
              and (plan_from(run) is not None or source.get("feeder_empty") is True))
    live = (run_id.startswith("scan_") and run.get("mode") == "ScanTwenty"
            or run_id.startswith("replay_") and run.get("mode") == "Archive"
            and str(run.get("recorded_source")).startswith("scan_"))
    manifest = _digest(run)
    faces = _warnings(run, status)
    unfinished_review = False
    try:
        decisions, last, revision, has_cursor = _read_history(folder, manifest, len(faces))
        for n, decision in decisions.items():
            faces[n - 1].update(decision)
        records_ok = True
    except (KeyError, OSError, ValueError, TypeError) as exc:
        # Do not let an unreadable review journal hide the saved images.
        unfinished_review = isinstance(exc, _PendingDecision)
        decisions, last, revision, records_ok, has_cursor = {}, 1, 0, False, False
    status.update(run=run_id, closed=closed, records_ok=records_ok,
                  sheets=status.get("sheets", plan_from(run)), total_faces=len(faces),
                  can_record=bool(run) and bool(faces) and records_ok,
                  faces=faces, revision=revision, history=_digest(decisions), unfinished_review=unfinished_review,
                  synthetic=not live or job.get("synthetic") is True, last_face=last, manifest=manifest,
                  has_cursor=has_cursor,
                  fields={k: v for k, v in job.get("fields", {}).items()
                          if k in ("project", "box", "book", "bundle", "operator") and isinstance(v, str)})
    return _summarize(status)


def record_decision(run_id, face, state, operator, reason="", expected_revision=None, *,
                    snapshot=None, on_verified=None):
    operator, reason = operator.strip(), reason.strip()
    _check_decision(face, state, operator, reason)
    folder = run_folder(run_id)
    run = _read_json(folder / "run.json", 4 * 1024**2)
    manifest = _digest(run)
    total = storage.run_shape(folder)[1]
    _face_number(face, total)
    if snapshot is not None:
        decisions, _, revision, _ = _read_history(folder, manifest, total)
        if (snapshot["run"] != run_id or snapshot["manifest"] != manifest
                or len(snapshot["faces"]) != total
                or snapshot["revision"] != revision or snapshot["history"] != _digest(decisions)):
            raise ValueError("Stale review")
    # Don't reread the entire batch for each individual GUI decision. Never
    # derive handoff eligibility from the cached inspection, even on edits.
    if (snapshot is None or state == "confirmed"
            and sum(d["state"] == "confirmed" for d in decisions.values()) >= total - 1):
        status = review_status(run_id, on_verified=on_verified)
    else:
        status = deepcopy(snapshot)
    if (not status["can_record"] or status["manifest"] != manifest
            or expected_revision is not None and expected_revision != status["revision"]):
        raise ValueError("Stale or unreadable review history")
    row = status["faces"][face - 1]
    if state == "confirmed":
        if not row["raw"] or not row["png"]:
            raise ValueError("Missing image")
        expected = run["faces"][face - 1]
        for kind in ("raw", "png"):
            read_image(run_id, face, kind, expected)
    directory = _journal(run_folder(run_id), create=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    decision = dict(state=state, operator=operator, reason=reason, at=stamp)
    revision = status["revision"] + 1
    entry = dict(run=run_id, manifest=status["manifest"], n=face, revision=revision, **decision)
    entry["sha256"] = _digest(entry)
    # Racing editors contend for exactly the same exclusive file, never overwrite.
    destination = directory / f"{revision:08d}.json"
    if len(_history_files(directory)) != revision - 1:
        raise ValueError("Review revision changed")
    storage._commit(destination, storage._json(entry))
    row.update(decision)
    current = {row["n"]: {k: row[k] for k in decision} for row in status["faces"] if row["at"]}
    status.update(revision=revision, last_face=face, history=_digest(current), has_cursor=False)
    _summarize(status)
    if status["review_complete"]:
        persisted, _, version, _ = _read_history(folder, manifest, total)
        if version != revision or current != persisted:
            raise ValueError("Review revision changed")
    return status
