"""Offline admission and dispatch checks. All GitHub responses are synthetic."""
import base64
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
RELEASE = cut.Release(VERSION, SHA, '2026-12-26T12:00:00Z')
HEAD = '/git/ref/heads/nightly'
PUBLIC = '/releases/tags/' + TAG


class HarnessPin(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'GH_TOKEN': 'reader'}, clear=True))

    def test_only_a_valid_mismatch_prints_a_reminder(self):
        reminder = (f'Harness pin differs from put.gd nightly (lab {SHA}, app {OTHER}). '
                    'Review the difference before updating nightly/harness.rev.\n')
        for pin, expected in ((SHA, ''), (OTHER, reminder)):
            with self.subTest(pin=pin):
                source = base64.encodebytes(f"PIN = '{pin}'\n".encode()).decode()
                with patch.object(cut, 'api', return_value=dict(encoding='base64', content=source)) as api, \
                        patch('sys.stdout', new_callable=io.StringIO) as output:
                    cut.remind_harness_pin(SHA)
                self.assertEqual(output.getvalue(), expected)
                api.assert_called_once_with('/contents/tools/maintenance/harness.py?ref=nightly', 'reader')

    def test_invalid_response_and_fetch_failure_do_not_raise(self):
        ambiguous = base64.b64encode(f"PIN = '{SHA}'\nPIN = '{OTHER}'\n".encode()).decode()
        for response in (dict(encoding='base64', content='!'), dict(encoding='base64', content=ambiguous),
                         dict(encoding='none', content=''), cut.TemporaryFailure('unavailable'),
                         RuntimeError('GitHub request refused (404)')):
            with self.subTest(response=response), patch.object(cut, 'api', side_effect=[response]), \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                cut.remind_harness_pin(SHA)
                self.assertEqual(output.getvalue().strip(), 'Could not compare the reviewed harness pin with put.gd nightly')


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
        self.tip = OTHER
        self.kube = self.enterContext(patch.object(cut, 'cut_active', return_value=False))

    def fake_clock(self):
        clock = self.enterContext(patch.object(cut.time, 'monotonic', return_value=0))

        def advance(seconds):
            clock.return_value += seconds

        self.pause.side_effect = advance
        return clock

    def reply(self, path, token):
        if path == PUBLIC:
            self.assertIsNone(token)
            return self.public
        self.assertIn(token, ('reader', 'dedicated'))
        if path == '/actions/workflows/nightly.yml/runs?branch=nightly&per_page=30':
            return dict(workflow_runs=self.active)
        if path == HEAD:
            self.tip = self.heads.pop(0)
            return dict(ref='refs/heads/nightly', object=dict(type='commit', sha=self.tip))
        if path == '/git/ref/tags/' + TAG:
            return dict(ref='refs/tags/' + TAG, object=dict(type='commit', sha=self.tag_sha))
        if path == '/releases?per_page=10&page=1':
            return self.releases[:10]
        if path == '/releases?per_page=10&page=2':
            return self.releases[10:20]
        if path == '/actions/workflows/ci.yml/runs?event=push&branch=nightly&head_sha=' + self.tip:
            return dict(workflow_runs=self.runs)
        if path == '/actions/runs/123/attempts/2/jobs?per_page=100':
            return dict(total_count=len(self.jobs), jobs=self.jobs)
        if path == '/actions/workflows/nightly.yml/runs?branch=nightly&head_sha=' + self.tip:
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
        self.assertEqual(len(self.heads), 1)
        self.assertEqual(self.api.call_args.args, (PUBLIC, None))

    def test_existing_release_or_inflight_job_does_not_dispatch(self):
        self.releases = [self.release]
        cut.main()
        self.heads = [SHA, SHA, SHA]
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
        self.assertEqual(cut.desktop_release(), RELEASE)

    def test_missing_then_running_push_waits_for_latest_green_attempt(self):
        self.heads = [SHA] * 5
        self.runs = []

        def advance(seconds):
            self.assertEqual(seconds, 60)
            if not self.runs:
                self.runs = [dict(self.run_info, run_number=98),
                             dict(self.run_info, status='in_progress', conclusion=None)]
            else:
                self.runs = [self.run_info]

        self.pause.side_effect = advance
        cut.main()
        self.assertEqual(self.pause.call_count, 2)
        self.assertEqual(self.sent, 1)

    def test_new_tip_does_not_restart_ci_deadline(self):
        self.heads = [SHA] * 59 + [OTHER]
        self.runs = []
        clock = self.fake_clock()
        with self.assertRaisesRegex(TimeoutError, 'nightly push CI'):
            cut.main()
        self.assertEqual(clock.return_value, 3600)
        self.assertEqual(self.heads, [])
        self.assertEqual(self.sent, 0)

    def test_recheck_for_publication_or_active_workflow_after_ci(self):
        for published in (True, False):
            with self.subTest(published=published):
                self.heads = [SHA, SHA, SHA]
                self.releases = []

                def during_ci(path, token):
                    result = self.reply(path, token)
                    if path.endswith('/jobs?per_page=100'):
                        if published:
                            self.releases = [self.release]
                        else:
                            self.active = [dict(status='queued')]
                    return result

                self.api.side_effect = during_ci
                self.pause.side_effect = lambda _: self.releases.append(self.release)
                cut.main()
                self.assertEqual(self.sent, 0)

    def test_failed_or_unrelated_push(self):
        for change in (dict(event='pull_request'), dict(head_sha=OTHER), dict(head_branch='main'),
                       dict(repository={'full_name': 'elsewhere'}), dict(head_repository={'full_name': 'elsewhere'}),
                       dict(status='queued', conclusion=None, head_sha=OTHER), dict(conclusion='failure'),
                       dict(conclusion='cancelled'), dict(path='other.yml')):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.heads = [SHA, SHA]
                self.runs = [self.run_info, dict(self.run_info, run_number=100, **change)]
                cut.main()
        self.assertEqual(self.sent, 0)

    def test_missing_ambiguous_or_failed_job(self):
        for jobs in ([], [self.job] * 2, [dict(self.job, head_sha=OTHER)], [dict(self.job, conclusion='cancelled')],
                     [dict(self.job, status='queued')], [dict(self.job, name='Other')]):
            with self.subTest(jobs=jobs), self.assertRaises(RuntimeError):
                self.heads = [SHA, SHA]
                self.jobs = jobs
                cut.main()
        self.assertEqual(self.sent, 0)

    def test_superseded_failure_follows_new_push_before_dispatch(self):
        self.heads = [SHA, OTHER, OTHER, OTHER]
        self.runs = [dict(self.run_info, conclusion='cancelled')]

        def new_push(_):
            self.assertEqual(self.sent, 0)
            self.runs = [dict(self.run_info, head_sha=OTHER)]
            self.jobs = [dict(self.job, head_sha=OTHER)]
            self.tag_sha = OTHER

        self.pause.side_effect = new_push
        cut.main()
        self.pause.assert_called_once_with(60)
        self.assertEqual(self.sent, 1)
        self.assertEqual(self.heads, [])

    def test_branch_move_before_dispatch_requires_new_green_push(self):
        self.heads = [SHA] + [OTHER] * 5

        def new_push(_):
            self.assertEqual(self.sent, 0)
            self.run_info['head_sha'] = self.job['head_sha'] = self.tag_sha = OTHER
            self.runs = [] if self.pause.call_count == 1 else [self.run_info]

        self.pause.side_effect = new_push
        cut.main()
        self.assertEqual(self.pause.call_count, 2)
        self.assertEqual(self.sent, 1)

    def test_desktops_take_published_commit_even_after_a_merge(self):
        self.heads = []
        self.releases = [self.release]
        self.assertEqual(cut.desktop_release(), RELEASE)
        self.pause.assert_not_called()
        self.assertEqual(self.sent, 0)
        self.assertTrue(all(c.args[1] in (None, 'reader') for c in self.api.call_args_list))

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

    def test_incomplete_upload_does_not_hide_previous_public_release(self):
        self.releases = [dict(self.release, id=12, published_at='2026-12-27T12:00:00Z',
                              tag_name='v26.1227.11851-nightly'), self.release]
        def partial(path, token):
            if path == '/git/ref/tags/v26.1227.11851-nightly':
                return dict(ref='refs/tags/v26.1227.11851-nightly', object=dict(type='commit', sha=OTHER))
            if path == '/releases/tags/v26.1227.11851-nightly':
                return dict(self.releases[0], assets=[])
            return self.reply(path, token)

        self.api.side_effect = partial
        self.assertEqual(cut.desktop_release(), RELEASE)

    def test_desktops_wait_only_while_cut_or_workflow_active(self):
        self.kube.side_effect = [True, False, False]
        self.active = [dict(status='in_progress')]
        def publish(_):
            if self.pause.call_count == 2:
                self.active.clear()
                self.releases = [self.release]

        self.pause.side_effect = publish
        self.assertEqual(cut.desktop_release(), RELEASE)
        self.assertEqual(self.pause.call_count, 2)

    def test_transient_status_failure_does_not_select_an_old_release(self):
        self.api.side_effect = [cut.TemporaryFailure(), dict(workflow_runs=[dict(status='queued')]),
                                dict(workflow_runs=[])]
        clock = self.fake_clock()
        with patch.object(cut, 'latest_public', return_value=RELEASE) as latest:
            self.assertEqual(cut.desktop_release(), RELEASE)
        self.assertEqual(clock.return_value, 120)
        latest.assert_called_once_with('reader')

    def test_permanent_status_failure_falls_back_without_waiting(self):
        self.api.side_effect = RuntimeError('refused')
        with patch.object(cut, 'latest_public', return_value=RELEASE):
            self.assertEqual(cut.desktop_release(), RELEASE)
        self.pause.assert_not_called()

    def test_desktop_retries_release_lookup_after_full_status_wait(self):
        self.active = [dict(status='queued')]
        clock = self.fake_clock()
        with patch.object(cut, 'latest_public', side_effect=[cut.TemporaryFailure(), RELEASE]) as latest:
            self.assertEqual(cut.desktop_release(), RELEASE)
        self.assertEqual(clock.return_value, 21 * 60)
        self.assertEqual(latest.call_count, 2)
        self.assertEqual(self.sent, 0)

    def test_status_and_selection_retries_are_bounded(self):
        self.api.side_effect = cut.TemporaryFailure()
        clock = self.fake_clock()
        with self.assertRaisesRegex(TimeoutError, 'public nightly'):
            cut.desktop_release()
        self.assertEqual(self.kube.call_count, 20)
        self.assertEqual(clock.return_value, 23 * 60)

    def test_permanent_selection_failure_is_not_retried(self):
        with patch.object(cut, 'latest_public', side_effect=RuntimeError('refused')):
            with self.assertRaisesRegex(RuntimeError, 'refused'):
                cut.desktop_release()
        self.pause.assert_not_called()

    def test_status_read_failure_does_not_prevent_selection(self):
        self.kube.side_effect = OSError()
        self.releases = [self.release]
        self.assertEqual(cut.desktop_release(), RELEASE)
        self.public = None
        with self.assertRaisesRegex(RuntimeError, 'No complete public'):
            cut.desktop_release()

    def test_catalog_must_be_ready_for_the_same_build(self):
        catalog = dict(name='ui-catalog', expired=False, size_in_bytes=10, workflow_run=dict(head_sha=SHA))
        self.api.side_effect = [cut.TemporaryFailure(), dict(artifacts=[
            dict(catalog, expired=True), dict(catalog, size_in_bytes=0), dict(catalog, workflow_run=dict(head_sha=OTHER))]),
            dict(artifacts=[catalog])]
        self.pause.side_effect = None
        cut.wait_catalog(SHA)
        self.assertEqual(self.pause.call_count, 2)
        self.assertEqual(self.api.call_count, 3)

    def test_lost_dispatch_response_is_not_retried(self):
        def uncertain(path, token):
            result = self.reply(path, token)
            if path == cut.DISPATCH:
                raise cut.TemporaryFailure()
            return result

        self.api.side_effect = uncertain
        cut.main()
        self.assertEqual(self.sent, 1)
        self.assertEqual(self.api.call_args.args, (PUBLIC, None))


class Transport(unittest.TestCase):
    def test_cronjob_uses_projected_account_with_no_redirects_or_proxy(self):
        root = Path('/var/run/secrets/kubernetes.io/serviceaccount')
        with patch.object(Path, 'read_text', autospec=True, return_value='synthetic\n') as read, \
                patch.object(cut.ssl, 'create_default_context') as context, \
                patch.object(cut.urllib.request, 'HTTPSHandler') as https, \
                patch.object(cut.urllib.request, 'build_opener') as opener:
            send = opener.return_value.open
            send.return_value.__enter__.return_value = io.BytesIO(b'{"status":{"active":[{}]}}')
            self.assertTrue(cut.cut_active())
            read.assert_called_once_with(root / 'token')
            context.assert_called_once_with(cafile=str(root / 'ca.crt'))
            https.assert_called_once_with(context=context.return_value)
            proxy, redirect, handler = opener.call_args.args
            self.assertEqual(proxy.proxies, {})
            self.assertIs(handler, https.return_value)
            req = send.call_args.args[0]
            self.assertEqual(req.get_method(), 'GET')
            self.assertEqual(req.full_url, 'https://kubernetes.default.svc/apis/batch/v1/namespaces/nightly/cronjobs/daily-cut')
            self.assertEqual(req.get_header('Authorization'), 'Bearer synthetic')
            self.assertIsNone(redirect.redirect_request(req))
            self.assertEqual(send.call_args.kwargs, dict(timeout=10))
            for code in (429, 503):
                send.side_effect = urllib.error.HTTPError(req.full_url, code, 'busy', {}, io.BytesIO())
                with self.assertRaises(cut.TemporaryFailure):
                    cut.cut_active()
            send.side_effect = urllib.error.HTTPError(req.full_url, 403, 'denied', {}, io.BytesIO())
            with patch.object(cut, 'api', return_value=dict(workflow_runs=[])) as github:
                self.assertFalse(cut.publishing('reader'))
                github.assert_called_once()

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
        modules = {'tools.lab': desktop, 'evidence': evidence, 'matrix': matrix, 'private': Mock()}
        env = dict(WAIT_FOR_DAILY_CUT='yes', NIGHTLY_LIVE='yes', NIGHTLY_PUBLISH='yes', NIGHTLY='/results/cluster')
        with patch.dict(sys.modules, modules), patch.dict(os.environ, env, clear=True), patch.object(sys, 'path', sys.path[:]), \
                patch.object(sys, 'argv', ['nightly.py']), patch.object(sys, 'dont_write_bytecode', True), \
                patch.object(cut, 'desktop_release', return_value=RELEASE) as gate, \
                patch.object(cut, 'remind_harness_pin') as remind:
            reviewed = Path(__file__).with_name('harness.rev').read_text().strip()
            controller = runpy.run_path(str(Path(__file__).with_name('nightly.py')))
            main = controller['main']
            run = controller['run']
            main.__globals__.update(lab=lab, newest=Mock(return_value=VERSION), run=Mock())
            gate.return_value = RELEASE._replace(published_at='2026-02-30T00:00:00Z')
            with self.assertRaises(ValueError):
                main()
            evidence.scheduled.assert_not_called()
            main.__globals__['run'].assert_not_called()
            remind.assert_not_called()
            gate.reset_mock()
            gate.return_value = RELEASE
            main()
            remind.assert_called_once_with(reviewed)
            remind.reset_mock()
            self.assertEqual(evidence.scheduled.call_args.kwargs, dict(expected=SHA))
            evidence.scheduled.call_args.args[-1](VERSION, 'folder')
            main.__globals__['run'].assert_called_once_with(VERSION, 'folder', RELEASE)
            sys.argv.append(VERSION)
            with self.assertRaisesRegex(ValueError, 'Only scheduled'):
                main()
            sys.argv.pop()
            os.environ['E2E_TIER'] = 'weekly'
            main()
            matrix.main.assert_called_once()
            remind.assert_not_called()
            del os.environ['E2E_TIER'], os.environ['WAIT_FOR_DAILY_CUT']
            main()
            remind.assert_called_once_with(reviewed)
            main.__globals__['newest'].assert_called_once()
            self.assertIsNone(evidence.scheduled.call_args.kwargs['expected'])
            gate.assert_called_once()

            lab.CONFIG = {'nightly': [('desktop', 'deb')], 'registry': 'registry.invalid'}
            lab.has_image.return_value = True
            lab.Failed = RuntimeError
            providers = Mock()
            receipt = {'cells': {'flow': {'observedBuild': OTHER}}}
            main.__globals__.update(providers=providers, row=Mock(return_value=receipt),
                                    recording=Mock(return_value=receipt), McpTests=Mock())
            tests = main.__globals__['McpTests'].return_value.result
            tests.return_value = receipt['cells']['flow']
            with self.assertRaisesRegex(RuntimeError, 'published nightly'):
                run(VERSION, 'folder', RELEASE)
            providers.assert_not_called()

            receipt['cells']['flow']['observedBuild'] = SHA
            lab.has_image.return_value = False
            with patch.object(cut, 'wait_catalog') as catalog, patch('subprocess.run') as download:
                result = run(VERSION, 'folder', RELEASE)
            self.assertEqual(result['published_at'], RELEASE.published_at)
            self.assertEqual(result['build'], SHA)
            self.assertEqual(result['mcp'], dict(observedBuild=SHA))
            catalog.assert_called_once_with(SHA)
            download.assert_called_once()

            lab.has_image.return_value = True
            desktop.nightly_desktops.cell.return_value = dict(status='not_run')
            tests.return_value = dict(status='green', observedBuild=OTHER)
            self.assertEqual(run(VERSION, 'folder', RELEASE)['mcp']['status'], 'not_run')
