"""Variable-length duplex runs. Only generated frames and isolated temporary storage."""
from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import fast_batch
from gui_demo import DemoSource
import side_check
import storage
import verify_fast

if __package__:
    from . import test_pipeline as fixtures
else:
    import test_pipeline as fixtures


class Feeder(fixtures.SyntheticSource):
    def __init__(self, pages, *, empty=True, **options):
        super().__init__(pages, **options)
        self.empty = empty
        self.requests = []

    def get(self, index):
        self.requests.append(index)
        return super().get(index)

    def measure(self, live):
        info = super().measure(live)
        if self.empty is not None:
            info['feeder_empty'] = self.empty
        return info


class PlanTests(unittest.TestCase):
    def test_cli_passes_exactly_one_scan_plan(self):
        with patch.object(fast_batch, 'run') as acquire, patch.object(
                verify_fast, 'load', return_value=dict(transfer_and_write_complete=True,
                                                      report_saved=True)):
            for options, expected in (([], 20), (['--sheets', '1'], 1), (['--sheets', '500'], 500),
                                      (['--all-sheets'], None)):
                with self.subTest(options=options), patch.object(
                        sys, 'argv', ['fast_batch.py', 'ScanTwenty', *options]):
                    self.assertEqual(fast_batch.main(), 0)
                    self.assertEqual(acquire.call_args.kwargs['sheets'], expected)
            acquire.reset_mock()
            for argv in ('ScanTwenty --sheets 0', 'ScanTwenty --sheets 501',
                         'ScanTwenty --sheets 1.5', 'ScanTwenty --sheets 1_0',
                         'ScanTwenty --sheets 1 --sheets 2',
                         'ScanTwenty --all-sheets --sheets 2',
                         'ScanTwenty --all-sheets --all-sheets',
                         'ScanTwenty --sheets 2 --resume-from invalid',
                         'Archive --recording invalid --all-sheets',
                         'Archive --recording invalid --sheets 20'):
                with self.subTest(argv=argv), redirect_stderr(io.StringIO()), patch.object(
                        sys, 'argv', ['fast_batch.py', *argv.split()]), self.assertRaises(SystemExit):
                    fast_batch.main()
            acquire.assert_not_called()

    def test_progress_renews_verification_timeout_but_silence_does_not(self):
        def verify(*, on_progress):
            for _ in range(10):
                time.sleep(.05)
                on_progress()
            return 'verified'

        self.assertEqual(fast_batch._bounded(verify, heartbeat=True, limit=.35), 'verified')
        release = threading.Event()
        try:
            with self.assertRaises(TimeoutError):
                fast_batch._bounded(lambda **kw: release.wait(5), heartbeat=True, limit=.1)
        finally:
            release.set()

    def test_demo_loads_and_short_scenarios(self):
        self.assertEqual(DemoSource('normal', sheets=None).loaded_sheets, 20)
        self.assertEqual(DemoSource('normal', sheets=None, loaded_sheets=500).total_faces, 1000)
        for options in (dict(sheets=True), dict(sheets=0), dict(sheets=501),
                        dict(sheets=1, loaded_sheets=1), dict(sheets=None, loaded_sheets=-1),
                        dict(sheets=None, loaded_sheets=True), dict(sheets=None, loaded_sheets=501)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                DemoSource('normal', **options)
        for scenario in ('normal', 'warning', 'mixed', 'interrupted'):
            with self.subTest(scenario=scenario):
                source = DemoSource(scenario, sheets=1)
                source.start('Synthetic')
                self.assertEqual(source.get(0)[2], 1)
                last = source.get(1)
                if scenario == 'interrupted':
                    self.assertIsNone(last)
                else:
                    self.assertEqual(last[2], 2)
                    self.assertEqual(source.correct(last[0], 2)[1]['angle_review'],
                                     scenario in ('warning', 'mixed'))
                    self.assertIsNone(source.get(2))
                source.close()
                self.assertEqual(source.measure(False)['feeder_empty'], scenario != 'interrupted')


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'practice'
        self.enterContext(patch.dict(os.environ, FI_DATA_DIR=str(folder)))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(fast_batch, 'correct', fixtures.tiny_correction))
        self.enterContext(patch.object(side_check, 'extract', lambda _: dict(valid=False)))
        for obj, attr in ((fast_batch, 'LocalRing'), (fast_batch, 'profiles'), (socket.socket, 'connect')):
            guard = self.enterContext(patch.object(obj, attr, side_effect=AssertionError(attr)))
            self.addCleanup(guard.assert_not_called)
        self.pages = fixtures.images('0' * 32)

    def assert_held(self, dest):
        record = fixtures.manifest(dest)
        self.assertFalse(record['transfer_and_write_complete'])
        self.assertFalse(verify_fast.status(dest)['replay_allowed'])
        with self.assertRaises(ValueError):
            fast_batch.run('Archive', dest.name)

    def test_fixed_counts_keep_exact_boundaries_and_reject_a_changed_reservation(self):
        source = DemoSource('normal', sheets=1)
        reserved = storage.create_run('Synthetic', 2)
        storage.atomic_json(reserved / 'job.json', dict(run=reserved.name, mode='demo',
                            synthetic=True, recording=None, scenario='normal', sheets=2))
        with self.assertRaises(ValueError):
            fast_batch.run('Synthetic', sheets=1, source=source, reserve=lambda: reserved)
        self.assertIsNone(source.started)
        self.assertFalse((reserved / 'start.json').exists())
        for count in (1, 2, 3):
            with self.subTest(received=count):
                events = []
                feeder = Feeder(self.pages[:count])
                dest = fast_batch.run('Synthetic', source=feeder, sheets=1, on_progress=events.append)
                run = fixtures.manifest(dest)
                self.assertEqual((run['sheets'], run['total_faces']), (1, 2))
                self.assertTrue(all((e['sheets'], e['total_faces']) == (1, 2) for e in events))
                if count != 2:
                    self.assert_held(dest)
                    continue
                verify_fast.verify(dest)
                self.assertEqual(run['side_check']['quorum'], 1)
                self.assertNotIn('02_front', (dest / 'side-check.html').read_text(encoding='utf8'))
                self.assertEqual(fixtures.manifest(fast_batch.run('Archive', dest.name))['sheets'], 1)
                with self.assertRaises(ValueError):
                    fast_batch.run('Synthetic', source=Feeder(self.pages), resume_from=dest.name)

    def test_all_requires_eof_even_pairs_no_pending_and_explicit_feeder_empty(self):
        for count, options in ((0, {}), (1, {}), (2, dict(empty=None)), (2, dict(empty=False)),
                               (2, dict(empty=1)), (2, dict(closed=False)), (2, dict(pending=1))):
            with self.subTest(received=count, options=options):
                feeder = Feeder(self.pages[:count], **options)
                events = []
                dest = fast_batch.run('Synthetic', source=feeder, sheets=None, on_progress=events.append)
                self.assertEqual(feeder.requests, list(range(count + 1)))
                self.assertEqual((feeder.starts, feeder.closes), (1, 1))
                self.assertEqual(fixtures.manifest(dest)['total_faces'], count)
                self.assertTrue(all(e['total_faces'] is None for e in events))
                self.assert_held(dest)

    def test_all_stops_before_next_transfer_on_insufficient_space_or_overflow(self):
        checks = []

        def window(dest, faces):
            checks.append(len(faces))
            if len(faces) == 2:
                raise storage.SpaceError('No room')

        feeder = Feeder(self.pages[:4])
        with patch.object(storage, 'check_window', window):
            dest = fast_batch.run('Synthetic', source=feeder, sheets=None)
        self.assertEqual(checks, [0, 1, 2])
        self.assertEqual(feeder.requests, [0, 1])
        self.assertEqual(verify_fast.status(dest)['raw'], [1, 2])
        self.assertIn('No room', [i.get('capacity') for i in fixtures.manifest(dest)['issues']])
        self.assert_held(dest)
        with patch.object(fast_batch, 'MAX_FACES', 2):
            dest = fast_batch.run('Synthetic', source=Feeder(self.pages[:3]), sheets=None)
        self.assertIn('extra event', [i['stage'] for i in fixtures.manifest(dest)['issues']])
        self.assert_held(dest)

    def test_storage_failure_stops_new_grants_in_fixed_and_open_runs(self):
        for sheets in (4, None):
            for n, suffix in ((1, 'bmp.zst'), (3, 'bmp.zst'), (2, 'raw.json'),
                              (3, 'received.json'), (2, 'png')):
                with self.subTest(sheets=sheets, n=n, suffix=suffix):
                    self.assert_storage_halt(sheets, n, suffix)

    def assert_storage_halt(self, sheets, n, suffix):
        commit = storage._commit
        key = fast_batch.key_for(n - 1)
        failures = []

        def fail(path, data):
            if path.name == key + '.' + suffix:
                failures.append(path.name)
                raise OSError('Destination unavailable')
            return commit(path, data)

        # With one slot the next grant must wait for the writer's
        # success or failure, even if the reader is already waiting.
        source = Feeder(self.pages[:8])
        with patch.object(fast_batch, 'QUEUE_FACES', 1), \
                patch.object(storage, '_commit', fail), \
                patch.object(storage, 'create_run', wraps=storage.create_run) as create:
            dest = fast_batch.run('Synthetic', source=source, sheets=sheets)
        self.assertEqual(create.call_count, 1)
        self.assertEqual((source.starts, source.closes), (1, 1))
        issues = fixtures.manifest(dest)['issues']
        self.assertEqual(failures, [key + '.' + suffix], issues)
        stage = {'received.json': 'save received', 'png': 'save png'}.get(suffix, 'save raw')
        self.assertIn(dict(stage=stage, face=key), issues)
        self.assertEqual(source.requests, list(range(n)), issues)
        state = storage.inspect_run(dest)
        self.assertEqual(state['raw'], list(range(1, n + (suffix == 'png'))))
        self.assertEqual(state['received'], list(range(1, n + (suffix != 'received.json'))))
        self.assert_held(dest)

    def test_in_flight_frame_is_collected_and_queued_images_are_saved_after_failure(self):
        granted = threading.Event()
        save = storage.save

        class InFlight(Feeder):
            def get(self, index):
                if index == 1:
                    granted.set()
                return super().get(index)

        def fail_first(dest, row, kind, blob):
            if kind == 'raw' and row['n'] == 1:
                if not granted.wait(5):
                    raise TimeoutError('Second grant did not arrive')
                raise OSError('Original unavailable')
            save(dest, row, kind, blob)

        source = InFlight(self.pages[:8])
        with patch.object(fast_batch, 'QUEUE_FACES', 2), patch.object(storage, 'save', fail_first):
            dest = fast_batch.run('Synthetic', source=source, sheets=None)
        self.assertTrue(granted.is_set())
        self.assertEqual(source.requests, [0, 1])
        self.assertEqual((source.starts, source.closes), (1, 1))
        state = storage.inspect_run(dest)
        self.assertEqual(state['received'], [1, 2])
        self.assertEqual(state['raw'], [2])
        self.assertEqual(state['png'], [1, 2])
        self.assert_held(dest)

    def test_correction_failure_does_not_block_remaining_originals(self):
        def fail_first(bmp):
            if bmp == self.pages[0]:
                raise ValueError('Correction failed')
            return fixtures.tiny_correction(bmp)

        source = Feeder(self.pages[:4])
        with patch.object(fast_batch, 'QUEUE_FACES', 1), patch.object(fast_batch, 'correct', fail_first):
            dest = fast_batch.run('Synthetic', source=source, sheets=None)
        self.assertEqual(source.requests, list(range(5)))
        state = verify_fast.status(dest)
        self.assertEqual(state['raw'], [1, 2, 3, 4])
        self.assertEqual(state['png'], [2, 3, 4])
        self.assertTrue(state['replay_allowed'])
        before = fixtures.snapshot(dest)
        with patch.object(storage, 'create_run', wraps=storage.create_run) as create:
            replay = fast_batch.run('Archive', dest.name)
        create.assert_called_once_with('Archive', 2)
        verify_fast.verify(replay)
        self.assertNotEqual(dest, replay)
        self.assertEqual(before, fixtures.snapshot(dest))

    def test_more_than_forty_faces_wait_for_both_writers_without_loss(self):
        snapshots = []
        second = threading.Event()
        save = storage.save

        def slow(dest, row, kind, data):
            if row['n'] == 1 and not second.wait(5):
                raise TimeoutError('Missing concurrent receipt')
            save(dest, row, kind, data)

        def progress(row):
            snapshots.append(row)
            if row['received'] == 2:
                second.set()

        feeder = Feeder(self.pages + self.pages[:2])
        with patch.object(fast_batch, 'QUEUE_FACES', 2), patch.object(storage, 'save', slow):
            dest = fast_batch.run('Synthetic', source=feeder, sheets=None, on_progress=progress)
        verify_fast.verify(dest)
        run = fixtures.manifest(dest)
        self.assertIsNone(run['sheets'])
        self.assertEqual(run['total_faces'], 42)
        self.assertEqual(run['side_check']['quorum'], 11)
        self.assertEqual(run['side_check']['missing'], [])
        self.assertIn('21_back.png', (dest / 'side-check.html').read_text(encoding='utf8'))
        self.assertEqual(feeder.requests, list(range(43)))
        self.assertEqual(max(e['pending_raw'] for e in snapshots), 2)
        self.assertEqual(max(e['pending_png'] for e in snapshots), 2)
        self.assertTrue(all(e['total_faces'] is None for e in snapshots if e['phase'] == 'receiving'))
        self.assertEqual(snapshots[-1]['total_faces'], 42)
        self.assertEqual(snapshots[-1]['png_faces'], list(range(1, 43)))

    def test_101_sheets_keep_three_digit_ids_and_original_order(self):
        pages = self.pages * 5 + self.pages[:2]
        feeder = Feeder(pages)
        dest = fast_batch.run('Synthetic', source=feeder, sheets=101)
        verify_fast.verify(dest)
        run = fixtures.manifest(dest)
        self.assertEqual((run['sheets'], run['total_faces']), (101, 202))
        self.assertEqual((feeder.starts, feeder.closes), (1, 1))
        self.assertEqual([row['bmp_sha256'] for row in run['faces']],
                         [fast_batch.sha(page) for page in pages])
        self.assertEqual(run['side_check']['quorum'], 51)
        self.assertEqual(len(run['side_check']['pairs']), 101)
        report = (dest / 'side-check.html').read_text(encoding='utf8')
        for key in ('99_back', '100_front', '100_back', '101_front', '101_back'):
            self.assertIn('png/' + key + '.png', report)
            self.assertIn('raw/' + key + '.bmp.zst', report)
        self.assertNotIn('102_front', report)

    def test_all_replays_missing_correction_into_separate_output_with_known_total(self):
        demo = DemoSource('missing_png', sheets=None, loaded_sheets=1)
        dest = fast_batch.run('Synthetic', source=demo, sheets=None)
        state = verify_fast.status(dest)
        self.assertEqual(state['raw'], [1, 2])
        self.assertEqual(state['png'], [1])
        self.assertTrue(state['replay_allowed'])
        prior = fixtures.snapshot(dest)
        events = []
        with patch.object(storage, 'create_run', wraps=storage.create_run) as create:
            replay = fast_batch.run('Archive', dest.name, on_progress=events.append)
        create.assert_called_once_with('Archive', 1, practice=True)
        verify_fast.verify(replay)
        self.assertNotEqual(dest, replay)
        self.assertEqual(fixtures.snapshot(dest), prior)
        for folder in (dest, replay):
            self.assertIsNone(verify_fast.load(folder, 'start.json')['sheets'])
            run = fixtures.manifest(folder)
            self.assertIsNone(run['sheets'])
            self.assertEqual(run['total_faces'], 2)
            self.assertIs(run['source']['feeder_empty'], True)
        self.assertTrue(all(e['total_faces'] == 2 and e['sheets'] is None for e in events))
        reserved = storage.create_run('Archive', 1, practice=True)
        storage.atomic_json(reserved / 'job.json', dict(run=reserved.name, mode='replay',
                            recording=dest.name, synthetic=True, scenario=demo.scenario, sheets=None))
        with patch.object(storage, '_require', side_effect=storage.SpaceError('No room')) as require, \
                self.assertRaises(storage.SpaceError):
            fast_batch.run('Archive', dest.name, reserve=lambda: reserved)
        require.assert_called_once_with(reserved, storage.capacity('Archive', 1, practice=True)['required'])
        self.assertFalse((reserved / 'start.json').exists())
