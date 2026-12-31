"""Offline tests of the finished AWS SDK. No cluster, registry or GitHub access."""
import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import sdk

COMMIT, TAG = 'c' * 40, 'sdk:0123456789abcdef'


class Refresh(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry, self.started, self.removed, self.pushed = set(), [], [], []
        self.data, self.line = b'archive', None

        def follow(name, log, seen):
            self.assertFalse(seen('== Building'))
            return seen(self.line or '== Ready ' + hashlib.sha256(b'archive').hexdigest())
        self.lab = SimpleNamespace(
            Failed=RuntimeError, RUN='abcdef', KUBECTL=['kubectl'], CONFIG=dict(registry='registry'), follow=follow,
            run=lambda *command, **_: f'{COMMIT}\trefs/heads/nightly\n'.encode(), build_image=lambda source, profile, pin: 'image',
            sdk_image=lambda source, image: TAG, has_sdk=self.registry.__contains__, pod=lambda name, what: 'pod',
            start=lambda *args: self.started.append(args), remove=self.removed.append)

        def run(command, **options):
            if command[0] == 'kubectl':
                options['stdout'].write(self.data)
            else:
                self.assertEqual(command[:2], ['crane', 'append'])
                self.assertEqual(Path(command[command.index('-f') + 1]).read_bytes(), b'archive')
                self.pushed.append(command[-1])
                self.registry.add(TAG)
        self.enterContext(patch.object(subprocess, 'run', run))

    def test_a_missing_one_is_built_from_the_public_nightly_and_pushed_once(self):
        self.assertIn(TAG, sdk.refresh(self.lab, self.state))
        self.assertEqual(self.started, [('verify-abcdef-sdk', 'sdk', dict(image='image', commit=COMMIT))])
        self.assertEqual((self.pushed, self.removed), (['registry/' + TAG], ['verify-abcdef-sdk']))
        self.assertIsNone(sdk.refresh(self.lab, self.state))
        self.assertEqual(len(self.started), 1)

    def test_a_failed_or_damaged_one_is_not_pushed_and_waits(self):
        for data, line in ((b'other', None), (b'archive', '== error')):
            with self.subTest(line=line):
                self.data, self.line, self.lab.sdk_image = data, line, lambda *_, line=line: f'sdk:{line}'
                with self.assertRaises(RuntimeError):
                    sdk.refresh(self.lab, self.state)
                self.assertIsNone(sdk.refresh(self.lab, self.state))
        self.assertEqual((self.pushed, len(self.started), len(self.removed)), ([], 2, 2))
        with patch.object(sdk, 'AGAIN', 0), self.assertRaises(RuntimeError):
            sdk.refresh(self.lab, self.state)

    def test_reads_only_the_public_branch(self):
        with patch.object(sdk.urllib.request, 'urlopen', return_value=io.BytesIO(b'text')) as urlopen:
            self.assertEqual(sdk.Nightly(self.lab).blob('a/b'), b'text')
        self.assertEqual(urlopen.call_args.args[0], f'https://raw.githubusercontent.com/putgd/put.gd-desktop/{COMMIT}/a/b')


if __name__ == '__main__':
    unittest.main()
