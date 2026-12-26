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
        self.enterContext(patch.dict(sys.modules, suite_plan=SimpleNamespace(plan=self.plan),
                                     map_publish=SimpleNamespace(publish=self.publish, flush=Mock())))

    def worker(self, source, desktop, version, recipes, package, node, minutes):
        print('private-output')
        folder = self.lab.LOGS / desktop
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

        def worker(*params):
            if params[1] == 'nixos':
                raise RuntimeError('private-output')
            result = self.worker(*params)
            result[0]['result'] = 'failed'
            return result[:1]

        self.lab.checks.side_effect = worker
        self.publish.side_effect = lambda path: self.assertTrue((path / 'mint' / 'run').is_dir())
        self.assertFalse(matrix.run(self.lab, self.putgd, args, matrix.STATE, time.monotonic() + 5400))
        self.publish.assert_called_once()
        self.assertFalse(self.publish.call_args.args[0].exists())
        raw = (matrix.STATE / 'weekly.json').read_text()
        self.assertNotIn('private-output', raw + self.output.getvalue())
        mint, nixos = json.loads(raw)['rows']
        self.assertEqual(mint['failed'], ['editor.undo'])
        self.assertEqual(mint['unverified'], ['editor.redo'])
        self.assertEqual(nixos['unverified'], self.plan.return_value)

    def test_receipt_or_time_missing_never_passes(self):
        row = ('mint', 'ubuntu24.04', ['editor.undo'])
        self.putgd.verdict.return_value = {'green': False}
        for seconds in (0, 600):
            result = matrix.check(self.lab, self.putgd, None, self.version, row, time.monotonic() + seconds)
            self.assertEqual(result['unverified'], row[2])
            self.assertEqual(result['passed'], 0)
        self.lab.checks.assert_called_once()

    def test_reserved_window_never_acquires_lock(self):
        self.scheduled()
        with patch.object(matrix, 'datetime', wraps=datetime) as clock:
            clock.datetime.now.return_value = self.now.replace(hour=12, minute=15)
            with self.assertRaisesRegex(SystemExit, 'Reserved'):
                matrix.main(self.lab, self.newest, self.putgd, [])
        self.lab.run.assert_not_called()
        self.lab.checks.assert_not_called()

    def test_export_error_releases_lock_and_contention_does_not_delete_it(self):
        self.scheduled()
        self.publish.side_effect = RuntimeError('private-output')
        with patch.object(matrix, 'signal'), patch.object(matrix, 'datetime', wraps=datetime) as clock:
            clock.datetime.now.return_value = self.now
            clock.timedelta = datetime.timedelta
            with self.assertRaises(SystemExit) as stopped:
                matrix.main(self.lab, self.newest, self.putgd, [])
            self.assertNotIn('private-output', str(stopped.exception))
            self.assertEqual([c.args[1] for c in self.lab.run.call_args_list], ['create', 'delete'])
            self.assertEqual(json.loads((matrix.STATE / 'weekly.json').read_text())['stage'], 'export')
            self.lab.run.side_effect = RuntimeError('already locked')
            with self.assertRaises(SystemExit):
                matrix.main(self.lab, self.newest, self.putgd, [])
            self.assertEqual(self.lab.run.call_count, 3)
            self.publish.assert_called_once()


if __name__ == '__main__':
    unittest.main()
