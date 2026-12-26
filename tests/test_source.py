"""Offline contracts for lab checks --source. Run with python3 -B -m unittest discover -s tests."""
import argparse
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

loader = SourceFileLoader('lab', str(Path(__file__).resolve().parents[1] / 'lab'))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)


class Private(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.desktop = self.root / 'desktop'
        self.desktop.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@localhost')
        for name in ('tools/releases/native.py', 'tools/ci/ci_images.py'):
            path = self.desktop / name
            path.parent.mkdir(parents=True)
            path.write_text('raise AssertionError("never import the desktop")')
        self.inputs = self.desktop / 'tools/ci/images/profiles.json'
        self.inputs.parent.mkdir()
        self.inputs.write_text(json.dumps(dict(common=['tools/ci/ci_images.py'],
                                              profiles={'native-example': dict(base='fixture')})))
        (self.desktop / '.gitignore').write_text('ignored\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'one')
        self.head = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/nightly', self.head)
        self.work = self.root / 'work'
        self.work.mkdir()

    def git(self, *args):
        return lab.git(*args, cwd=self.desktop)

    def test_snapshot_includes_new_and_staged_but_not_ignored_files(self):
        (self.desktop / 'ignored').touch()
        (self.desktop / 'staged').touch()
        self.git('add', 'staged')
        (self.desktop / 'new').write_text('changed')
        index = self.desktop / '.git/index'
        before = index.read_bytes()
        snap = lab.Source(self.work, self.desktop)
        self.assertEqual(index.read_bytes(), before)
        self.assertTrue(snap.identity['dirty'])
        self.assertEqual(snap.identity['head'], self.head)
        self.assertNotEqual(snap.commit, self.head)
        self.assertEqual(snap.blob('new'), b'changed')
        self.assertEqual(snap.blob('staged'), b'')
        with self.assertRaises(lab.Failed):
            snap.blob('ignored')
        with self.assertRaises(lab.Failed):
            self.git('cat-file', '-e', snap.commit)
        self.assertTrue(snap.pack().startswith(b'PACK'))

    def test_commit_ignores_working_files_and_distinguishes_same_tree(self):
        self.git('commit', '-qm', 'two', '--allow-empty')
        self.inputs.write_text('not JSON')
        snap = lab.Source(self.work, self.desktop, self.head)
        self.assertFalse(snap.identity['dirty'])
        self.assertEqual(snap.identity['commit'], self.head)
        self.assertNotEqual(snap.commit, self.git('rev-parse', 'HEAD'))
        self.assertEqual(snap.tree, self.git('rev-parse', 'HEAD^{tree}'))
        self.assertEqual(len(list(lab.image_tags(snap, 'example'))), 5)
        with self.assertRaises(lab.Failed):
            lab.Source(self.work, self.desktop, '--upload-pack')

    def test_pr_fetch_uses_temporary_objects_and_exact_head(self):
        self.git('update-ref', 'refs/pull/42/head', self.head)
        self.git('commit', '-qm', 'later', '--allow-empty')
        original = lab.git

        def local(*args, **kwargs):
            if args[0] == 'fetch':
                self.assertEqual(args[2:], ('https://github.com/putgd/put.gd-desktop.git', 'refs/pull/42/head'))
                args = (*args[:2], str(self.desktop), args[3])
            return original(*args, **kwargs)
        with patch.object(lab, 'git', local):
            snap = lab.Source(self.work, self.desktop, pr=42)
        self.assertEqual((snap.identity['pr'], snap.commit), (42, self.head))
        self.assertFalse((self.desktop / '.git/FETCH_HEAD').exists())
        self.assertTrue(snap.pack().startswith(b'PACK'))

    def test_cli_builds_once_for_shared_package_and_propagates_failures(self):
        harness = object()
        args = ['lab', 'checks', '--source', str(self.desktop), '--commit', self.head,
                'auto', '--desktop', 'ubuntu', '--desktop', 'kubuntu']
        with patch.object(sys, 'argv', args), patch.object(lab, 'LOGS', self.root / 'logs'), \
                patch.object(lab.signal, 'signal'), patch.object(lab, 'Harness', return_value=harness), \
                patch.object(lab, 'private_recipes', return_value='example.check'), \
                patch.object(lab, 'build', return_value='archive') as build, \
                patch.object(lab, 'checks', side_effect=[[dict(result='passed')], [dict(result='failed')]]) as check:
            self.assertEqual(lab.main(), 1)
        build.assert_called_once()
        self.assertIsNotNone(build.call_args.kwargs['private'])
        self.assertEqual(check.call_count, 2)
        for call in check.call_args_list:
            self.assertIs(call.args[0], harness)
            self.assertIsNone(call.args[2])
            self.assertEqual(call.kwargs['identity']['commit'], self.head)
            self.assertEqual(call.kwargs['archive'], 'archive')

    def test_planner_exclusions_are_enforced_for_auto_and_explicit_selection(self):
        args = argparse.Namespace(root=self.root)
        inventory = dict(plan=['one'], recipes=[dict(id='one', category='local'), dict(id='two', category='gated')])
        with patch.object(lab, 'run', return_value=json.dumps(inventory)) as run:
            source = dict(kind='pr', commit=self.head)
            self.assertEqual(lab.private_recipes(args, 'profile', 'auto', source), 'one')
            self.assertIn('pr', run.call_args.args)
            for name in ('*', 'one,two', 'one,one'):
                with self.assertRaises(lab.Failed):
                    lab.private_recipes(args, 'profile', name, source)

    def test_rejects_links_and_traversal_in_private_results(self):
        for i, (name, kind) in enumerate([('../outside', tarfile.REGTYPE), ('run/link', tarfile.SYMTYPE)]):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode='w:gz') as archive:
                member = tarfile.TarInfo(name)
                member.type = kind
                archive.addfile(member)
            stream.seek(0)
            with self.assertRaises(lab.Failed):
                lab.take_private_results(stream, self.work / str(i))

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_rendered_private_jobs_have_no_creds_or_host_cache(self):
        for chart in ('build', 'desktop'):
            def render(private):
                return subprocess.check_output(['helm', 'template', 'trial', lab.LAB / 'charts' / chart, '--set',
                                                f'image=example,test=driver,private={private}'], text=True).split('kind: Job')[-1]
            job = render('true')
            self.assertIn('automountServiceAccountToken: false', job)
            self.assertNotRegex(job, 'secret:|secretName:|hostPath:|mountPath: /login|/crane')
            self.assertIn('/private/ready' if chart == 'desktop' else 'name: PRIVATE, value: "true"', job)
            ordinary = render('false')
            self.assertNotIn('/private/ready', ordinary)
            if chart == 'build':
                self.assertIn('secretName: package-push', ordinary)

    def test_receipt_binds_exact_recipes_harness_and_app(self):
        private = dict(commit=self.head, harness='b' * 40)
        settings = dict(privateSource=private, profile='desktop', recipes='some.check', red=False)
        plan = dict(privateSource=private, commit=self.head, tag='private-' + self.head, desktop='desktop', red=False)
        result = dict(recipe='some.check', result='passed', source=dict(commit=private['harness'], changed=[]))
        run = self.work / 'runs/one'
        run.mkdir(parents=True)
        (run / 'run.json').write_text(json.dumps(plan))
        (run / 'results.json').write_text(json.dumps(dict(results=[result])))
        lab.check_private_receipt(self.work, settings, [result])
        for difference in [dict(recipes='a,b'), dict(privateSource=dict(private, commit='c' * 40)), dict(red=True)]:
            with self.assertRaises(lab.Failed):
                lab.check_private_receipt(self.work, settings | difference, [result])
        result['source']['changed'] = ['changed.py']
        (run / 'results.json').write_text(json.dumps(dict(results=[result])))
        with self.assertRaises(lab.Failed):
            lab.check_private_receipt(self.work, settings, [result])
