"""Offline comparison contracts. Run from lab with python3 -B -m unittest discover -s tests."""
import contextlib
import gzip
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
        self.transfers = []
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
                gpu=None, comparison=None, session=None, compress=False):
        self.transfers.append(compress)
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
        self.assertEqual(self.transfers, [False, False])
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

    def test_compression_only_for_requested_private_transfers(self):
        _, report = self.compare(0, '--compress')
        self.assertEqual(report['privateTransfer'], 'gzip-1')
        self.assertEqual(self.transfers, [True, True])
        self.assertEqual([c.kwargs['compress'] for c in self.build.call_args_list], [True, True])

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

        def build(source, package, builder, stage, pod, work, *, record, compress):
            if stage == collect_stage:
                return real_build(source, package, builder, stage, pod, work, record=record, compress=compress)
            expected = build_recipe(lab, source, package, builder)['build']
            record['artifact'] = dict(build=expected, packageSha256=hashlib.sha256(b'private fixture').hexdigest())
            archive = work / 'private.tar'
            archive.write_bytes(fixture(expected).getvalue())
            return archive

        built = self.enterContext(patch.object(lab, 'session_build', side_effect=build))
        return compiler, image, container, built

    def test_trusted_build_waits_for_the_identity_observed_by_the_published_driver(self):
        flags = self.nightly()
        compiler, image, container, built = self.fake_compiler()

        def desktop(*args, **kwargs):
            rows = self.desktop(*args, **kwargs)
            if kwargs.get('comparison'):
                # Everything through publishedProof matches. The driver saw another build.
                out = Path(rows[0]['folder']) / 'runs/only/recipes' / RECIPE
                receipt = compare.read(out / 'receipt.json')
                receipt['environment']['observed_build']['gitCommit'] = '0' * 40
                write(out / 'receipt.json', receipt)
                terminal = compare.read(out / 'terminal.json')
                terminal['files']['receipt.json'] = hashlib.sha256((out / 'receipt.json').read_bytes()).hexdigest()
                write(out / 'terminal.json', terminal)
            return rows

        with patch.object(lab, 'checks', desktop), patch.object(lab.Source, 'snapshot') as snapshot:
            for result in ('passed', 'failed'):
                for extra in ([], ['--compiler-seed', 'a' * 64]):
                    with self.subTest(result=result, seed=bool(extra)):
                        self.baseline_result = result
                        args = compare.options(['--source', str(self.app), '--desktop', 'kubuntu',
                                                '--recipe', RECIPE, '--trusted-compiler', *flags, *extra])
                        root = Path(tempfile.mkdtemp(dir=self.base))
                        self.assertEqual(compare.compare(args, root, compiler), 2)
                        report = compare.read(root / 'manifest.json')
                        self.assertEqual(report['before']['reported'], result)
                        self.assertEqual(report['before']['result'], 'error')
                        self.assertIn('Installed build differs', report['before']['problem'])
                        self.assertNotIn('after', report)
                        self.assertFalse((root / 'after').exists())
                        self.assertFalse((root / 'before.png').exists())
        for operation in (snapshot, image, compiler.jobs.start, container, built, self.build):
            operation.assert_not_called()

    def test_verified_failure_allows_seed_but_an_unverified_repeat_blocks_the_edit(self):
        flags = self.nightly()
        compiler, _, container, built = self.fake_compiler()
        self.trusted_main(compiler, *flags, '--compiler-seed', 'a' * 64, '--frame', '01-folder.png')
        self.baseline_result = 'failed'

        def decide():
            (self.app / 'new').write_text('authorized edit')

            def corrupt(run):
                plan = run / 'run.json'
                write(plan, dict(compare.read(plan), publishedProof={}))

            self.published_change = corrupt
            return 'rebuild'

        self.decision.side_effect = decide
        self.assertEqual(compare.main(), 2)
        root, = self.base.glob('compare-*')
        first = compare.read(root / 'manifest.json')
        self.assertEqual([first[side]['result'] for side in compare.SIDES], ['failed', 'passed'])
        self.assertEqual(first['frame'], '01-folder.png')
        self.assertEqual(first['after']['compiler']['stage'], 'seed')
        second = compare.read(root / 'edit/manifest.json')
        self.assertEqual(second['before']['result'], 'error')
        self.assertNotIn('after', second)
        self.assertEqual([c[2] for c in self.calls], ['commit', 'worktree', 'commit'])
        container.assert_called_once()
        built.assert_called_once()
        compiler.jobs.remove.assert_called_once_with()
        self.build.assert_not_called()

    def test_overlap_requires_explicit_placement_seed_trust_and_published_inputs(self):
        args = ['--source', str(self.app), '--desktop', 'kubuntu', '--recipe', RECIPE, '--overlap-build']
        groups = [self.nightly(), ['--trusted-compiler'], ['--compiler-seed', 'a' * 64], ['--node', 'lab71']]
        valid = args + sum(groups, [])
        self.assertTrue(compare.options(valid).overlap_build)
        for bad in [args + sum([g for g in groups if g != omit], []) for omit in groups] + [
                valid + ['--node', 'lab66'], valid + ['--node', 'lab74'], valid + ['--cold']]:
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                compare.options(bad)

    def overlap(self, *, code=0, corrupt=False):
        compiler, self.image, self.container, self.sequential = self.fake_compiler()
        self.trusted_main(compiler, *self.nightly(), '--compiler-seed', 'a' * 64, '--node', 'lab71',
                          '--overlap-build', '--frame', '01-folder.png')
        self.decision.return_value = 'stop'
        self.events = []
        self.spawn = self.enterContext(patch.object(compare, 'Popen'))
        process = self.spawn.return_value
        process.poll.return_value = None

        def wait(timeout=None):
            if process.kill.called:
                return -signal.SIGKILL
            process.poll.return_value = code
            return code

        process.wait.side_effect = wait
        real_run = lab.run

        def run(*command, **options):
            if command[0] != 'kubectl':
                return real_run(*command, **options)
            self.assertEqual(command[-3:], ('--', 'touch', '/work/collected'))
            self.events.append('ack')

        def spawn(command, *, stdin, stdout, stderr, start_new_session):
            self.assertTrue(start_new_session)
            self.assertEqual(stderr, subprocess.STDOUT)
            self.assertEqual(stdin.read(4), b'PACK')
            stage = command[command.index('-c') + 1]
            self.events.append(stage)
            self.assertEqual(lab.LOGS.name, 'compiler')
            report = compare.read(lab.LOGS.parent / 'manifest.json')
            self.assertEqual(report['overlapBuild']['status'], 'launching')
            self.assertNotIn('after', report)
            snapshot = report['overlapBuild']['snapshot']
            self.assertIn('COMMIT=' + snapshot['commit'], command)
            self.assertIn('SOURCE_TREE=' + snapshot['tree'], command)
            with tempfile.TemporaryDirectory(dir=self.base) as tmp:
                source = lab.Source(Path(tmp), self.app)
                self.submitted_build = build_recipe(lab, source, report['package'], IMAGE)['build']
            stdout.write(stage.encode())
            process.poll.return_value = None
            return process

        def collect(where, archive, package, *, container, compress):
            self.assertEqual(compress, '--compress' in sys.argv)
            self.events.append('collect')
            self.assertEqual((where, lab.LOGS.name), ('pod', 'after'))
            report = compare.read(lab.LOGS.parent / 'manifest.json')
            self.assertIn(report['before']['result'], ('passed', 'failed'))
            archive.write_bytes(fixture(self.submitted_build, fault='catalog' if corrupt else None).getvalue())

        frames = compare.frames

        def audit(*args):
            result = frames(*args)
            self.events.append('audited-' + args[3])
            return result

        self.spawn.side_effect = spawn
        self.enterContext(patch.object(lab, 'run', run))
        self.enterContext(patch.object(lab, 'collect_build', collect))
        self.enterContext(patch.object(compare, 'frames', audit))
        self.published_change = lambda run: self.events.append('desktop')
        return compiler, process

    def test_overlap_audits_failed_assertions_and_reuses_only_the_authorized_pod(self):
        compiler, process = self.overlap()
        sys.argv.append('--compress')
        self.baseline_result = 'failed'

        def edit():
            (self.app / 'new').write_text('approved edit')
            return 'rebuild'

        self.decision.side_effect = edit
        self.assertEqual(compare.main(), 1)
        root, = self.base.glob('compare-*')
        self.assertEqual(self.transfers, [False, True] * 2)
        self.assertEqual(self.events, [event for stage in ('seed', 'build') for event in
                                       (stage, 'desktop', 'audited-before', 'collect', 'ack', 'audited-after')])
        for folder, stage in ((root, 'seed'), (root / 'edit', 'build')):
            report = compare.read(folder / 'manifest.json')
            overlap = report['overlapBuild']
            self.assertEqual(overlap['snapshot'], report['after']['snapshot'])
            self.assertEqual((overlap['status'], overlap['execExitCode']), ('validated', 0))
            self.assertGreaterEqual(report['wallSeconds'], overlap['secondsToValidatedArchive'])
            self.assertEqual((folder / overlap['compiler']['log']).read_bytes(), stage.encode())
            self.assertEqual(report['after']['compiler']['podUid'], 'uid')
        self.assertEqual([c[2] for c in self.calls], ['commit', 'worktree'] * 2)
        compiler.jobs.start.assert_called_once()
        self.container.assert_called_with(compiler.name, 'build', ('pod', 'uid'))
        self.assertEqual(compiler.jobs.remove.call_args_list, [call(compiler.name), call()])
        self.assertEqual(self.alarm.call_args_list, [call(4500), call(0)])
        process.kill.assert_not_called()
        self.sequential.assert_not_called()

    def test_overlap_rejects_late_published_failure_and_reaps_inflight_upload(self):
        compiler, process = self.overlap()
        self.published_change = lambda run: write(run / 'run.json', dict(compare.read(run / 'run.json'),
                                                                         publishedProof={}))
        self.assertEqual(compare.main(), 2)
        root, = self.base.glob('compare-*')
        report = compare.read(root / 'manifest.json')
        self.assertEqual(report['before']['result'], 'error')
        self.assertIn('No candidate desktop', report['problem'])
        self.assertNotIn('after', report)
        self.assertFalse((root / 'before.png').exists())
        self.assertEqual(report['overlapBuild']['status'], 'discarded')
        self.assertEqual(report['overlapBuild']['execExitCode'], -signal.SIGKILL)
        self.assertEqual(self.events, ['seed'])
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)
        compiler.jobs.remove.assert_called_once_with()
        self.decision.assert_not_called()

    def test_overlap_without_edit_releases_compiler_before_candidate_desktop(self):
        compiler, process = self.overlap()
        sys.argv.remove('--edit')

        def check_release(out):
            compiler.jobs.remove.assert_called_once_with(compiler.name)
            self.assertEqual(self.events[-1], 'ack')

        self.change = check_release
        self.assertEqual(compare.main(), 0)
        self.assertEqual(self.events, ['seed', 'desktop', 'audited-before', 'collect', 'ack', 'audited-after'])
        process.kill.assert_not_called()
        self.decision.assert_not_called()

    def test_overlap_authorized_edit_still_requires_new_published_audit(self):
        compiler, process = self.overlap()

        def edit():
            (self.app / 'new').write_text('approved edit')
            self.published_change = lambda run: None
            return 'rebuild'

        def reject_terminal(*args, **kwargs):
            rows = self.desktop(*args, **kwargs)
            if kwargs.get('comparison') and lab.LOGS.parent.name == 'edit':
                out = Path(rows[0]['folder']) / 'runs/only/recipes' / RECIPE
                write(out / 'terminal.json', dict(compare.read(out / 'terminal.json'), secret_scan=False))
            return rows

        self.decision.side_effect = edit
        with patch.object(lab, 'checks', reject_terminal):
            self.assertEqual(compare.main(), 2)
        self.assertEqual([c[2] for c in self.calls], ['commit', 'worktree', 'commit'])
        self.assertEqual(self.events[-1], 'build')
        root, = self.base.glob('compare-*')
        second = compare.read(root / 'edit/manifest.json')
        self.assertIn('terminal audit', second['before']['problem'])
        self.assertNotIn('after', second)
        process.kill.assert_called_once_with()
        compiler.jobs.remove.assert_called_once_with()

    def test_overlap_failed_exec_stops_before_collection(self):
        compiler, _ = self.overlap(code=-signal.SIGKILL)
        self.assertEqual(compare.main(), 2)
        self.assertEqual(self.events, ['seed', 'desktop', 'audited-before'])
        self.assertEqual([c[2] for c in self.calls], ['commit'])
        compiler.jobs.remove.assert_called_once_with()
        self.decision.assert_not_called()

    def test_overlap_corrupt_archive_stops_before_acknowledgement(self):
        compiler, _ = self.overlap(corrupt=True)
        self.assertEqual(compare.main(), 2)
        self.assertEqual(self.events, ['seed', 'desktop', 'audited-before', 'collect'])
        self.assertEqual([c[2] for c in self.calls], ['commit'])
        compiler.jobs.remove.assert_called_once_with()
        self.decision.assert_not_called()

    def test_overlap_snapshot_changed_while_published_desktop_ran(self):
        compiler, _ = self.overlap()
        self.published_change = lambda run: (self.app / 'new').write_text('unreviewed')
        self.assertEqual(compare.main(), 2)
        root, = self.base.glob('compare-*')
        report = compare.read(root / 'manifest.json')
        self.assertIn('snapshot', report['after']['problem'])
        self.assertEqual([c[2] for c in self.calls], ['commit'])
        compiler.jobs.remove.assert_called_once_with()
        self.decision.assert_not_called()

    def test_overlap_changed_image_prevents_desktop_even_with_valid_archive(self):
        compiler, _ = self.overlap()
        self.published_change = lambda run: setattr(self.image, 'return_value', IMAGE.replace('d'*64, 'e'*64))
        self.assertEqual(compare.main(), 2)
        self.assertEqual([c[2] for c in self.calls], ['commit'])
        compiler.jobs.remove.assert_called_once_with()
        self.decision.assert_not_called()

    def test_overlap_refuses_replaced_pod_at_collection(self):
        compiler, _ = self.overlap()
        pod = ('pod', 'uid')
        self.container.side_effect = [pod, pod, lab.Failed('Compiler session Pod changed.')]
        self.assertEqual(compare.main(), 2)
        self.container.assert_called_with(compiler.name, 'seed', pod)
        self.assertEqual(self.events, ['seed', 'desktop', 'audited-before'])
        compiler.jobs.remove.assert_called_once_with()

    def test_overlap_expiry_after_partial_published_create_reconciles_both_jobs(self):
        compiler, process = self.overlap()
        compiler.jobs = compare.ComparisonJobs()
        original = lab.run
        objects = {}
        created = []

        def run(*command, **options):
            if command[0] != 'kubectl':
                return original(*command, **options)
            verb, resource = command[len(lab.KUBECTL):][:2]
            if verb == 'create':
                name, chart, values = render.call_args.args
                created.append(chart)
                owner = values['sessionOwner'].encode()
                objects['configmap/' + name] = owner
                objects['job/' + name] = owner if chart == 'build' else b'foreign'
                self.assertEqual(set(objects), compiler.jobs.pending)
                if chart == 'desktop':
                    compiler.jobs.expire()
                return b''
            if verb == 'get':
                return objects[resource]
            self.assertEqual(verb, 'delete')
            process.wait.assert_called_once_with(timeout=5)
            self.assertEqual(objects.pop(resource), compiler.jobs.owner.encode())

        with patch.object(lab, 'checks', self.real_checks), patch.object(lab, 'run', run), \
                patch.object(lab, 'render', return_value=b'manifest') as render, \
                self.assertRaises(compare.SessionExpired):
            compare.main()
        self.assertEqual(created, ['build', 'desktop'])
        self.assertEqual(list(objects.values()), [b'foreign'])
        self.assertFalse(compiler.jobs.pending)
        process.kill.assert_called_once_with()
        self.decision.assert_not_called()

    def test_overlap_rechecks_after_waiting_for_pod_before_upload(self):
        compiler, _ = self.overlap()

        def ready(*args):
            (self.app / 'new').write_text('too late')
            return 'pod', 'uid'

        self.container.side_effect = ready
        self.assertEqual(compare.main(), 2)
        self.spawn.assert_not_called()
        self.assertFalse(self.calls)
        compiler.jobs.remove.assert_called_once_with()

    def test_overlap_rejects_protected_branch_before_create(self):
        compiler, _ = self.overlap()
        lab.git('update-ref', 'refs/heads/nightly', self.baseline, cwd=self.app)
        lab.git('symbolic-ref', 'HEAD', 'refs/heads/nightly', cwd=self.app)
        self.assertEqual(compare.main(), 2)
        self.spawn.assert_not_called()
        compiler.jobs.start.assert_not_called()
        self.assertFalse(self.calls)

    def test_overlap_expiry_while_running_published_desktop(self):
        self.overlap_stop(signal.SIGALRM, compare.SessionExpired)

    def test_overlap_interrupt_while_running_published_desktop(self):
        self.overlap_stop(signal.SIGTERM, SystemExit)

    def overlap_stop(self, stop, exception):
        compiler, process = self.overlap()
        self.published_change = lambda run: signal.getsignal(stop)(stop, None)
        with self.assertRaises(exception):
            compare.main()
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)
        compiler.jobs.remove.assert_called_once_with()
        self.decision.assert_not_called()
        self.assertEqual([c[2] for c in self.calls], ['commit'])
        root, = self.base.glob('compare-*')
        report = compare.read(root / 'manifest.json')
        self.assertNotIn('after', report)
        self.assertEqual(report['overlapBuild']['status'], 'discarded')
        self.assertEqual(report['before']['result'], 'error')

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


class CompressedBuild(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.package = 'ubuntu26.04'
        self.raw = fixture(dict(packageVersion='26.1226.1~dev+g123456abcdef')).getvalue()
        self.clean = self.root / 'clean.tar'

    def test_real_sender_and_desktop_only_deliver_sanitized_tar(self):
        popen = subprocess.Popen

        def local(command, **options):
            self.assertEqual(command[:command.index('--')], [*lab.KUBECTL, 'exec', 'pod', '-c', 'seed'])
            args = [arg.replace('/work/private.tar', 'private.tar') for arg in command[command.index('--') + 1:]]
            return popen(args, cwd=self.root, **options)

        (self.root / 'private.tar').write_bytes(self.raw)
        with patch.object(subprocess, 'Popen', local):
            lab.collect_build('pod', self.clean, self.package, container='seed', compress=True)
        expected = io.BytesIO()
        lab.take_private_build(io.BytesIO(self.raw), expected, self.package)
        self.assertEqual(self.clean.read_bytes(), expected.getvalue())
        self.assertNotEqual(self.raw, expected.getvalue())

        def send(*command, stdin):
            wire = stdin.read()
            self.assertEqual(gzip.decompress(wire), expected.getvalue())
            args = [arg.replace('/private', './private') for arg in command[command.index('--') + 1:]]
            for payload in (wire[:-1], wire + b'x', wire):
                with tempfile.TemporaryDirectory(dir=self.root) as folder:
                    result = subprocess.run(args, cwd=folder, input=payload, capture_output=True)
                    dest = Path(folder) / 'private'
                    self.assertEqual(result.returncode == 0, payload == wire)
                    self.assertEqual((dest / 'ready').is_file(), payload == wire)
                    if payload == wire:
                        self.assertTrue((dest / 'catalog/manifest.json').is_file())
                        self.assertFalse((dest / 'build.tar.gz').exists())

        with self.clean.open('rb') as data, patch.object(lab, 'run', side_effect=send) as upload:
            lab.send_compressed_build('desktop', data, self.clean.stat().st_size, self.root)
            upload.assert_called_once()

    def test_inflate_bounds_trailer_and_exact_end(self):
        raw = b'x' * (3 * 1024**2)
        wire = gzip.compress(raw, compresslevel=1)
        output = io.BytesIO()
        lab.inflate_build(io.BytesIO(wire), output, len(raw), float('inf'), None)
        self.assertEqual(output.getvalue(), raw)
        # FNAME extends an otherwise valid header beyond the wire budget.
        tiny = gzip.compress(b'x')
        padded = tiny[:3] + b'\x08' + tiny[4:10] + b'a' * 2048 + b'\0' + tiny[10:]
        for data, size, reason in (
                (padded, 1, 'Excess compressed'), (wire, len(raw) - 1, 'Excess expanded'),
                (wire, len(raw) + 1, 'size mismatch'), (wire[:-1], len(raw), 'Truncated'),
                (wire[:-8] + bytes([wire[-8] ^ 1]) + wire[-7:], len(raw), 'Invalid compressed'),
                (wire[:-1] + bytes([wire[-1] ^ 1]), len(raw), 'Invalid compressed'),
                (wire + b'\0', len(raw), 'Trailing'), (wire + gzip.compress(b''), len(raw), 'Trailing')):
            with self.subTest(reason=reason), self.assertRaisesRegex(lab.Failed, reason):
                lab.inflate_build(io.BytesIO(data), io.BytesIO(), size, float('inf'), None)

    def test_retry_restarts_member_and_preserves_metadata_and_deadline(self):
        deadlines, attempts = set(), []
        wire = gzip.compress(self.raw)

        def transfer(command, consume, *, deadline, cancelled):
            deadlines.add(deadline)
            if 'sh' in command:
                return build_reply(command, consume, self.raw)
            attempts.append(command)
            length = consume(io.BytesIO(wire[:-1] if len(attempts) == 1 else wire))
            if len(attempts) == 2:
                raise lab.InterruptedTransfer('exec failed after writing')
            return length

        with patch.object(lab, 'private_transfer', side_effect=transfer) as sender:
            lab.collect_build('pod', self.clean, self.package, container='seed', compress=True)
        self.assertEqual(len(deadlines), 1)
        self.assertEqual(sender.call_count, 4)
        self.assertEqual(attempts, [attempts[0]] * 3)
        self.assertTrue(self.clean.is_file())

    def test_untrusted_bytes_never_acknowledged(self):
        def transfer(command, consume, **options):
            if 'sh' in command:
                return build_reply(command, consume, declared)
            return consume(io.BytesIO(wire))

        packed = gzip.compress(self.raw)
        bad_tar = b'X' * 512
        for declared, wire, reason in (
                (self.raw, packed[:-1], 'Truncated'), (self.raw, packed + b'x', 'Trailing'),
                (self.raw, gzip.compress(b'X' * len(self.raw)), 'checksum mismatch'),
                (bad_tar, gzip.compress(bad_tar), 'archive header')):
            with self.subTest(reason=reason), patch.object(lab, 'private_transfer', transfer), \
                    patch.object(lab, 'run') as ack, self.assertRaisesRegex(lab.Failed, reason):
                lab.session_collect(dict(package=self.package), 'seed', 'pod', self.root, 0, {}, compress=True)
            ack.assert_not_called()
            self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_upload_never_replayed_or_followed_by_harness(self):
        self.clean.write_bytes(self.raw)
        with patch.object(lab, 'LOGS', self.root), patch.object(lab, 'start'), patch.object(lab, 'pod'), \
                patch.object(lab, 'run', side_effect=lab.Failed('disconnected')) as upload, \
                self.assertRaisesRegex(lab.Failed, 'disconnected'):
            lab.checks(unittest.mock.Mock(commit='pin'), 'kubuntu', None, 'one', self.package, '', 30,
                       archive=self.clean, identity=dict(comparisonTheme='dark'), compress=True)
        upload.assert_called_once()
