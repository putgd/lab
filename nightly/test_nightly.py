"""Offline contracts for the controller and exclusive drive checkout. No AWS or test logins."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import call, patch

import private
import report
from providers import session


class Manager:
    def __init__(self):
        self.active = None
        self.versions = {}

    def describe_secret(self, **_):
        return {'VersionIdsToStages': {v: ['AWSCURRENT'] if v == self.active else [] for v in self.versions}}

    def put_secret_value(self, ClientRequestToken, SecretBinary, **_):
        self.versions[ClientRequestToken] = SecretBinary
        if self.active is None:
            self.active = ClientRequestToken

    def get_secret_value(self, **_):
        return dict(VersionId=self.active, SecretBinary=self.versions[self.active])

    def update_secret_version_stage(self, RemoveFromVersionId, MoveToVersionId, **_):
        if self.active != RemoveFromVersionId:
            raise RuntimeError('Conflict')
        self.active = MoveToVersionId


class Sessions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.client = Manager()
        self.enterContext(patch.object(os, "fchown"))  # Unprivileged tests use a single uid.
        profiles = [dict(provider=p, credentials=dict(mode='keychain')) for p in session.DRIVES]
        for name, data in zip(session.FILES, (json.dumps(dict(profiles=profiles)).encode(), b'login', b'synthetic')):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        session.transfer(self.client, self.root, 'initialize')

    def test_rotation_and_double_checkout(self):
        self.assertFalse(any((self.root / name).exists() for name in session.FILES))
        session.transfer(self.client, self.root, 'checkout')
        with tempfile.TemporaryDirectory() as elsewhere, self.assertRaises(RuntimeError):
            session.transfer(self.client, Path(elsewhere), 'checkout')
        keyring = self.root / session.FILES[-1]
        keyring.write_bytes(b'refreshed')
        session.transfer(self.client, self.root, 'return')
        session.transfer(self.client, self.root, 'checkout')
        self.assertEqual(keyring.read_bytes(), b'refreshed')

    def test_stale_owner_cannot_return(self):
        session.transfer(self.client, self.root, 'checkout')
        (self.root / '.checkout').write_text('wrong')
        with self.assertRaises(RuntimeError):
            session.transfer(self.client, self.root, 'return')
        self.assertEqual(json.loads(session.current(self.client)[1])['state'], 'checked-out')
        self.assertTrue((self.root / session.FILES[-1]).exists())

    def test_no_loss_on_write_failure(self):
        session.transfer(self.client, self.root, 'checkout')
        with patch.object(self.client, 'update_secret_version_stage', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            session.transfer(self.client, self.root, 'return')
        self.assertTrue((self.root / '.checkout').is_file())
        self.assertEqual(json.loads(session.current(self.client)[1])['state'], 'checked-out')
        session.transfer(self.client, self.root, 'return')

    def test_no_stale_commit(self):
        old, value = session.current(self.client)
        session.transfer(self.client, self.root, 'checkout')
        with self.assertRaises(RuntimeError):
            session.move(self.client, old, 'stale', value)
        self.assertEqual(json.loads(session.current(self.client)[1])['state'], 'checked-out')


class Controller(unittest.TestCase):
    version = '26.1225.11794-nightly'

    def test_isolation(self):
        for lane in private.LANES:
            manifest = private.pod(self.version, lane, commit='a' * 40)
            desktop, = manifest['spec']['containers']
            self.assertFalse(manifest['spec']['automountServiceAccountToken'])
            self.assertNotIn('ports', desktop)
            mounts = {m['name'] for m in desktop['volumeMounts']}
            self.assertNotIn('access', mounts)
            self.assertEqual('stores' in mounts, lane == 'stores')
            self.assertEqual('drive-access' in json.dumps(manifest), lane == 'drives')
            secrets = {v['secret']['secretName'] for v in manifest['spec']['volumes'] if 'secret' in v}
            if lane in ('b2', 'gcs'):
                self.assertEqual(secrets, {lane + '-login'})
                self.assertEqual(manifest['metadata']['name'], lane)
                self.assertLess(manifest['spec']['activeDeadlineSeconds'], 2400)
                claim, = [v['persistentVolumeClaim'] for v in manifest['spec']['volumes']
                          if 'persistentVolumeClaim' in v]
                self.assertEqual(claim['claimName'], lane)
            else:
                self.assertTrue(secrets.isdisjoint({'b2-login', 'gcs-login'}))
        self.assertEqual(private.pod(self.version, enroll=True)['spec']['containers'][0]['ports'][0]['name'], 'vnc')

    def controller(self):
        """nightly.py with a stand-in for the harness."""
        tools = types.ModuleType('tools')
        lab_tools = types.ModuleType('tools.lab')
        lab_tools.nightly_desktops = types.SimpleNamespace(cell=lambda status='not_run', assertion='', **more: dict(status=status, **more))
        spec = importlib.util.spec_from_file_location('nightly_dispatch', Path(__file__).with_name('nightly.py'))
        controller = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'tools': tools, 'tools.lab': lab_tools}), patch.object(sys, 'path', sys.path[:]):
            spec.loader.exec_module(controller)
        return controller

    def test_a_scheduled_run_that_broke_keeps_its_error_on_the_private_volume(self):
        controller = self.controller()
        try:        # as matrix.main does when the cluster stops answering: the run breaks, and then its lock can't be released
            try:
                try:
                    raise ConnectionError('no answer from a-machine')
                except ConnectionError:
                    raise SystemExit('Matrix stopped (transport)') from None
            finally:
                try:
                    raise OSError('still no answer')
                except OSError:
                    raise SystemExit('Could not release the matrix controller lock') from None
        except SystemExit as error:
            stopped = error
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / 'results'
            with patch.dict(os.environ, NIGHTLY=str(root), E2E_TIER='weekly'):
                for code in (None, 0, 1):       # 1: checks failed or desktops gave no result, which the report has
                    controller.keep_error(SystemExit(code))
                self.assertFalse(root.exists())
                controller.keep_error(stopped)
                text = (root / 'weekly-error.txt').read_text()
                self.assertRegex(text, r'^\S+Z: Could not release the matrix controller lock\n')
                for part in ('OSError: still no answer', 'SystemExit: Matrix stopped (transport)', 'ConnectionError: no answer from a-machine'):
                    self.assertIn(part, text)
                self.assertTrue(stopped.__suppress_context__)       # the pod's log still shows none of it
                os.environ['E2E_TIER'] = 'nightly'
                controller.keep_error(SystemExit('Could not acquire the matrix controller lock'))
                self.assertEqual((root / 'weekly-error.txt').read_text(), text)
                del os.environ['E2E_TIER']
                controller.keep_error(ValueError('Release mismatch'))
                self.assertIn('ValueError: Release mismatch', (root / 'error.txt').read_text())
                (root / 'error.txt').unlink()
                (root / 'error.txt').mkdir()
                controller.keep_error(ValueError('first'))      # what can't be saved never hides the error itself
                os.environ['NIGHTLY'] = ''      # a run started by hand
                with patch.object(Path, 'write_text') as written:
                    controller.keep_error(ValueError('by hand'))
                written.assert_not_called()

    def test_mcp_verdicts(self):
        controller = self.controller()
        build = 'a' * 40
        passed, failed = (f'Ran 1 test\nMCP tests {word} at {build}\n' for word in ('passed', 'failed'))
        broken = controller.lab.Failed('no place')
        for tries, status, seen, unused in (
                ([(True, passed), None], 'green', build, 1),
                ([(False, failed), None], 'red', build, 1),   # a failed test gets no second try
                ([(False, passed), None], 'red', build, 1),   # the exit code has to agree
                ([(True, failed), None], 'red', build, 1),
                ([(True, ''), (True, passed)], 'green', build, 0),
                ([broken, (True, passed)], 'green', build, 0),
                ([broken, broken], 'not_run', None, 0),
                ([(True, 'nothing'), (False, 'nothing')], 'not_run', None, 0)):
            left = list(tries)

            def test(desktop, tag, script, node, title):
                self.assertEqual((desktop, tag), ('kubuntu', f'putgd:{self.version}-ubuntu26.04'))
                self.assertTrue(script.is_file())
                found = left.pop(0)
                if isinstance(found, Exception):
                    raise found
                (controller.lab.LOGS / f'test-{desktop}-{script.stem}.log').write_text(found[1])
                return found[0]

            with self.subTest(tries=tries), tempfile.TemporaryDirectory() as folder, \
                    patch.object(controller.lab, 'LOGS', Path(folder)), patch.object(controller.lab, 'test', test):
                result = controller.McpTests(self.version).result()
                self.assertEqual((result['status'], result.get('observedBuild'), len(left)), (status, seen, unused))

    def test_the_report_never_waits_long_for_the_mcp_tests(self):
        controller, answer, asked = self.controller(), threading.Event(), []

        def stuck(*_):
            asked.append(1)
            answer.wait(10)  # a cluster that says nothing
            raise controller.lab.Failed('no answer')

        with patch.object(controller, 'MCP_LIMIT', .1), patch.object(controller.lab, 'test', stuck):
            tests = controller.McpTests(self.version)
            began = time.monotonic()
            self.assertEqual(tests.result()['status'], 'not_run')
            self.assertLess(time.monotonic() - began, 5)
            answer.set()
            tests.join(5)
        self.assertEqual(asked, [1])  # nothing starts after the report went on

    def test_controller_runs_every_private_lane_for_a_new_release(self):
        controller = self.controller()
        with patch.dict(os.environ, NIGHTLY_LIVE='yes'), patch.object(private, 'run') as run:
            run.side_effect = lambda _, lane, __: dict.fromkeys(private.LANES[lane], 'cleanup' if lane == 'b2' else 'passed')
            result = controller.providers(self.version, 'a' * 40)
        self.assertEqual(run.call_args_list, [call(self.version, lane, 'a' * 40) for lane in private.LANES])
        self.assertEqual(set(result), set(report.NAMES))
        self.assertEqual(result['b2']['status'], 'red')
        self.assertEqual(result['gcs']['status'], 'green')
        self.assertEqual(result['s3']['status'], 'green')
        self.assertEqual(result['r2']['status'], 'green')

    def test_existing_report_without_new_provider_rows_can_still_publish(self):
        rows = {name: dict(status='green') for name in report.NAMES if name not in ('b2', 'gcs')}
        result = dict(date='2026-12-25T00:00:00Z', release='v' + self.version, desktops=[], providers=rows)
        rendering = report.summary(result, [], {})
        self.assertIn('🟢 S3', rendering)
        self.assertNotIn('Backblaze B2', rendering)
        self.assertNotIn('Google Cloud Storage', rendering)

    def test_failed_return_never_green(self):
        result = dict(build='a' * 40, checks=dict.fromkeys(private.LANES['drives'], 'passed'))
        with patch.object(private, 'execute', side_effect=[dict(message=json.dumps(result)), OSError()]):
            self.assertEqual(set(private.run(self.version, 'drives', 'a' * 40).values()), {'unavailable'})

    def test_only_update_the_right_issue_once(self):
        cell = {'status': 'green'}
        result = dict(release='v' + self.version, scheduled=True, date='2026-12-25T00:00:00Z',
                      desktops=[], providers=dict.fromkeys(report.NAMES, cell))
        issue = dict(title='Nightly desktop results', state='open', body='Release: **v26.1225.11792-nightly**')
        posted = []

        def api(url, body=None):
            self.assertEqual(url, report.ISSUE)
            if body:
                issue['body'] = body
                posted.append(body)
            return issue

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, NIGHTLY_PUBLISH='yes', NIGHTLY='/results/cluster'):
            with patch.object(report, 'api', api):
                report.publish(Path(tmp), result, [], {})
                report.publish(Path(tmp), result, [], {})
                self.assertEqual(len(posted), 1)
                (Path(tmp) / 'published').unlink()
                issue['body'] = 'Release: **v26.1226.11795-nightly**'
                with self.assertRaises(ValueError):
                    report.publish(Path(tmp), result, [], {})
                self.assertEqual(len(posted), 1)

    def test_summary_has_no_raw_evidence(self):
        cell = {'status': 'red', 'assertion': 'private-text', 'receiptUrl': 'private-text'}
        result = dict(date='2026-12-25T00:00:00Z', release='v' + self.version, desktops=[dict(desktop='mint (appimage)', cells={'local': cell})],
                      providers=dict.fromkeys(report.NAMES, cell))
        self.assertNotIn('private-text', report.summary(result, ['local'], {'local': 'Local'}))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, NIGHTLY_PUBLISH='no'), patch.object(report, 'api') as api:
            report.publish(Path(tmp), result, ['local'], {'local': 'Local'})
            api.assert_not_called()


if __name__ == '__main__':
    unittest.main()
