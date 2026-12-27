"""One duplex acquisition. Synthetic and archive inputs have no device path."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import struct
import threading
import zlib
from compression import zstd

from archive_source import RecordedSource
from channel import LocalRing, key_for, SLOT, clock
from correction import correct, encode_png
from scan_plan import DEFAULT_SHEETS, MAX_FACES, MAX_SHEETS, plan_from, target_faces, validate_sheets
from side_check import SideCheck
from side_report import render
import storage
import verify_fast

WAIT_SECONDS = 90
QUEUE_FACES = 40
PNG_LIMIT = 16 * 1024**2


class _StorageHalt(Exception):
    """An output writer failed before this transfer could be authorized."""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def crc(data):
    return '%08x' % zlib.crc32(data)


def _pixel_digest(bmp):
    """Identify matching RGB content without BMP metadata, row order or padding."""
    if len(bmp) < 54:
        return None
    magic, offset, header, width, height, planes, depth, codec = struct.unpack_from(
        '<2s8xIIiiHHI', bmp)
    row = width * 3
    stride = (row + 3) & ~3
    rows = abs(height)
    if (magic != b'BM' or (planes, depth, codec) != (1, 24, 0)
            or header < 40 or offset < 14 + header or width <= 0 or rows == 0
            or offset + rows * stride > len(bmp)):
        return None
    digest = hashlib.sha256(struct.pack('<II', width, rows))
    data = memoryview(bmp)[offset:offset + rows * stride]
    if height > 0 and stride == row:
        digest.update(data)
    else:
        for index in (range(rows) if height > 0 else reversed(range(rows))):
            start = index * stride
            digest.update(data[start:start + row])
    return digest.hexdigest()


def profiles():
    return {p: sha((Path(os.environ['LOCALAPPDATA']) / 'Fujitsu' / 'iCube' / p).read_bytes())
            for p in ('FJIC4000.xml', 'fjictwinGui.ini')}


def _counts(dest, batch, *, preview=False):
    # Observe each receipt flag once. The two writers can progress independently
    # and a failed correction may leave a hole anywhere in the sequence.
    faces = [(r['n'], r['bmp_bytes'], 'raw_saved' in r, 'png_saved' in r)
             for r in tuple(batch['faces'])]
    raw = [n for n, _, saved, _ in faces if saved]
    png = [n for n, _, _, saved in faces if saved]
    sheets = plan_from(batch)
    total = batch.get('total_faces', target_faces(sheets))
    if sheets is None and batch['mode'] != 'Archive' and not batch.get('source_closed_ok'):
        total = None
    counts = dict(run=dest.name, mode=batch['mode'], state='saving',
                  sheets=sheets, total_faces=total,
                  received=len(faces), raw=len(raw), png=len(png),
                  pending_raw=len(faces)-len(raw), pending_png=len(faces)-len(png),
                  pending_bytes=sum(size for _, size, a, b in faces if not (a and b)))
    if preview:
        counts.update(raw_faces=raw, png_faces=png)
    return counts


def progress(dest, batch):
    """Only counts and the generated run ID belong in the progress stream."""
    print(json.dumps(_counts(dest, batch)), flush=True)


def _timing(bridge, live, count, sheets):
    # Never forward arbitrary device output, exception text or local file paths.
    info = bridge.measure(live)
    rows = info['transfers']
    if (info['closed'] is not True or type(info['pending']) is not int or info['pending'] != 0
            or not 2 <= count <= MAX_FACES or count % 2
            or (sheets is not None and count != target_faces(sheets))
            or (sheets is None and info.get('feeder_empty') is not True)
            or len(rows) != count or any(len(row) != 4 or row[0] != i + 1
                or any(type(v) is not int or v < 0 for v in row) for i, row in enumerate(rows))):
        raise ValueError('transfer not confirmed')
    return dict(start=float(info['start']), hz=int(info['hz']), transfers=rows,
                closed=True, pending=0, physical_scan=live,
                **({'feeder_empty': True} if sheets is None else {}),
                last_transfer_sec=rows[-1][3] / 1000,
                disabled_sec=float(info['disabled_sec']) if live else None)


def _correct(r, packed, demo=None):
    r['processing_at'] = clock()
    raw = zstd.decompress(packed)
    if len(raw) != r['bmp_bytes'] or sha(raw) != r['bmp_sha256']:
        raise ValueError('raw data mismatch')
    r['decoded_at'] = clock()
    r['source_pixels_sha256'] = _pixel_digest(raw)
    result, info = correct(raw) if demo is None else demo.correct(raw, r['n'])
    r.update(info)
    r['corrected_at'] = clock()
    r['pixel_crc'] = crc(result)
    png = encode_png(result)
    r['encoded_at'] = clock()
    if not 0 < len(png) <= PNG_LIMIT:
        raise ValueError('PNG exceeds budget')
    return png


def _bounded(operation, *args, limit=None, heartbeat=False, **kwargs):
    """Do not let a missing completion signal block the operator indefinitely."""
    result = queue.SimpleQueue()

    def call():
        try:
            # Verification may take many minutes. Restart the idle timeout
            # only on actual progress through the files and receipts.
            if heartbeat:
                kwargs['on_progress'] = lambda: result.put(None)
            result.put((True, operation(*args, **kwargs)))
        except Exception as exc:
            result.put((False, exc))

    threading.Thread(target=call, daemon=True).start()
    try:
        timeout = WAIT_SECONDS if limit is None else min(WAIT_SECONDS, limit)
        while True:
            message = result.get(timeout=timeout)
            if message is not None:
                ok, value = message
                break
    except queue.Empty:
        raise TimeoutError('completion unconfirmed') from None
    if not ok:
        raise value
    return value


def _check_parent(mode, name):
    parent = verify_fast.original(name)
    start = verify_fast.load(parent, 'start.json')
    prefix = 'scan_' if mode == 'ScanTwenty' else 'sim_'
    if (start['run'] != name or start['mode'] != mode or not name.startswith(prefix)
            or plan_from(start) != DEFAULT_SHEETS):
        raise ValueError('Wrong parent acquisition')
    for filename in ('job.json', 'run.json'):
        if (parent / filename).exists() and plan_from(verify_fast.load(parent, filename)) != DEFAULT_SHEETS:
            raise ValueError('Inconsistent parent scan plan')


def run(mode, recording=None, *, source=None, resume_from=None, reserve=None,
        on_progress=None, cancel=None, sheets=DEFAULT_SHEETS):
    entered = clock()
    validate_sheets(sheets)
    live = mode == 'ScanTwenty'
    synthetic = mode == 'Synthetic'
    if not (live or synthetic or mode == 'Archive') or synthetic != (source is not None):
        raise ValueError('Unexpected acquisition mode')
    if live and os.environ.get('FI_LOCAL_TWENTY') != 'once':
        raise RuntimeError('Use fast_twenty.ps1 -ScanTwenty')
    if ((mode == 'Archive') != (recording is not None)
            or recording is not None and (not isinstance(recording, str) or not recording)):
        raise ValueError('Select a recording for Archive mode only')
    parent = {}
    if resume_from is not None:
        if (mode == 'Archive' or not resume_from or sheets != DEFAULT_SHEETS or
                (live and os.environ.get('FI_CONFIRMED_REACQUISITION') != resume_from)):
            raise ValueError('Full reacquisition must be explicitly confirmed')
        _bounded(_check_parent, mode, resume_from)
        parent = dict(resume_from=resume_from, resume_strategy='full_reacquisition')
    archive = _bounded(RecordedSource, recording, heartbeat=True) if recording else None
    if archive:
        original_sheets = plan_from(vars(archive))
        if sheets not in (DEFAULT_SHEETS, original_sheets):
            raise ValueError('Replay must retain the original scan plan')
        sheets = original_sheets
    expected = target_faces(sheets)
    if archive and expected is None:
        expected = archive.total_faces
    budget_sheets = expected // 2 if archive else sheets
    profile = _bounded(profiles) if live else ({'synthetic': 'fixture'} if synthetic else archive.profile_before)
    demo = None
    if synthetic or (archive and recording.startswith('sim_')):
        from gui_demo import DemoSource
        if synthetic and isinstance(source, DemoSource):
            if source.sheets != sheets:
                raise ValueError('Mismatched practice plan')
            demo = source
            profile = demo.profile
        elif archive and profile.get('synthetic') == DemoSource.VERSION:
            demo = DemoSource(profile['scenario'], replay=True, sheets=sheets,
                              loaded_sheets=budget_sheets if sheets is None else None)
    # Only a verified generated archive can use the smaller replay budget.
    replay_options = {'practice': True} if archive and demo is not None else {}
    if reserve is None:
        dest = _bounded(storage.create_run, mode, budget_sheets, **replay_options)
    else:
        # The UI reserved this run before launch. start.json is exclusive even
        # if the same launcher request arrives twice or a response was lost.
        dest = _bounded(reserve)
        storage._run(dest)
        job = verify_fast.load(dest, 'job.json')
        if (not dest.name.startswith(storage._PREFIX[mode] + '_') or job['run'] != dest.name
                or job['mode'] != {'ScanTwenty': 'live', 'Synthetic': 'demo', 'Archive': 'replay'}[mode]
                or job['recording'] != recording or job['synthetic'] is not (demo is not None)
                or plan_from(job) != sheets
                or demo is not None and job['scenario'] != demo.scenario):
            raise ValueError('Wrong reserved job')
        storage._require(dest, storage.capacity(mode, budget_sheets, **replay_options)['required'])
    batch = dict(mode=mode, directory=dest.name, issues=[], faces=[], app_enter=entered,
                 sheets=sheets, total_faces=expected,
                 profile_before=profile, source_closed_ok=False, raw_complete=False,
                 transfer_and_write_complete=False, handoff_ready=False, **parent)
    if archive:
        batch['recorded_source'] = archive.name
    _bounded(storage.atomic_json, dest / 'start.json', dict(mode=mode, run=dest.name,
                                                          sheets=sheets, total_faces=expected,
                                                          profile_before=profile, app_enter=entered, **parent))
    bridge = LocalRing(sheets=sheets) if live else (source if synthetic else archive)
    monitor = demo.monitor if demo else SideCheck(dest, emit=(lambda _: None) if on_progress else None)
    monitor.sheets = budget_sheets
    faces = batch['faces']
    # Reserve both consumer paths *before* detaching a frame. Its original
    # and correction each occupy one slot until written or explicitly failed.
    raw_slots = threading.BoundedSemaphore(QUEUE_FACES)
    png_slots = threading.BoundedSemaphore(QUEUE_FACES)
    raw_jobs = queue.Queue(QUEUE_FACES)
    jobs = queue.Queue(QUEUE_FACES)
    png_jobs = queue.Queue(QUEUE_FACES)
    worker_progress = threading.Event()
    received_done = threading.Event()
    corrected_done = threading.Event()
    storage_failed = threading.Event()
    stop = threading.Event()
    output_lock = threading.Lock()

    def error(step, face, exc=None):
        issue = dict(stage=step, face=face)
        if isinstance(exc, storage.SpaceError):
            issue['capacity'] = str(exc)
        batch['issues'].append(issue)

    def notify(phase=None):
        with output_lock:
            if on_progress is None:
                progress(dest, batch)
                return
            snapshot = _counts(dest, batch, preview=True)
            if phase is None:
                phase = 'saving' if received_done.is_set() or len(faces) == expected else 'receiving'
                if not live and cancel is not None and cancel.is_set():
                    phase = 'stopping'
            warnings = {n for event in monitor.events for n in event['faces']}
            warnings.update(f['face'] for f in monitor.failures if f.get('face'))
            failures = {e['face'] for e in batch['issues']}
            warnings.update(r['n'] for r in faces if r.get('angle_review') or r['id'] in failures)
            warnings.update(n for group in batch.get('duplicate_content', []) for n in group)
            check = batch.get('side_check', {})
            for sheet in check.get('uncertain', []) + check.get('missing', []):
                warnings.update((2 * sheet - 1, 2 * sheet))
            try:
                on_progress(dict(snapshot, phase=phase, warnings=sorted(warnings)))
            except Exception:
                # A detached window must not interrupt acquisition or saving.
                pass

    def consume(kind, tasks, done):
        try:
            while not stop.is_set():
                try:
                    r, data = tasks.get(timeout=0.05)
                except queue.Empty:
                    if done.is_set() and tasks.empty():
                        return
                    continue
                try:
                    if kind == 'correct':
                        png_jobs.put_nowait((r, _correct(r, data, demo)))
                    else:
                        try:
                            storage.save(dest, r, kind, data)
                        except Exception:
                            # Block new transfers without stopping either writer.
                            # The other queued frames may still be recoverable.
                            storage_failed.set()
                            raise
                        notify()
                except Exception as exc:
                    error('correct' if kind == 'correct' else 'save ' + kind, r['id'], exc)
                    if kind == 'correct':
                        png_slots.release()
                finally:
                    del data
                    if kind == 'raw':
                        raw_slots.release()
                    elif kind == 'png':
                        png_slots.release()
                    worker_progress.set()
        finally:
            if kind == 'correct':
                corrected_done.set()

    workers = [threading.Thread(target=consume, name=k, args=(k, q, done), daemon=True)
               for k, q, done in [('raw', raw_jobs, received_done), ('correct', jobs, received_done),
                                  ('png', png_jobs, corrected_done)]]
    for worker in workers:
        worker.start()
    batch['source_launch'] = clock()
    call = _bounded if not live else lambda operation, *args: operation(*args)

    def reserve_writes(index):
        # A duplex transfer may finish without another image. Do not wait for
        # disk space or a queue slot until the bridge actually requests one.
        deadline = clock() + (min(25, WAIT_SECONDS) if live else WAIT_SECONDS)
        if (not raw_slots.acquire(timeout=max(0, deadline - clock()))
                or not png_slots.acquire(timeout=max(0, deadline - clock()))):
            error('storage backlog', index + 1)
            raise _StorageHalt
        if expected is None:
            _bounded(storage.check_window, dest, faces, limit=max(0, deadline - clock()))

    def get(index):
        # Check at the actual grant, after all waits (including thread launch).
        # A grant already in flight must be collected and saved even on failure.
        if storage_failed.is_set():
            raise _StorageHalt
        if live:
            return bridge.get(index, storage_failed=storage_failed,
                              before_grant=lambda: reserve_writes(index))
        return bridge.get(index)

    receipt_uncertain = False
    boundary_confirmed = False
    try:
        call(bridge.start, mode)
        for i in range(expected if expected is not None else MAX_FACES + 1):
            if storage_failed.is_set():
                break
            if not live and cancel is not None and cancel.is_set():
                error('cancelled', i + 1)
                break
            if not live and not (synthetic and demo is not None and i == demo.total_faces):
                reserve_writes(i)
            if not live and cancel is not None and cancel.is_set():
                error('cancelled', i + 1)
                break
            obj = call(get, i)
            if obj is None:
                if expected is not None or not i or i % 2:
                    error('short batch', i + 1)
                else:
                    boundary_confirmed = True
                break
            if i == MAX_FACES or (synthetic and demo is not None and i >= demo.total_faces):
                error('extra event', i + 1)
                break
            b, ticks = obj[:2]
            # The physical sequence was checked against the shared-memory header.
            event_id = obj[2] if synthetic else i + 1
            if type(event_id) is not int or event_id != i + 1:
                error('duplicate event' if type(event_id) is int and 1 <= event_id <= i
                      else 'unexpected event', i + 1)
                break
            if not 0 < len(b) <= SLOT:
                error('input size', i + 1)
                break
            r = dict(n=i+1, id=key_for(i), event_id=event_id, ticks=tuple(map(int, ticks)),
                     received_at=clock(), bmp_bytes=len(b), bmp_sha256=sha(b), bmp_crc=crc(b))
            faces.append(r)
            try:
                # Stop before the bridge's 30-second empty-slot deadline.
                _bounded(storage.received, dest, r, limit=25)
            except TimeoutError:
                receipt_uncertain = True
                break
            except Exception as exc:
                error('save received', r['id'], exc)
                break
            packed = zstd.compress(b, level=-1)
            if len(packed) > SLOT:
                error('archive size', i + 1)
                break
            r['packed_at'] = clock()
            raw_jobs.put_nowait((r, packed))
            jobs.put_nowait((r, packed))
            notify()
            try:
                monitor.observe(r, b)
            except Exception:
                monitor.failures.append(dict(face=i+1))
            del b, obj, packed
        else:
            # Never request another physical transfer to check a boundary.
            if synthetic and call(get, expected) is not None:
                error('extra event', expected + 1)
            else:
                boundary_confirmed = True
    except _StorageHalt:
        pass  # The writer or reservation records the failing stage.
    except storage.SpaceError as exc:
        error('capacity', len(faces) + 1, exc)
    except Exception as exc:
        error('source', len(faces) + 1, exc)
    finally:
        received_done.set()
        if expected is None:
            # Preserve actual receipts even for an unconfirmed end. Progress
            # still has an unknown denominator until closure is validated.
            batch['total_faces'] = len(faces)
        try:
            call(bridge.close)
            batch['source_closed'] = clock()
            if not boundary_confirmed:
                raise ValueError('Unconfirmed input boundary')
            timing = call(_timing, bridge, live, len(faces), sheets)
            if not batch['source_launch'] <= timing['start'] <= faces[0]['received_at']:
                raise ValueError('clock mismatch')
            batch['source'] = timing
            batch['source_closed_ok'] = True
            monitor.sheets = len(faces) // 2
        except Exception:
            error('termination unknown', 0)
        deadline = clock() + WAIT_SECONDS
        for worker in workers:
            while worker.is_alive():
                if worker_progress.is_set():
                    worker_progress.clear()
                    deadline = clock() + WAIT_SECONDS
                if clock() >= deadline:
                    break
                worker.join(timeout=min(.2, max(0, deadline - clock())))
        if any(worker.is_alive() for worker in workers):
            stop.set()
    if receipt_uncertain or stop.is_set():
        # Do not publish a manifest while a storage operation may be in flight.
        if on_progress is None:
            print('保存待ち期限超過。確定記録を確認し、再給紙しないでください。', dest.name, flush=True)
        return dest
    batch['workers_done'] = clock()

    try:
        batch['profile_after'] = _bounded(profiles) if live else profile
        if batch['profile_after'] != profile:
            error('settings', 0)
    except Exception:
        error('settings', 0)

    for r in faces:
        for kind in ('raw', 'png'):
            if kind + '_saved' not in r:
                error('missing durable ' + kind, r['id'])
    groups = {}
    for r in faces:
        groups.setdefault(r.get('source_pixels_sha256') or r['bmp_sha256'], []).append(r['n'])
    batch['duplicate_content'] = [group for group in groups.values() if len(group) > 1]
    batch['angle_review_faces'] = [r['n'] for r in faces if r.get('angle_review')]
    check = monitor.summary()
    # An advisory failure may only identify a batch. Never echo exception text.
    failures = []
    for failure in check['failures']:
        n = failure.get('face') if isinstance(failure, dict) else None
        failures.append(dict(face=n if type(n) is int and 1 <= n <= len(faces) else None,
                             reason='analysis unavailable'))
    check['failures'] = failures
    check['review_required'] = bool(check['review_required'] or batch['duplicate_content']
                                    or batch['angle_review_faces'])
    batch['side_check'] = check
    batch['review_required'] = check['review_required']
    if on_progress is not None:
        notify('verifying')
    if batch['source_closed_ok']:
        start = batch['source']['start']
        for ev in monitor.events:
            ev['elapsed_s'] = round(ev['at'] - start, 6)
        for v in check['pairs']:
            v['received_s'] = round(v['completed_at'] - start, 6)
        batch['signal_total_s'] = round(sum(f.get('signal_elapsed_s', 0) for f in faces), 6)
        if len(faces) == batch['total_faces'] and not batch['issues']:
            for a, b in zip(faces[::2], faces[1::2]):
                if 'source_dims' in a and 'source_dims' in b:
                    if any(abs(x-y) > 20 for x, y in zip(a['source_dims'], b['source_dims'])):
                        error('pair dimensions', a['n'])
            png = max(f['png_saved'] for f in faces)
            raw = max(f['raw_saved'] for f in faces)
            end = max(png, raw, batch['source_closed'])
            batch.update(enable_to_png_s=png-start, enable_to_archive_s=raw-start,
                         enable_to_closed_and_saved_s=end-start, app_to_all_s=end-entered,
                         launch_to_all_s=end-batch['source_launch'],
                         max_slot_wait_s=max((r['ticks'][1]-r['ticks'][0])/timing['hz']
                                             for r in faces) if live else None,
                         elapsed_per_side_s=[r['png_saved']-start for r in faces])

    verification_timeout = False
    if not batch['issues']:
        try:
            _bounded(verify_fast.validate, dest, batch, False, heartbeat=True)
            batch['transfer_and_write_complete'] = True
            batch['raw_complete'] = True
        except TimeoutError:
            error('verification timeout', 0)
            verification_timeout = True
        except Exception:
            error('verification', 0)
    if not batch['raw_complete'] and not verification_timeout:
        try:
            _bounded(verify_fast.validate, dest, batch, True, heartbeat=True)
            batch['raw_complete'] = True
        except Exception:
            error('raw verification', 0)
    batch['verified_at'] = clock()
    # The report is a derivative. Failure must not invalidate verified originals
    # or hide the recovery evidence, and is reported separately to the caller.
    try:
        _bounded(render, dest, batch)
        batch['report_saved'] = True
    except Exception:
        batch['report_saved'] = False
        batch['review_required'] = check['review_required'] = True
        if on_progress is None:
            print('閲覧用の結果を保存できませんでした。保存記録を確認してください。')
    _bounded(storage.atomic_json, dest / 'run.json', batch)
    if on_progress is not None:
        return dest
    print(json.dumps(dict(run=dest.name, mode=mode, raw_complete=batch['raw_complete'],
                          sheets=sheets, total_faces=batch['total_faces'],
                          saved=batch['transfer_and_write_complete'], report=batch['report_saved'],
                          review=batch['review_required'],
                          issues=batch['issues']), ensure_ascii=False), flush=True)
    if not batch['transfer_and_write_complete']:
        print('排紙と保存記録を確認してください。再給紙せず、未確定の面を照合してください。')
    return dest


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Invalid options can contain filenames or other private values.
        super().error('Invalid operation or recording ID. See --help.')


def main():
    p = _Parser(allow_abbrev=False)
    p.add_argument('mode', choices=['Archive', 'ScanTwenty'])
    plan = p.add_mutually_exclusive_group()
    plan.add_argument('--sheets', action='append', metavar='N',
                      help=f'Scan 1 to {MAX_SHEETS} sheets (default {DEFAULT_SHEETS})')
    plan.add_argument('--all-sheets', action='count', default=0,
                      help='Read until the feeder is empty')
    p.add_argument('--recording', help='Run ID for Archive mode')
    p.add_argument('--gui-run', help=argparse.SUPPRESS)
    p.add_argument('--resume-from', help='Link a new, explicitly confirmed full batch to a previous run')
    args = p.parse_args()
    fixed_operation = args.mode == 'Archive' or args.resume_from is not None
    if ((args.mode == 'Archive') != (args.recording is not None)
            or (fixed_operation and (args.sheets or args.all_sheets))
            or args.all_sheets > 1):
        p.error('Unexpected scan plan')
    sheets = None if args.all_sheets else DEFAULT_SHEETS
    if args.sheets:
        value = args.sheets[0]
        if (len(args.sheets) != 1 or not value.isascii() or not value.isdecimal()
                or len(value) > len(str(MAX_SHEETS)) or not 1 <= int(value) <= MAX_SHEETS):
            p.error('Invalid sheet count')
        sheets = int(value)
    try:
        gui = {}
        if args.gui_run is not None:
            if args.mode != 'ScanTwenty' or args.resume_from or not args.gui_run.startswith('scan_'):
                raise ValueError('Unexpected GUI operation')
            gui = dict(reserve=lambda: verify_fast.original(args.gui_run),
                       on_progress=lambda row: print(json.dumps(row), flush=True))
        dest = run(args.mode, args.recording, resume_from=args.resume_from, sheets=sheets, **gui)
        batch = _bounded(verify_fast.load, dest, 'run.json')
        return 0 if batch['transfer_and_write_complete'] and batch['report_saved'] else 2
    except storage.SpaceError as exc:
        print(str(exc))
    except Exception:
        print('処理を確定できません。保存先・原稿・機器終了を確認し、再給紙しないでください。')
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
