"""Scan-plan contracts across the local service, operator journal and storage."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

import fast_batch
import gui_ops
import gui_records
from scan_plan import checked_total, plan_from, target_faces
import storage
import verify_fast


class PlanContractTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.practice, self.normal = base / 'practice', base / 'normal'
        self.enterContext(patch.dict(os.environ, FI_DATA_DIR=str(self.normal),
                                    FI_DEMO_DIR=str(self.practice)))
        self.fields = dict.fromkeys(gui_ops.FIELDS, 'DEMO')
        for obj, name in ((fast_batch, 'LocalRing'), (fast_batch, 'profiles'),
                          (subprocess, 'Popen'), (socket.socket, 'connect')):
            guard = self.enterContext(patch.object(obj, name, side_effect=AssertionError(name)))
            self.addCleanup(guard.assert_not_called)

    def cli(self, *args, code=0):
        output = io.StringIO()
        with redirect_stdout(output), patch.dict(os.environ, FI_DATA_DIR=str(self.normal)):
            self.assertEqual(gui_ops.main(args), code)
        self.assertNotIn(str(self.practice.parent), output.getvalue())
        return json.loads(output.getvalue())

    def test_legacy_defaults_and_bounded_integer_plans(self):
        self.assertEqual(plan_from({}), 20)
        self.assertEqual(checked_total({'mode': 'Synthetic'}), 40)
        self.assertIsNone(target_faces(None))
        for count in (1, 19, 20, 21, 100, 500):
            self.assertEqual(target_faces(count), 2 * count)
            self.assertEqual(checked_total(dict(sheets=count, total_faces=count * 2)), 2 * count)
        for count in (True, False, -1, 0, 501, 20.0, '100'):
            with self.subTest(count=count), self.assertRaises(ValueError):
                storage.create_run('Synthetic', count)
        self.assertFalse(self.normal.exists())
        for record in (dict(sheets=1), dict(sheets=1, total_faces=4),
                       dict(sheets=None, total_faces=2, source={'feeder_empty': 1}),
                       *(dict(sheets=None, total_faces=n, source={'feeder_empty': True})
                         for n in (0, 1, 3, 1002, 2.0))):
            with self.subTest(record=record), self.assertRaises(ValueError):
                checked_total(record)

    def test_space_budget_retains_outstanding_writes_and_recovery(self):
        initial = storage.capacity('ScanTwenty', None)
        self.assertEqual(initial, storage.capacity('ScanTwenty', 20))
        self.assertLess(storage.capacity('ScanTwenty', 1)['required'], initial['required'])
        self.assertLess(initial['required'], storage.capacity('ScanTwenty', 21)['required'])
        self.assertLess(storage.capacity('Synthetic', 500)['required'],
                        storage.capacity('ScanTwenty', 500)['required'])
        with self.assertRaises(ValueError):
            storage.capacity('ScanTwenty', 500, practice=True)
        faces = [{} for _ in range(42)]
        dest = self.normal / 'scan_example'
        with patch.object(storage.shutil, 'disk_usage') as usage:
            usage.return_value.free = initial['required']
            storage.check_window(dest, [])
            with self.assertRaises(storage.SpaceError):
                storage.check_window(dest, faces)
            for row in faces:
                row.update(raw_saved=1, png_saved=1)
            storage.check_window(dest, faces)
            usage.return_value.free = storage.capacity('Archive', 21)['required'] - 1
            with self.assertRaises(storage.SpaceError):
                storage.check_window(dest, faces)
            usage.side_effect = OSError('unknown')
            with self.assertRaises(storage.SpaceError):
                storage.check_window(dest, faces)

    def test_bad_demo_arguments_never_create_a_job(self):
        for flags in ('--sheets 0', '--sheets -1', '--sheets 1.5', '--sheets 501',
                      '--sheets 1 --sheets 2', '--all-sheets --all-sheets',
                      '--loaded-sheets 2', '--all-sheets --loaded-sheets 0'):
            with self.subTest(flags=flags):
                self.assertFalse(self.cli('demo', *flags.split(), code=2)['complete'])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            gui_ops.main(['demo', '--sheets', '1', '--all-sheets'])
        self.assertFalse(self.practice.exists())
        self.assertFalse(self.normal.exists())

    def test_unknown_total_and_changed_choice_cannot_start_or_forge_progress(self):
        snapshot = (str(self.normal), ('', 'checked'))
        with patch.object(gui_ops, '_bundle_snapshot', return_value=snapshot), \
                patch.object(gui_ops, '_launch', side_effect=AssertionError) as launch:
            for expected, selected in ((snapshot, None), ((*snapshot, 1, None), 2),
                                       ((*snapshot, None, None), 20), ((*snapshot, True, None), 1)):
                with self.subTest(selected=selected), self.assertRaises(gui_ops.BundleChanged):
                    gui_ops.run_job('live', self.fields, lambda _: None, threading.Event(),
                                    confirm_live=True, sheets=selected, expected_bundle=expected,
                                    request_id=uuid.uuid4().hex)
            launch.assert_not_called()
        self.assertFalse(self.normal.exists())
        event = dict(phase='receiving', run='demo', sheets=None, total_faces=None,
                     received=101, raw=99, png=98, warnings=[98], pending_bytes=16)
        self.assertEqual(gui_ops._progress_event(event, 'demo', None), event)
        for changed in (dict(total_faces=101), dict(total_faces=102), dict(sheets=50),
                        dict(received=1001), dict(warnings=[False]), dict(sheets=False)):
            self.assertIsNone(gui_ops._progress_event(dict(event, **changed), 'demo', None))

    def test_launcher_arguments_carry_the_confirmed_plan_only(self):
        for request, switches in ((1, ['-Scan', '-Sheets', '1']),
                                  (20, ['-ScanTwenty']), (500, ['-Scan', '-Sheets', '500']),
                                  (None, ['-Scan', '-AllSheets'])):
            with self.subTest(request=request), patch.object(subprocess, 'Popen') as mocked:
                child = mocked.return_value.__enter__.return_value
                child.stdout = []
                child.wait.return_value = 2
                with self.assertRaises(RuntimeError):
                    gui_ops._launch(self.normal, lambda _: None, request)
                mocked.assert_called_once()
                args = mocked.call_args.args[0]
                self.assertEqual(args[args.index('-File') + 2:], [*switches, '-GuiRun', self.normal.name])

    def test_plan_survives_cli_review_restart_and_replay(self):
        rid = uuid.uuid4().hex
        args = ('demo', '--all-sheets', '--loaded-sheets', '1', '--request-id', rid)
        job = self.cli(*args)
        self.assertEqual((job['sheets'], job['total_faces'], job['received']), (None, 2, [1, 2]))
        self.assertEqual(self.cli(*args)['run'], job['run'])
        for flags in (('--sheets', '1'), ('--all-sheets', '--loaded-sheets', '2')):
            self.assertFalse(self.cli('demo', *flags, '--request-id', rid, code=2)['complete'])
        self.assertEqual(len(list(self.practice.glob('sim_*'))), 1)
        gui_ops.use_demo_storage()
        run = job['run']
        events = []
        status = gui_records.review_status(run, on_total=lambda n: events.append(('total', n)),
                                           on_verified=lambda n: events.append(('face', n)))
        self.assertEqual(events, [('total', 2), ('face', 1), ('face', 2)])
        with self.assertRaises(ValueError):
            gui_records.remember_face(run, 3)
        with self.assertRaises(ValueError):
            gui_records.record_decision(run, 3, 'hold', 'DEMO', 'check', snapshot=status)
        with patch.object(gui_records, 'read_image', return_value=object()):
            for n in (1, 2):
                status = gui_records.record_decision(run, n, 'confirmed', 'DEMO', snapshot=status)
                self.assertEqual(status['review_complete'], n == 2)
        self.assertTrue(self.cli('status', run)['review_complete'])
        replay = self.cli('replay', run)
        self.assertEqual((replay['sheets'], replay['total_faces'], replay['confirmed']), (None, 2, 0))
        self.assertNotEqual(replay['run'], run)
        self.assertFalse(replay['handoff_allowed'])
        source = self.practice / run
        path = source / 'run.json'
        record = json.loads(path.read_bytes())
        record['source'].pop('feeder_empty')
        path.write_bytes(storage._json(record))
        for folder in (source, self.practice / replay['run']):
            state = verify_fast.status(folder)
            self.assertFalse(state['complete'])
            self.assertFalse(state['replay_allowed'])

    def test_feeder_end_does_not_need_space_for_another_face(self):
        reserve = storage.check_window
        attempted = []

        def last_two(folder, faces):
            attempted.append(len(faces))
            if len(faces) >= 2:
                raise storage.SpaceError('no further space')
            reserve(folder, faces)

        with patch.object(storage, 'check_window', last_two):
            row = self.cli('demo', '--all-sheets', '--loaded-sheets', '1')
        self.assertTrue(row['complete'])
        self.assertEqual(attempted, [0, 1])

    def test_interrupted_feeder_marks_half_a_sheet_and_no_invented_tail(self):
        row = self.cli('demo', '--all-sheets', '--loaded-sheets', '1',
                       '--scenario', 'interrupted', code=2)
        self.assertFalse(row['complete'])
        self.assertFalse(row['replay_allowed'])
        self.assertEqual((row['received'], row['missing'], row['total_faces']), ([1], [2], 2))
        folder = self.practice / row['run']
        (folder / 'run.json').unlink()
        gui_ops.use_demo_storage()
        state = gui_records.review_status(row['run'])
        self.assertEqual((state['sheets'], state['total_faces'], state['check_sheets']), (None, 2, [1]))
        self.assertEqual(state['raw'], [1])
        self.assertFalse(state['can_record'])
        self.assertFalse(state['complete'])
        self.assertFalse(state['replay_allowed'])
