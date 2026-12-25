"""Check a completed local batch, optionally against its recorded source."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def check(valid, message):
    if not valid:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def manifest(folder):
    return json.loads((folder / "run.json").read_text(encoding="utf8"))


def verify(folder, reference=None):
    folder = folder.resolve(strict=True)
    run = manifest(folder)
    faces = run["faces"]
    check(not run["issues"] and run["transfer_and_write_complete"] and len(faces) == 40,
          "Incomplete batch")
    check(run["mode"] in ("Archive", "ScanTwenty"), "Unknown mode")
    if run["mode"] == "Archive":
        name = run["recorded_source"]
        check(re.fullmatch(r"scan_\d{8}_\d{6}_\d{6}", name), "Invalid recording name")
        if reference is None:
            reference = folder.parent / name
        check(reference.name == name, "Unexpected recording")
    else:
        check(run["profile_before"] == run["profile_after"], "Changed scanner profile")
    if reference is not None:
        original = manifest(reference)
        check(original["mode"] == "ScanTwenty" and len(original["faces"]) == 40,
              "Invalid reference")
        if run["mode"] == "ScanTwenty":
            check(run["profile_after"] == original["profile_after"], "Different scanner profile")

    for kind, ext in (("raw", ".bmp.zst"), ("png", ".png")):
        directory = folder / kind
        check(len(list(directory.iterdir())) == 40, f"Unexpected {kind} file count")
        for i, face in enumerate(faces):
            key = f"{i // 2 + 1:02}_" + ("back" if i % 2 else "front")
            check(face["id"] == key and face["n"] == i + 1, "Invalid face order")
            check(face[kind + "_write_start"] <= face[kind + "_written"]
                  <= face[kind + "_flush_start"] <= face[kind + "_saved"] <= run["workers_done"],
                  f"Invalid save timing for {kind} {key}")
            path = directory / (key + ext)
            check(path.is_file() and path.stat().st_size == face[kind + "_bytes"],
                  f"File missing or wrong size for {kind} {key}")
            if reference is not None:
                prior = original["faces"][i]
                check(key == prior["id"], "Reference order mismatch")
                if run["mode"] == "Archive":
                    check(digest(path) == digest(reference / kind / path.name),
                          f"Content mismatch for {kind} {key}")
                    for field in ("bmp_crc", "pixel_crc", "matrix", "angle", "scale", "outside"):
                        check(face[field] == prior[field], f"Mismatch for {key} {field}")
        print(kind, len(faces), "confirmed", run["mode"])

    start = run["source"]["start"]
    print("timing", [(k, round(run[k], 3)) for k in (
        "enable_to_archive_s", "enable_to_png_s", "enable_to_closed_and_saved_s", "app_to_all_s")])
    print("last encoded, written", max(x["encoded_at"] for x in faces) - start,
          max(x["png_written"] for x in faces) - start)
    print("review", run["angle_review_faces"], run["side_check"]["review_required"])
    if run["mode"] == "ScanTwenty":
        print("transfer", run["source"]["last_transfer_sec"], run["max_slot_wait_s"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--reference", type=Path, help="Original scan directory")
    args = parser.parse_args()
    verify(args.folder, args.reference)
