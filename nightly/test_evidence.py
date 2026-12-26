"""Privacy, retry and retention contracts for scheduled evidence."""
import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import evidence
import private
import report
import screenshots


class Evidence(unittest.TestCase):
    version = '26.1225.11794-nightly'
    local = ['region']
    labels = {'region': 'Region'}
    rows = [('mint', 'appimage')]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        cell = dict(status='green', assertion='private-text', receiptUrl='private-text')
        retry = dict(cell, attempts=[dict(status='red', assertion='private-text'), cell])
        desktops = [dict(desktop='mint (appimage)', cells=dict(region=retry))]
        desktops += [dict(desktop=name + ' (appimage)', cells=dict(long_recording=cell)) for name in ('kubuntu', 'aurora')]
        self.result = dict(release='v' + self.version, date='2026-12-25T00:00:00Z', scheduled=True,
                           build='a' * 40, driver='b' * 40, desktops=desktops,
                           providers={k: dict(cell, reasonCode='passed') for k in report.NAMES})

    def clean(self):
        return evidence.compact(self.result, self.rows, self.local)

    def test_allowlist(self):
        self.assertNotIn('private-text', json.dumps(self.clean()))
        text = evidence.render(self.clean(), self.local, self.labels)
        self.assertIn('🔴 → 🟢', text)
        self.assertNotIn('private-text', text)
        for key, val in [('scheduled', False), ('driver', 'private-text'), ('build', None), ('date', 'invalid')]:
            with patch.dict(self.result, {key: val}), self.assertRaises(ValueError):
                self.clean()
        with patch.dict(self.result['desktops'][0], desktop='private (text)'), self.assertRaises(ValueError):
            self.clean()
        with patch.dict(self.result['providers']['imgur'], reasonCode='failed'), self.assertRaises(ValueError):
            self.clean()

    def test_never_overwrite_or_accept_wrong_bytes(self):
        path = evidence.record(self.version)
        with patch.object(evidence, 'read', return_value='other'), patch.object(evidence, 'push') as push:
            with self.assertRaises(ValueError):
                evidence.add(path, 'new')
            push.assert_not_called()
        with patch.object(evidence, 'read', side_effect=[None, 'other']), patch.object(evidence, 'push', return_value='a' * 40):
            with self.assertRaises(ValueError):
                evidence.add(path, 'new')

    def test_resume_without_uploading_again(self):
        run = Mock(return_value=self.result)
        args = self.root, self.version, self.rows, self.local, self.labels, run
        with patch.object(evidence, 'read', return_value=None), patch.object(evidence, 'add', side_effect=OSError):
            with self.assertRaises(OSError):
                evidence.scheduled(*args)
        pending = self.root / 'pending.json'
        self.assertNotIn('private-text', pending.read_text())
        body = evidence.render(self.clean(), self.local, self.labels)
        with patch.object(evidence, 'read', return_value=body), patch.object(evidence, 'add', return_value='verified'), \
                patch.object(report, 'publish', side_effect=[OSError, None]), patch.object(evidence, 'canary'):
            with self.assertRaises(OSError):
                evidence.scheduled(*args)
            self.assertTrue(pending.exists())
            evidence.scheduled(*args)
            self.assertFalse(pending.exists())
        run.assert_called_once()

    def test_screenshots_and_record_resume_together(self):
        import base64
        import hashlib
        import io
        from PIL import Image
        stream = io.BytesIO()
        Image.new('RGB', (40, 20), 'green').save(stream, 'WEBP')
        data = stream.getvalue()
        shots = [dict(desktop='mint', flow='copy_text', data=base64.b64encode(data).decode(),
                      sha256=hashlib.sha256(data).hexdigest())]
        cells = self.result['desktops'][0]['cells']
        cells['copy_text'] = cells.pop('region')
        run = Mock(return_value=self.result)
        args = self.root, self.version, self.rows, ['copy_text'], {'copy_text': 'Copy text'}, run
        with patch.object(screenshots, 'sample', return_value=shots) as sample, patch.object(evidence, 'read', return_value=None), \
                patch.object(evidence, 'add', side_effect=[OSError, 'verified']) as add, patch.object(report, 'publish'):
            with self.assertRaises(OSError):
                evidence.scheduled(*args)
            with patch.object(evidence, 'read', return_value='done'), patch.object(evidence, 'canary'):
                evidence.scheduled(*args)
            first, second = add.call_args_list
            self.assertEqual(first, second)
            self.assertIn('(mint-copy_text.webp)', first.args[1])
            self.assertEqual(first.args[2], {'mint-copy_text.webp': data})
            self.assertFalse((self.root / 'pending.json').exists())
            sample.assert_called_once()
            run.assert_called_once()

    def test_keep_only_failed_attempt(self):
        work = self.root / 'work'
        attempts = self.result['desktops'][0]['cells']['region']['attempts']
        for attempt in attempts:
            receipt = work / attempt['status'] / 'run/recipes/region/receipt.json'
            receipt.parent.mkdir(parents=True)
            receipt.write_text('private-text')
            attempt['receipt'] = str(receipt)
        evidence.keep_failures(self.root, work, self.version, self.result)
        saved, = (self.root / 'failures').rglob('receipt.json')
        self.assertIn('red', saved.parts)

    def test_between_releases(self):
        body = evidence.render(self.clean(), self.local, self.labels)
        with patch.object(private, 'run', side_effect=lambda v, lane, build: dict.fromkeys(private.LANES[lane], 'passed')) as run:
            for day in [25, 26, 26, 30, 30]:
                evidence.canary(self.root, self.version, body, datetime.date(2026, 12, day))
            self.assertEqual([call.args[1] for call in run.call_args_list], ['imgur', 'imgur', 'drives'])

    def test_canary_failure(self):
        with patch.object(private, 'run', return_value={'imgur': 'challenge'}), patch.object(evidence, 'add', return_value='verified') as add:
            with self.assertRaises(RuntimeError):
                evidence.canary(self.root, self.version, evidence.render(self.clean(), self.local, self.labels),
                                datetime.date(2026, 12, 26))
            self.assertIn('person check', add.call_args.args[1])
