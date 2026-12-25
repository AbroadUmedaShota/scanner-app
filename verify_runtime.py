"""Read-only preflight for a separately provisioned PaperStream runtime."""
import hashlib
import json
import os
from pathlib import Path
import re


def external_path(variable):
    value = os.environ.get(variable, "")
    path = Path(value)
    if not path.is_absolute() or not re.fullmatch(r"[a-zA-Z]:", path.drive):
        raise RuntimeError(f"Set {variable} to an absolute local path")
    path = path.resolve(strict=True)
    if path.is_relative_to(Path(__file__).resolve().parent):
        raise RuntimeError(f"{variable} must be outside the source tree")
    return path


def check_digest(path, expected):
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise RuntimeError("Invalid SHA-256 in local baseline")
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Missing or linked file in runtime or profiles")
    with path.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != expected.lower():
        raise RuntimeError("Driver or profile mismatch: " + path.name)


def verify():
    root = external_path("FI_RUNTIME_DIR")
    baseline = json.loads(external_path("FI_BASELINE_JSON").read_text("utf-8-sig"))
    installed = Path(os.environ["WINDIR"]) / "twain_32" / "Fjicube"
    profiles = Path(os.environ["LOCALAPPDATA"]) / "Fujitsu" / "iCube"
    expected = baseline["runtime"]
    if not isinstance(expected, dict) or "Fjic4000.ds" not in expected:
        raise RuntimeError("Missing TWAIN source baseline")
    names = set()
    for directory, folders, files in root.walk(on_error=raise_error):
        for name in folders + files:
            path = directory / name
            if path.is_symlink() or path.is_junction():
                raise RuntimeError("Links are not allowed in the runtime")
        for name in files:
            names.add((directory / name).relative_to(root).as_posix())
    if names != set(expected):
        raise RuntimeError("Local runtime inventory does not match baseline")
    for name, digest in expected.items():
        check_digest(root / name, digest)
        check_digest(installed / ("Fjicwrap.wrp" if name == "Fjic4000.ds" else name), digest)
    for name in ("FJIC4000.xml", "fjictwinGui.ini"):
        check_digest(profiles / name, baseline["profiles"][name])


def raise_error(error):
    raise error


if __name__ == "__main__":
    verify()
    print("Driver, local runtime and profiles verified")
