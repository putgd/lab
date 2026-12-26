"""Offline admission and dispatch checks. All GitHub responses are synthetic."""
import io
import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch
import urllib.error

import daily_cut as cut

SHA = 'a' * 40
OTHER = 'b' * 40
VERSION = '26.1226.11850-nightly'
TAG = 'v' + VERSION
HEAD = '/git/ref/heads/nightly'
PUBLIC = '/releases/tags/' + TAG


class Cut(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'DISPATCH_TOKEN': 'dedicated', 'GH_TOKEN': 'reader'}, clear=True))
        self.pause = self.enterContext(patch.object(cut.time, 'sleep', side_effect=AssertionError('unexpected wait')))
        self.api = self.enterContext(patch.object(cut, 'api', side_effect=self.reply))
        self.release = dict(id=11, tag_name=TAG, published_at='2026-12-26T12:00:00Z', prerelease=True, draft=False,
                            assets=[dict(name=n, size=10, state='uploaded') for n in cut.packages(VERSION)])
        self.run_info = dict(id=123, run_attempt=2, run_number=99, status='completed', conclusion='success',
                             event='push', path='.github/workflows/ci.yml', head_sha=SHA, head_branch='nightly',
                             repository=dict(full_name=cut.REPO), head_repository=dict(full_name=cut.REPO))
        self.job = dict(name='CI', status='completed', conclusion='success', head_sha=SHA)
        self.runs = [self.run_info]
        self.jobs = [self.job]
        self.active = []
        self.releases = []
        self.tag_sha = SHA
        self.public = self.release
        self.heads = [SHA, SHA, SHA]
        self.sent = 0

    def reply(self, path, token):
        if path == PUBLIC:
            self.assertIsNone(token)
            return self.public
        self.assertIn(token, ('reader', 'dedicated'))
        if path == HEAD:
            return dict(ref='refs/heads/nightly', object=dict(type='commit', sha=self.heads.pop(0)))
        if path == '/git/ref/tags/' + TAG:
            return dict(ref='refs/tags/' + TAG, object=dict(type='commit', sha=self.tag_sha))
        if path == '/releases?per_page=10&page=1':
            return self.releases[:10]
        if path == '/releases?per_page=10&page=2':
            return self.releases[10:20]
        if path == '/actions/workflows/ci.yml/runs?event=push&branch=nightly&head_sha=' + SHA:
            return dict(workflow_runs=self.runs)
        if path == '/actions/runs/123/attempts/2/jobs?per_page=100':
            return dict(total_count=len(self.jobs), jobs=self.jobs)
        if path == '/actions/workflows/nightly.yml/runs?branch=nightly&head_sha=' + SHA:
            return dict(workflow_runs=self.active)
        if path == '/actions/workflows/nightly.yml/dispatches':
            self.assertEqual(token, 'dedicated')
            self.sent += 1
            self.releases = [self.release]
            return
        self.fail(path)

    def test_missing_secret_never_borrows_reader_or_calls_github(self):
        del os.environ['DISPATCH_TOKEN']
        cut.main()
        os.environ['DISPATCH_TOKEN'] = '  '
        cut.main()
        self.api.assert_not_called()

    def test_single_dispatch_for_green_push_and_public_handoff(self):
        cut.main()
        self.assertEqual(self.sent, 1)
        self.assertEqual(len(self.heads), 0)
        self.assertEqual(self.api.call_args_list[-2].args, (PUBLIC, None))

    def test_existing_release_or_inflight_job_does_not_dispatch(self):
        self.releases = [self.release]
        cut.main()
        self.heads = [SHA, SHA]
        self.releases = []
        self.active = [dict(status='queued')]
        self.pause.side_effect = lambda _: self.releases.append(self.release)
        cut.main()
        self.assertEqual(self.sent, 0)
        self.pause.assert_called_once()

    def test_existing_nightly_behind_drafts_and_sources_is_not_dispatched_again(self):
        self.releases = [dict(tag_name=None), dict(tag_name='sources-' + TAG + '-files')] * 5 + [self.release]
        cut.main()
        self.assertEqual(self.sent, 0)
        self.heads = [SHA, SHA]
        self.assertEqual(cut.desktop_release(), (VERSION, SHA))

    def test_missing_failed_or_unrelated_push(self):
        for change in (dict(event='pull_request'), dict(head_sha=OTHER), dict(head_branch='main'),
                       dict(repository={'full_name': 'elsewhere'}), dict(head_repository={'full_name': 'elsewhere'}),
                       dict(status='in_progress'), dict(conclusion='failure'), dict(path='other.yml'), None):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.heads = [SHA]
                self.runs = [] if change is None else [self.run_info, dict(self.run_info, run_number=100, **change)]
                cut.main()
        self.assertEqual(self.sent, 0)

    def test_missing_ambiguous_or_failed_job(self):
        for jobs in ([], [self.job] * 2, [dict(self.job, head_sha=OTHER)], [dict(self.job, conclusion='cancelled')],
                     [dict(self.job, status='queued')], [dict(self.job, name='Other')]):
            with self.subTest(jobs=jobs), self.assertRaises(RuntimeError):
                self.heads = [SHA]
                self.jobs = jobs
                cut.main()
        self.assertEqual(self.sent, 0)

    def test_branch_move_before_dispatch_or_desktop_admission(self):
        self.heads = [SHA, OTHER]
        with self.assertRaises(RuntimeError):
            cut.main()
        self.assertEqual(self.sent, 0)
        self.heads = [SHA, OTHER]
        self.releases = [self.release]
        with self.assertRaises(RuntimeError):
            cut.desktop_release()

    def test_public_identity_and_complete_packages(self):
        self.releases = [self.release]
        self.tag_sha = OTHER
        self.assertIsNone(cut.public_version(SHA, 'reader'))
        self.tag_sha = SHA
        assets = self.release['assets']
        for change in (dict(draft=True), dict(prerelease=False), dict(id=12), dict(tag_name='v1.1.1-nightly'),
                       dict(published_at=None), dict(assets=assets[:-1]), dict(assets=assets + assets),
                       dict(assets=[dict(assets[0], size=0)] + assets[1:]),
                       dict(assets=[dict(assets[0], state='new')] + assets[1:]), None):
            with self.subTest(change=change):
                self.public = None if change is None else dict(self.release, **change)
                self.assertIsNone(cut.public_version(SHA, 'reader'))

    def test_desktop_waits_without_dispatch_and_never_falls_back(self):
        with patch.object(cut.time, 'monotonic', side_effect=[0, 0, 1199, 1200]):
            self.pause.side_effect = None
            with self.assertRaises(TimeoutError):
                cut.desktop_release()
            self.pause.assert_called_once_with(1)
        self.releases = [self.release]
        self.assertEqual(cut.desktop_release(), (VERSION, SHA))
        self.assertEqual(self.sent, 0)
        self.assertTrue(all(c.args[1] in (None, 'reader') for c in self.api.call_args_list))

    def test_catalog_must_be_ready_for_the_same_build(self):
        catalog = dict(name='ui-catalog', expired=False, size_in_bytes=10, workflow_run=dict(head_sha=SHA))
        self.api.side_effect = [cut.TemporaryFailure(), dict(artifacts=[
            dict(catalog, expired=True), dict(catalog, size_in_bytes=0), dict(catalog, workflow_run=dict(head_sha=OTHER))]),
            dict(artifacts=[catalog]), self.reply(HEAD, 'reader')]
        self.pause.side_effect = None
        cut.wait_catalog(SHA)
        self.assertEqual(self.pause.call_count, 2)
        self.assertEqual(self.api.call_args.args, (HEAD, 'reader'))

    def test_lost_dispatch_response_is_not_retried(self):
        def uncertain(path, token):
            result = self.reply(path, token)
            if path == cut.DISPATCH:
                raise cut.TemporaryFailure()
            return result

        self.api.side_effect = uncertain
        cut.main()
        self.assertEqual(self.sent, 1)
        self.assertEqual(self.api.call_args_list[-2].args, (PUBLIC, None))


class Transport(unittest.TestCase):
    def test_malformed_header_rejected_before_transport(self):
        with patch.object(cut.urllib.request, 'build_opener') as opener:
            with self.assertRaisesRegex(ValueError, '^Malformed GitHub credential$'):
                cut.api(HEAD, 'sensitive\nvalue')
            opener.assert_not_called()

    def test_fixed_ref_and_no_redirect_or_error_body_disclosure(self):
        with patch.object(cut.urllib.request, 'build_opener') as opener:
            send = opener.return_value.open
            for status in (200, 204):
                send.return_value.__enter__.return_value.status = status
                cut.api(cut.DISPATCH, 'dedicated')
                req = send.call_args.args[0]
                self.assertEqual(req.data, b'{"ref":"nightly"}')
                self.assertEqual(req.full_url, cut.API + cut.DISPATCH)
                self.assertIsNone(opener.call_args.args[0].redirect_request(req))
            send.side_effect = urllib.error.HTTPError(cut.API, 403, 'sensitive', {}, io.BytesIO(b'sensitive'))
            with self.assertRaisesRegex(RuntimeError, r'^GitHub request refused \(403\)$'):
                cut.api(cut.DISPATCH, 'dedicated')
            for headers in ({'X-RateLimit-Remaining': '0'}, {'Retry-After': '60'}):
                send.side_effect = urllib.error.HTTPError(cut.API, 403, 'limited', headers, io.BytesIO())
                with self.assertRaises(cut.TemporaryFailure):
                    cut.api(PUBLIC, None)


class Selection(unittest.TestCase):
    def test_scheduled_gate_and_manual_and_matrix_isolation(self):
        lab = Mock(LOGS='/results/cluster', CONFIG={'nightly': []})
        evidence, matrix, desktop = Mock(), Mock(), Mock()
        modules = {'tools.lab': desktop, 'evidence': evidence, 'matrix': matrix, 'private': Mock(), 'report': Mock()}
        env = dict(REQUIRE_DAILY_CUT='yes', NIGHTLY_LIVE='yes', NIGHTLY_PUBLISH='yes', NIGHTLY='/results/cluster')
        with patch.dict(sys.modules, modules), patch.dict(os.environ, env, clear=True), patch.object(sys, 'path', sys.path[:]), \
                patch.object(sys, 'argv', ['nightly.py']), patch.object(sys, 'dont_write_bytecode', True), \
                patch.object(cut, 'desktop_release', return_value=(VERSION, SHA)) as gate:
            controller = runpy.run_path(str(Path(__file__).with_name('nightly.py')))
            main = controller['main']
            run = controller['run']
            main.__globals__.update(lab=lab, newest=Mock(return_value=VERSION), run=Mock())
            main()
            self.assertEqual(evidence.scheduled.call_args.kwargs, dict(expected=SHA))
            evidence.scheduled.call_args.args[-1](VERSION, 'folder')
            main.__globals__['run'].assert_called_once_with(VERSION, 'folder', SHA)
            sys.argv.append(VERSION)
            with self.assertRaisesRegex(ValueError, 'Only scheduled'):
                main()
            sys.argv.pop()
            os.environ['E2E_TIER'] = 'weekly'
            main()
            matrix.main.assert_called_once()
            del os.environ['E2E_TIER'], os.environ['REQUIRE_DAILY_CUT']
            main()
            main.__globals__['newest'].assert_called_once()
            gate.assert_called_once()

            lab.CONFIG = {'nightly': [('desktop', 'deb')], 'registry': 'registry.invalid'}
            lab.has_image.return_value = True
            lab.Failed = RuntimeError
            providers = Mock()
            receipt = {'cells': {'flow': {'observedBuild': OTHER}}}
            main.__globals__.update(providers=providers, row=Mock(return_value=receipt),
                                    recording=Mock(return_value=receipt))
            with self.assertRaisesRegex(RuntimeError, 'admitted nightly'):
                run(VERSION, 'folder', SHA)
            providers.assert_not_called()
