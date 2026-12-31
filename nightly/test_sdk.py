"""Offline tests of the finished AWS SDK. No cluster, registry or GitHub access."""
import contextlib
import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import sdk

COMMIT, TAG = 'c' * 40, 'sdk:0123456789abcdef'


class Refresh(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry, self.started, self.removed, self.pushed = set(), [], [], []
        self.data, self.line, self.lost = b'archive', None, None

        def follow(name, log, seen):
            self.assertFalse(seen('== Building'))
            log.write_text('error: no such pin')
            print('http://machine')
            return seen(self.line or '== Ready ' + hashlib.sha256(b'archive').hexdigest())
        self.lab = SimpleNamespace(
            Failed=RuntimeError, RUN='abcdef', KUBECTL=['kubectl'], CONFIG=dict(registry='registry'), follow=follow,
            run=lambda *command, **_: f'{COMMIT}\trefs/heads/nightly\n'.encode(), build_image=lambda source, profile, pin: 'image',
            sdk_image=lambda source, image: TAG, has_sdk=self.registry.__contains__, pod=lambda name, what: 'pod',
            start=lambda *args: self.started.append(args), LOGS='logs')

        def run(command, **options):
            self.assertTrue(options['check'] and options['timeout'])
            self.assertTrue(options.get('capture_output') or options['stderr'] == subprocess.PIPE)      # it may name a machine
            if self.lost == command[0]:
                raise subprocess.CalledProcessError(1, command, stderr=b'http://machine')
            if command[0] == 'kubectl':
                options['stdout'].write(self.data)
            else:
                self.assertEqual(command[:2], ['crane', 'append'])
                self.assertEqual(Path(command[command.index('-f') + 1]).read_bytes(), b'archive')
                self.pushed.append(command[-1])
                self.registry.add(TAG)
        self.enterContext(patch.object(subprocess, 'run', run))

    def refresh(self):
        try:
            with contextlib.redirect_stdout(io.StringIO()) as told:
                return sdk.refresh(self.lab, lambda lab, names: self.removed.extend(names), self.state)
        finally:
            self.assertEqual((self.lab.LOGS, told.getvalue()), ('logs', ''))
            self.assertEqual(len(self.removed), len(self.started))

    def test_a_missing_one_is_built_from_the_public_nightly_and_pushed_once(self):
        self.assertIn(TAG, self.refresh())
        self.assertEqual(self.started, [('verify-abcdef-sdk', 'sdk', dict(image='image', commit=COMMIT))])
        self.assertEqual((self.pushed, self.removed), (['registry/' + TAG], ['verify-abcdef-sdk']))
        self.assertIsNone(self.refresh())
        self.assertEqual(len(self.started), 1)

    def test_a_failed_or_damaged_one_is_not_pushed_and_waits(self):
        for data, line in ((b'other', None), (b'archive', '== error')):
            with self.subTest(line=line):
                self.data, self.line, self.lab.sdk_image = data, line, lambda *_, line=line: f'sdk:{line}'
                with self.assertRaisesRegex(RuntimeError, 'no such pin' if line else 'damaged'):
                    self.refresh()
                self.assertIsNone(self.refresh())       # the second one has a new pin, and doesn't wait for the first
        self.assertEqual((self.pushed, len(self.started)), ([], 2))
        with patch.object(sdk, 'AGAIN', 0), self.assertRaises(RuntimeError):
            self.refresh()

    def test_a_lost_connection_leaves_no_job_behind(self):
        for self.lost in ('kubectl', 'crane'):
            with self.subTest(self.lost), patch.object(sdk, 'AGAIN', 0), self.assertRaises(subprocess.CalledProcessError):
                self.refresh()
        self.assertEqual((self.pushed, len(self.started)), ([], 2))

    def test_an_unknown_test_image_is_no_failure_of_the_sdk(self):
        self.lab.build_image = Mock(side_effect=RuntimeError('GitHub'))
        with self.assertRaises(RuntimeError):
            self.refresh()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_reads_only_the_public_branch(self):
        with patch.object(sdk.urllib.request, 'urlopen', return_value=io.BytesIO(b'text')) as urlopen:
            self.assertEqual(sdk.Nightly(self.lab).blob('a/b'), b'text')
        self.assertEqual(urlopen.call_args.args[0], f'https://raw.githubusercontent.com/putgd/put.gd-desktop/{COMMIT}/a/b')


if __name__ == '__main__':
    unittest.main()
