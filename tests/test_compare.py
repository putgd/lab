"""Offline comparison contracts. Run from lab with python3 -B -m unittest discover -s tests."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import compare
from baseline import recipe as build_recipe
if __package__:
    from .test_baseline import build_reply, fixture, IMAGE
else:
    from test_baseline import build_reply, fixture, IMAGE

lab = compare.lab
RECIPE = 'history.saved_copy_strip'
PNG = b'\x89PNG\r\n\x1a\n'


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


class Pictures(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.app = self.base / 'app'
        self.harness = self.base / 'harness'
        for repo in self.app, self.harness:
            lab.git('init', '-q', repo)
            lab.git('config', 'user.email', 'fixture@localhost', cwd=repo)
            lab.git('config', 'user.name', 'Fixture', cwd=repo)
        write(self.app / 'tools/releases/native.py', {})
        self.baseline = self.commit(self.app)
        lab.git('update-ref', 'refs/remotes/origin/nightly', self.baseline, cwd=self.app)
        (self.app / 'new').write_text('uncommitted')
        (self.harness / 'bundle.py').write_text('print("fixture")')
        (self.harness / 'map_export.py').touch()
        (self.harness / 'suite_plan.py').write_text(
            f'print(\'{{"recipes":[{{"id":"{RECIPE}","category":"local"}}]}}\')')
        collect = self.harness / 'tools/lab/surface_driver/collect.py'
        collect.parent.mkdir(parents=True)
        collect.write_text('import json\nfrom pathlib import Path\ndef require_terminal(folder):\n'
                           '    assert json.loads((Path(folder) / "terminal.json").read_text())["secret_scan"]\n')
        self.pin = self.commit(self.harness)
        self.enterContext(contextlib.chdir(self.harness))
        self.enterContext(patch.object(lab, 'LOGS', self.base / 'logs'))
        self.enterContext(patch.object(lab, 'RUN', 'fixture'))
        self.real_build = lab.build
        self.read_archive = False
        self.build = self.enterContext(patch.object(lab, 'build', return_value=self.base / 'package'))
        self.enterContext(patch.object(lab, 'checks', self.desktop))
        self.calls = []
        self.change = lambda out: None
        self.baseline_result = 'passed'
        self.result = 'passed'
        self.labels = {'commit': ('before', 'folder', 'after'), 'worktree': ('before', 'folder', 'after')}
        self.steps = {'commit': [], 'worktree': []}
        self.desktop_id = 'kubuntu'

    def commit(self, repo):
        lab.git('add', '.', cwd=repo)
        lab.git('commit', '-qm', 'fixture', cwd=repo)
        return lab.git('rev-parse', 'HEAD', cwd=repo)

    def desktop(self, harness, desktop, version, recipe, package, node, minutes, red, *, archive, identity, gpu=None):
        self.assertIsNone(gpu)
        self.assertEqual((harness.commit, desktop, version, recipe, package, node, red),
                         (self.pin, self.desktop_id, None, RECIPE, lab.CONFIG['desktops'][self.desktop_id]['package'], 'lab71', False))
        self.calls.append((lab.RUN, lab.LOGS, identity['kind']))
        folder = lab.LOGS / 'fresh'
        run = folder / 'runs/only'
        out = run / 'recipes' / recipe
        source = dict(identity, harness=harness.commit, package=package)
        self.assertEqual(source['comparisonTheme'], 'dark')
        profile = lab.CONFIG['desktops'][desktop]['checks']
        write(folder / 'source.json', dict(privateSource=source, recipes=recipe, profile=profile, red=False))
        native = lab.CONFIG['packages'][package]['format'].lower()
        write(run / 'run.json', dict(privateSource=source, recipes=[dict(name=recipe)], desktop=profile, red=False,
                                     package=native, asset=f'{package}-x86_64.{native}', commit=identity['commit'], tag='private-' + identity['commit']))
        result = self.result if identity['kind'] == 'worktree' else self.baseline_result
        row = dict(result=result, recipe=recipe, seconds=1, reason='synthetic')
        write(run / 'results.json', dict(results=[dict(row, evidence=recipe, source=dict(commit=self.pin, changed=[]))]))
        frames, masks = [], {}
        for i, label in enumerate(self.labels[identity['kind']]):
            name = f'frames/{recipe}/{i:02}-{label}.png'
            frame = dict(path=name, label=label)
            if i == 5 and label == 'after':
                frame.update(window='history', reference='69b-history-dismissed-copy')
            frames.append(frame)
            data = PNG + (identity['kind'] + label).encode()
            if self.labels[identity['kind']].count(label) > 1:
                data += bytes([i])
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            (out / name).write_bytes(data)
            masks[name] = dict(sha256=hashlib.sha256(data).hexdigest(), visible_pixels=True)
        write(out / 'frame-masks.json', dict(frames=masks))
        fields = dict(build=identity['commit'], desktop=profile, package=native, host='container', destination='local')
        observed = dict(gitCommit=identity['commit'], gitTree=identity['tree'], dirty=False, schemaVersion=1)
        if self.read_archive:
            with tarfile.open(archive, 'r:') as bundle:
                observed = json.load(bundle.extractfile('putgd/build-info.json'))
        else:
            self.assertEqual(archive, self.base / 'package')
        export = dict(published=True, scanned_before_copy=True, copy_scan_passed=True)
        proof = dict(theme='dark', steps=self.steps[identity['kind']],
                     frames=[dict(path=path, sha256=mask['sha256'], theme='dark', source='ui.viewState')
                             for path, mask in masks.items()])
        write(out / 'receipt.json', dict(environment=dict(fields, observed_build=observed, coverage_export=export,
                                                          comparison=proof),
                                         secret_scan=dict(passed=True),
                                         interactions=[dict(fields, recipe=recipe, interaction='history.saved-copy-strip',
                                                            frames=frames, functional=result)]))
        write(out / 'coverage.json', {})
        files = {name: hashlib.sha256((out / name).read_bytes()).hexdigest()
                 for name in ('coverage.json', 'receipt.json')}
        write(out / 'terminal.json', dict(schemaVersion=1, exit_code=int(result != 'passed'),
                                          secret_scan=True, coverage_export=True, files=files))
        if identity['kind'] == 'worktree':
            self.change(out)
        return [dict(row, folder=str(folder))]

    def compare(self, expected, *extra):
        args = compare.options(['--source', str(self.app), '--desktop', self.desktop_id, '--recipe', RECIPE, *extra])
        root = Path(tempfile.mkdtemp(dir=self.base))
        self.assertEqual(compare.compare(args, root), expected)
        return root, json.loads((root / 'manifest.json').read_text())

    def test_two_private_checks_use_one_pin_and_different_job_names(self):
        root, report = self.compare(0)
        self.assertEqual(len(self.calls), 2)
        self.assertNotEqual(self.calls[0][0], self.calls[1][0])
        self.assertEqual([c[1:] for c in self.calls], [(root / 'before', 'commit'), (root / 'after', 'worktree')])
        self.assertTrue(all(c.kwargs['private'] for c in self.build.call_args_list))
        self.assertEqual(self.build.call_args_list[0].kwargs['baseline'].commit, self.baseline)
        self.assertNotIn('baseline', self.build.call_args_list[1].kwargs)
        self.assertEqual(report['before']['source']['commit'], self.baseline)
        self.assertTrue(report['after']['source']['dirty'])
        self.assertNotEqual(report['before']['source']['tree'], report['after']['source']['tree'])
        self.assertEqual(report['frame'], '01-folder.png')
        self.assertEqual((root / 'before.png').read_bytes(), PNG + b'commitfolder')
        self.assertEqual((root / 'after.png').read_bytes(), PNG + b'worktreefolder')
        for side in compare.SIDES:
            for key in 'settings', 'plan', 'results', 'receipt', 'original', 'picture':
                self.assertTrue((root / report[side][key]).is_file())
            self.assertEqual((root / side).stat().st_mode & 0o777, 0o700)

    def test_second_comparison_reuses_only_before_and_runs_both_desktops(self):
        started = []
        original = lab.run

        def build(source, package, **kwargs):
            def transfer(command, consume, **options):
                if 'sh' in command:
                    started.append(source.identity['kind'])
                raw = fixture(build_recipe(lab, source, package, IMAGE)['build']).getvalue()
                return build_reply(command, consume, raw)

            def send(*args, **options):
                if args[0] == 'git':
                    return original(*args, **options)
                self.assertEqual(args[0], 'kubectl')

            with patch.object(lab, 'build_image', return_value=IMAGE), patch.object(lab, 'start'), \
                    patch.object(lab, 'pod', return_value='test'), patch.object(lab, 'follow', return_value=True), \
                    patch.object(lab, 'run', send), patch.object(lab, 'private_transfer', transfer), patch.object(lab, 'remove'):
                return self.real_build(source, package, **kwargs)

        self.build.side_effect = build
        self.read_archive = True
        _, first = self.compare(0)
        _, second = self.compare(0)
        self.assertEqual(started, ['commit', 'worktree', 'worktree'])
        self.assertEqual([c[2] for c in self.calls], ['commit', 'worktree'] * 2)
        self.assertTrue(first['before']['stored'])
        self.assertEqual(second['before']['cache'], 'hit')
        self.assertEqual(first['before']['origin'], second['before']['origin'])
        self.assertNotIn('cache', second['after'])
        for side in compare.SIDES:
            self.assertGreaterEqual(second[side]['packageSeconds'], 0)
            self.assertEqual(second[side]['recipeSeconds'], 1)

    def test_an_unverified_install_cannot_store_a_baseline(self):
        def mismatch(source, package, **kwargs):
            if 'baseline' in kwargs:
                build = dict(gitCommit=source.commit, gitTree=source.tree, dirty=False, schemaVersion=1)
                kwargs['baseline'].record['artifact'] = dict(build=build | change)
            return self.base / 'package'

        self.build.side_effect = mismatch
        # A boolean and an integer compare equal in Python but differ in a build receipt.
        for change in (dict(gitCommit='a' * 40), dict(schemaVersion=True)):
            with self.subTest(change=change), patch.object(compare.Baseline, 'store') as store:
                _, report = self.compare(2)
                store.assert_not_called()
                self.assertEqual(report['before']['result'], 'error')
                self.assertEqual(report['before']['problem'], 'Installed build differs from the private baseline.')
                self.assertEqual(report['after']['result'], 'passed')

    def saved_copy(self, reverse=False):
        # #3818 had a cropped 'after' before the check for automatic dismissal.
        prefix = ('before', 'before', 'shown-2', 'folder', 'shown-4', 'after', 'shown-6', 'shown-7')
        failed, passed = prefix + ('after',), prefix + ('shown-8', 'after')
        self.labels['commit'], self.labels['worktree'] = (passed, failed) if reverse else (failed, passed)
        self.baseline_result, self.result = ('passed', 'failed') if reverse else ('failed', 'passed')
        step = hashlib.sha256(json.dumps([['history.saved-copy-strip'], 'left alone, the strip goes away by itself']).encode()).hexdigest()
        missed = [dict(step=step, result='missed', path=None)]
        shown = [dict(step=step, result='shown', path=f'frames/{RECIPE}/08-shown-8.png')]
        self.steps['commit'], self.steps['worktree'] = (shown, missed) if reverse else (missed, shown)

    def test_failure_selects_last_after_on_each_side_in_either_direction(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                self.saved_copy(reverse)
                root, report = self.compare(1)
                names = ['08-after.png', '09-after.png']
                if reverse:
                    names.reverse()
                self.assertEqual(report['frame'], dict(zip(compare.SIDES, names)))
                for side, name in zip(compare.SIDES, names):
                    record = report[side]
                    self.assertEqual(Path(record['original']).name, name)
                    self.assertEqual(record['appearance'], dict(theme='dark', source='ui.viewState'))
                    self.assertEqual((root / record['picture']).read_bytes(), (root / record['original']).read_bytes())
                    self.assertEqual(record['reported'], record['result'])

    def test_pass_continued_after_the_failed_step(self):
        self.saved_copy()
        self.steps['worktree'].append(dict(step='b' * 64, result='shown', path=None))
        _, report = self.compare(1)
        self.assertEqual(report['frame'], dict(before='08-after.png', after='08-shown-8.png'))
        self.steps['worktree'][1]['step'] = self.steps['worktree'][0]['step']
        root, report = self.compare(1)
        self.assertNotIn('frame', report)
        self.assertFalse((root / 'before.png').exists())

    def test_early_failure_without_a_missed_observation_is_not_the_last_step(self):
        self.saved_copy()
        self.steps['commit'] = []
        for mode in ('before-first', 'between-steps', 'no-observations'):
            with self.subTest(mode=mode):
                if mode == 'between-steps':
                    self.steps['commit'] = [dict(step='f' * 64, result='shown', path=None)]
                if mode == 'no-observations':
                    self.steps = {'commit': [], 'worktree': []}
                root, report = self.compare(1)
                self.assertNotIn('frame', report)
                self.assertFalse((root / 'before.png').exists())

    def test_no_final_frame_cannot_pair_a_previous_picture_with_a_later_observation(self):
        self.saved_copy()
        self.steps['worktree'].append(dict(step='b' * 64, result='shown', path=None))
        self.labels['commit'] = self.labels['commit'][:-1]
        root, report = self.compare(1)
        self.assertNotIn('frame', report)
        self.assertFalse((root / 'after.png').exists())

    def test_prefer_both_assertion_pictures_to_later_teardown(self):
        self.saved_copy()
        self.steps['commit'][0]['path'] = f'frames/{RECIPE}/07-shown-7.png'
        _, report = self.compare(1)
        self.assertEqual(report['frame'], dict(before='07-shown-7.png', after='08-shown-8.png'))

    def test_matching_filename_cannot_override_different_assertions(self):
        self.baseline_result = 'failed'
        for name in ('01-folder.png', '02-after.png'):
            with self.subTest(name=name):
                path = f'frames/{RECIPE}/{name}' if name == '01-folder.png' else None
                self.steps['commit'] = [dict(step='a' * 64, result='missed', path=path)]
                self.steps['worktree'] = [dict(step='b' * 64, result='shown', path=path)]
                root, report = self.compare(1, '--frame', name)
                self.assertIn('different audited assertions', report['problem'])
                self.assertNotIn('frame', report)
                for side in compare.SIDES:
                    self.assertFalse((root / (side + '.png')).exists())
                self.steps['worktree'][0]['step'] = 'a' * 64
                _, report = self.compare(1, '--frame', name)
                self.assertEqual(report['frame'], name)

    def test_explicit_frame_does_not_hide_failure(self):
        self.result = 'failed'
        root, report = self.compare(1, '--frame', '01-folder.png')
        self.assertEqual(report['after']['result'], 'failed')
        self.assertEqual((root / 'after.png').read_bytes(), PNG + b'worktreefolder')

    def test_failed_step_does_not_fall_back_to_an_earlier_shared_picture(self):
        self.saved_copy()
        for wrong in ('interaction', 'window', 'mask'):
            def change(out):
                path = out / 'receipt.json'
                receipt = json.loads(path.read_text())
                entry = receipt['interactions'][0]
                if wrong == 'interaction':
                    entry['interaction'] = 'other'
                elif wrong == 'window':
                    entry['frames'][-1]['window'] = 'other'
                else:
                    path = out / 'frame-masks.json'
                    receipt = json.loads(path.read_text())
                    receipt['frames'][entry['frames'][-1]['path']]['visible_pixels'] = False
                write(path, receipt)

            with self.subTest(wrong=wrong):
                self.change = change
                root, report = self.compare(1)
                self.assertNotIn('frame', report)
                self.assertFalse((root / 'before.png').exists())
                self.assertFalse((root / 'after.png').exists())

    def test_missing_or_changed_theme_blocks_both_pictures_even_with_override(self):
        self.saved_copy()
        for wrong in ('missing', 'light', 'unverified', 'changed', 'digest'):
            def change(out):
                path = out / 'receipt.json'
                receipt = json.loads(path.read_text())
                env = receipt['environment']
                proof = env['comparison']
                if wrong == 'missing':
                    del env['comparison']
                elif wrong == 'light':
                    proof['theme'] = 'light'
                elif wrong == 'unverified':
                    proof['frames'].clear()
                elif wrong == 'digest':
                    proof['frames'][3]['sha256'] = '0' * 64
                else:
                    proof['frames'][3]['theme'] = 'light'
                write(path, receipt)

            with self.subTest(wrong=wrong):
                self.change = change
                root, report = self.compare(2, '--frame', '03-folder.png')
                self.assertEqual(report['before']['result'], 'failed')
                self.assertEqual(report['after']['result'], 'error')
                self.assertNotIn('frame', report)
                self.assertFalse((root / 'before.png').exists())
                self.assertFalse((root / 'after.png').exists())

    def test_default_cannot_pair_a_running_window_with_settings_alone(self):
        self.saved_copy()

        def stopped(out):
            path = out / 'receipt.json'
            receipt = json.loads(path.read_text())
            receipt['environment']['comparison']['frames'][-1]['source'] = 'settings'
            write(path, receipt)

        self.change = stopped
        root, report = self.compare(2)
        self.assertTrue(report['integrity_error'])
        self.assertFalse((root / 'before.png').exists())
        self.assertFalse((root / 'after.png').exists())

    def test_no_fallback_to_bookends_or_previous_run(self):
        self.compare(0)
        self.result = 'couldnt-run'
        self.change = lambda out: write(out / 'frame-masks.json', {'frames': {}})
        root, report = self.compare(1)
        self.assertEqual(report['after']['result'], 'couldnt-run')
        self.assertNotIn('frame', report)
        self.assertFalse((root / 'before.png').exists())

    def test_missing_requested_frame_does_not_select_another(self):
        root, report = self.compare(2, '--frame', '03-other.png')
        self.assertNotIn('frame', report)
        self.assertFalse((root / 'after.png').exists())

    def test_refuse_changed_or_unsafe_evidence(self):
        def link(out):
            path = out / 'frames' / RECIPE / '01-folder.png'
            path.symlink_to(path.rename(out / 'outside'))

        for change in (link, lambda out: (out / 'frames' / RECIPE / '01-folder.png').write_bytes(PNG + b'changed'),
                       lambda out: write(out / 'terminal.json', False),
                       lambda out: write(out.parents[1] / 'run.json', {}),
                       lambda out: write(out.parents[2] / 'extra/run.json', {})):
            with self.subTest(change=change):
                self.change = change
                root, report = self.compare(2)
                self.assertEqual(report['after']['result'], 'error')
                self.assertNotIn('frame', report)
                self.assertFalse((root / 'before.png').exists())

    def test_receipt_must_confirm_a_pass(self):
        for name, key, value in [('terminal.json', 'exit_code', 1), ('receipt.json', 'interactions', []),
                                 ('receipt.json', 'functional', 'blocked')]:
            def change(out):
                target = out / name
                data = json.loads(target.read_text())
                if key == 'functional':
                    data['interactions'][0][key] = value
                else:
                    data[key] = value
                write(target, data)

            with self.subTest(key=key):
                self.change = change
                root, report = self.compare(2)
                self.assertEqual(report['after']['result'], 'error')
                self.assertNotIn('receipt', report['after'])
                self.assertFalse((root / 'after.png').exists())

    def test_rpm_asset(self):
        self.desktop_id = 'gnome'
        _, report = self.compare(0)
        self.assertEqual(report['package'], 'fedora45')

    def test_integrity_errors_take_priority_over_a_failed_check(self):
        self.result = 'failed'
        self.change = lambda out: (out / 'frames' / RECIPE / '02-after.png').write_bytes(PNG + b'changed')
        _, report = self.compare(2)
        self.assertEqual(report['after']['reported'], 'failed')
        self.assertEqual(report['after']['result'], 'error')

    def test_failed_build_keeps_other_result(self):
        self.build.side_effect = [lab.Failed('build failed'), self.base / 'package']
        root, report = self.compare(2)
        self.assertEqual(report['before']['result'], 'error')
        self.assertEqual(report['before']['problem'], 'build failed')
        self.assertEqual(report['after']['result'], 'passed')
        self.assertNotIn('--frame', report['problem'])
        self.assertFalse((root / 'after.png').exists())

    def test_changed_harness_stops_second_build(self):
        def move(*args, **kwargs):
            (self.harness / 'changed').touch()
            self.commit(self.harness)
            return self.base / 'package'

        self.build.side_effect = move
        root, report = self.compare(2)
        self.assertEqual(report['after']['result'], 'error')
        self.assertFalse((root / 'after.png').exists())
        self.build.assert_called_once()

    def test_refuse_nonlocal_or_dirty_harness_before_build(self):
        with self.assertRaises(lab.Failed):
            self.compare(0, '--recipe', 'unknown')
        (self.harness / 'new').touch()
        with self.assertRaises(lab.Failed):
            self.compare(0)
        self.build.assert_not_called()

    def test_refuse_globs_lists_and_paths(self):
        for option, value in (('--recipe', 'auto'), ('--recipe', 'a,b'), ('--recipe', 'a.*'),
                              ('--frame', '../01-folder.png'), ('--frame', '*.png')):
            with self.assertRaises(SystemExit):
                self.compare(0, option, value)
        self.build.assert_not_called()
