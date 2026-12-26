"""The host seed belongs to a fixed installer and a read-only restore step."""
import contextlib
import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import compare
import prepare_seed

ROOT = Path(__file__).resolve().parents[1]
IMAGE = 'ghcr.io/putgd/putgd-ci:native-ubuntu26.04-2026w50-' + 'a' * 16 + '@sha256:' + 'b' * 64


class Seed(unittest.TestCase):
    def test_cli_requires_trusted_ubuntu(self):
        args = ['--source', '.', '--desktop', 'kubuntu', '--recipe', 'settings_folders.config_file']
        seed = ['--compiler-seed', 'c' * 64]
        self.assertEqual(compare.options(args + seed + ['--trusted-compiler']).compiler_seed, seed[1])
        for extra in [[], ['--trusted-compiler', '--desktop', 'gnome'], ['--trusted-compiler', '--cold'],
                      ['--trusted-compiler', '--compiler-seed', '../other']]:
            with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                compare.options(args + seed + extra)

    def test_refuse_an_unpublished_tip(self):
        with patch.object(compare.lab, 'run', return_value=b'a' * 40 + b'\trefs/heads/nightly\n'), patch.object(compare.lab, 'Source') as source, \
                patch.object(compare.lab.SessionJobs, 'start') as start:
            source.return_value.base = 'b' * 40
            with self.assertRaisesRegex(compare.lab.Failed, 'Fetch origin/nightly'):
                prepare_seed.prepare(Path('.'))
            start.assert_not_called()

    def test_restore_authenticates_before_extracting(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for part in ('dev-cache', 'dependencies', 'compiler', 'input/compiler', 'input/build'):
            (root / part).mkdir(parents=True)
        src = root / 'input'
        (src / 'image').write_text(IMAGE)
        (src / 'revision').write_text('e' * 40)
        (src / 'compiler/object').write_bytes(b'cache')
        (src / 'compiler/tmp').mkdir()
        (src / 'build/.lab-sdk').write_text('sdk')
        archive = root / 'dev-cache/ubuntu26.04.tar'
        subprocess.run(['tar', '-cf', archive, 'image', 'revision', 'build', 'compiler'], cwd=src, check=True)
        archive.chmod(0o444)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        script = (ROOT / 'charts/build/restore-seed.sh').read_text()
        # Simulate a failed reflink that leaves a read-only destination.
        script = script.replace('if cp --reflink=always "$src" seed.tar 2>/dev/null; then',
                                'if (cp "$src" seed.tar && exit 1); then')
        for folder in ('dependencies', 'compiler', 'dev-cache'):
            script = script.replace(' /' + folder, ' ' + str(root / folder)).replace('=/' + folder, '=' + str(root / folder))
        for expected, image in [('f' * 64, IMAGE), (digest, 'other'), (digest, IMAGE)]:
            result = subprocess.run(['bash', '-c', script], env=dict(EXPECTED=expected, IMAGE=image),
                                    capture_output=True, text=True)
            if (expected, image) != (digest, IMAGE):
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(list((root / 'compiler').iterdir()), [])
                self.assertFalse((root / 'dependencies/build').exists())
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root / 'compiler/object').read_bytes(), b'cache')
                self.assertFalse((root / 'compiler/tmp').exists())
                self.assertEqual((root / 'dependencies/build/.lab-sdk').read_text(), 'sdk')
