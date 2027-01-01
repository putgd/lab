"""Offline unit tests for the daily five-file Google Drive batch check."""
import contextlib
import email.message
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import urllib.response

import private
import report
from providers import drives


loader = importlib.machinery.SourceFileLoader('provider_run_gdrive', str(Path(__file__).with_name('providers') / 'run'))
runner = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(runner)


def gdrive_profile(profile_id='prof-gdrive', **overrides):
    settings = {
        'shareByDefault': True,
        'folderId': 'folder-nightly-123',
        'folderName': 'put.gd Nightly Tests',
        'accountId': 'acct-synthetic',
    }
    settings.update(overrides)
    return {
        'id': profile_id,
        'provider': 'google-drive',
        'credentials': {'mode': 'keychain'},
        'settings': settings,
    }


def fake_http_response(url, code, body=b'', location=None):
    headers = email.message.Message()
    if location is not None:
        headers['Location'] = location
    resp = urllib.response.addinfourl(io.BytesIO(body), headers, url, code)
    resp.msg = 'Redirect' if 300 <= code < 400 else ('OK' if code == 200 else 'Error')
    return resp


class FakeSession:
    def __init__(self, profile=None, *, marker=None, item_order=None, clip_order=None,
                 duplicate_link=False, op_state='completed', delete_outcomes=None,
                 bad_target=None):
        self.profile = profile or gdrive_profile()
        self.marker = marker
        self.item_order = item_order
        self.clip_order = clip_order
        self.duplicate_link = duplicate_link
        self.op_state = op_state
        self.delete_outcomes = list(delete_outcomes) if delete_outcomes is not None else []
        self.bad_target = bad_target
        self.calls = []
        self.uploaded_paths = []
        self.uploaded_digests = []
        self.marker_at_detail = None
        self.prepare_ids = []
        self.confirm_ids = []
        self.links = [f'https://drive.google.com/file/d/SYNTH-LINK-{i}/view?usp=sharing' for i in range(5)]
        self.drive_names = [f'DriveRecord-{i}.png' for i in range(5)]
        self.ids = [f'hist-{i}' for i in range(5)]
        self.last_delete_ids = []

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == 'settings.get':
            return {'document': {'profiles': [self.profile]}}
        if method == 'upload.files':
            paths = list(params['paths'])
            self.uploaded_paths = paths
            self.uploaded_digests = []
            for p in paths:
                raw = Path(p).read_bytes()
                assert raw.startswith(b'\x89PNG\r\n\x1a\n'), 'expected PNG payload'
                self.uploaded_digests.append(hashlib.sha256(raw).hexdigest())
            return {'operationId': 'op-batch-1'}
        if method == 'operation.inspect':
            order = list(range(len(self.uploaded_paths))) if self.item_order is None else list(self.item_order)
            items = [{'uploadStatus': 'uploaded', 'artifact': {'id': self.ids[i]}} for i in order]
            clip_idx = order if self.clip_order is None else list(self.clip_order)
            clip_links = [self.links[0 if (self.duplicate_link and i == 4) else i] for i in clip_idx]
            return {'state': self.op_state, 'settling': False, 'items': items, 'clipboardText': '\n'.join(clip_links)}
        if method == 'history.list':
            return {'records': []}
        if method == 'history.detail':
            if self.marker is not None and self.marker_at_detail is None and self.marker.exists():
                self.marker_at_detail = json.loads(self.marker.read_text())
            idx = self.ids.index(params['id'])
            link = self.links[0] if (self.duplicate_link and idx == 4) else self.links[idx]
            digest = self.uploaded_digests[idx]
            return {
                'operationId': 'op-batch-1',
                'sha256': digest,
                'shareStatus': 'shared',
                'link': link,
                'receipt': {
                    'destination': {'providerId': 'google-drive', 'profileId': self.profile['id']},
                    'directUrl': link,
                    'objectReference': {'sha256': digest, 'name': self.drive_names[idx]},
                },
            }
        if method == 'delete.prepare':
            req_ids = list(params['ids'])
            self.prepare_ids.append(req_ids)
            if self.bad_target == 'foreign_id':
                targets = [{'historyId': 'foreign-999',
                            'receipt': {'destination': {'providerId': 'google-drive', 'profileId': self.profile['id']}}}]
            elif self.bad_target == 'wrong_profile':
                targets = [{'historyId': hid,
                            'receipt': {'destination': {'providerId': 'google-drive', 'profileId': 'other-profile'}}}
                           for hid in req_ids]
            elif self.bad_target == 'wrong_provider':
                targets = [{'historyId': hid,
                            'receipt': {'destination': {'providerId': 'dropbox', 'profileId': self.profile['id']}}}
                           for hid in req_ids]
            else:
                targets = [{'historyId': hid,
                            'receipt': {'destination': {'providerId': 'google-drive', 'profileId': self.profile['id']}}}
                           for hid in req_ids]
            return {'acknowledgement': 'ack-1', 'targets': targets}
        if method == 'delete.confirm':
            assert params['acknowledgement'] == 'ack-1'
            self.last_delete_ids = list(params['ids'])
            self.confirm_ids.append(list(params['ids']))
            return {'deleteOperationId': f'del-{len(self.confirm_ids)}'}
        if method == 'delete.inspect':
            if self.delete_outcomes:
                state, status_map = self.delete_outcomes.pop(0)
            else:
                state, status_map = 'completed', {hid: 'removed' for hid in self.last_delete_ids}
            return {'state': state, 'items': [{'historyId': hid, 'status': status_map.get(hid, 'unknown')}
                                              for hid in self.last_delete_ids]}
        raise AssertionError(f'Unexpected call: {method}')


def wait_now(fn, seconds=240):
    answer = fn()
    assert answer
    return answer


class GoogleDriveBatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.recovery = Path(tmp.name)
        self.marker = self.recovery / 'google-drive-batch'

    def test_happy_path_ordered_links_exact_delete_and_zero_url_leak(self):
        session = FakeSession(marker=self.marker)
        opened = []

        def fake_https_open(handler, req):
            headers = {k.lower(): v for k, v in req.header_items()}
            self.assertNotIn('cookie', headers)
            self.assertNotIn('authorization', headers)
            opened.append(req.full_url)
            idx = session.links.index(req.full_url)
            body = f'<html><title>{session.drive_names[idx]} - Google Drive</title></html>'.encode('utf-8')
            return fake_http_response(req.full_url, 200, body)

        out, err = io.StringIO(), io.StringIO()
        setup = lambda pid, method, **kw: {'state': 'completed'}
        with patch.object(drives, 'RECOVERY', self.recovery), \
             patch.dict(os.environ, {'http_proxy': '', 'https_proxy': '', 'HTTP_PROXY': '', 'HTTPS_PROXY': ''}), \
             patch.object(urllib.request.HTTPSHandler, 'https_open', fake_https_open), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            verdict = drives.destination('google-drive-batch', session.call, setup, None, wait_now)

        self.assertEqual(verdict, 'passed')
        self.assertEqual(len(session.uploaded_paths), 5)
        self.assertEqual(len(set(session.uploaded_digests)), 5)
        self.assertEqual(session.marker_at_detail, {'ids': session.ids})
        self.assertEqual(opened, session.links)
        self.assertEqual(session.prepare_ids, [session.ids])
        self.assertEqual(session.confirm_ids, [session.ids])
        self.assertFalse(self.marker.exists())
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(err.getvalue(), '')
        for text in (verdict, out.getvalue(), err.getvalue()):
            self.assertNotIn('SYNTH-LINK-', text)
            self.assertNotIn('drive.google.com', text)

    def test_rejects_reordered_duplicate_or_private_links_and_still_deletes_exact_five(self):
        cases = [
            ('reordered_items', dict(item_order=[0, 2, 1, 3, 4]), ['yes'] * 5),
            ('reordered_clipboard', dict(clip_order=[0, 1, 3, 2, 4]), ['yes'] * 5),
            ('duplicate_link', dict(duplicate_link=True), ['yes'] * 5),
            ('unauthenticated_denied', {}, ['yes', 'yes', 'no', 'yes', 'yes']),
        ]
        setup = lambda pid, method, **kw: {'state': 'completed'}
        for label, kwargs, reach in cases:
            with self.subTest(case=label):
                session = FakeSession(marker=self.marker, **kwargs)
                expected_ids = [session.ids[i] for i in kwargs.get('item_order', range(5))]
                with patch.object(drives, 'RECOVERY', self.recovery), \
                     patch.object(drives, '_public_reachable', side_effect=reach):
                    verdict = drives.destination('google-drive-batch', session.call, setup, None, wait_now)
                self.assertEqual(verdict, 'failed')
                self.assertEqual(session.confirm_ids, [expected_ids])
                self.assertFalse(self.marker.exists())

        # Swapped links: all 5 links are distinct, public, and in clipboard order,
        # but files 1 and 2 received each other's Drive link -> must fail and delete exact five.
        session = FakeSession(marker=self.marker)
        session.links[1], session.links[2] = session.links[2], session.links[1]
        page_by_url = {
            f'https://drive.google.com/file/d/SYNTH-LINK-{i}/view?usp=sharing':
                f'<html><title>{session.drive_names[i]} - Google Drive</title></html>'.encode('utf-8')
            for i in range(5)
        }
        clock = [0.0]

        def fake_sleep(dt):
            clock[0] += dt

        with patch.object(drives, 'RECOVERY', self.recovery), \
             patch.dict(os.environ, {'http_proxy': '', 'https_proxy': '', 'HTTP_PROXY': '', 'HTTPS_PROXY': ''}), \
             patch.object(drives.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(drives.time, 'sleep', side_effect=fake_sleep), \
             patch.object(urllib.request.HTTPSHandler, 'https_open',
                          lambda h, r: fake_http_response(r.full_url, 200, page_by_url[r.full_url])):
            verdict = drives.destination('google-drive-batch', session.call, setup, None, wait_now)
        self.assertEqual(verdict, 'failed')
        self.assertEqual(session.confirm_ids, [session.ids])
        self.assertFalse(self.marker.exists())

    def test_unauthenticated_link_check_public_redirect_errors_and_no_url_leak(self):
        secret_url = 'https://drive.google.com/file/d/SECRET-FILE-ID-99/view?usp=sharing'
        content_url = 'https://drive.usercontent.google.com/download?id=SECRET-FILE-ID-99'
        login_url = 'https://accounts.google.com/ServiceLogin?continue=' + secret_url
        drive_name = 'DriveRecord-99.png'

        def run_check(handler_fn, url=secret_url, name=drive_name):
            out, err = io.StringIO(), io.StringIO()
            clock = [0.0]

            def fake_sleep(dt):
                clock[0] += dt

            with patch.dict(os.environ, {'http_proxy': '', 'https_proxy': '', 'HTTP_PROXY': '', 'HTTPS_PROXY': ''}), \
                 patch.object(drives.time, 'monotonic', side_effect=lambda: clock[0]), \
                 patch.object(drives.time, 'sleep', side_effect=fake_sleep), \
                 patch.object(urllib.request.HTTPSHandler, 'https_open', handler_fn), \
                 contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                answer = drives._public_reachable(url, name)
            self.assertIn(answer, ('yes', 'no'))
            self.assertEqual(out.getvalue(), '')
            self.assertEqual(err.getvalue(), '')
            self.assertNotIn('SECRET-FILE-ID-99', answer + out.getvalue() + err.getvalue())
            return answer, clock[0]

        # Direct public 200 containing the Drive filename without cookies or auth headers -> yes.
        seen = []

        def public_200(handler, req):
            headers = {k.lower(): v for k, v in req.header_items()}
            self.assertNotIn('cookie', headers)
            self.assertNotIn('authorization', headers)
            seen.append(req.full_url)
            return fake_http_response(req.full_url, 200, f'<html><title>{drive_name} - Google Drive</title></html>'.encode())

        answer, elapsed = run_check(public_200)
        self.assertEqual(answer, 'yes')
        self.assertEqual(elapsed, 0.0)
        self.assertEqual(seen, [secret_url])

        # Reads up to 1 MB (name past 4 KB matches; name past 1 MB does not).
        body_500k = (b' ' * (500 * 1024)) + f'<title>{drive_name}</title>'.encode()
        self.assertEqual(run_check(lambda h, r: fake_http_response(r.full_url, 200, body_500k))[0], 'yes')
        body_over_1m = (b' ' * (1024 * 1024 + 64)) + f'<title>{drive_name}</title>'.encode()
        self.assertEqual(run_check(lambda h, r: fake_http_response(r.full_url, 200, body_over_1m))[0], 'no')

        # Status 200 "Request access" page without the file's name -> retries up to 30 s, returns no.
        req_access_calls = []

        def request_access_200(handler, req):
            req_access_calls.append(req.full_url)
            return fake_http_response(req.full_url, 200, b'<html><title>Google Drive - Access Denied</title><body>Request access</body></html>')

        answer, elapsed = run_check(request_access_200)
        self.assertEqual(answer, 'no')
        self.assertEqual(elapsed, 30.0)
        self.assertGreater(len(req_access_calls), 1)

        # Transient private/403 then public within 30 s -> retries and returns yes.
        attempts = [0]

        def eventual_public(handler, req):
            attempts[0] += 1
            if attempts[0] == 1:
                return fake_http_response(req.full_url, 200, b'<html><body>Request access</body></html>')
            if attempts[0] == 2:
                return fake_http_response(req.full_url, 403, b'denied')
            return fake_http_response(req.full_url, 200, f'<html><title>{drive_name} - Google Drive</title></html>'.encode())

        answer, elapsed = run_check(eventual_public)
        self.assertEqual(answer, 'yes')
        self.assertEqual(attempts[0], 3)
        self.assertEqual(elapsed, 4.0)

        # Redirect to drive.usercontent.google.com returning 200 with filename -> yes.
        seen.clear()

        def redirect_to_content(handler, req):
            seen.append(req.full_url)
            if req.full_url == secret_url:
                return fake_http_response(req.full_url, 302, b'', location=content_url)
            return fake_http_response(req.full_url, 200, f'<html>{drive_name}</html>'.encode())

        self.assertEqual(run_check(redirect_to_content)[0], 'yes')
        self.assertEqual(seen, [secret_url, content_url])

        # Redirect to accounts.google.com -> no, and never requests accounts.google.com.
        seen.clear()

        def redirect_to_login(handler, req):
            seen.append(req.full_url)
            return fake_http_response(req.full_url, 302, b'', location=login_url)

        self.assertEqual(run_check(redirect_to_login)[0], 'no')
        self.assertTrue(all(u == secret_url for u in seen))

        # HTTP 403 and 404 -> no.
        for status in (403, 404):
            with self.subTest(status=status):
                self.assertEqual(run_check(lambda h, r, s=status: fake_http_response(r.full_url, s, b'denied'))[0], 'no')

        # Network/URL error containing URL -> no, never leaks URL.
        def raise_url_error(handler, req):
            raise urllib.error.URLError(f'blocked {secret_url}')

        self.assertEqual(run_check(raise_url_error)[0], 'no')

        # Non-HTTPS / non-Google-Drive / credentialed URL / empty name -> no without hitting network.
        for bad_url in ('http://drive.google.com/file/d/x/view',
                        'https://accounts.google.com/ServiceLogin',
                        'https://user:pass@drive.google.com/file/d/x/view',
                        'https://example.invalid/file'):
            with self.subTest(bad_url=bad_url):
                self.assertEqual(run_check(lambda h, r: self.fail('should not open'), url=bad_url)[0], 'no')
        self.assertEqual(run_check(lambda h, r: self.fail('should not open'), name='')[0], 'no')

    def test_unconfirmed_delete_recovery_retains_only_unconfirmed_ids_and_recovers_next_run(self):
        session = FakeSession(
            marker=self.marker,
            delete_outcomes=[
                ('partial', {'hist-0': 'removed', 'hist-1': 'failed', 'hist-2': 'removed',
                             'hist-3': 'unknown', 'hist-4': 'already_missing'}),
                ('partial', {'hist-1': 'removed', 'hist-3': 'failed'}),
                ('completed', {'hist-3': 'already_missing'}),
            ],
        )
        setup = lambda pid, method, **kw: {'state': 'completed'}

        with patch.object(drives, 'RECOVERY', self.recovery), \
             patch.object(runner, 'RECOVERY', self.recovery), \
             patch.object(drives, '_public_reachable', return_value='yes'), \
             patch.object(runner, 'call', side_effect=session.call), \
             patch.object(runner, 'setup', side_effect=setup), \
             patch.object(runner, 'wait', side_effect=wait_now), \
             patch.dict(sys.modules, {'drives': drives}):
            # Run 1: partial delete retains ONLY exact unconfirmed IDs [hist-1, hist-3].
            self.assertEqual(runner.check('google-drive-batch'), 'cleanup')
            self.assertTrue(self.marker.exists())
            self.assertEqual(json.loads(self.marker.read_text()), {'ids': ['hist-1', 'hist-3']})

            # Run 2: enters exact-ID recovery (no upload, no folder/list scan), deletes ONLY [hist-1, hist-3].
            session.calls.clear()
            self.assertEqual(runner.check('google-drive-batch'), 'cleanup')
            methods_r2 = [m for m, _ in session.calls]
            self.assertNotIn('upload.files', methods_r2)
            self.assertNotIn('history.list', methods_r2)
            self.assertEqual(session.prepare_ids[-1], ['hist-1', 'hist-3'])
            self.assertEqual(session.confirm_ids[-1], ['hist-1', 'hist-3'])
            self.assertEqual(json.loads(self.marker.read_text()), {'ids': ['hist-3']})

            # Run 3: deletes ONLY [hist-3], confirms removal, unlinks marker, returns pending.
            session.calls.clear()
            self.assertEqual(runner.check('google-drive-batch'), 'pending')
            methods_r3 = [m for m, _ in session.calls]
            self.assertNotIn('upload.files', methods_r3)
            self.assertNotIn('history.list', methods_r3)
            self.assertEqual(session.prepare_ids[-1], ['hist-3'])
            self.assertEqual(session.confirm_ids[-1], ['hist-3'])
            self.assertFalse(self.marker.exists())

    def test_delete_refuses_foreign_targets_and_corrupt_marker(self):
        setup = lambda pid, method, **kw: {'state': 'completed'}
        for bad in ('foreign_id', 'wrong_profile', 'wrong_provider'):
            with self.subTest(bad_target=bad):
                self.marker.write_text(json.dumps({'ids': ['hist-1', 'hist-2']}) + '\n')
                session = FakeSession(marker=self.marker, bad_target=bad)
                with patch.object(drives, 'RECOVERY', self.recovery):
                    self.assertEqual(drives.destination('google-drive-batch', session.call, setup, None, wait_now), 'cleanup')
                self.assertEqual(session.confirm_ids, [])
                self.assertEqual(json.loads(self.marker.read_text()), {'ids': ['hist-1', 'hist-2']})

        self.marker.write_text('not-json\n')
        session = FakeSession(marker=self.marker)
        with patch.object(drives, 'RECOVERY', self.recovery):
            self.assertEqual(drives.destination('google-drive-batch', session.call, setup, None, wait_now), 'cleanup')
        self.assertEqual([m for m, _ in session.calls], ['settings.get'])
        self.assertTrue(self.marker.exists())

    def test_failure_isolation_between_google_drive_and_google_drive_batch(self):
        profile = gdrive_profile()
        session = FakeSession(
            profile=profile,
            marker=self.marker,
            delete_outcomes=[('partial', {'hist-0': 'failed'})],
        )

        def setup(pid, method, **kw):
            if method == 'inspectAccount':
                return {'state': 'completed'}
            if method == 'testDestination':
                return {
                    'state': 'completed',
                    'result': {
                        'cleanupStatus': 'removed',
                        'shareCleanupStatus': 'removed',
                        'encrypt': {'cleanup': 'removed'},
                        'resumable': {'start': 'ok', 'cancel': 'ok'},
                        'shareTested': True,
                        'shareVerified': True,
                        'publicReachable': True,
                    },
                }
            raise AssertionError(method)

        with patch.object(drives, 'RECOVERY', self.recovery), \
             patch.object(runner, 'RECOVERY', self.recovery), \
             patch.object(drives, '_public_reachable', return_value='no'), \
             patch.object(runner, 'call', side_effect=session.call), \
             patch.object(runner, 'setup', side_effect=setup), \
             patch.object(runner, 'wait', side_effect=wait_now), \
             patch.dict(sys.modules, {'drives': drives}):
            single = runner.check('google-drive')
            batch = runner.check('google-drive-batch')
            # A leftover batch recovery marker never blocks or hides the 1-file google-drive check.
            single_after = runner.check('google-drive')

        self.assertEqual(single, 'passed')
        self.assertEqual(batch, 'cleanup')
        self.assertEqual(single_after, 'passed')
        self.assertFalse((self.recovery / 'google-drive').exists())
        self.assertTrue(self.marker.exists())

        # Report renders them on independent rows.
        providers = {name: {'status': 'red' if name == 'google-drive-batch' else 'green'} for name in report.NAMES}
        rendered = report.summary(
            {'release': 'v26.1225.11794-nightly', 'date': '2026-12-25T00:00:00Z', 'desktops': [], 'providers': providers},
            [], {},
        )
        self.assertIn('- 🟢 Google Drive\n', rendered)
        self.assertIn('- 🔴 Google Drive (5 files)\n', rendered)

    def test_lanes_report_names_and_scheduled_pod_in_sync(self):
        self.assertEqual(private.LANES['drives'], ('proton-drive', 'google-drive', 'google-drive-batch', 'dropbox'))
        self.assertNotIn('gdrive', private.LANES)
        self.assertEqual({name for names in private.LANES.values() for name in names}, set(report.NAMES))
        self.assertEqual(report.NAMES['google-drive-batch'], 'Google Drive (5 files)')

        # Pending reports from before google-drive-batch still render without it.
        legacy = {name: {'status': 'green'} for name in report.NAMES if name != 'google-drive-batch'}
        self.assertNotIn('google-drive-batch', report.provider_names(legacy))
        legacy_md = report.summary(
            {'release': 'v26.1225.11794-nightly', 'date': '2026-12-25T00:00:00Z', 'desktops': [], 'providers': legacy},
            [], {},
        )
        self.assertIn('- 🟢 Google Drive\n', legacy_md)
        self.assertNotIn('Google Drive (5 files)', legacy_md)

        # Scheduled drives pod spec stays untouched and rejects one-off gdrive lane.
        version, commit = '26.1225.11794-nightly', 'a' * 40
        manifest = private.pod(version, 'drives', commit=commit)
        self.assertEqual(manifest['metadata']['name'], 'providers')
        self.assertEqual([c['name'] for c in manifest['spec']['initContainers']], ['transfer', 'prepare'])
        self.assertEqual(manifest['spec']['containers'][0]['command'], ['/lab-test/start', 'drives', version, commit])
        release_vol, = [v for v in manifest['spec']['volumes'] if v['name'] == 'release']
        self.assertTrue(release_vol['image']['reference'].endswith(f'putgd:{version}-ubuntu24.04'))
        with self.assertRaises(ValueError):
            private.pod(version, 'gdrive', commit=commit)

        # providers/run executes all four drives checks independently and has no gdrive lane.
        written = []
        diag = {'build': {'dirty': False, 'version': version, 'gitCommit': commit}}
        with patch.object(runner.os, 'umask'), \
             patch.object(Path, 'read_text', return_value=f'drives\n{version}\n{commit}\n'), \
             patch.object(Path, 'write_text', side_effect=written.append), \
             patch.object(runner, 'call', return_value=diag), \
             patch.object(runner, 'check', side_effect=lambda p: 'failed' if p == 'google-drive-batch' else 'passed') as checked:
            runner.main()
        self.assertEqual([c.args[0] for c in checked.call_args_list], list(private.LANES['drives']))
        self.assertEqual(json.loads(written[-1]), {
            'build': commit,
            'checks': {'proton-drive': 'passed', 'google-drive': 'passed', 'google-drive-batch': 'failed', 'dropbox': 'passed'},
        })
        with patch.object(runner.os, 'umask'), \
             patch.object(Path, 'read_text', return_value=f'gdrive\n{version}\n{commit}\n'), \
             patch.object(runner, 'call', return_value=diag), \
             self.assertRaises(KeyError):
            runner.main()


if __name__ == '__main__':
    unittest.main()
