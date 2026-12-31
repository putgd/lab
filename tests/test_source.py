"""Offline contracts for lab checks --source. Run with python3 -B -m unittest discover -s tests."""
import argparse
import concurrent.futures
import gzip
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

loader = SourceFileLoader('lab', str(Path(__file__).resolve().parents[1] / 'lab'))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)


class BuildSpace(unittest.TestCase):
    def test_build_volumes(self):
        with tempfile.TemporaryDirectory() as directory:
            stat = Path(directory) / 'stat'
            stat.write_text("""#!/bin/sh
case "$4" in
  /work) echo "$WORK" ;;
  /cache) echo "$CACHE" ;;
  *) exit 1 ;;
esac
""")
            stat.chmod(0o700)

            def check(work, cache, node='lab66'):
                return subprocess.run(['/bin/sh', lab.LAB / 'charts/build/space.sh', '/work', '/cache'],
                                      env=dict(PATH=directory, NODE_NAME=node, WORK=work, CACHE=cache),
                                      capture_output=True, text=True)

            enough = '15728640 4096'  # exactly 60 GiB
            low = '15728639 4096'
            self.assertEqual(check(enough, enough).returncode, 0)
            self.assertEqual(check(low, low, 'lab71').returncode, 0)
            self.assertNotEqual(check(enough, enough, '').returncode, 0)
            for work, cache, path in [(low, enough, '/work'), (enough, low, '/cache'), ('?', enough, '/work')]:
                result = check(work, cache)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('lab66', result.stderr)
                self.assertIn(path, result.stderr)

    def test_remote_store_before_unpack_or_login(self):
        script = """
git() { echo /unused/.git; }
ssh() { bash -c "${!#}"; }
kubectl() { echo registry >&2; }
uname() { echo "$WORKER_NAME"; }
podman() {
  if [ "$1" = info ]; then
    [ "$3" = '{{.Store.GraphRoot}}' ] || exit 2
    [ -n "$SPACE" ] || { echo diagnostic >&2; exit 1; }
    echo '/disk/podman store'
  else echo "$1" >&2; fi
}
stat() { [ "$4" = '/disk/podman store' ] || exit 2; echo "$SPACE"; }
tar() { cat; }
flock() { while [[ $1 == -* ]]; do shift; done; shift; [ "$1" = sh ] || "$@"; }   # not clean.sh: that has its own tests
export -f uname podman stat tar flock
. images/lib.sh
build_and_push trial:tag
"""

        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)

        def build(node, space):
            return subprocess.run(['bash', '-c', script], cwd=lab.LAB, text=True, capture_output=True,
                                  input='context', env=dict(WORKER='alias', LAB_WORKER_KEY='/keys/id', WORKER_NAME=node,
                                                            SPACE=space, HOME=home.name, PATH=os.environ['PATH']))

        denied = build('lab66.example', '1 4096')
        self.assertNotEqual(denied.returncode, 0)
        self.assertEqual(denied.stdout, '')
        self.assertIn('60 GiB', denied.stderr)
        self.assertNotRegex(denied.stderr, 'registry|build|login|push')
        unknown = build('lab66', '')
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn('Podman store', unknown.stderr)
        self.assertNotRegex(unknown.stderr, 'registry|diagnostic|login|push')
        for node, space in [('lab66', '15728640 4096'), ('lab74', '0 4096')]:
            allowed = build(node, space)
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            self.assertEqual(allowed.stdout, 'context')
            self.assertIn('push', allowed.stderr)

    def test_a_missing_worker_login_is_named_before_anything_connects(self):
        script = 'ssh() { echo connected; }; kubectl() { :; }; . images/lib.sh; "${on_worker[@]}" true'
        for given, missing in ((dict(WORKER='alias'), 'LAB_WORKER_KEY'), (dict(LAB_WORKER_KEY='/keys/id'), 'WORKER')):
            result = subprocess.run(['bash', '-c', script], cwd=lab.LAB, text=True, capture_output=True, env=given)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '')
            self.assertIn(missing + ': Set it to', result.stderr)

    def test_refusal_reaches_caller_before_source_transfer(self):
        init = dict(name='build-space', state=dict(terminated=dict(exitCode=1, message='lab66 needs 60 GiB')))
        status = dict(phase='Failed', initContainerStatuses=[init])
        with patch.object(lab, 'run', return_value=json.dumps(dict(items=[dict(status=status)]))), \
                self.assertRaisesRegex(lab.Failed, 'lab66 needs 60 GiB'):
            lab.pod('build-trial', 'example')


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

    def checkout(self, snap, *, private=True, count=None):
        # Exercise the chart's actual checkout commands, stopping before any build.
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = (lab.LAB / 'charts/build/build.sh').read_text().split('if [[ -n $VERIFY', 1)[0]
        script = script.replace('/work/', str(root) + '/').replace('/cache/', str(root) + '/cache/')
        env = dict(HOME=str(root), PACKAGE='example', COMMIT=snap.commit, PRIVATE=str(private).lower(),
                   GIT_CONFIG_NOSYSTEM='1', GIT_TRACE=str(root / 'trace'))
        if private:
            expected, pack = snap.private_input
            env.update(COMMIT_COUNT=str(expected if count is None else count), GIT_ALLOW_PROTOCOL='')
        else:
            pack = snap.pack()
            env.update(REPOSITORY=str(self.desktop), BASE=snap.base)
        (root / 'source.pack').write_bytes(pack)
        subprocess.run(['bash', '-c', script], cwd=root, env=env, check=True, capture_output=True)
        repo = root / 'src'
        if private:
            self.assertNotRegex((root / 'trace').read_text(), r'git (clone|fetch) ')
            self.assertEqual(lab.git('rev-parse', '--is-shallow-repository', cwd=repo), 'true')
            self.assertEqual(lab.git('rev-list', '--count', 'HEAD', cwd=repo), str(expected))
            self.assertEqual(lab.git('tag', cwd=repo), '')
            lab.git('fsck', '--no-progress', cwd=repo)
        self.assertEqual(lab.git('rev-parse', 'HEAD', cwd=repo), snap.commit)
        self.assertEqual(lab.git('rev-parse', 'HEAD^{tree}', cwd=repo), snap.tree)
        self.assertEqual(lab.git('show', '-s', '--format=%ct', 'HEAD', cwd=repo),
                         lab.git('show', '-s', '--format=%ct', snap.commit, cwd=snap.root, env=snap.env))
        self.assertEqual(lab.git('status', '--porcelain', cwd=repo), '')
        return repo

    def test_private_pack_contains_only_selected_files_and_needed_metadata(self):
        old = self.desktop / 'removed'
        old.write_text('only in history')
        self.git('add', 'removed')
        self.git('commit', '-qm', 'public')
        self.git('update-ref', 'refs/remotes/origin/nightly', 'HEAD')
        self.git('tag', '-a', 'local-only', '-m', 'not for the job')
        side = self.git('commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', 'unrelated')
        self.git('branch', 'unrelated', side)
        old.unlink()
        (self.desktop / 'ignored').write_text('private')
        (self.desktop / 'added').write_text('new file')
        (self.desktop / 'staged').touch()
        self.git('add', 'staged')
        snap = lab.Source(self.work, self.desktop)
        repo = self.checkout(snap)
        self.assertEqual(snap.private_input[0], 3)
        self.assertEqual((repo / 'added').read_text(), 'new file')
        self.assertTrue((repo / 'staged').is_file())
        self.assertFalse((repo / 'ignored').exists() or (repo / 'removed').exists())
        # Enumerate even unreachable pack entries and reject any extra blob or tag.
        stored = lab.git('cat-file', '--batch-all-objects', '--batch-check=%(objectname)', cwd=repo)
        trees = self.git('rev-list', '--objects', '--no-object-names', '--filter=blob:none', 'HEAD^{tree}')
        selected = lab.git('rev-list', '--objects', '--no-object-names', 'HEAD^{tree}', cwd=repo)
        self.assertEqual(set(stored.splitlines()), set(trees.splitlines() + selected.splitlines()
                                                       + [snap.commit] + self.git('rev-list', 'HEAD').splitlines()))
        with self.assertRaises(subprocess.CalledProcessError):
            self.checkout(snap, count=1)

    def test_private_merge_keeps_full_count_and_both_parent_trees(self):
        left = self.git('commit-tree', 'HEAD^{tree}', '-p', self.head, '-m', 'left')
        self.inputs.write_text('different')
        self.git('commit', '-qam', 'right')
        merge = self.git('commit-tree', 'HEAD^{tree}', '-p', left, '-p', 'HEAD', '-m', 'merge')
        self.git('update-ref', 'refs/remotes/origin/nightly', merge)
        snap = lab.Source(self.work, self.desktop, merge)
        self.assertEqual(snap.private_input[0], 4)
        self.checkout(snap)

    def test_private_rejects_unpublished_ancestry_shallow_source_and_credentials(self):
        self.git('commit', '-qm', 'local ancestor', '--allow-empty')
        self.git('commit', '-qm', 'selected', '--allow-empty')
        snap = lab.Source(self.work, self.desktop, self.git('rev-parse', 'HEAD'))
        with self.assertRaisesRegex(lab.Failed, 'public ancestry'):
            _ = snap.private_input
        self.git('update-ref', 'refs/remotes/origin/nightly', 'HEAD')
        (self.desktop / '.git/shallow').write_text(self.head + '\n')
        with self.assertRaisesRegex(lab.Failed, 'full commit count'):
            _ = snap.private_input
        (self.desktop / '.git/shallow').unlink()
        (self.desktop / 'tools/credentials.txt').touch()
        with self.assertRaisesRegex(lab.Failed, 'credentials.txt'):
            _ = lab.Source(self.work, self.desktop).private_input

    def test_a_shallow_unrelated_ref_does_not_truncate_the_selected_history(self):
        other = self.git('commit-tree', 'HEAD^{tree}', '-m', 'unrelated history')
        self.git('update-ref', 'refs/remotes/origin/unrelated', other)
        (self.desktop / '.git/shallow').write_text(other + '\n')
        snap = lab.Source(self.work, self.desktop, self.head)
        self.assertEqual(snap.private_input[0], int(self.git('rev-list', '--count', self.head)))
        self.checkout(snap)

    def test_pack_limits_only_apply_to_private_jobs(self):
        (self.desktop / 'added').touch()
        snap = lab.Source(self.work, self.desktop)
        with patch.object(lab, 'SOURCE_OBJECTS', 1), self.assertRaisesRegex(lab.Failed, 'Too many'):
            _ = snap.private_input
        with patch.object(lab, 'SOURCE_BYTES', 1):
            with self.assertRaisesRegex(lab.Failed, 'size limit'):
                _ = snap.private_input
            repo = self.checkout(snap, private=False)
            self.assertEqual(lab.git('rev-parse', '--is-shallow-repository', cwd=repo), 'false')
            self.assertEqual(lab.git('remote', cwd=repo), 'origin')

    def test_package_uses_standalone_input_only_for_private_jobs(self):
        snap = lab.Source(self.work, self.desktop)
        count, pack = snap.private_input
        ordinary = snap.pack()
        for private in (self.work, None):
            with patch.object(lab, 'build_image', return_value='image'), patch.object(lab, 'has_image', return_value=False), \
                    patch.object(lab, 'start') as start, patch.object(lab, 'pod', return_value='test'), \
                    patch.object(lab, 'run') as send, patch.object(lab, 'follow', return_value=True), \
                    patch.object(snap, 'pack', return_value=ordinary) as thin, \
                    patch.object(lab, 'collect_build'), patch.object(lab, 'remove'):
                lab.build(snap, 'ubuntu26.04', private=private)
            values = start.call_args.args[2]
            if private:
                thin.assert_not_called()
                self.assertEqual(values['commitCount'], count)
                self.assertNotIn('base', values)
                self.assertIs(send.call_args.kwargs['input'], pack)
            else:
                thin.assert_called_once_with()
                self.assertEqual(values['base'], snap.base)
                self.assertNotIn('commitCount', values)
                self.assertEqual(send.call_args.kwargs['input'], ordinary)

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
        remote = self.root / 'public'
        self.git('clone', '-q', '--no-local', '.', str(remote))
        (remote / 'only-in-pr').touch()
        lab.git('add', '.', cwd=remote)
        lab.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost', 'commit', '-qm', 'PR', cwd=remote)
        tip = lab.git('rev-parse', 'HEAD', cwd=remote)
        lab.git('update-ref', 'refs/pull/42/head', tip, cwd=remote)
        original = lab.git

        def local(*args, **kwargs):
            if args[0] == 'fetch':
                self.assertEqual(args[2:], ('https://github.com/putgd/put.gd-desktop.git', 'refs/pull/42/head'))
                args = (*args[:2], str(remote), args[3])
            return original(*args, **kwargs)
        with patch.object(lab, 'git', local):
            snap = lab.Source(self.work, self.desktop, pr=42)
        self.assertEqual((snap.identity['pr'], snap.commit), (42, tip))
        self.assertFalse((self.desktop / '.git/FETCH_HEAD').exists())
        with self.assertRaises(lab.Failed):
            self.git('cat-file', '-e', tip)
        self.assertTrue((self.checkout(snap) / 'only-in-pr').is_file())
        self.assertTrue(snap.pack().startswith(b'PACK'))

    def test_published_omarchy_checks_default_to_the_nightly_appimage(self):
        self.assertEqual(lab.CONFIG['desktops']['omarchy']['package'], 'archlinux')
        self.assertEqual(dict(lab.CONFIG['nightly'])['omarchy'], 'appimage')
        args = ['lab', 'checks', '26.1226.11860-nightly', 'editor.tool_rectangle', '--desktop', 'omarchy']
        for extra, expected in [([], 'appimage'), (['--package', 'archlinux'], 'archlinux')]:
            with self.subTest(extra=extra), patch.object(sys, 'argv', args + extra), \
                    patch.object(lab, 'LOGS', self.root / expected), patch.object(lab.signal, 'signal'), \
                    patch.object(lab, 'Harness'), patch.object(lab, 'checks', return_value=[dict(result='passed')]) as check:
                self.assertEqual(lab.main(), 0)
                check.assert_called_once()
                self.assertEqual(check.call_args.args[4], expected)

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

    def test_test_profiles_use_their_own_ci_image_inputs(self):
        config = json.loads(self.inputs.read_text())
        for profile in ('linux-26.04', 'sanitizers'):
            config['profiles'][profile] = dict(base='fixture')
        self.inputs.write_text(json.dumps(config))
        snap = lab.Source(self.work, self.desktop)
        for profile in ('linux-26.04', 'sanitizers'):
            self.assertTrue(next(lab.image_tags(snap, profile)).startswith(profile + '-'))

    def test_verify_rejects_partial_or_ambiguous_selection_before_sending_source(self):
        for args in (['unit', '--target', 'foo'], ['unit', '--test', 'foo'],
                     ['contracts', '--target', 'x', '--test', 'y'],
                     ['stress', '--target', 'x', '--test', 'y'],
                     ['sanitizers', '--target', 'test_example', '--test', '.*']):
            with self.subTest(args=args), patch.object(sys, 'argv', ['lab', 'verify', *args]), \
                    patch.object(lab, 'Source') as source, patch.object(sys, 'stderr', io.StringIO()), \
                    self.assertRaises(SystemExit) as stopped:
                lab.main()
            self.assertEqual(stopped.exception.code, 2)
            source.assert_not_called()

    def test_verify_keeps_source_private_and_waits_for_the_pod_exit(self):
        snap = lab.Source(self.work, self.desktop)
        count, pack = snap.private_input

        def finish(name, log, seen):
            self.assertFalse(seen('== Ready'))
            self.assertFalse(seen('== Private build ready'))
            return False
        for suite in ('unit', 'contracts', 'sanitizers', 'stress'):
            args = argparse.Namespace(suite=suite, target='', test='')
            with patch.object(lab, 'build_image', return_value='image') as image, \
                    patch.object(lab, 'start') as start, patch.object(lab, 'pod', return_value='test'), \
                    patch.object(lab, 'run') as send, \
                    patch.object(lab, 'follow', side_effect=finish), patch.object(lab, 'say'), \
                    patch.object(lab, 'refresh_log') as refresh:
                self.assertEqual(lab.verify(snap, args), 1)
                refresh.assert_called_once()
            _, chart, values = start.call_args.args
            self.assertEqual(chart, 'build')
            self.assertTrue(values['private'])
            self.assertEqual(values['verify'], suite)
            self.assertEqual(values['commit'], self.head)
            self.assertEqual(values['commitCount'], count)
            self.assertNotIn('base', values)
            self.assertIs(send.call_args.kwargs['input'], pack)
            image.assert_called_once_with(snap, 'sanitizers' if suite == 'sanitizers' else 'linux-26.04', pin=True)
            self.assertEqual(values['sdk'], '')    # an image without a digest

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_values_of_any_size_reach_the_chart(self):
        values = dict(image='example', test='driver', title='')
        with patch.object(lab, 'LOGS', self.work):
            for size in (4095, 4096, 4097, 8191, 8192, 12288):
                values['title'] = ''
                values['title'] = 'x' * (size - len(json.dumps(values)))
                with self.subTest(size=size):
                    self.assertIn(b'/example', lab.render('trial', 'desktop', values))

    def test_unit_checks_get_a_finished_sdk_only_for_their_own_files_and_image(self):
        files = {path: b'1' for path in lab.SDK_INPUTS}
        source = argparse.Namespace(commit=self.head, private_input=(1, b''), blob=lambda path: files[path])
        image = 'ghcr.io/putgd/putgd-ci:linux@sha256:' + 'a' * 64
        there = {lab.sdk_image(source, image)}

        def given(suite='unit', image=image, has=lambda url: 'sdk:' + url.rsplit('/', 1)[1] in there):
            with patch.object(lab, 'build_image', return_value=image), patch.object(lab, 'has_image', side_effect=has), \
                    patch.object(lab, 'start') as start, patch.object(lab, 'pod'), patch.object(lab, 'run'), \
                    patch.object(lab, 'follow', return_value=True), patch.object(lab, 'say'), patch.object(lab, 'refresh_log'):
                self.assertEqual(lab.verify(source, argparse.Namespace(suite=suite, target='', test='')), 0)
            return start.call_args.args[2]['sdk']
        self.assertEqual({given(), given('stress')}, there)
        self.assertEqual(given('sanitizers'), '')
        self.assertEqual(given('contracts'), '')
        self.assertEqual(given(image=image[:-1] + 'b'), '')
        self.assertEqual(given(has=Mock(side_effect=lab.Failed('registry'))), '')
        for path in lab.SDK_INPUTS:
            with self.subTest(path=path), patch.dict(files, {path: b'2'}):
                self.assertEqual(given(), '')
        self.assertEqual(given(has=OSError), '')
        with patch.object(source, 'blob', side_effect=lab.Failed('an older commit without one of these files')):
            self.assertEqual(given(), '')

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_the_job_that_builds_the_sdk_has_no_login(self):
        def render(*values):
            return subprocess.run(['helm', 'template', 'trial', lab.LAB / 'charts/sdk', *values], capture_output=True, text=True)
        job = render('--set', 'image=example,commit=' + self.head)
        self.assertEqual(job.returncode, 0, job.stderr)
        self.assertIn('automountServiceAccountToken: false', job.stdout)
        self.assertIn(self.head, job.stdout)
        for word in ('secret', 'hostPath', 'privileged'):
            self.assertNotIn(word, job.stdout)
        for value in ('image=example', 'commit=' + self.head):
            self.assertNotEqual(render('--set', value).returncode, 0)

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_the_finished_sdk_is_mounted_read_only(self):
        def render(*extra):
            return subprocess.check_output(['helm', 'template', 'trial', lab.LAB / 'charts/build', '--set',
                                            ','.join(['image=example,private=true,verify=unit', *extra])], text=True).split('kind: Job')[-1]
        job = render('sdk=sdk:0123456789abcdef')
        self.assertIn('{ name: sdk, mountPath: /sdk, readOnly: true }', job)
        self.assertIn('{ name: sdk, image: { reference: "localhost:30500/sdk:0123456789abcdef" } }', job)
        self.assertNotIn('sdk', render())

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_rendered_private_jobs_have_no_creds_or_host_cache(self):
        for chart in ('build', 'desktop'):
            def render(private):
                return subprocess.check_output(['helm', 'template', 'trial', lab.LAB / 'charts' / chart, '--set',
                                                f'image=example,test=driver,private={private},commitCount=123'], text=True).split('kind: Job')[-1]
            job = render('true')
            self.assertIn('automountServiceAccountToken: false', job)
            self.assertNotRegex(job, 'secret:|secretName:|hostPath:|mountPath: /login|/crane')
            self.assertIn('/private/ready' if chart == 'desktop' else 'name: PRIVATE, value: "true"', job)
            ordinary = render('false')
            self.assertNotIn('/private/ready', ordinary)
            if chart == 'build':
                self.assertIn('secretName: package-push', ordinary)
                for manifest in (job, ordinary):
                    init = manifest.split('initContainers:')[1].split('containers:')[0]
                    self.assertIn('fieldPath: spec.nodeName', init)
                    self.assertIn('/lab/space.sh, /work, /cache', init)
                    self.assertNotRegex(init, '/login|/crane')
                self.assertIn('name: COMMIT_COUNT, value: "123"', job)
                self.assertNotIn('name: COMMIT_COUNT', ordinary)

    def test_receipt_binds_exact_recipes_harness_and_app(self):
        private = dict(commit=self.head, harness='b' * 40, dirty=False)
        settings = dict(privateSource=private, profile='desktop', recipes='some.check', red=False)
        plan = dict(privateSource=private, commit=self.head, tag='private-' + self.head, desktop='desktop',
                    recipes=[dict(name='some.check')], red=False)
        result = dict(recipe='some.check', result='passed', reason='ok', seconds=1,
                      source=dict(commit=private['harness'], changed=[]))
        run = self.work / 'runs/one'
        run.mkdir(parents=True)
        (run / 'run.json').write_text(json.dumps(plan))
        (run / 'results.json').write_text(json.dumps(dict(results=[result])))
        lab.check_private_receipt(self.work, settings, [result])
        for difference in [dict(recipes='a,b'), dict(privateSource=dict(private, commit='c' * 40)), dict(red=True)]:
            with self.assertRaises(lab.Failed):
                lab.check_private_receipt(self.work, settings | difference, [result])
        for invalid in (None, [], dict(plan, recipes=[None]), dict(plan, privateSource=dict(private, dirty=0))):
            (run / 'run.json').write_text(json.dumps(invalid))
            with self.assertRaises(lab.Failed):
                lab.check_private_receipt(self.work, settings, [result])
        (run / 'run.json').write_text(json.dumps(plan))
        for invalid in (None, [], {}, dict(results={}), dict(results=[None]),
                        dict(results=[dict(result, source=[])]), dict(results=[dict(result, recipe=3)]),
                        dict(results=[dict(result, seconds=2)])):
            (run / 'results.json').write_text(json.dumps(invalid))
            with self.assertRaises(lab.Failed):
                lab.check_private_receipt(self.work, settings, [result])
        result['source']['changed'] = ['changed.py']
        (run / 'results.json').write_text(json.dumps(dict(results=[result])))
        with self.assertRaises(lab.Failed):
            lab.check_private_receipt(self.work, settings, [result])


class Transfers(unittest.TestCase):
    deb = 'putgd/putgd_26.1225.123~dev+g012345abcdef_amd64.deb'
    rpm = 'putgd/putgd-26.1225.123~dev+g012345abcdef-1.fc44.x86_64.rpm'
    contents = ['putgd/', 'putgd/SHA256SUMS', 'putgd/build-info.json', 'catalog/', 'catalog/manifest.json',
                'catalog/tray-native-layout.txt', 'catalog/01-home.controls.json', 'catalog/large-text/',
                'catalog/large-text/01-home.png', 'catalog/widths/', 'catalog/widths/widths-captures.json',
                'catalog/widths-large-text/', 'catalog/widths-large-text/page.png']

    def stream(self, names, compressed=False):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w:gz' if compressed else 'w', format=tarfile.GNU_FORMAT) as archive:
            for name in names:
                if isinstance(name, tarfile.TarInfo):
                    archive.addfile(name)
                    continue
                entry = tarfile.TarInfo(name)
                entry.uid, entry.mode = 123, 0o4777
                if name.endswith('/'):
                    entry.type = tarfile.DIRTYPE
                else:
                    entry.size = 3
                archive.addfile(entry, io.BytesIO(b'abc'))
        data.seek(0)
        return data

    def test_native_packages_and_catalog_are_repacked_without_pod_metadata(self):
        for package, file in [('ubuntu26.04', self.deb), ('fedora44', self.rpm)]:
            output = io.BytesIO()
            lab.take_private_build(self.stream([file, *self.contents]), output, package)
            output.seek(0)
            with tarfile.open(fileobj=output, mode='r:') as archive:
                self.assertEqual(archive.extractfile(file).read(), b'abc')
                self.assertEqual(archive.getmember(file).mode, 0o644)
                self.assertEqual(archive.getmember(file).uid, 0)
                self.assertEqual(archive.getmember('catalog').mode, 0o755)
                self.assertEqual(len(archive.getnames()), len(self.contents) + 1)

    def test_rejects_unexpected_missing_duplicate_compressed_and_unsafe_build_files(self):
        files = [self.deb, *self.contents]
        invalid = [files[1:], [self.rpm, *self.contents]]
        for required in ('putgd/SHA256SUMS', 'putgd/build-info.json', 'catalog/manifest.json'):
            invalid.append([n for n in files if n != required])
        for extra in ('outside', '/catalog/b.png', 'catalog/../bad.png', 'catalog/other/', 'catalog/evil.sh',
                      'putgd/install', 'putgd/other.deb', self.deb.replace('123', '456'), 'catalog/manifest.json'):
            invalid.append([*files, extra])
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE, tarfile.GNUTYPE_SPARSE):
            entry = tarfile.TarInfo('catalog/extra.png')
            entry.type = kind
            invalid.append([*files, entry])
        for names in invalid:
            with self.subTest(names=names), self.assertRaises(lab.Failed):
                lab.take_private_build(self.stream(names), io.BytesIO(), 'ubuntu26.04')
        raw = self.stream(files).getvalue()
        for data in (gzip.compress(raw), raw[:1024], raw + b'extra'):
            with self.assertRaises(lab.Failed):
                lab.take_private_build(io.BytesIO(data), io.BytesIO(), 'ubuntu26.04')
        with patch.object(lab, 'BUILD_BYTES', 1024), self.assertRaises(lab.Failed):
            lab.take_private_build(self.stream(files), io.BytesIO(), 'ubuntu26.04')

    def test_short_private_build_header_member_and_trailer(self):
        raw = self.stream([self.deb, *self.contents]).getvalue()
        with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
            last = archive.getmembers()[-1]
            end = last.offset_data + tarfile.BLOCKSIZE
        for cut in (0, 12, 513, 1024, end + 512, end + 1025):
            with self.subTest(cut=cut), self.assertRaises(lab.InterruptedTransfer):
                lab.take_private_build(io.BytesIO(raw[:cut]), io.BytesIO(), 'ubuntu26.04')

    def test_real_build_commands_read_unaligned_offsets_and_preserve_existing_output(self):
        popen = subprocess.Popen

        def local(command, **options):
            self.assertEqual(command[:len(lab.KUBECTL) + 3], [*lab.KUBECTL, 'exec', 'pod', '--'])
            args = [arg.replace('/work/private.tar', 'private.tar') for arg in command[command.index('--') + 1:]]
            self.assertIn(args[0], ('sh', 'dd'))
            return popen(args, cwd=folder, **options)

        raw = self.stream([self.deb, *self.contents]).getvalue()
        with tempfile.TemporaryDirectory() as folder, patch.object(subprocess, 'Popen', local), \
                patch.object(lab, 'BUILD_CHUNK', 4097), patch.object(lab, 'BUILD_BYTES', len(raw)):
            pod_file, output = Path(folder) / 'private.tar', Path(folder) / 'clean.tar'
            pod_file.write_bytes(raw)
            lab.collect_build('pod', output, 'ubuntu26.04')
            expected = io.BytesIO()
            lab.take_private_build(io.BytesIO(raw), expected, 'ubuntu26.04')
            self.assertEqual(output.read_bytes(), expected.getvalue())
            output.write_bytes(b'existing')
            with self.assertRaises(FileExistsError):
                lab.collect_build('pod', output, 'ubuntu26.04')
            self.assertEqual(output.read_bytes(), b'existing')
            self.assertEqual(set(Path(folder).iterdir()), {pod_file, output})

    def test_invalid_metadata_or_bytes_never_reach_the_tar_reader(self):
        sha = hashlib.sha256(b'abc').hexdigest().encode()
        good = b'3\n' + sha + b'  -\n'

        def transfer(command, consume, **options):
            return consume(io.BytesIO(metadata if 'sh' in command else payload))

        invalid = [b'', b'0' + good[1:], b'-' + good, b'03' + good[1:], good[:-1], good + b'x',
                   str(lab.BUILD_BYTES + 1).encode() + good[1:], good.replace(sha, sha[:-1]),
                   good.replace(sha, b'X' * 64), b'x' * 129]
        cases = [(data, b'', 1) for data in invalid] + [(good, b'xyz', 2), (good, b'abcd', 2)]
        for metadata, payload, calls in cases:
            with self.subTest(metadata=metadata, payload=payload), tempfile.TemporaryDirectory() as folder, \
                    patch.object(lab, 'private_transfer', side_effect=transfer) as read, \
                    patch.object(lab, 'take_private_build') as sanitize:
                with self.assertRaises(lab.Failed):
                    lab.collect_build('pod', Path(folder) / 'clean.tar', 'ubuntu26.04')
                self.assertEqual(read.call_count, calls)
                sanitize.assert_not_called()
                self.assertEqual(list(Path(folder).iterdir()), [])

    def test_cancelled_transfer_never_reopens_the_pod(self):
        cancelled = threading.Event()

        def interrupt(*args, **kwargs):
            cancelled.set()
            raise lab.InterruptedTransfer('short')

        with tempfile.TemporaryDirectory() as folder, patch.object(lab, 'private_transfer', side_effect=interrupt) as read:
            for name in ('during', 'before'):
                with self.assertRaisesRegex(lab.Failed, 'Cancelled'):
                    lab.collect_build('pod', Path(folder) / name, 'ubuntu26.04', cancelled=cancelled)
            read.assert_called_once()

    def test_cancellation_stops_a_sender_stalled_after_stdout_closes(self):
        cancelled = threading.Event()
        command = [sys.executable, '-c', 'import os, time; os.close(1); time.sleep(8)']

        def consume(pipe):
            self.assertEqual(pipe.read(1), b'')
            cancelled.set()

        start = time.monotonic()
        with self.assertRaises(lab.InterruptedTransfer):
            lab.private_transfer(command, consume, cancelled=cancelled)
        self.assertLess(time.monotonic() - start, 4)

    def test_results_bound_entries_sizes_and_retain_long_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            file = 'run/' + 'a' * 120
            lab.take_private_results(self.stream(['./', file], True), root / 'one')
            self.assertEqual((root / 'one' / file).read_bytes(), b'abc')
            with patch.object(lab, 'MAX_ENTRIES', 1), self.assertRaises(lab.Failed):
                lab.take_private_results(self.stream(['./', 'run/'], True), root / 'two')
            with patch.object(lab, 'RESULT_BYTES', 5), self.assertRaises(lab.Failed):
                lab.take_private_results(self.stream(['a', 'b'], True), root / 'three')
            entry = tarfile.TarInfo('negative')
            entry.size = -1
            data = entry.tobuf(tarfile.GNU_FORMAT) + bytes(1024)
            with self.assertRaises(lab.Failed):
                lab.take_private_results(io.BytesIO(gzip.compress(data)), root / 'four')
            with self.assertRaises(lab.Failed):
                lab.take_private_build(io.BytesIO(data), io.BytesIO(), 'ubuntu26.04')

    def test_sender_is_killed_on_rejection_and_timeout(self):
        command = [sys.executable, '-c', 'import time; print("x", flush=True); time.sleep(8)']

        def reject(stream):
            self.assertEqual(stream.readline(), b'x\n')
            raise lab.Failed('rejected')

        start = time.monotonic()
        with self.assertRaisesRegex(lab.Failed, 'rejected'):
            lab.private_transfer(command, reject)
        with patch.object(lab, 'TRANSFER_SECONDS', 0.2), self.assertRaises(lab.Failed):
            lab.private_transfer(command, lambda stream: stream.read())
        self.assertLess(time.monotonic() - start, 4)

    def test_private_messages_are_scoped_validated_and_taken_once(self):
        row = dict(recipe='one', result='passed', seconds=1, reason='ok')
        with tempfile.TemporaryDirectory() as folder, patch.object(lab, 'LOGS', Path(folder)), \
                patch.object(lab, 'start') as start, patch.object(lab, 'pod'), patch.object(lab, 'run') as run, \
                patch.object(lab, 'take_results', side_effect=lambda as_lab, folder, *_: folder.mkdir()) as take, \
                patch.object(lab, 'follow') as follow:
            package = Path(folder) / 'private.tar'
            package.touch()
            source = argparse.Namespace(commit='a' * 40, bundle=b'')

            def logs(name, log, step):
                prefix = 'RESULTS ' + start.call_args.args[2]['settings']['resultsId'] + ' '
                step('RESULTS []')
                step('suite: ' + prefix + '{"results": []}')
                take.assert_not_called()
                step(prefix + message)
                step(prefix + message)
                self.fail('accepted duplicate results')

            follow.side_effect = logs
            good = [[], [row]]
            bad = [None], [{}], [row, row], [dict(row, seconds=True)], [dict(row, result=[])], [dict(row, recipe={})]
            for message in ('{', '{}', '[]', json.dumps([row]), *(json.dumps(dict(results=rows)) for rows in (*bad, *good))):
                take.reset_mock()
                run.reset_mock()
                with self.subTest(message=message), self.assertRaises(lab.Failed):
                    lab.checks(source, 'ubuntu', None, 'one', 'ubuntu26.04', '', 30, archive=package, identity={})
                expected = int(message in [json.dumps(dict(results=rows)) for rows in good])
                self.assertEqual(take.call_count, expected)
                self.assertEqual(sum(c.args[-1] == 'touch ~/results-taken' for c in run.call_args_list), expected)

    def test_cancel_only_siblings_when_second_build_fails(self):
        args = argparse.Namespace(desktop=['ubuntu', 'mint'], package=None, source='.', commit=None, pr=None,
                                  recipes='auto')
        waiting = threading.Event()
        active = {'unrelated'}
        cancelled = []

        def build(source, package, *, private, cancelled):
            if package == 'ubuntu24.04':
                self.assertTrue(waiting.wait(3))
                raise lab.Failed('broken')
            active.add(f'build-{lab.RUN}-{package}')
            waiting.set()
            if not cancelled.wait(3):
                raise AssertionError('waited for first build')

        def remove(*names):
            cancelled.extend(names)

        with concurrent.futures.ThreadPoolExecutor(2) as pool, patch.object(lab, 'Source'), \
                patch.object(lab, 'private_recipes'), patch.object(lab, 'build', build), \
                patch.object(lab, 'jobs', active), patch.object(lab, 'remove', remove), \
                self.assertRaisesRegex(lab.Failed, 'broken'):
            lab.private_checks(object(), args, None, pool)
        self.assertEqual(set(cancelled), active - {'unrelated'})
        self.assertEqual(len(cancelled), 1)

    def test_ccache_launchers_are_only_enabled_for_public_builds(self):
        script = (lab.LAB / 'charts/build/build.sh').read_text().split('git config', 1)[0]
        for private, expected in [('true', '1::'), ('false', ':ccache:ccache')]:
            output = subprocess.check_output(['bash', '-c', script + '''
echo "${CCACHE_DISABLE-}:${CMAKE_C_COMPILER_LAUNCHER-}:${CMAKE_CXX_COMPILER_LAUNCHER-}"
'''], env={'PRIVATE': private, 'PACKAGE': 'example'}, text=True)
            self.assertEqual(output.strip(), expected)
