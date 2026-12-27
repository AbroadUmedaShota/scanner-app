"""Prove a run belongs to the selected storage area before reading operator data."""
import json
import os
from pathlib import Path
import re

from gui_demo import DemoSource, SCENARIOS
from scan_plan import plan_from
import storage

RUN = re.compile(r'(scan|sim|replay)_[0-9]{8}_[0-9]{6}_[0-9]{6}')
_MODES = {'scan': ('ScanTwenty', 'live'), 'sim': ('Synthetic', 'demo'), 'replay': ('Archive', 'replay')}


def practice_root():
    return Path(os.getenv('FI_DEMO_DIR', Path(os.environ['LOCALAPPDATA']) / 'ScannerApp' / 'practice'))


def overlap(a, b):
    a, b = Path(os.path.normpath(a)), Path(os.path.normpath(b))
    return a.is_relative_to(b) or b.is_relative_to(a)


def _require(value):
    if not value:
        raise ValueError('Run origin does not match the selected storage area')


def _record(path):
    try:
        size = storage._regular(path)
    except FileNotFoundError:
        return None
    _require(0 < size <= (4 * 1024**2 if path.name == 'run.json' else 4096))
    data = json.loads(path.read_bytes())
    _require(isinstance(data, dict) and data)
    return data


def _physical(profile):
    return (isinstance(profile, dict) and set(profile) == {'FJIC4000.xml', 'fjictwinGui.ini'}
            and all(isinstance(v, str) and re.fullmatch('[a-f0-9]{64}', v) for v in profile.values()))


def _check_profile(profile, demo):
    if demo:
        _require(profile == {'synthetic': 'fixture'} or
                 any(profile == {'synthetic': DemoSource.VERSION, 'scenario': case}
                     for case in SCENARIOS))
    else:
        _require(_physical(profile))


def check_practice_root(root):
    """Reject an old physical records location, even if FI_DATA_DIR has changed."""
    if not root.exists():
        return
    for folder in root.iterdir():
        if not RUN.fullmatch(folder.name):
            continue
        _require(not folder.name.startswith('scan_'))
        if folder.name.startswith('replay_'):
            try:
                storage._directory(folder)
                start = _record(folder / 'start.json') or {}
            except (OSError, ValueError, RecursionError):
                continue  # Unreadable entries are individually denied by guard_run.
            _require(not _physical(start.get('profile_before')))
            try:
                run = _record(folder / 'run.json') or {}
            except (OSError, ValueError, RecursionError):
                continue
            _require(not str(run.get('recorded_source')).startswith('scan_'))


def _reserved(folder, job):
    """A launch can fail before start.json. Accept only a bound, still empty reservation."""
    req = job['request_id']
    _require(re.fullmatch('[a-f0-9]{32}', req))
    claims = folder.parent / '.requests'
    storage._directory(claims)
    storage._directory(claims / req)
    marker = claims / req / 'run'
    _require(storage._regular(marker) <= 64 and marker.read_bytes() == folder.name.encode('ascii'))
    for kind in ('raw', 'png', 'ledger'):
        storage._directory(folder / kind)
        _require(not any((folder / kind).iterdir()))


def _origin(folder, demo):
    storage._run(folder)
    prefix = RUN.fullmatch(folder.name)[1]
    _require(prefix == 'replay' or prefix == ('sim' if demo else 'scan'))
    mode, operation = _MODES[prefix]
    start = _record(folder / 'start.json')
    profile = None
    if start is not None:
        _require(start['run'] == folder.name and start['mode'] == mode)
        profile = start['profile_before']
        _check_profile(profile, demo)
    run = _record(folder / 'run.json')
    if run is not None:
        _require(start is not None and run['mode'] == mode and run['directory'] == folder.name
                 and run['profile_before'] == profile)
        if 'profile_after' in run:
            _check_profile(run['profile_after'], demo)
        if 'source' in run:
            _require(run['source']['physical_scan'] is (prefix == 'scan'))
    job = _record(folder / 'job.json')
    plans = {plan_from(item) for item in (job, start, run) if item is not None}
    _require(len(plans) == 1)
    if job is not None:
        _require(job['run'] == folder.name and job['mode'] == operation and job['synthetic'] is demo)
    if start is None:
        _require(job is not None and run is None)
        _reserved(folder, job)
    if prefix == 'replay':
        parent = run['recorded_source'] if run is not None else job['recording']
        _require(RUN.fullmatch(parent) and parent.startswith('sim_' if demo else 'scan_'))
        if job is not None:
            _require(job['recording'] == parent)
        before = _origin(folder.parent / parent, demo)
        _require(before is not None and (not start or before == profile))
    else:
        _require(not (job or {}).get('recording') and not (run or {}).get('recorded_source'))
    return profile


def guard_run(folder: Path):
    """Check all available origin evidence. Missing summaries alone are recoverable."""
    try:
        root = folder.parent
        practice = practice_root()
        _require(RUN.fullmatch(folder.name) and (root == practice or not overlap(root, practice)))
        _origin(folder, root == practice)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError('Run origin unavailable or inconsistent') from None
