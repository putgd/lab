"""Offline matrix contracts. No cluster, release service or publisher access."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import matrix


class Matrix(unittest.TestCase):
    version = '26.1225.11794-nightly'
    now = datetime.datetime(2026, 12, 27, 0, 30, tzinfo=datetime.timezone.utc)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(matrix, 'STATE', self.root / 'state'))
        self.newest = Mock(return_value=self.version)
        self.putgd = SimpleNamespace(TAG=re.compile(r'v\d{2}\.\d{3,4}\.\d+-nightly'),
                                    STABLE_TAG=re.compile(r'v\d{2}\.\d{3,4}\.\d+'),
                                    verdict=Mock(return_value={'green': True}))
        config = dict(registry='registry', nightly=[['nixos', 'appimage']], desktops={
            'mint': dict(checks='mint-cinnamon-x11', package='ubuntu24.04'),
            'nixos': dict(checks='nixos-hyprland-wayland', package='nix'),
            'other': dict(package='fedora45')})
        self.lab = SimpleNamespace(CONFIG=config, LAB=self.root, LOGS=self.root / 'private', RUN='abc', KUBECTL=['kubectl'],
                                   Harness=Mock(return_value=SimpleNamespace(commit='a' * 40)),
                                   run=Mock(), remove=Mock(), jobs=set(), checks=Mock(side_effect=self.worker),
                                   has_image=Mock(return_value=True))
        self.plan = Mock(return_value=['editor.undo', 'editor.redo'])
        self.publish = Mock()

        def dispatch(config, desktop, package, names, tag):
            return Mock(requested=tuple(names), rejection=None, run=None, termination=None, expected={})

        self.publisher = SimpleNamespace(publish=self.publish, flush=Mock(), ProvenanceError=ValueError,
                                         TransportError=ConnectionError, dispatch=dispatch)
        self.enterContext(patch.dict(sys.modules, suite_plan=SimpleNamespace(plan=self.plan),
                                     map_publish=self.publisher))

    def worker(self, source, desktop, version, recipes, package, node, minutes, *, delivery=None):
        print('private-output')
        print('private-output', file=sys.stderr)
        folder = self.lab.LOGS / desktop
        if delivery is not None:
            delivery.run = folder / 'run'
        for recipe in recipes.split(','):
            (folder / 'run' / 'recipes' / recipe).mkdir(parents=True)
        return [dict(recipe=name, folder=str(folder), result='passed', reason='private-output')
                for name in recipes.split(',')]

    def scheduled(self, tier='weekly'):
        os.environ.update(NIGHTLY=str(matrix.STATE), E2E_TIER=tier)
        return matrix.options([], self.newest, self.putgd, self.now)

    def test_rotation_and_profiles(self):
        for tier, days in [('nightly', 1), ('weekly', 7)]:
            args = self.scheduled(tier)
            following = matrix.options([], self.newest, self.putgd, self.now + datetime.timedelta(days=days))
            self.assertEqual(int(following.seed), int(args.seed) + 1)
            rows = matrix.batches(self.lab.CONFIG, args, self.plan)
            self.assertEqual([(d, p) for d, p, _ in rows], [('mint', 'ubuntu24.04'), ('nixos', 'appimage')])
            self.plan.assert_any_call('mint-cinnamon-x11', tier, args.seed)

    def test_explicit_checks_package_keeps_the_report_unchanged(self):
        config = self.lab.CONFIG
        config["desktops"]["plasma"] = dict(checks="nixos-kde-wayland", package="nix", checksPackage="appimage")
        rows = matrix.batches(config, self.scheduled(), self.plan)
        self.assertEqual(rows[-1][:2], ("plasma", "appimage"))
        self.assertNotIn("plasma", dict(config["nightly"]))

    def test_weekly_uses_the_debian_profile_and_package_for_hml(self):
        config = json.loads((Path(matrix.__file__).resolve().parents[1] / 'lab.json').read_text())
        hml = config['desktops']['hml']
        self.assertEqual(hml['checks'], config['desktops']['debian']['checks'])
        self.assertEqual(hml['package'], 'debian13')
        self.assertEqual(len(config['nightly']), 10)
        self.assertNotIn('hml', dict(config['nightly']))

        self.lab.CONFIG['desktops']['hml'] = hml
        args = self.scheduled()
        self.assertEqual(matrix.batches(self.lab.CONFIG, args, self.plan)[-1][:2], ('hml', 'debian13'))
        self.plan.assert_any_call('debian-kde-wayland', 'weekly', args.seed)

    def test_private_reproduction(self):
        args = matrix.options(['v26.1225.11794', '--desktop', 'mint', '--recipe', 'editor.undo', '--seed', '123'],
                              self.newest, self.putgd, self.now)
        self.assertTrue(matrix.run(self.lab, self.putgd, args, self.lab.LOGS, time.monotonic() + 5400))
        self.plan.assert_called_once_with('mint-cinnamon-x11', 'stable', '123')
        self.assertEqual(self.lab.checks.call_args.args[1:], ('mint', '26.1225.11794', 'editor.undo', 'ubuntu24.04', '', 60))
        self.newest.assert_not_called()
        self.publish.assert_not_called()
        self.assertNotIn('private-output', self.output.getvalue())

    def test_refuse_unplanned_or_live_checks(self):
        args = self.scheduled()
        for names in ([], ['outcomes_live.s3_region_upload'], ['editor.*'], ['editor.undo,links.visit']):
            with self.assertRaises(ValueError):
                matrix.batches(self.lab.CONFIG, args, lambda *_: names)
        args.recipe = ['links.visit']
        with self.assertRaises(ValueError):
            matrix.batches(self.lab.CONFIG, args, self.plan)
        with self.assertRaises(ValueError):
            matrix.options(['v' + self.version], self.newest, self.putgd, self.now)
        with patch.dict(os.environ, NIGHTLY_LIVE='yes'), self.assertRaises(ValueError):
            self.scheduled()
        with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            matrix.options(['main', '--desktop', 'mint'], self.newest, self.putgd, self.now)

    def test_sync_only_missing_formats(self):
        rows = matrix.batches(self.lab.CONFIG, self.scheduled(), self.plan)
        self.lab.has_image.side_effect = [True, False, False, True, True]
        with patch.object(matrix.subprocess, 'run') as call:
            matrix.sync(self.lab, self.version, rows)
        self.assertEqual(call.call_args.args[0], [self.root / 'images/putgd.sh', self.version, 'catalog', 'ubuntu24.04'])

    def test_partial_run_still_exports_once_and_retains_only_summary(self):
        args = self.scheduled()
        self.plan.return_value.append('editor.save')
        self.plan.side_effect = [self.plan.return_value, ['review.trim']]

        def worker(*params, delivery):
            if params[1] == 'nixos':
                raise RuntimeError('private-output')
            result = self.worker(*params, delivery=delivery)
            result[0].update(result='failed', reason='Expected: private-output /home/fixture/key')
            result[1].update(result='couldnt-run', reason='no compositor window for private-output',
                             code='passed', screenshot='/home/fixture/frame.png')
            return result[:2]

        self.lab.checks.side_effect = worker
        self.publish.side_effect = lambda path, batch, source: self.assertTrue((path / 'mint' / 'run').is_dir())
        self.assertFalse(matrix.run(self.lab, self.putgd, args, matrix.STATE, time.monotonic() + 5400))
        self.publish.assert_called_once()
        deliveries = self.publish.call_args.args[1]
        self.assertIs(self.publish.call_args.args[2], self.lab.Harness.return_value)
        self.assertEqual(len(set(deliveries)), 2)
        self.assertCountEqual(deliveries, [call.kwargs['delivery'] for call in self.lab.checks.call_args_list])
        for call in self.lab.checks.call_args_list:
            self.assertEqual(call.kwargs['delivery'].requested, tuple(call.args[3].split(',')))
        self.assertFalse(self.publish.call_args.args[0].exists())
        raw = (matrix.STATE / 'weekly.json').read_text()
        self.assertEqual({p.name for p in matrix.STATE.iterdir()}, {'weekly.json', 'weekly-last-failure.json'})
        for path in matrix.STATE.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.read_text(), raw)
        for private in ('private-output', '/home', '.png', str(self.publish.call_args.args[0])):
            self.assertNotIn(private, raw + self.output.getvalue() + self.errors.getvalue())
        mint, nixos = json.loads(raw)['rows']
        self.assertEqual(mint['failed'], ['editor.undo'])
        self.assertEqual(mint['unverified'], ['editor.redo', 'editor.save'])
        self.assertEqual(mint['diagnosis'], {'editor.undo': 'failed.expectation', 'editor.redo': 'couldnt-run.window',
                                            'editor.save': 'reply.missing'})
        self.assertEqual(nixos['unverified'], ['review.trim'])
        self.assertEqual(nixos['batch_error'], 'worker.error')
        self.assertFalse(nixos['failed'])

    def test_cross_delivery_reply_cannot_supply_a_pass_or_gallery_cell(self):
        name = 'outcomes.edit_upload'
        foreign = self.root / 'foreign'
        (foreign / 'run' / 'recipes' / name).mkdir(parents=True)
        delivery = SimpleNamespace(run=self.root / 'expected' / 'run')
        cells = {}
        self.assertEqual(matrix.audit(self.putgd, dict(folder=str(foreign)), name, cells, self.root, delivery),
                         'audit.mismatch')
        self.putgd.verdict.assert_not_called()
        self.assertFalse(cells)

    def test_rejected_pass_is_not_delivered_and_cannot_supply_a_screenshot(self):
        args = self.scheduled()
        self.lab.CONFIG['desktops']['debian'] = dict(checks='debian-kde-wayland', package='debian13')

        def publish(work, deliveries, source):
            # No provisional success even while the exporter is working.
            self.assertNotIn('rows', json.loads((matrix.STATE / 'weekly.json').read_text()))
            deliveries[1].rejection = 'receipt'
            return 'verified', {}

        self.publish.side_effect = publish
        gallery = Mock()
        with patch.dict(sys.modules, matrix_samples=gallery):
            self.assertFalse(matrix.run(self.lab, self.putgd, args, matrix.STATE, time.monotonic() + 5400))
        gallery.publish.assert_not_called()
        raw = (matrix.STATE / 'weekly.json').read_text()
        self.assertEqual(raw, (matrix.STATE / 'weekly-last-failure.json').read_text())
        report = json.loads(raw)
        self.assertEqual(report['stage'], 'incomplete')
        first, rejected, last = report['rows']
        self.assertEqual([first['passed'], rejected['passed'], last['passed']], [2, 0, 2])
        self.assertEqual(rejected['unverified'], self.plan.return_value)
        self.assertEqual(rejected['delivery'], 'not delivered')
        self.assertEqual(rejected['delivery_error'], 'receipt')
        self.assertIn('nixos (appimage): not delivered', self.output.getvalue())
        self.assertNotIn('nixos (appimage): 2/2', self.output.getvalue())
        self.assertNotIn('private-output', raw + self.output.getvalue() + self.errors.getvalue())

    def test_missing_batch_retains_termination_only_in_private_report(self):
        def worker(*params, delivery):
            if params[1] == 'mint':
                delivery.termination = dict(exit_code=137, reason='OOMKilled')
                return [dict(recipe=params[3], result='couldnt-run', reason='private-output')]
            return self.worker(*params, delivery=delivery)

        def publish(work, deliveries, source):
            deliveries[0].rejection = 'missing'
            return 'verified', {}

        self.lab.checks.side_effect = worker
        self.publish.side_effect = publish
        self.assertFalse(matrix.run(self.lab, self.putgd, self.scheduled(), matrix.STATE, time.monotonic() + 5400))
        raw = (matrix.STATE / 'weekly-last-failure.json').read_text()
        missing, good = json.loads(raw)['rows']
        self.assertEqual(missing['termination'], dict(exit_code=137, reason='OOMKilled'))
        self.assertEqual(missing['batch_error'], 'couldnt-run.other')
        self.assertEqual(missing['unverified'], self.plan.return_value)
        self.assertEqual(missing['passed'], 0)
        self.assertEqual(good['passed'], 2)
        self.assertNotIn('termination', good)
        output = self.output.getvalue() + self.errors.getvalue()
        self.assertNotIn('OOMKilled', output)
        self.assertNotIn('private-output', raw + output)

    def test_transport_outage_keeps_checking_and_reports_missing_separately(self):
        self.publisher.flush.side_effect = ConnectionError('private-output')

        def worker(*params, delivery):
            if params[1] == 'nixos':
                raise RuntimeError('copying results from nixos failed: private-output')
            return self.worker(*params, delivery=delivery)

        def publish(work, deliveries, source):
            deliveries[1].rejection = 'missing'
            raise ConnectionError('private-output')

        self.lab.checks.side_effect = worker
        self.publish.side_effect = publish
        with self.assertRaises(ConnectionError):
            matrix.run(self.lab, self.putgd, self.scheduled(), matrix.STATE, time.monotonic() + 5400)
        self.publish.assert_called_once()
        raw = (matrix.STATE / 'weekly.json').read_text()
        self.assertEqual(raw, (matrix.STATE / 'weekly-last-failure.json').read_text())
        report = json.loads(raw)
        self.assertEqual(report['export_error'], 'transport')
        good, missing = report['rows']
        self.assertEqual((good['passed'], good['delivery']), (2, 'queued'))
        self.assertEqual((missing['passed'], missing['delivery']), (0, 'not delivered'))
        self.assertEqual(missing['batch_error'], 'worker.transfer')
        self.assertEqual(missing['delivery_error'], 'missing')
        self.assertNotIn('termination', missing)
        self.assertNotIn('private-output', raw + self.output.getvalue() + self.errors.getvalue())

    def test_rejection_keeps_failure_and_invalidates_remaining_passes(self):
        row = dict(desktop='mint', package='ubuntu24.04', planned=3, passed=1,
                   failed=['editor.undo'], unverified=['editor.redo'])
        names = ['editor.undo', 'editor.redo', 'editor.save']
        matrix.summarize({}, [('mint', 'ubuntu24.04', names)], [row], [SimpleNamespace(rejection='evidence')])
        self.assertEqual(row['passed'], 0)
        self.assertEqual(row['failed'], ['editor.undo'])
        self.assertEqual(row['unverified'], ['editor.redo', 'editor.save'])

    def test_a_known_failure_is_named_and_still_counts_as_failed(self):
        names = ['editor.undo', 'editor.redo', 'editor.save']
        expected = {'editor.undo': dict(result='failed', issue=2821), 'editor.redo': dict(result='failed'),
                    'editor.save': dict(result='passed')}
        for delivery, known in ((SimpleNamespace(rejection=None, expected=expected), {'editor.undo': 2821}),
                                (SimpleNamespace(rejection=None), None), (None, None)):
            row = dict(planned=3, passed=1, failed=names[:2], unverified=[])
            with contextlib.redirect_stdout(io.StringIO()) as told:
                matrix.summarize({}, [('mint', 'ubuntu24.04', names)], [row], [delivery])
            self.assertEqual((row['passed'], row['failed'], row.get('known')), (1, names[:2], known))
            self.assertIn('2 failed (1 known), 0 unverified' if known else '2 failed, 0 unverified', told.getvalue())

    def test_queue_integrity_failure_does_not_start_workers(self):
        self.publisher.flush.side_effect = ValueError('invalid queue')
        with self.assertRaises(ValueError):
            matrix.run(self.lab, self.putgd, self.scheduled(), matrix.STATE, time.monotonic() + 5400)
        self.lab.checks.assert_not_called()
        self.publish.assert_not_called()

    def test_specific_driver_codes_do_not_copy_window_or_control_text(self):
        cases = {
            'geometry.no-window': 'geometry: RuntimeError: live window match is missing or ambiguous (0 matches)',
            'geometry.ambiguous': 'live window match is missing or ambiguous (2 matches)',
            'geometry.popup': 'owned live control has no desktop placement: compositor popup window for pid 100',
            'geometry.witness': 'clear_screen: no compositor window witness configured',
            'geometry.unplaced': 'Wayland window cannot be placed on the desktop',
            'geometry.wait': 'No unambiguous live geometry after waiting for historyConfirmAction',
            'input.obscured': "input target 'region' is obscured by an unnamed window",
            'input.unverified': "input target 'history' could not be verified on screen",
            'control.tray': 'Desktop tray icon selector is missing',
            'control.clipped': 'owned live control is clipped by ancestor',
            'control.missing': 'owned live control is missing, hidden, disabled or ambiguous (0 matches)',
            'control.ambiguous': 'owned live control is missing, hidden, disabled or ambiguous (3 matches)',
            'guest.held-keys': 'physical held keys require input-agent scoped cleanup',
            'guest.file-dialog': 'a stand-in file dialog needs a disposable guest',
            'resident.start': 'isolated resident did not answer capabilities'
        }
        for text in ('Desktop tray icon selector is ambiguous', 'Profile has no owned desktop tray icon selector'):
            self.assertEqual(matrix.reason_code(text), 'control.tray')
        self.assertEqual(matrix.reason_code('the graphics chip was reset at 2026-12-31 06:46Z (program: krfb); '
                                            'without that it would be couldnt-run: cleanup, no evidence'), 'shell')
        self.assertEqual(matrix.reason_code('Wayland window cannot be placed: compositor popup window for pid 1'),
                         'geometry.popup')
        self.assertEqual(matrix.reason_code('owned live control has no desktop placement: private'), 'geometry.unplaced')
        for code, text in cases.items():
            with self.subTest(code=code):
                self.assertEqual(matrix.reason_code(text + ': private example window title'), code)

    def check(self, names):
        row = ('mint', 'ubuntu24.04', names)
        return matrix.check(self.lab, self.putgd, None, self.version, row, time.monotonic() + 600)

    def test_malformed_or_aborted_batch_invalidates_all_passes(self):
        names = self.plan.return_value
        passed = dict(recipe=names[0], result='passed', folder='/private-output')
        aborted = dict(recipe=','.join(names), result='couldnt-run', reason='deadline exceeded: private-output')
        for replies, code in (([passed, passed], 'reply.invalid'),
                              ([passed, dict(recipe='private-output')], 'reply.invalid'),
                              ([passed, None], 'reply.invalid'),
                              ([passed, aborted], 'couldnt-run.timeout')):
            self.lab.checks.side_effect = lambda *_: replies
            result = self.check(names)
            self.assertEqual(result['batch_error'], code)
            self.assertEqual(result['unverified'], names)
            self.assertEqual(result['passed'], 0)
            self.assertNotIn('private-output', json.dumps(result))
        self.putgd.verdict.assert_not_called()

    def test_only_one_receipt_and_a_boolean_green_pass(self):
        names = ['editor.' + name for name in ('missing', 'multiple', 'invalid', 'malformed', 'good')]
        folder = self.lab.LOGS
        for run, selected in [('one', names[1:]), ('two', names[1:2])]:
            for name in selected:
                (folder / run / 'recipes' / name).mkdir(parents=True)
        self.lab.checks.side_effect = lambda *_: [dict(recipe=n, folder=str(folder), result='passed') for n in names]
        self.putgd.verdict.side_effect = [
            dict(green=False, assertion='installed clean build was not verified: private-output'),
            dict(green='private-output', assertion={'note': 'private-output'}), dict(green=True)]
        result = self.check(names)
        self.assertEqual(result['passed'], 1)
        self.assertEqual(result['unverified'], names[:-1])
        self.assertEqual(result['diagnosis'], dict(zip(names, ['audit.missing', 'audit.multiple',
                                                              'audit.build', 'audit.other'])))
        self.assertNotIn('private-output', json.dumps(result))

    def test_infrastructure_errors_keep_the_batch_unverified(self):
        names = self.plan.return_value
        self.putgd.verdict.side_effect = [dict(green=True), OSError('private-output')]
        result = self.check(names)
        self.assertEqual(result['batch_error'], 'audit.io')
        self.assertEqual(result['passed'], 0)
        self.assertEqual(result['unverified'], names)
        self.assertNotIn('private-output', json.dumps(result))
        for error, code in [(TimeoutError('private-output'), 'worker.timeout'),
                            (RuntimeError('copying results from mint failed: private-output'), 'worker.transfer'),
                            (RuntimeError('mint does not start: private-output'), 'worker.startup')]:
            self.lab.checks.side_effect = error
            result = self.check(names)
            self.assertEqual(result['batch_error'], code)
            self.assertNotIn('private-output', json.dumps(result))

    def test_bounded_hints_never_override_reply_status(self):
        names = ['editor.' + 'a' * 122] + [f'editor.{i:0121d}' for i in range(matrix.BATCH - 1)]
        replies = [dict(recipe=n, result='failed', reason='x' * 512 + 'window private-output') for n in names]
        replies[-1].update(result='private-output', reason=['private-output'])
        self.lab.checks.side_effect = lambda *_: replies
        result = self.check(names)
        self.assertEqual(result['failed'], names[:-1])
        self.assertEqual(result['unverified'], names[-1:])
        self.assertEqual(result['diagnosis_omitted'], 1)
        self.assertNotIn(names[0], result['diagnosis'])
        self.assertEqual(result['diagnosis'][names[-1]], 'reply.invalid')
        self.assertEqual(result['diagnosis'][names[1]], 'failed.other')
        self.assertLess(len(json.dumps(result['diagnosis'])), 8192)
        self.assertNotIn('private-output', json.dumps(result))

    def test_receipt_or_time_missing_never_passes(self):
        row = ('mint', 'ubuntu24.04', ['editor.undo'])
        self.putgd.verdict.return_value = {'green': False}
        for seconds in (0, 600):
            result = matrix.check(self.lab, self.putgd, None, self.version, row, time.monotonic() + seconds)
            self.assertEqual(result['unverified'], row[2])
            self.assertEqual(result['passed'], 0)
            if seconds:
                self.assertEqual(result['diagnosis'], {'editor.undo': 'audit.other'})
            else:
                self.assertEqual(result['batch_error'], 'budget.exhausted')
        self.lab.checks.assert_called_once()

    def test_reserved_window_never_acquires_lock(self):
        self.scheduled()
        with patch.object(matrix, 'datetime', wraps=datetime) as clock:
            clock.datetime.now.return_value = self.now.replace(hour=12, minute=15)
            with self.assertRaisesRegex(SystemExit, 'Reserved'):
                matrix.main(self.lab, self.newest, self.putgd, [])
        self.lab.run.assert_not_called()
        self.lab.checks.assert_not_called()

    def test_a_scheduled_run_with_failed_checks_ends_well_but_one_without_results_does_not(self):
        args = self.scheduled()

        def worker(*params, delivery):
            first, *others = self.worker(*params, delivery=delivery)
            return [dict(first, result='failed'), *others]

        self.lab.checks.side_effect = worker
        self.assertTrue(matrix.run(self.lab, self.putgd, args, matrix.STATE, time.monotonic() + 5400))
        report = json.loads((matrix.STATE / 'weekly-last-failure.json').read_text())
        self.assertEqual(report['stage'], 'incomplete')
        self.assertTrue(all(row['failed'] for row in report['rows']))
        # No check could run on one of the desktops.
        self.lab.checks.side_effect = lambda *params, delivery: [
            dict(row, result='couldnt-run') if params[1] == 'mint' else row for row in self.worker(*params, delivery=delivery)]
        self.assertFalse(matrix.run(self.lab, self.putgd, args, matrix.STATE, time.monotonic() + 5400))
        args.scheduled = False      # a person's own run still says that a check failed
        self.lab.checks.side_effect = lambda *params: worker(*params, delivery=None)
        self.assertFalse(matrix.run(self.lab, self.putgd, args, self.root / 'own', time.monotonic() + 5400))

        good = dict(passed=3, failed=['editor.undo'], unverified=['editor.redo'])
        self.assertTrue(matrix.finished([good, good]))
        self.assertFalse(matrix.finished([]))
        for broken in (dict(passed=0, failed=[], unverified=['editor.undo']), dict(good, batch_error='reply.invalid'),
                       dict(good, delivery='not delivered'), dict(good, delivery='queued')):
            self.assertFalse(matrix.finished([good, broken]))

    def test_provenance_failure_is_visible_without_receipt_contents(self):
        self.publish.side_effect = ValueError('private-output')
        with self.assertRaises(ValueError):
            matrix.run(self.lab, self.putgd, self.scheduled(), matrix.STATE, time.monotonic() + 5400)
        for name in ('weekly.json', 'weekly-last-failure.json'):
            raw = (matrix.STATE / name).read_text()
            report = json.loads(raw)
            self.assertEqual(report['export_error'], 'provenance')
            self.assertTrue(all(r['passed'] == 0 and r['delivery'] == 'not delivered' for r in report['rows']))
            self.assertNotIn('private-output', raw)

    def test_export_error_releases_lock_and_contention_does_not_delete_it(self):
        self.scheduled()
        self.publish.side_effect = RuntimeError('private-output')
        self.putgd.verdict.return_value = dict(green=False, assertion='private target cleanup failed: private-output')
        with patch.object(matrix, 'signal'), patch.object(matrix, 'datetime', wraps=datetime) as clock:
            clock.datetime.now.return_value = self.now
            clock.timedelta = datetime.timedelta
            with self.assertRaises(SystemExit) as stopped:
                matrix.main(self.lab, self.newest, self.putgd, [])
            self.assertNotIn('private-output', str(stopped.exception))
            self.assertEqual([c.args[1] for c in self.lab.run.call_args_list], ['create', 'delete'])
            last = (matrix.STATE / 'weekly-last-failure.json').read_text()
            self.assertEqual(last, (matrix.STATE / 'weekly.json').read_text())
            self.assertNotIn('private-output', last)
            report = json.loads(last)
            self.assertEqual(report['stage'], 'export')
            self.assertEqual(report['rows'][0]['diagnosis']['editor.undo'], 'audit.cleanup')
            self.lab.run.side_effect = RuntimeError('already locked')
            with self.assertRaises(SystemExit):
                matrix.main(self.lab, self.newest, self.putgd, [])
            self.assertEqual(self.lab.run.call_count, 3)
            self.publish.assert_called_once()


if __name__ == '__main__':
    unittest.main()
