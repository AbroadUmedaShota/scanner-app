"""Local practice jobs only. Device, profile, network and process access are prohibited."""
from contextlib import redirect_stdout
import hashlib
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import uuid

import fast_batch
import gui_ops
import gui_records
import storage
import verify_fast


_PHYSICAL = {'FJIC4000.xml': 'a' * 64, 'fjictwinGui.ini': 'b' * 64}


def _snapshot(directory):
    return {p.relative_to(directory): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob('*') if p.is_file()}


class GuiOpsTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.practice, self.records = base / 'practice', base / 'records'
        self.enterContext(patch.dict(os.environ, FI_DATA_DIR=str(self.records),
                                    FI_DEMO_DIR=str(self.practice)))
        self.fields = dict.fromkeys(gui_ops.FIELDS, uuid.uuid4().hex)
        self.events = []
        self.cancel = threading.Event()
        for module, name in ((fast_batch, 'LocalRing'), (fast_batch, 'profiles'),
                             (subprocess, 'Popen'), (socket.socket, 'connect')):
            guard = self.enterContext(patch.object(module, name, side_effect=AssertionError(name)))
            self.addCleanup(guard.assert_not_called)

    def demo(self, scenario, *, callback=None, rid=None):
        return gui_ops.run_job('demo', self.fields, callback or self.events.append,
                               self.cancel, scenario=scenario, request_id=rid or uuid.uuid4().hex)

    def cli(self, *args, data=None, expected=0):
        output = io.StringIO()
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(data).encode('utf8')))
        with patch.dict(os.environ, FI_DATA_DIR=str(self.records)), \
                patch.object(sys, 'stdin', stdin), redirect_stdout(output):
            self.assertEqual(gui_ops.main(args), expected)
        text = output.getvalue()
        self.assertNotIn(self.fields['project'], text)
        self.assertNotIn(str(self.practice.parent), text)
        return json.loads(text)

    def test_storage_boundaries_preflight_and_no_live_fallback(self):
        for bad in (self.records, self.records / 'nested', self.records.parent):
            with self.subTest(bad=bad), patch.dict(os.environ, FI_DEMO_DIR=str(bad)):
                with self.assertRaises(ValueError):
                    gui_ops.use_demo_storage()
                with self.assertRaises(ValueError):
                    gui_ops.use_record_storage()
        with patch.dict(os.environ, FI_DATA_DIR=str(self.records / '..' / 'practice')):
            with self.assertRaises(ValueError):
                gui_ops.use_demo_storage()
        self.assertFalse(gui_ops.preflight('demo')['ok'])
        with self.assertRaises(ValueError):
            gui_ops.run_job('live', self.fields, self.events.append, self.cancel,
                            request_id=uuid.uuid4().hex)
        gui_ops.use_demo_storage()
        self.assertFalse(gui_ops.preflight('live')['ok'])
        self.assertTrue(gui_ops.preflight('demo')['ok'])
        self.assertEqual(gui_ops.preflight('replay')['required'],
                         storage.capacity('Archive', practice=True)['required'])
        for free in (-1, 0):
            with patch.object(storage.shutil, 'disk_usage') as space:
                space.return_value.free = free
                self.assertFalse(gui_ops.preflight('demo')['ok'])
                with self.assertRaises(storage.SpaceError):
                    self.demo('normal')
        with self.assertRaises(ValueError):
            gui_ops.run_job('replay', None, self.events.append, self.cancel,
                            recording='scan_20000101_000000_000000', request_id=uuid.uuid4().hex)
        for bad in ('', 'x' * 65, 'a\nb'):
            with self.assertRaises(ValueError), patch.dict(self.fields, project=bad):
                self.demo('normal')
        self.assertFalse(self.records.exists())
        self.assertFalse(self.practice.exists())

    def test_slow_write_and_duplicate_request_share_one_run(self):
        gui_ops.use_demo_storage()
        rid = uuid.uuid4().hex
        received = threading.Event()
        duplicate = []
        save = storage.save

        def observe(event):
            self.events.append(event)
            if event['phase'] == 'preparing':
                duplicate.append(self.demo('normal', rid=rid))
            if event['received'] == 40:
                received.set()

        def delayed(dest, face, kind, data):
            if kind == 'raw' and face['n'] == 38 and not received.wait(10):
                raise TimeoutError('Expected 40 receipts')
            return save(dest, face, kind, data)

        with patch.object(storage, 'save', delayed):
            name = self.demo('normal', callback=observe, rid=rid)
        self.assertEqual(duplicate, [name])
        self.assertEqual(self.demo('normal', rid=rid), name)
        with self.assertRaises(ValueError):
            self.demo('warning', rid=rid)
        self.assertEqual(len(list(self.practice.glob('sim_*'))), 1)
        self.assertTrue(any(e['received'] == 40 and e['raw'] == 37 and e['phase'] == 'saving'
                            and e['pending_bytes'] > 0 for e in self.events))
        self.assertEqual(self.events[-1]['phase'], 'verifying')
        self.assertNotIn(self.fields['operator'], str(self.events))
        result = self.cli('status', name)
        self.assertTrue(result['complete'] and result['synthetic'])
        self.assertEqual(result['flagged'], [])
        self.assertFalse(result['handoff_allowed'])
        self.assertFalse(self.records.exists())

    def test_three_angular_warnings_and_versioned_practice_decision(self):
        result = self.cli('demo', '--scenario', 'warning')
        name = result['run']
        self.assertEqual(result['flagged'], [7, 18, 33])
        data = dict(face=7, state='hold', revision=0, operator=self.fields['operator'],
                    reason=self.fields['project'])
        changed = self.cli('decide', name, data=data)
        self.assertEqual((changed['revision'], changed['hold']), (1, 1))
        self.cli('decide', name, data=data, expected=2)
        self.assertEqual(self.cli('status', name)['revision'], 1)

    def test_repair_one_missing_png_preserves_the_source(self):
        gui_ops.use_demo_storage()
        name = self.demo('missing_png')
        source = self.practice / name
        before = _snapshot(source)
        status = gui_records.review_status(name)
        self.assertEqual((len(status['raw']), len(status['png'])), (40, 39))
        self.assertTrue(status['replay_allowed'])
        self.assertEqual(self.events[-1]['warnings'], [15])
        self.assertEqual(self.events[-1]['raw_faces'], list(range(1, 41)))
        self.assertEqual(self.events[-1]['png_faces'], [i for i in range(1, 41) if i != 15])
        for row in self.events[1:]:
            self.assertEqual(row['raw'], len(row['raw_faces']))
            self.assertEqual(row['png'], len(row['png_faces']))
            self.assertNotIn(15, row['png_faces'])
        replay = self.cli('replay', name)
        self.assertTrue(replay['complete'] and replay['synthetic'])
        self.assertTrue(replay['run'].startswith('replay_'))
        self.assertEqual(len(replay['png']), 40)
        self.assertEqual(_snapshot(source), before)
        job = verify_fast.load(self.practice / replay['run'], 'job.json')
        self.assertEqual(job['fields'], self.fields)
        self.assertEqual(job['recording'], name)
        self.assertEqual(job['scenario'], 'missing_png')
        with self.assertRaises(ValueError):
            gui_ops.run_job('replay', dict(self.fields, box='other'), self.events.append,
                            self.cancel, recording=name, request_id=uuid.uuid4().hex)

    def test_interruption_and_cooperative_stop_are_held(self):
        gui_ops.use_demo_storage()
        name = self.demo('interrupted')
        result = self.cli('status', name, expected=2)
        self.assertEqual(result['raw'], list(range(1, 30)))
        self.assertEqual(result['missing'], list(range(30, 41)))
        self.assertEqual(result['flagged'], self.events[-1]['warnings'])
        self.assertFalse(result['replay_allowed'])
        self.cli('replay', name, expected=2)
        self.assertFalse(list(self.practice.glob('replay_*')))

        def stop(event):
            if event['received'] == 3:
                self.cancel.set()

        stopped = self.demo('normal', callback=stop)
        info = gui_records.review_status(stopped)
        self.assertEqual(info['raw'], [1, 2, 3])
        self.assertFalse(info['complete'] or info['replay_allowed'])

    def test_archive_advisory_cannot_pollute_cli_output(self):
        # Substitute an empty archive transport and a harmless synthetic notice.
        # No recorded scan, scanner adapter or side inference is involved.
        marker = self.fields['project']
        checker = fast_batch.SideCheck

        def notify(dest, emit):
            monitor = checker(dest, emit=emit)
            monitor.emit(marker)
            return monitor

        output = io.StringIO()
        gui_ops.use_demo_storage()
        with patch.object(fast_batch, 'RecordedSource') as source, \
                patch.object(fast_batch, 'SideCheck', side_effect=notify) as monitor, \
                redirect_stdout(output):
            archive = source.return_value
            archive.profile_before = {'synthetic': 'fixture'}
            archive.name = 'sim_20000101_000000_000000'
            archive.get.return_value = None
            archive.measure.side_effect = ValueError('No data')
            fast_batch.run('Archive', archive.name, on_progress=self.events.append)
        monitor.assert_called_once()
        self.assertEqual(output.getvalue(), '')

    def test_old_physical_location_is_not_a_practice_area(self):
        for kind in ('scan', 'replay'):
            old = self.practice / kind
            name = kind + '_20000101_000000_000000'
            folder = old / name
            folder.mkdir(parents=True)
            start = dict(run=name, mode='ScanTwenty' if kind == 'scan' else 'Archive',
                         profile_before=_PHYSICAL)
            (folder / 'start.json').write_text(json.dumps(start))
            with self.subTest(kind=kind), patch.dict(os.environ, FI_DEMO_DIR=str(old)):
                before = _snapshot(old)
                with self.assertRaises(ValueError):
                    gui_ops.use_demo_storage()
                self.cli('status', name, expected=2)
                self.cli('demo', expected=2)
                self.assertEqual(_snapshot(old), before)

    @unittest.skipUnless(find_spec('PySide6'), 'GUI history requires the desktop dependencies')
    def test_unreadable_history_warns_without_disclosing_rejected_runs(self):
        from gui_history import duplicate, history_page

        gui_ops.use_demo_storage()
        self.assertEqual(history_page(0, include_warning=True), ([], 0, 0, ''))
        self.assertEqual(duplicate(self.fields), ('', '同じ束の記録なし'))

        def acquisition(name, fields):
            folder = self.practice / name
            folder.mkdir(parents=True)
            storage.atomic_json(folder / 'start.json', dict(run=name, mode='Synthetic',
                                                            profile_before={'synthetic': 'fixture'}))
            storage.atomic_json(folder / 'job.json', dict(run=name, mode='demo', synthetic=True,
                                                          fields=fields, recording=None))
            return folder

        rejected = acquisition('sim_20000101_000000_000001', self.fields)
        (rejected / 'run.json').write_bytes(b'{')
        rows, index, count, warning = history_page(0, include_warning=True)
        self.assertEqual((rows, index, count), ([], 0, 0))
        self.assertIn('照合できない記録', warning)
        self.assertIn('再取込前', warning)
        self.assertEqual(duplicate(self.fields), ('', warning))

        # An unrelated readable job and a known duplicate both remain available.
        other = dict.fromkeys(gui_ops.FIELDS, 'EXAMPLE')
        valid = acquisition('sim_20000101_000000_000002', other)
        page = history_page(0, include_warning=True)
        self.assertEqual(history_page(0), page[:3])
        self.assertEqual([row[0] for row in page[0]], [valid.name])
        self.assertEqual(page[-1], warning)
        self.assertEqual(duplicate(self.fields), ('', warning))
        prior, message = duplicate(other)
        self.assertEqual(prior, valid.name)
        self.assertIn(warning, message)
        for private in (rejected.name, self.fields['project']):
            self.assertNotIn(private, str((page, message)))

    @unittest.skipUnless(find_spec('PySide6'), 'GUI history requires the desktop dependencies')
    def test_mixed_history_checks_provenance_before_opening_jobs(self):
        from gui_history import duplicate, history_page

        gui_ops.use_demo_storage()
        valid = self.demo('normal')
        # Add fabricated foreign, contradictory and unknown metadata after startup.
        foreign = dict.fromkeys(gui_ops.FIELDS, uuid.uuid4().hex)
        blocked = []
        for kind, mode, profile in [('scan', 'ScanTwenty', _PHYSICAL),
                                    ('replay', 'Archive', _PHYSICAL),
                                    ('sim', 'Synthetic', _PHYSICAL),
                                    ('sim', 'Synthetic', dict(_PHYSICAL, synthetic=gui_ops.DemoSource.VERSION,
                                                              scenario='normal')),
                                    ('sim', 'Synthetic', {'synthetic': 'fixture'}),
                                    ('replay', 'Archive', {'synthetic': 'fixture'}),
                                    ('sim', 'Synthetic', None)]:
            name = f'{kind}_20000101_000000_{len(blocked):06d}'
            folder = self.practice / name
            folder.mkdir()
            blocked.append(name)
            if profile:
                storage.atomic_json(folder / 'start.json',
                                    dict(run=name, mode=mode, profile_before=profile))
            if kind == 'sim' and profile == {'synthetic': 'fixture'}:
                storage.atomic_json(folder / 'run.json', dict(
                    directory=name, mode=mode, profile_before=profile, profile_after=_PHYSICAL))
            storage.atomic_json(folder / 'job.json', dict(run=name, mode='replay' if kind == 'replay'
                                else 'live' if kind == 'scan' else 'demo', fields=foreign,
                                synthetic=kind != 'scan', recording=blocked[0] if kind == 'replay' else None))
        before = _snapshot(self.practice)
        self.assertEqual([row[0] for row in history_page(0)[0]], [valid])
        self.assertEqual(duplicate(foreign)[0], '')
        self.assertEqual(duplicate(self.fields)[0], valid)
        for name in blocked:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    gui_records.review_status(name)
                with self.assertRaises(ValueError):
                    gui_records.read_image(name, 1, 'raw')
                with self.assertRaises(ValueError):
                    gui_records.record_decision(name, 1, 'hold', 'demo', 'test')
                with self.assertRaises(ValueError):
                    gui_records.remember_face(name, 1)
                with self.assertRaises(ValueError):
                    gui_ops.run_job('replay', None, self.events.append, self.cancel,
                                    recording=name, request_id=uuid.uuid4().hex)
        with patch.dict(os.environ, FI_DEMO_DIR=str(self.records)):
            # The current data directory is now classified as ordinary storage.
            self.assertEqual([row[0] for row in history_page(0)[0]], [blocked[0]])
            with self.assertRaises(ValueError):
                gui_records.review_status(valid)
            self.assertEqual(duplicate(self.fields)[0], '')
        self.assertEqual(_snapshot(self.practice), before)

    def test_preview_transport_rejects_invalid_numbers_and_unexpected_fields(self):
        row = dict(run='recording', phase='saving', received=3, raw=3, png=2,
                   raw_faces=[1, 2, 3], png_faces=[1, 3], warnings=[2], pending_bytes=8)
        self.assertEqual(gui_ops._progress_event(dict(row, memo='discard'), 'recording'), row)
        self.assertIsNone(gui_ops._progress_event(row, 'other'))
        for bad in ([0, 3], [1, 4], [3, 1], [True, 3], [1, 1], [1], [1, {}], '13'):
            self.assertIsNone(gui_ops._progress_event(dict(row, png_faces=bad), 'recording'))
        self.assertIsNone(gui_ops._progress_event(dict(row, received=2), 'recording'))
        self.assertIsNone(gui_ops._progress_event(dict(row, received=41), 'recording'))

    def test_mixed_practice_replays_both_orientations_and_binds_the_review(self):
        gui_ops.use_demo_storage()
        name = self.demo('mixed')
        source = self.practice / name
        status = gui_records.review_status(name)
        self.assertTrue(status['complete'] and status['synthetic'])
        self.assertFalse(status['handoff_allowed'] or status['has_cursor'])
        self.assertEqual(status['flagged'], [7, 18, 33])
        original = verify_fast.load(source, 'run.json')['faces']
        self.assertEqual(sum(w > h for w, h in (r['target_px'] for r in original)), 18)
        self.assertEqual(original[6]['target_px'], [1440, 960])
        self.assertEqual(original[17]['target_px'], [960, 1440])
        gui_records.remember_face(name, 1)
        status = gui_records.review_status(name)
        self.assertTrue(status['has_cursor'])
        self.assertEqual(status['last_face'], 1)
        changed = gui_records.record_decision(name, 7, 'hold', 'operator', 'tilt', snapshot=status)
        self.assertFalse(changed['has_cursor'])
        self.assertFalse(gui_records.review_status(name)['has_cursor'])
        before = _snapshot(source)
        replay = self.cli('replay', name)
        self.assertTrue(replay['complete'] and replay['synthetic'])
        result = verify_fast.load(self.practice / replay['run'], 'run.json')['faces']
        self.assertEqual([r['png_sha256'] for r in original], [r['png_sha256'] for r in result])
        self.assertEqual(_snapshot(source), before)

    @unittest.skipUnless(find_spec('PySide6'), 'Bundle review requires the desktop dependencies')
    def test_changed_bundle_blocks_before_reservation_and_before_launch(self):
        from gui_history import duplicate
        snapshot = str(self.records), duplicate(self.fields)

        def run(expected, emit):
            return gui_ops.run_job('live', self.fields, emit, self.cancel, request_id=uuid.uuid4().hex,
                                   confirm_live=True, expected_bundle=expected)

        with self.assertRaises(ValueError):
            run(None, self.events.append)
        with self.assertRaises(gui_ops.BundleChanged):
            run((str(self.practice), snapshot[1]), self.events.append)
        self.assertFalse(self.events)
        self.assertFalse(self.records.exists())

        def competing_reservation(event):
            self.events.append(event)
            other = dict(self.fields, operator='another')
            folder = storage.create_run('ScanTwenty')
            storage.atomic_json(folder / 'start.json', dict(mode='ScanTwenty',
                                run=folder.name, profile_before=_PHYSICAL))
            storage.atomic_json(folder / 'job.json', dict(run=folder.name, mode='live',
                                fields=other, synthetic=False, recording=None))

        with patch.object(gui_ops, '_launch', side_effect=AssertionError('no feed')) as launch:
            with self.assertRaises(gui_ops.BundleChanged):
                run(snapshot, competing_reservation)
            self.assertEqual(len(self.events), 1)
            self.assertTrue(duplicate(self.fields, skip_run=self.events[0]['run'])[0])
            with self.assertRaises(gui_ops.BundleChanged):
                run(snapshot, self.events.append)
            self.assertEqual(len(self.events), 1)
            launch.assert_not_called()

    def test_full_progress_does_not_mask_unconfirmed_launcher_exit(self):
        # Intercept the launch itself. No script, process or acquisition is started.
        for case in ('nonzero', 'missing summary', 'closure unknown', 'pending unknown'):
            self.events.clear()

            def fake_child(args, **kwargs):
                name = args[-1]
                self.assertEqual(args[-3:-1], ['-ScanTwenty', '-GuiRun'])
                dest = self.records / name
                start = dict(mode='ScanTwenty', run=name, profile_before=_PHYSICAL)
                storage.atomic_json(dest / 'start.json', start)
                if case != 'missing summary':
                    source = dict(physical_scan=True, closed=case != 'closure unknown',
                                  pending=None if case == 'pending unknown' else 0)
                    storage.atomic_json(dest / 'run.json', dict(
                        directory=name, mode='ScanTwenty', profile_before=_PHYSICAL, source=source,
                        source_closed_ok=True, raw_complete=True, transfer_and_write_complete=True,
                        report_saved=True, issues=[]))
                child = MagicMock()
                running = child.__enter__.return_value
                running.stdout = [json.dumps(dict(run=name, phase='verifying', received=40,
                                                 raw=40, png=40, pending_bytes=0, warnings=[]))]
                running.wait.return_value = 2 if case == 'nonzero' else 0
                return child

            snapshot = str(self.records), ('', 'checked')
            with (self.subTest(case=case), patch.object(subprocess, 'Popen', side_effect=fake_child),
                  patch.object(gui_ops, '_bundle_snapshot', return_value=snapshot)):
                with self.assertRaises(RuntimeError):
                    gui_ops.run_job('live', self.fields, self.events.append, self.cancel,
                                    request_id=uuid.uuid4().hex, confirm_live=True, expected_bundle=snapshot)
                first, last = self.events
                self.assertEqual(first['run'], last['run'])
                self.assertEqual((first['phase'], last['raw'], last['png']), ('preparing', 40, 40))
                self.assertEqual(gui_records.run_folder(first['run']).name, first['run'])
