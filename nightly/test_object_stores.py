"""Exercise the private upload runner with synthetic replies. No provider access."""

import hashlib
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import call, patch


loader = importlib.machinery.SourceFileLoader('provider_run', str(Path(__file__).with_name('providers') / 'run'))
runner = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(runner)


class ObjectStores(unittest.TestCase):
    def test_gcs_public_custom_signed_and_resumable(self):
        login = dict(bucket='example-public', privateBucket='example-private', serviceAccountJson='synthetic')
        trial_settings = []

        def check(lane, profile, credentials, source):
            self.assertEqual(lane, 'gcs')
            self.assertEqual(profile['provider'], 'gcs')
            self.assertEqual(profile['credentials']['mode'], 'session')
            self.assertEqual(credentials, {'values': {'serviceAccountJson': 'synthetic'}})
            trial_settings.append(profile['settings'])
            if len(trial_settings) == 4:
                self.assertGreater(source.stat().st_size, 8 * 1024**2)
            else:
                picture = source.read_bytes()
                self.assertGreater(len(picture), 50_000)
                self.assertEqual(struct.unpack('>II', picture[16:24]), (1280, 720))
            return 'passed'

        with patch.object(Path, 'read_text', return_value=json.dumps(login)), \
             patch.object(runner, 'upload_and_remove', side_effect=check):
            self.assertEqual(runner.object_store_uploads('gcs'), 'passed')
        self.assertEqual([(s['bucket'], s['linkMode'], bool(s['publicUrlBase']), s['linkValidityDays'])
                          for s in trial_settings],
                         [('example-public', 'public', False, 1), ('example-public', 'public', True, 1),
                          ('example-private', 'signed', False, 1), ('example-public', 'public', False, 1)])

    def test_b2_uses_the_native_destination_and_one_picture(self):
        login = dict(bucket='example', keyId='synthetic-id', applicationKey='synthetic-value')
        with patch.object(Path, 'read_text', return_value=json.dumps(login)), \
             patch.object(runner, 'upload_and_remove', return_value='passed') as upload:
            self.assertEqual(runner.object_store_uploads('b2'), 'passed')
        lane, profile, credentials, source = upload.call_args.args
        self.assertEqual(lane, 'b2')
        self.assertEqual(profile['provider'], 'backblaze-b2')
        self.assertEqual(credentials, dict(accessKey='synthetic-id', secretKey='synthetic-value'))
        self.assertEqual(source.name, 'lab-capture.png')
        self.assertEqual(upload.call_count, 1)

    def test_gcs_does_not_upload_again_after_uncertain_cleanup(self):
        login = dict(bucket='example-public', privateBucket='example-private', serviceAccountJson='synthetic')
        with patch.object(Path, 'read_text', return_value=json.dumps(login)), \
             patch.object(runner, 'upload_and_remove', side_effect=['passed', 'cleanup']) as upload:
            self.assertEqual(runner.object_store_uploads('gcs'), 'cleanup')
        self.assertEqual(upload.call_count, 2)

    def signed_upload(self, replies, foreign=False, delete_status='removed', history_status='removed', validity=86400):
        data = b'synthetic'
        digest = hashlib.sha256(data).hexdigest()
        owner = dict(providerId='gcs', profileId='nightly-gcs-signed')
        profile = dict(id=owner['profileId'], provider='gcs', settings=dict(linkMode='signed'))
        url = f'https://storage.googleapis.com/example/object?X-Goog-Expires={validity}&signature=synthetic'
        receipt = dict(destination=owner, publicationId='run',
                       objectReference=dict(key='', sha256=digest))
        row = dict(operationId='operation', profileId=profile['id'], uploadStatus='uploaded',
                   sha256=digest, receipt=receipt, link=url)
        methods = []

        def select(config, keep_uploads):
            self.assertFalse(keep_uploads)
            prefix = 'other/' if foreign else config['settings']['objectPrefix']
            receipt['objectReference']['key'] = prefix + 'lab-capture.png'

        def session(method, **params):
            methods.append(method)
            if method == 'delete.confirm':
                self.assertEqual(params, dict(ids=['file'], acknowledgement='confirmed'))
            if method == 'upload.files':
                self.assertEqual(params['profileId'], profile['id'])
                self.assertEqual(params['sensitiveText'], 'report')
            if method == 'history.detail' and 'delete.inspect' in methods:
                return dict(row, remoteStatus=history_status, deleteOperationId='delete', link='')
            return {
                'upload.files': dict(operationId='operation'),
                'operation.inspect': dict(state='completed', items=[dict(uploadStatus='uploaded', artifact=dict(id='file'))]),
                'history.detail': row,
                'delete.prepare': dict(acknowledgement='confirmed', targets=[dict(historyId='file', receipt=receipt)]),
                'delete.confirm': dict(deleteOperationId='delete'),
                'delete.inspect': dict(state='completed', items=[dict(historyId='file', status=delete_status)]),
            }[method]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'file'
            source.write_bytes(data)
            with patch.object(runner, 'RECOVERY', root), patch.object(runner, 'select', side_effect=select), \
                 patch.object(runner, 'call', side_effect=session), \
                 patch.object(runner, 'setup', return_value=dict(state='completed')), \
                 patch.object(runner, 'download', side_effect=replies) as download:
                try:
                    result = runner.upload_and_remove('gcs', profile, {}, source)
                except runner.Refused:
                    result = 'refused'
            return result, (root / 'gcs').exists(), methods, download.call_args_list, url

    def test_signed_link_and_exact_history_deletion(self):
        for denied in (401, 403):
            with self.subTest(denied=denied):
                status, marker, methods, reads, link = self.signed_upload([(200, b'synthetic'), (denied, b'')])
                self.assertEqual(status, 'passed')
                self.assertFalse(marker)
                self.assertEqual(methods[-3:], ['delete.confirm', 'delete.inspect', 'history.detail'])
                self.assertEqual(reads, [call(link, len(b'synthetic') + 1), call(link.split('?')[0], 1)])

    def test_failed_read_still_cleans_up_its_own_file(self):
        status, marker, methods, _, _ = self.signed_upload([(500, b'')])
        self.assertEqual(status, 'failed')
        self.assertFalse(marker)
        self.assertIn('delete.confirm', methods)

    def test_signed_link_with_wrong_validity_still_cleans_up(self):
        status, marker, methods, reads, _ = self.signed_upload([(200, b'synthetic')], validity=3600)
        self.assertEqual(status, 'failed')
        self.assertFalse(marker)
        self.assertIn('delete.confirm', methods)
        self.assertEqual(len(reads), 1)

    def test_unknown_deletion_leaves_recovery_marker(self):
        status, marker, _, _, _ = self.signed_upload([(200, b'synthetic'), (403, b'')], delete_status='unknown')
        self.assertEqual(status, 'cleanup')
        self.assertTrue(marker)

    def test_keeps_recovery_marker_until_history_confirms_deletion(self):
        status, marker, _, _, _ = self.signed_upload([(200, b'synthetic'), (403, b'')], history_status='present')
        self.assertEqual(status, 'cleanup')
        self.assertTrue(marker)

    def test_foreign_receipt_is_never_deleted(self):
        status, marker, methods, reads, _ = self.signed_upload([], foreign=True)
        self.assertEqual(status, 'refused')
        self.assertTrue(marker)
        self.assertNotIn('delete.prepare', methods)
        self.assertEqual(reads, [])
