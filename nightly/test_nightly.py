"""Offline contracts for the controller and exclusive drive checkout. No AWS or test logins."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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
        self.assertEqual(private.pod(self.version, enroll=True)['spec']['containers'][0]['ports'][0]['name'], 'vnc')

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
