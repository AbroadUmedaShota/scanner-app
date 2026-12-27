"""Synchronous operator service and local CLI. No device access on import or inquiry."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import uuid

import fast_batch
import gui_records
from scan_plan import DEFAULT_SHEETS, MAX_FACES, MAX_SHEETS, checked_total, plan_from, target_faces, validate_sheets
from gui_demo import DemoSource, SCENARIOS
from gui_scope import check_practice_root, guard_run, overlap, practice_root
import storage
import verify_fast

MODES = {'demo': 'Synthetic', 'live': 'ScanTwenty', 'replay': 'Archive'}
FIELDS = ('project', 'box', 'book', 'bundle', 'operator')


def use_demo_storage():
    """Select once at process startup, before creating worker threads."""
    practice = practice_root()
    actual = Path(os.getenv('FI_DATA_DIR', Path(os.environ['LOCALAPPDATA']) / 'ScannerApp' / 'runs'))
    storage._check_tree(practice)
    if overlap(practice, actual):
        raise ValueError('デモと通常の保存先を分けてください。')
    check_practice_root(practice)
    os.environ['FI_DATA_DIR'] = str(practice)


def use_record_storage():
    """Check the records namespace without checking capacity or starting hardware."""
    _location('live')


def _location(mode):
    path = storage._root_path()
    practice = practice_root()
    if (mode == 'demo' and path != practice or
            overlap(path, practice) and (mode == 'live' or path != practice)):
        raise ValueError('保存先とモードを確認してください。')
    if path == practice:
        check_practice_root(path)
    return path


def preflight(mode, sheets=DEFAULT_SHEETS):
    """Local path and space only. Do not create folders, launch a scanner or read profiles."""
    result = dict(ok=False, path='', free=-1, required=0, reason='保存先の設定を確認してください。')
    try:
        path = _location(mode)
        result['required'] = storage.capacity(
            MODES[mode], sheets, practice=mode == 'replay' and path == practice_root())['required']
        result.update(path=str(path), reason=f'{path.drive} 空き容量不明')
        base = next(p for p in (path, *path.parents) if p.exists())
        free = shutil.disk_usage(base).free
        if type(free) is int and free >= 0:
            short = result['required'] - free
            result.update(free=free, ok=short <= 0,
                          reason=f'{path.drive} 不足 {short:,} bytes' if short > 0 else '')
    except (KeyError, OSError, ValueError, StopIteration):
        pass
    return result


def _identity(fields):
    if not isinstance(fields, dict) or set(fields) != set(FIELDS):
        raise ValueError('案件、箱、冊子、束、担当を指定してください。')
    cleaned = {}
    for key, text in fields.items():
        if (not isinstance(text, str) or not 1 <= len(text.strip()) <= 64
                or any(unicodedata.category(c).startswith('C') for c in text)):
            raise ValueError('各項目を制御文字のない1～64文字で入力してください。')
        cleaned[key] = text.strip()
    return cleaned


def _existing(claim, job):
    # Only the process that created the claim can start. A crash before publishing
    # the binding leaves an unknown request; never acquire again on its behalf.
    storage._directory(claim)
    marker = claim / 'run'
    for _ in range(40):
        try:
            if storage._regular(marker) > 64:
                raise ValueError('Invalid request binding')
            break
        except FileNotFoundError:
            time.sleep(.05)
    else:
        raise RuntimeError('処理中または結果不明です。履歴を確認してください。')
    name = marker.read_text(encoding='ascii')
    folder = gui_records.run_folder(name)
    prior = gui_records._read_json(folder / 'job.json')
    prior['sheets'] = plan_from(prior)
    if 'loaded_sheets' in prior:
        validate_sheets(prior['loaded_sheets'])
    if prior != dict(job, run=name):
        raise ValueError('要求IDと記録が一致しません。')
    return name


def _progress_event(event, run, sheets=DEFAULT_SHEETS):
    """Copy only bounded progress facts. Counts alone never identify a face."""
    target = target_faces(sheets)
    limit = target or MAX_FACES
    if (not isinstance(event, dict) or event.get('run') != run
            or event.get('phase') not in ('receiving', 'saving', 'verifying')
            or not all(type(event.get(k)) is int and event[k] >= 0
                       for k in ('received', 'raw', 'png', 'pending_bytes'))
            or not max(event['raw'], event['png']) <= event['received'] <= limit
            or not isinstance(event.get('warnings'), list)
            or not all(type(n) is int and 1 <= n <= limit for n in event['warnings'])):
        return None
    row = {k: event[k] for k in ('run', 'phase', 'received', 'raw', 'png',
                                'pending_bytes', 'warnings')}
    if 'sheets' in event or 'total_faces' in event:
        total = event.get('total_faces')
        if (type(event.get('sheets')) is not type(sheets) or event.get('sheets') != sheets or
                target is not None and (type(total) is not int or total != target) or
                target is None and total is not None and
                (type(total) is not int or total != row['received'] or total < 2 or total % 2)):
            return None
        row.update(sheets=sheets, total_faces=total)
    for kind in ('raw', 'png'):
        key = kind + '_faces'
        if key not in event:
            continue
        numbers = event[key]
        if (not isinstance(numbers, list) or len(numbers) != event[kind]
                or not all(type(n) is int and 1 <= n <= row['received'] for n in numbers)
                or numbers != sorted(set(numbers))):
            return None
        row[key] = numbers
    return row


def _launch(dest, emit, sheets=DEFAULT_SHEETS):
    """Only after explicit confirmation. Keep the existing checks and mutex in the launcher."""
    ps = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    launcher = Path(__file__).resolve().with_name('fast_twenty.ps1')
    validate_sheets(sheets)
    selection = (['-ScanTwenty'] if sheets == DEFAULT_SHEETS else
                 ['-Scan', '-AllSheets'] if sheets is None else ['-Scan', '-Sheets', str(sheets)])
    args = [str(ps), '-NoProfile', '-NonInteractive', '-File', str(launcher),
            *selection, '-GuiRun', dest.name]
    with subprocess.Popen(args, cwd=launcher.parent, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW) as child:
        for line in child.stdout:
            # The launcher also writes fixed notices. Never forward arbitrary text.
            try:
                event = _progress_event(json.loads(line), dest.name, sheets)
                if event is not None:
                    emit(event)
            except (KeyError, ValueError):
                continue
        if child.wait() != 0:
            raise RuntimeError('実機処理が正常に終了していません。保存記録と機器を確認してください。')
    # Exit and progress alone do not prove transfer closure.
    try:
        guard_run(dest)
        run = gui_records._read_json(dest / 'run.json', 4 * 1024**2)
        source = run['source']
        if (run['mode'] != 'ScanTwenty' or plan_from(run) != sheets
                or run['source_closed_ok'] is not True
                or source['physical_scan'] is not True or source['closed'] is not True
                or type(source['pending']) is not int or source['pending'] != 0
                or checked_total(run) != len(run['faces']) or len(source['transfers']) != len(run['faces'])
                or run['raw_complete'] is not True or run['transfer_and_write_complete'] is not True
                or run['report_saved'] is not True or run['issues']):
            raise ValueError('Unconfirmed transfer')
    except (OSError, KeyError, TypeError, ValueError):
        raise RuntimeError('実機終了と保存記録を確認できません。再給紙しないでください。') from None


class BundleChanged(RuntimeError):
    """The operator has not seen the current destination or duplicate record."""


def _bundle_snapshot(path, fields, skip_run):
    # CLI-only practice jobs need no Qt dependencies.
    from gui_history import duplicate
    return str(path), duplicate(fields, skip_run=skip_run)


def run_job(mode, fields, on_progress, cancel, *, scenario='normal', recording=None,
            request_id, confirm_live=False, pace_demo=False, expected_bundle=None,
            sheets=DEFAULT_SHEETS, loaded_sheets=None):
    """Execute once per local request ID. Returns a run name, never a completion verdict."""
    if (mode not in MODES or scenario not in SCENARIOS or mode != 'demo' and scenario != 'normal'
            or not isinstance(request_id, str)
            or not re.fullmatch(r'[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}', request_id)
            or (mode == 'replay') != (recording is not None)
            or mode == 'live' and (confirm_live is not True or expected_bundle is None)):
        raise ValueError('開始条件を確認してください。')
    validate_sheets(sheets)
    if loaded_sheets is not None:
        if mode != 'demo' or sheets is not None:
            raise ValueError('仮の原稿枚数はデモの「すべて」で指定してください。')
        validate_sheets(loaded_sheets)
    elif mode == 'demo' and sheets is None:
        loaded_sheets = DEFAULT_SHEETS
    budget = sheets
    path = _location(mode)
    synthetic = path == practice_root()
    if mode == 'replay':
        prefix = 'sim' if synthetic else 'scan'
        if not isinstance(recording, str) or not re.fullmatch(
                prefix + r'_[0-9]{8}_[0-9]{6}_[0-9]{6}', recording):
            raise ValueError('保存先と取得元が一致しません。')
        folder = gui_records.run_folder(recording)
        record = gui_records._optional(folder / 'run.json')
        if sheets != DEFAULT_SHEETS:
            raise ValueError('再補正では元の枚数を使用します。')
        sheets = plan_from(record)
        budget = checked_total(record) // 2
        original = gui_records._optional(folder / 'job.json')
        if original and original.get('run') != recording:
            raise ValueError('取得元を確認してください。')
        previous = original.get('fields', {})
        if fields is None:
            fields = previous
        elif previous and any(fields.get(k) != previous.get(k) for k in FIELDS if k != 'operator'):
            raise ValueError('元の案件と束を確認してください。')
        if synthetic:
            scenario = original.get('scenario')
            if scenario not in SCENARIOS:
                raise ValueError('デモの取得条件を確認してください。')
    identity = {} if mode == 'replay' and fields == {} else _identity(fields)
    job = dict(request_id=request_id, mode=mode, scenario=scenario, recording=recording,
               fields=identity, synthetic=synthetic, sheets=sheets)
    if loaded_sheets is not None:
        job['loaded_sheets'] = loaded_sheets
    claims = path / '.requests'
    claim = claims / request_id
    if claims.exists():
        storage._directory(claims)
        if claim.exists():
            return _existing(claim, job)
    plan = preflight(mode, budget)
    if not plan['ok']:
        raise storage.SpaceError(plan['reason'])

    def check_bundle(skip_run=None):
        if expected_bundle is None:
            return
        try:
            current = _bundle_snapshot(_location(mode), identity, skip_run)
            if len(expected_bundle) == 4:
                validate_sheets(expected_bundle[2])
                validate_sheets(expected_bundle[3])
                current = (*current, sheets, loaded_sheets)
            elif sheets != DEFAULT_SHEETS or loaded_sheets is not None:
                raise BundleChanged('Unconfirmed scan plan')
        except (OSError, ValueError, KeyError, TypeError):
            raise BundleChanged('Cannot recheck the bundle') from None
        if current != expected_bundle or current[0] != str(path):
            raise BundleChanged('Destination or bundle history changed')

    check_bundle()
    if cancel.is_set():
        raise RuntimeError('開始前に取り消しました。')
    storage.root()
    claims.mkdir(exist_ok=True)
    storage._directory(claims)
    try:
        claim.mkdir()
    except FileExistsError:
        return _existing(claim, job)

    def emit(event):
        try:
            on_progress(event)
        except Exception:
            pass  # Closing the observer cannot discard a received page.

    def reserve():
        folder = storage.create_run(MODES[mode], budget, practice=mode == 'replay' and synthetic)
        storage.atomic_json(folder / 'job.json', dict(job, run=folder.name))
        storage._commit(claim / 'run', folder.name.encode('ascii'))
        emit(dict(run=folder.name, phase='preparing', received=0, raw=0, png=0,
                  sheets=sheets, total_faces=target_faces(budget),
                  pending_bytes=0, warnings=[]))
        # Two windows may both have observed an empty history. Publish our
        # reservation first, then reject a competing one before launching.
        check_bundle(folder.name)
        return folder

    if mode == 'live':
        dest = reserve()
        if cancel.is_set():
            raise RuntimeError('開始前に取り消しました。')
        _launch(dest, emit, sheets)
    else:
        source = (DemoSource(scenario, paced=pace_demo, sheets=sheets, loaded_sheets=loaded_sheets)
                  if mode == 'demo' else None)
        dest = fast_batch.run(MODES[mode], recording, source=source, reserve=reserve,
                              on_progress=emit, cancel=cancel, sheets=sheets)
    return dest.name


def _public(status):
    """Allowlisted facts only. In particular, no fields, review reasons or paths."""
    return {k: status[k] for k in (
        'run', 'synthetic', 'sheets', 'total_faces', 'received', 'raw', 'png', 'pending', 'missing', 'complete',
        'review_required', 'replay_allowed', 'confirmed', 'pending_count', 'hold', 'rescan',
        'revision', 'flagged', 'records_ok', 'review_complete', 'handoff_allowed')}


def main(argv=None):
    parser = verify_fast.Parser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    demo = actions.add_parser('demo', help='Generate an offline practice run')
    demo.add_argument('--scenario', choices=SCENARIOS, default='normal')
    selection = demo.add_mutually_exclusive_group()
    selection.add_argument('--sheets', metavar='N', action='append',
                           help=f'Scan a fixed number of sheets (1 to {MAX_SHEETS})')
    selection.add_argument('--all-sheets', action='count', default=0,
                           help='Simulate a read until the feeder is empty')
    demo.add_argument('--loaded-sheets', metavar='N', action='append',
                      help='Number of simulated sheets for --all-sheets')
    replay = actions.add_parser('replay', help='Correct saved originals into a new folder')
    status = actions.add_parser('status', help='Verify images and review status')
    decide = actions.add_parser('decide', help='Practice only. JSON stdin: face, state, operator, reason, revision')
    for cmd in (status, replay, decide):
        cmd.add_argument('run')
    for cmd in (status, replay):
        cmd.add_argument('--records', action='store_true', help='Use actual local records instead of practice')
    for cmd in (demo, replay):
        cmd.add_argument('--request-id', default=None, help='UUID4 as 32 lowercase hex digits')
    args = parser.parse_args(argv)
    try:
        options = {}
        if args.action == 'demo':
            if args.all_sheets > 1 or args.loaded_sheets and not args.all_sheets:
                raise ValueError('Invalid practice options')
            if args.all_sheets:
                options['sheets'] = None
            for key in ('sheets', 'loaded_sheets'):
                values = getattr(args, key)
                if values is not None:
                    if len(values) != 1 or not re.fullmatch(r'[1-9][0-9]{0,2}', values[0]):
                        raise ValueError('Invalid sheet count')
                    options[key] = validate_sheets(int(values[0]))
        if not getattr(args, 'records', False):
            use_demo_storage()
        else:
            use_record_storage()
        rid = getattr(args, 'request_id', None)
        if rid is None:
            rid = uuid.uuid4().hex
        if args.action in ('demo', 'replay'):
            original = getattr(args, 'run', None)
            fields = (None if original else
                      dict(project='DEMO-001', box='01', book='001', bundle='01', operator='担当A'))
            name = run_job(args.action, fields, lambda _: None, threading.Event(),
                           request_id=rid, scenario=getattr(args, 'scenario', 'normal'),
                           recording=original, **options)
        else:
            name = args.run
        result = gui_records.review_status(name)
        if args.action == 'decide':
            if not result['synthetic'] or not result['complete']:
                raise ValueError('Completed practice run required')
            raw = sys.stdin.buffer.read(4097)
            if len(raw) > 4096:
                raise ValueError('Input too long')
            data = json.loads(raw.decode('utf8'))
            if (set(data) != {'revision', 'face', 'state', 'operator', 'reason'}
                    or type(data['revision']) is not int):
                raise ValueError('Invalid decision')
            result = gui_records.record_decision(name, data['face'], data['state'], data['operator'],
                                                 data['reason'], expected_revision=data['revision'])
        output = _public(result)
        if args.action in ('demo', 'replay'):
            output['request_id'] = rid
        print(json.dumps(output))
        return 0 if result['complete'] else 2
    except Exception:
        print(json.dumps(dict(error='operation_unconfirmed', complete=False)))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
