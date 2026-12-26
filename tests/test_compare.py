"""Offline comparison contracts. Run from lab with python3 -B -m unittest discover -s tests."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import call, patch

import compare
from charts.desktop import comparison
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
        self.real_checks = lab.checks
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

    def desktop(self, harness, desktop, version, recipe, package, node, minutes, red, *, archive=None, identity,
                gpu=None, comparison=None, session=None):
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
        if comparison:
            self.assertIsNone(archive)
            observed = comparison['build']
            proof = dict(catalogBuild=comparison['catalogBuild'], releaseBuildsSha256='a'*64,
                         catalogManifestSha256='b'*64, sumsSha256='c'*64)
            for path in (folder / 'source.json', run / 'run.json'):
                doc = compare.read(path)
                doc.update(publishedNightly=comparison)
                if path.name == 'run.json':
                    doc.update(sha256=comparison['packageSha256'], publishedProof=proof,
                               mode='container', host='container')
                write(path, doc)
            self.published_change(run)
        elif self.read_archive:
            with tarfile.open(archive, 'r:') as bundle:
                observed = json.load(bundle.extractfile('putgd/build-info.json'))
            if session is not None:
                path = run / 'run.json'
                write(path, dict(compare.read(path), sha256=hashlib.sha256(b'private fixture').hexdigest(),
                                 host='container', mode='container'))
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

    def fake_builds(self):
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
        return started

    def test_second_comparison_reuses_only_before_and_runs_both_desktops(self):
        started = self.fake_builds()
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
        _, cold = self.compare(0, '--cold')
        self.assertEqual(started[-2:], ['commit', 'worktree'])
        self.assertEqual(cold['before']['cache'], 'cold')
        self.assertNotIn('stored', cold['before'])
        self.assertIn('artifact', cold['before'])

    def nightly(self, count=1):
        source = lab.Source(self.base, self.app, self.baseline)
        dev = compare.git_build(lab, source, count)
        version = dev['baseVersion'] + '-nightly'
        lab.git('tag', 'v' + version, self.baseline, cwd=self.app)
        self.published_change = lambda run: None
        return ['--published-nightly', version, '--package-sha256', 'e' * 64]

    def test_opt_in_uses_nearest_published_tag_without_disguising_it_as_the_tip(self):
        flags = self.nightly()
        tip = self.commit(self.app)
        lab.git('update-ref', 'refs/remotes/origin/nightly', tip, cwd=self.app)
        _, report = self.compare(0, *flags)
        self.assertEqual((report['baseline'], report['nightlyTip'], report['firstParentBehind']),
                         (self.baseline, tip, 1))
        self.assertEqual((report['branchBase'], report['branchBaseFirstParentBehind']), (tip, 1))
        self.assertEqual(report['before']['artifact']['packageSha256'], flags[-1])
        self.assertEqual(report['before']['publishedProof']['catalogManifestSha256'], 'b' * 64)
        self.assertEqual(report['before']['packageSeconds'], 0)
        self.build.assert_called_once()
        self.assertEqual(self.build.call_args.args[0].identity['kind'], 'worktree')
        _, ordinary = self.compare(0)
        self.assertEqual(ordinary['baseline'], tip)
        self.assertNotIn('publishedTag', ordinary)
        self.assertNotIn('branchBase', ordinary)
        lab.git('tag', 'v26.1226.9000-nightly', tip, cwd=self.app)
        with self.assertRaisesRegex(lab.Failed, 'nearest'):
            self.compare(0, *flags)

    def node(self, name, *parents):
        links = [arg for parent in parents for arg in ('-p', parent)]
        return lab.git('commit-tree', 'HEAD^{tree}', *links, '-m', name, cwd=self.app)

    def test_distance_uses_snapshot_head_even_if_checkout_moves_before_and_after_build(self):
        flags = self.nightly()
        fork = self.node('fork', self.baseline)
        tip = self.node('tip', fork)
        branch = self.node('fix', fork)
        lab.git('update-ref', 'refs/remotes/origin/nightly', tip, cwd=self.app)
        self.published_change = lambda run: lab.git('update-ref', 'HEAD', branch, cwd=self.app)
        self.change = lambda out: lab.git('update-ref', 'HEAD', tip, cwd=self.app)
        _, report = self.compare(0, *flags)
        self.assertEqual(report['after']['source']['head'], branch)
        self.assertEqual((report['nightlyTip'], report['firstParentBehind']), (tip, 2))
        self.assertEqual((report['branchBase'], report['branchBaseFirstParentBehind']), (fork, 1))
        self.assertIn(f'v{flags[1]}, 1 first-parent commit behind branch base {fork}', sys.stdout.getvalue())

    def test_matching_receipts_cannot_substitute_a_different_snapshot_head(self):
        flags = self.nightly()
        other = self.node('other', self.baseline)

        def change(out):
            run = out.parent.parent
            for path in (run.parent.parent / 'source.json', run / 'run.json'):
                data = compare.read(path)
                data['privateSource']['head'] = other
                write(path, data)

        self.change = change
        _, report = self.compare(2, *flags)
        self.assertIn('snapshot mismatch', report['after']['problem'])
        self.assertEqual(report['branchBase'], self.baseline)
        self.assertEqual(report['branchBaseFirstParentBehind'], 0)

    def test_branch_build_failure_still_reports_the_selected_fork(self):
        flags = self.nightly()
        fork = self.node('fork', self.baseline)
        lab.git('update-ref', 'HEAD', fork, cwd=self.app)
        lab.git('update-ref', 'refs/remotes/origin/nightly', self.node('tip', fork), cwd=self.app)
        self.build.side_effect = lab.Failed('transfer failed')
        _, report = self.compare(2, *flags)
        self.assertIn('transfer failed', report['after']['problem'])
        self.assertEqual((report['branchBase'], report['branchBaseFirstParentBehind']), (fork, 1))

    def test_nightly_newer_than_fork_is_ahead(self):
        fork = self.baseline
        self.baseline = self.node('published', fork)
        lab.git('update-ref', 'refs/remotes/origin/nightly', self.baseline, cwd=self.app)
        _, report = self.compare(0, *self.nightly(2))
        self.assertEqual(report['branchBase'], fork)
        self.assertIsNone(report['branchBaseFirstParentBehind'])
        self.assertEqual(report['branchBaseFirstParentAhead'], 1)
        self.assertIn(f'ahead of branch base {fork}', sys.stdout.getvalue())

    def test_no_invented_distance_for_side_history_multiple_bases_or_shallow_tip(self):
        flags = self.nightly()
        left, right = self.node('left', self.baseline), self.node('right', self.baseline)
        tip = self.node('merge', left, right)
        lab.git('update-ref', 'refs/remotes/origin/nightly', tip, cwd=self.app)
        for head, problem in [(right, 'outside'), (self.node('other merge', right, left), 'multiple'),
                              (left, 'incomplete')]:
            with self.subTest(problem=problem):
                lab.git('update-ref', 'HEAD', head, cwd=self.app)
                if problem == 'incomplete':
                    (self.app / '.git/shallow').write_text(right + '\n')
                _, report = self.compare(0, *flags)
                self.assertIsNone(report['branchBaseFirstParentBehind'])
                self.assertIn(problem, report['branchBaseProblem'])

    def test_nightly_mismatch_never_falls_back_or_runs_branch(self):
        flags = self.nightly()
        for field, bad in [('sha256', 'a' * 64), ('publishedProof', {}), ('publishedNightly', {}),
                           ('host', 'guest'), ('privateSource', {}), ('asset', 'other.deb')]:
            def change(run):
                path = run / 'run.json'
                write(path, dict(compare.read(path), **{field: bad}))
            self.published_change = change
            with self.subTest(field=field):
                root, report = self.compare(2, *flags)
                self.assertEqual(report['before']['result'], 'error')
                self.assertNotIn('after', report)
                self.assertFalse((root / 'before.png').exists())
        self.build.assert_not_called()

    def fake_compiler(self, *, collect_stage=None):
        lab.git('symbolic-ref', 'HEAD', 'refs/heads/fix', cwd=self.app)
        lab.git('update-ref', 'refs/heads/fix', self.baseline, cwd=self.app)
        self.read_archive = True
        compiler = compare.Compiler()
        self.enterContext(patch.object(compiler.jobs, 'start'))
        self.enterContext(patch.object(compiler.jobs, 'remove'))
        image = self.enterContext(patch.object(lab, 'build_image', return_value=IMAGE))
        container = self.enterContext(patch.object(lab, 'session_container', return_value=('pod', 'uid')))
        real_build = lab.session_build

        def build(source, package, builder, stage, pod, work, *, record):
            if stage == collect_stage:
                return real_build(source, package, builder, stage, pod, work, record=record)
            expected = build_recipe(lab, source, package, builder)['build']
            record['artifact'] = dict(build=expected, packageSha256=hashlib.sha256(b'private fixture').hexdigest())
            archive = work / 'private.tar'
            archive.write_bytes(fixture(expected).getvalue())
            return archive

        built = self.enterContext(patch.object(lab, 'session_build', side_effect=build))
        return compiler, image, container, built

    def test_compiler_keeps_only_authorized_edit_in_same_pod_and_rechecks_every_desktop(self):
        flags = self.nightly()
        args = compare.options(['--source', str(self.app), '--desktop', 'kubuntu', '--recipe', RECIPE,
                                *flags, '--trusted-compiler', '--edit'])
        compiler, image, container, built = self.fake_compiler()

        def check(expected):
            root = Path(tempfile.mkdtemp(dir=self.base))
            self.assertEqual(compare.compare(args, root, compiler), expected)
            return compare.read(root / 'manifest.json')['after']

        first = check(0)
        self.assertEqual(first['compiler']['stage'], 'seed')
        self.assertEqual(first['compiler']['podUid'], 'uid')
        (self.app / 'new').write_text('reviewed edit')
        compiler.authorize_edit(args)
        (self.app / 'new').write_text('unreviewed change')
        self.assertEqual(check(2)['result'], 'error')
        (self.app / 'new').write_text('reviewed edit')
        image.return_value = IMAGE.replace('d'*64, 'e'*64)
        self.assertEqual(check(2)['result'], 'error')
        built.assert_called_once()
        image.return_value = IMAGE
        second = check(0)
        self.assertNotEqual(first['source']['tree'], second['source']['tree'])
        self.assertEqual(second['compiler']['stage'], 'build')
        compiler.jobs.start.assert_called_once()
        self.assertTrue(compiler.jobs.start.call_args.args[2]['compilerSession'])
        self.assertTrue(compiler.jobs.start.call_args.args[2]['private'])
        container.assert_called_with(compiler.name, 'build', ('pod', 'uid'))
        compiler.jobs.remove.assert_called_once_with(compiler.name)
        self.assertEqual([c[2] for c in self.calls], ['commit', 'worktree', 'commit', 'commit', 'commit', 'worktree'])
        self.build.assert_not_called()

    def trusted_main(self, compiler, *extra):
        self.enterContext(patch.object(compare, 'Compiler', return_value=compiler))
        self.enterContext(patch.object(sys, 'argv', ['compare.py', '--source', str(self.app), '--desktop', 'kubuntu',
                                                    '--recipe', RECIPE, '--trusted-compiler', '--edit', *extra]))
        self.enterContext(patch.object(compare.os, 'umask'))
        self.enterContext(patch.object(lab, 'jobs', set()))
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        self.previous_alarm = signal.getsignal(signal.SIGALRM)
        self.alarm = self.enterContext(patch.object(signal, 'alarm'))
        self.decision = self.enterContext(patch.object(lab, 'session_decision', return_value='rebuild'))

    def test_interrupt_during_published_create_cleans_both_objects(self):
        self.check_published_create(signal.SIGINT)

    def test_expiry_during_published_create_preserves_foreign_job(self):
        self.check_published_create(signal.SIGALRM, foreign='job')

    def test_partial_published_create_preserves_foreign_configmap(self):
        self.check_published_create(None, foreign='configmap')

    def check_published_create(self, stop, *, foreign=None):
        compiler = compare.Compiler()
        flags = self.nightly()
        self.trusted_main(compiler, *flags)
        self.enterContext(patch.object(lab, 'checks', self.real_checks))
        self.enterContext(patch.object(lab, 'start', side_effect=AssertionError('untracked create')))
        generic = self.enterContext(patch.object(lab, 'remove'))
        branch = self.enterContext(patch.object(compiler, 'check'))
        render = self.enterContext(patch.object(lab, 'render', return_value=b'manifest'))
        original = lab.run
        objects, inspected, deleted = {}, [], []

        def run(*args, **options):
            if args[0] != 'kubectl':
                return original(*args, **options)
            verb, resource = args[len(lab.KUBECTL):][:2]
            if verb == 'create':
                name, chart, values = render.call_args.args
                self.assertEqual(chart, 'desktop')
                self.assertTrue(values['private'])
                settings = values['settings']
                self.assertEqual(settings['privateSource']['commit'], self.baseline)
                self.assertEqual(settings['publishedNightly']['packageSha256'], flags[-1])
                self.assertEqual(values['sessionOwner'], compiler.jobs.owner)
                for kind in ('job', 'configmap'):
                    objects[f'{kind}/{name}'] = b'foreign' if kind == foreign else values['sessionOwner'].encode()
                self.assertEqual(compiler.jobs.pending, set(objects))
                if stop is not None:
                    signal.getsignal(stop)(stop, None)
                raise lab.Failed('already exists')
            if verb == 'get':
                self.assertIn('lab.put.gd/session', args[-1])
                inspected.append(resource)
                return objects[resource]
            self.assertEqual(verb, 'delete')
            deleted.append(resource)
            del objects[resource]

        with patch.object(lab, 'run', run):
            if stop == signal.SIGINT:
                with self.assertRaises(SystemExit) as interrupted:
                    compare.main()
                self.assertEqual(interrupted.exception.code, 130)
            elif stop == signal.SIGALRM:
                with self.assertRaisesRegex(compare.SessionExpired, 'expired'):
                    compare.main()
            else:
                self.assertEqual(compare.main(), 2)
        render.assert_called_once()
        name = render.call_args.args[0]
        self.assertCountEqual(inspected, [f'job/{name}', f'configmap/{name}'])
        self.assertCountEqual(deleted, [f'{kind}/{name}' for kind in ('job', 'configmap') if kind != foreign])
        self.assertEqual(objects, {f'{foreign}/{name}': b'foreign'} if foreign else {})
        self.assertFalse(compiler.jobs.pending)
        self.assertFalse(any(c.args for c in generic.call_args_list))
        root, = self.base.glob('compare-*')
        self.assertNotIn('after', compare.read(root / 'manifest.json'))
        branch.assert_not_called()
        self.build.assert_not_called()
        self.decision.assert_not_called()

    def test_failed_private_build_stops_session_before_branch(self):
        self.check_failed_baseline('build')

    def test_failed_private_desktop_stops_session_before_branch(self):
        self.check_failed_baseline('desktop')

    def check_failed_baseline(self, chart):
        compiler = compare.Compiler()
        self.trusted_main(compiler)
        branch = self.enterContext(patch.object(compiler, 'check'))
        self.enterContext(patch.object(lab, 'render', return_value=b'manifest'))
        original = lab.run
        deleted = []

        def run(*args, **options):
            if args[0] != 'kubectl':
                return original(*args, **options)
            verb, resource = args[len(lab.KUBECTL):][:2]
            if verb == 'create':
                return b''
            if verb == 'get':
                return compiler.jobs.owner.encode()
            self.assertEqual(verb, 'delete')
            deleted.append(resource)

        def interrupted(*args, session, **kwargs):
            self.assertIs(session, compiler.jobs)
            session.start('baseline', chart, {})
            raise lab.Failed('baseline transfer stopped')

        with patch.object(lab, 'run', run), patch.object(lab, 'private_checks', interrupted):
            self.assertEqual(compare.main(), 2)
        root, = self.base.glob('compare-*')
        report = compare.read(root / 'manifest.json')
        self.assertEqual(report['before']['problem'], 'baseline transfer stopped')
        self.assertNotIn('after', report)
        branch.assert_not_called()
        self.decision.assert_not_called()
        self.assertCountEqual(deleted, ['job/baseline', 'configmap/baseline'])
        self.assertFalse(compiler.jobs.pending)

    def test_edit_reuses_private_baseline_outside_both_comparisons(self):
        started = self.fake_builds()
        compiler, _, _, built = self.fake_compiler()
        self.trusted_main(compiler)
        self.assertEqual(compare.main(), 0)
        root, = self.base.glob('compare-*')
        first = compare.read(root / 'manifest.json')['before']
        second = compare.read(root / 'edit/manifest.json')['before']
        self.assertTrue(first['stored'])
        self.assertEqual(second['cache'], 'hit')
        self.assertEqual(first['origin'], second['origin'])
        self.assertTrue((self.base / 'private-baselines/ubuntu26.04.bundle').is_file())
        self.assertFalse((root / 'private-baselines').exists())
        self.assertEqual(started, ['commit'])
        self.assertEqual([c.args[3] for c in built.call_args_list], ['seed', 'build'])
        self.assertEqual([c[2] for c in self.calls], ['commit', 'worktree'] * 2)
        self.assertIs(signal.getsignal(signal.SIGALRM), self.previous_alarm)

    def test_expiry_collecting_seed_metadata_stops_before_edit(self):
        self.check_archive_expiry('seed')

    def test_expiry_collecting_edit_chunk_stops_before_desktop(self):
        self.check_archive_expiry('build')

    def check_archive_expiry(self, stage):
        compiler, _, _, _ = self.fake_compiler(collect_stage=stage)
        self.trusted_main(compiler, *self.nightly())
        original = subprocess.run
        submissions = []

        def submit(command, **options):
            if command[0] != 'kubectl':
                return original(command, **options)
            self.assertIn('/lab/build.sh', command)  # no collection acknowledgement
            submissions.append(command[command.index('-c') + 1])
            return subprocess.CompletedProcess(command, 0)

        def transfer(command, consume, **options):
            self.assertEqual(command[command.index('-c') + 1], stage)
            if stage == 'build' and 'sh' in command:
                return build_reply(command, consume, b'fixture')
            self.assertIn('sh' if stage == 'seed' else 'dd', command)
            signal.getsignal(signal.SIGALRM)(signal.SIGALRM, None)

        with patch.object(subprocess, 'run', submit), patch.object(lab, 'private_transfer', transfer), \
                self.assertRaisesRegex(compare.SessionExpired, 'expired'):
            compare.main()
        self.assertEqual(submissions, [stage])
        expected = ['commit'] if stage == 'seed' else ['commit', 'worktree', 'commit']
        self.assertEqual([c[2] for c in self.calls], expected)
        self.assertEqual(self.decision.call_count, int(stage == 'build'))
        compiler.jobs.remove.assert_called_once_with()

    def test_expiry_in_baseline_helper_aborts_before_compiler_and_cleans_session(self):
        self.check_expiry(masked=False)

    def test_cache_cleanup_error_cannot_trigger_a_build_after_expiry(self):
        self.check_expiry(masked=True)

    def check_expiry(self, *, masked):
        compiler = compare.Compiler()
        self.trusted_main(compiler)
        check = self.enterContext(patch.object(compiler, 'check'))
        self.enterContext(patch.object(lab, 'build_image', return_value=IMAGE))
        self.enterContext(patch.object(lab, 'start', side_effect=AssertionError('unexpected build')))
        self.enterContext(patch.object(lab.SessionJobs, 'start', side_effect=AssertionError('unexpected session build')))
        compiler.jobs.pending.update(('job/seed', 'configmap/seed'))
        deleted = []
        original = lab.run

        def run(*args, **options):
            if args[0] != 'kubectl':
                return original(*args, **options)
            verb, resource = args[len(lab.KUBECTL):][:2]
            if verb == 'get':
                return compiler.jobs.owner.encode()
            self.assertEqual(verb, 'delete')
            deleted.append(resource)

        def expire(*args):
            self.assertIs(threading.current_thread(), threading.main_thread())
            try:
                signal.getsignal(signal.SIGALRM)(signal.SIGALRM, None)
            finally:
                if masked:
                    raise OSError('cache cleanup failed')

        # Baseline.restore treats lab.Failed and malformed inputs as cache misses.
        # An expired session must never turn into permission to build on a miss.
        self.build.side_effect = self.real_build
        slot = self.base / 'private-baselines/ubuntu26.04.bundle'
        slot.parent.mkdir(mode=0o700)
        slot.touch(mode=0o600)
        with patch.object(lab, 'run', run), patch('baseline.open_slot', side_effect=expire), \
                self.assertRaisesRegex(compare.SessionExpired, 'expired'):
            compare.main()
        root, = self.base.glob('compare-*')
        report = compare.read(root / 'manifest.json')
        self.assertEqual(report['before'].get('cache'), 'miss-invalid' if masked else None)
        self.assertEqual(report['before']['result'], 'error')
        self.assertIn('expired', report['before']['problem'])
        self.assertNotIn('after', report)
        self.assertCountEqual(deleted, ['job/seed', 'configmap/seed'])
        self.assertFalse(compiler.jobs.pending)
        self.assertEqual(self.alarm.call_args_list, [call(4500), call(0)])
        self.assertIs(signal.getsignal(signal.SIGALRM), self.previous_alarm)
        check.assert_not_called()
        self.decision.assert_not_called()
        self.assertFalse(self.calls)

    def test_cleanup_reports_failure_without_replacing_interrupt(self):
        compiler = compare.Compiler()
        self.trusted_main(compiler)
        with patch.object(compiler.jobs, 'remove', side_effect=lab.Failed('cleanup failed')), \
                patch.object(compare, 'compare', side_effect=[SystemExit(130), 2]):
            with self.assertRaises(SystemExit) as interrupted:
                compare.main()
            self.assertEqual(interrupted.exception.code, 130)
            self.assertIn('cleanup failed', sys.stderr.getvalue())
            self.assertIs(signal.getsignal(signal.SIGALRM), self.previous_alarm)
            with self.assertRaisesRegex(lab.Failed, 'cleanup failed'):
                compare.main()
            self.assertIs(signal.getsignal(signal.SIGALRM), self.previous_alarm)

    def test_guard_options(self):
        flags = self.nightly()
        for extra in [flags[:2], flags[2:], flags + ['--cold'], ['--edit'], ['--cold', '--trusted-compiler'],
                      flags[:3] + ['X' * 64], flags[:1] + ['latest'] + flags[2:]]:
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                self.compare(0, *extra)
        self.build.assert_not_called()

    def test_mounted_asset_and_installed_release_must_match_same_catalog_source(self):
        for target, fmt, arch in [('ubuntu26.04', 'DEB', 'amd64'), ('fedora45', 'RPM', 'x86_64')]:
            with self.subTest(target=target):
                self.check_release(target, fmt, arch)

    def check_release(self, target, fmt, arch):
        mount = self.base / target
        mount.mkdir()
        package = mount / f'putgd-26.1225.123-nightly-{target}-x86_64.{fmt.lower()}'
        package.write_bytes(b'fixture')
        checksum = comparison.digest(package)
        build = dict(gitCommit='a'*40, gitTree='b'*40, version='26.1225.123-nightly',
                     packageVersion='26.1225.123~nightly', dirty=False)
        dev = dict(build, version='26.1225.123-dev+gaaaaaaaaaaaa')
        pin = dict(packageSha256=checksum, file=package.name, format=fmt, package=target,
                   build=build, catalogBuild=dev, catalogScope=compare.SCOPE)
        comparison.verify_mount(pin, mount)
        with self.assertRaises(ValueError):
            comparison.verify_mount(dict(pin, packageSha256='c'*64), mount)
        (mount / 'SHA256SUMS').write_text('fixture')
        with self.assertRaises(ValueError):
            comparison.verify_mount(pin, mount)
        installed = self.base / 'installed'
        write(installed, build)
        native = dict(name='putgd', format=fmt, architecture=arch, size=7, sha256=checksum,
                      version=build['packageVersion'])
        if fmt == 'RPM':
            native['release'] = '1.fc45'
        receipt = dict(manifest=build, package=native)
        release = dict(gitCommit='a'*40, gitTree='b'*40, tag='v' + build['version'], version=build['version'],
                       packageVersion=build['packageVersion'], channel='nightly', prerelease=True)
        write(mount / 'release-builds.json', dict(release=release, receipts={pin['package']: receipt}))
        catalog = self.base / 'catalog'
        doc = dict(kind='synthetic-ui-catalog', scope=compare.SCOPE, platform='offscreen', build=dev,
                   images=['ui.png'], captures=[dict(file='ui.png')], sourceReads=0, skippedCaptures=[])
        write(catalog / 'manifest.json', doc)
        (catalog / 'ui.png').write_bytes(PNG)
        comparison.verify_release(pin, package, installed, catalog)
        for change in (dict(version=build['version']), dict(sha256='c'*64)):
            bad = dict(receipt, package=dict(native, **change))
            write(mount / 'release-builds.json', dict(release=release, receipts={target: bad}))
            with self.assertRaises(ValueError):
                comparison.verify_release(pin, package, installed, catalog)
        write(mount / 'release-builds.json', dict(release=release, receipts={target: receipt}))
        for changes in (dict(build=dict(dev, dirty=0)), dict(build=dict(dev, gitTree='f'*40)),
                        dict(images=['../installed']), dict(skippedCaptures=['ui'])):
            write(catalog / 'manifest.json', dict(doc, **changes))
            with self.assertRaises(ValueError):
                comparison.verify_release(pin, package, installed, catalog)
        write(catalog / 'manifest.json', doc)
        write(installed, dev)
        with self.assertRaises(ValueError):
            comparison.verify_release(pin, package, installed, catalog)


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
