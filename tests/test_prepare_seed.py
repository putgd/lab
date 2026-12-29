"""Check the public seed controller and its fixed installer without a cluster."""
import contextlib
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import prepare_seed as seed

ROOT = Path(__file__).resolve().parents[1]
TIP = 'a' * 40
REMOTE = TIP.encode() + b'\trefs/heads/nightly\n'
DIGEST = hashlib.sha256(b'seed').hexdigest().encode()
BUILT = DIGEST + b'  /work/seed.tar\n'
INSTALLED = DIGEST + b'  .ubuntu26.04.tar.tmp\n'


class PublicTip(unittest.TestCase):
    def test_only_one_exact_public_head_without_prompts(self):
        with patch.object(seed.lab, 'run', return_value=REMOTE) as run:
            self.assertEqual(seed.public_tip(), TIP)
            args, options = run.call_args
            self.assertEqual(args[-5:], ('ls-remote', '--heads', '--exit-code',
                                          'https://github.com/putgd/put.gd-desktop.git', 'refs/heads/nightly'))
            self.assertEqual(options['env']['GIT_TERMINAL_PROMPT'], '0')
            self.assertEqual(options['env']['GIT_ASKPASS'], '/bin/false')
            self.assertGreater(options['timeout'], 0)
            for reply in (b'', TIP.encode(), REMOTE[1:], REMOTE.upper(), REMOTE.replace(b'\t', b' '),
                          REMOTE.replace(b'heads', b'tags'), REMOTE * 2, REMOTE + b'\n', b'\xff' + REMOTE):
                with self.subTest(reply=reply), self.assertRaises(seed.lab.Failed):
                    run.return_value = reply
                    seed.public_tip()


class Prepare(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        lab = seed.lab
        self.enterContext(patch.object(lab, 'LOGS', self.root / 'logs'))
        self.enterContext(patch.object(lab, 'KUBECTL', ['kubectl']))
        self.say = self.enterContext(patch.object(lab, 'say'))
        self.command = self.enterContext(patch.object(lab, 'run', side_effect=[REMOTE, b'', b'', INSTALLED]))
        source = self.enterContext(patch.object(lab, 'Source')).return_value
        source.configure_mock(base=TIP, commit=TIP, tree='b' * 40, private_input=(42, b'pack'))
        self.enterContext(patch.object(lab, 'build_image', return_value='image'))
        self.jobs = self.enterContext(patch.object(lab, 'SessionJobs')).return_value
        self.container = self.enterContext(patch.object(lab, 'session_container', return_value=('pod', 'uid')))
        self.replica = self.enterContext(patch.object(seed, 'replicate'))
        self.build = self.enterContext(patch.object(subprocess, 'run', side_effect=self.write_log))
        self.output = b'\xff' * 1024 + b'\n' + BUILT

    def write_log(self, command, *, stdout, **options):
        stdout.write(self.output)

    def test_binary_build_log_and_same_pod(self):
        seed.prepare(self.root)
        self.assertEqual(self.container.call_args.args[2], ('pod', 'uid'))
        self.replica.assert_called_once()
        self.assertEqual(self.replica.call_args.args[2:], ('image', DIGEST.decode(),
                         ('pod', '-c', 'seed', '--', 'cat', '/work/seed.tar')))
        self.assertIn('--compiler-seed ' + DIGEST.decode(), self.say.call_args.args[1])
        self.jobs.remove.assert_called_once_with()

    def test_bad_build_log_never_acknowledged(self):
        for output in (b'', b'\xff', b'x' + BUILT, BUILT + b'extra\n', BUILT.replace(b'  ', b' '),
                       BUILT.replace(b'/work', b'/else'), BUILT.rstrip()):
            with self.subTest(output=output):
                log = self.root / 'build.log'
                log.write_bytes(output)
                with self.assertRaisesRegex(seed.lab.Failed, 'invalid compiler seed hash'):
                    seed.build_digest(log)
        self.output = b''
        with self.assertRaises(seed.lab.Failed):
            seed.prepare(self.root)
        self.command.assert_called_once()  # Only ls-remote.
        self.jobs.remove.assert_called_once_with()

    def test_replica_failure_never_acknowledges_lab66_or_advertises_digest(self):
        self.replica.side_effect = seed.lab.Failed('Could not install seed on lab71.')
        with self.assertRaisesRegex(seed.lab.Failed, 'lab71'):
            seed.prepare(self.root)
        self.command.assert_called_once()  # Only ls-remote.
        self.jobs.remove.assert_called_once_with()
        self.assertNotIn('--compiler-seed', self.say.call_args.args[1])

    def test_bad_install_log_never_advertised(self):
        for output in (b'', b'\xff', BUILT, INSTALLED * 2, b'0' * 64 + INSTALLED[64:]):
            with self.subTest(output=output), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(seed.lab, 'LOGS', Path(tmp) / 'logs'):
                self.command.side_effect = [REMOTE, b'', b'', output]
                with self.assertRaisesRegex(seed.lab.Failed, 'Installed compiler seed'):
                    seed.prepare(self.root)
                self.assertNotIn('--compiler-seed', self.say.call_args.args[1])

    def test_cleanup_deferred_on_partial_start_and_does_not_hide_stop(self):
        self.jobs.start.side_effect = SystemExit(130)
        with patch.object(seed.lab, 'defer_session_stop') as defer, \
                contextlib.redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as stop:
            def fail_cleanup():
                defer.return_value.__enter__.assert_called_once_with()
                defer.return_value.__exit__.assert_not_called()
                raise seed.lab.Failed('cleanup failed')

            self.jobs.remove.side_effect = fail_cleanup
            seed.prepare(self.root)
        self.assertEqual(stop.exception.code, 130)
        self.assertIn('cleanup failed', errors.getvalue())
        self.jobs.remove.assert_called_once_with()

    def test_second_stop_during_cleanup_preserves_first_failure(self):
        original = seed.lab.Failed('start failed')
        self.jobs.start.side_effect = original
        with patch.object(seed.lab, 'defer_session_stop') as defer, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(seed.lab.Failed) as failed:
            defer.return_value.__exit__.side_effect = SystemExit(130)
            seed.prepare(self.root)
        self.assertIs(failed.exception, original)
        self.jobs.remove.assert_called_once_with()

    def test_build_error_has_a_short_diagnostic(self):
        self.build.side_effect = subprocess.CalledProcessError(1, ['kubectl', 'exec'])
        with patch.object(seed.signal, 'signal'), patch.object(seed.os, 'umask'), \
                patch.object(seed.sys, 'argv', ['prepare_seed.py', '--source', '.']), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(seed.main(), 2)
        self.assertEqual(errors.getvalue(), f'Compiler seed build failed. See {seed.lab.LOGS / "prepare.log"}.\n')
        self.jobs.remove.assert_called_once_with()

    def test_cleanup_failure_after_success_is_fatal(self):
        self.jobs.remove.side_effect = seed.lab.Failed('cleanup failed')
        with self.assertRaisesRegex(seed.lab.Failed, 'cleanup failed'):
            seed.prepare(self.root)
        self.assertNotIn('--compiler-seed', self.say.call_args.args[1])


class Installer(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = root / 'dev-cache'
        self.cache.mkdir()
        (root / 'input').mkdir()
        (root / 'input/seed.tar').write_bytes(b'seed')
        (root / 'input/collected').write_bytes(DIGEST + b'\n')
        self.tmp = self.cache / '.ubuntu26.04.tar.tmp'
        self.archive = self.cache / f'ubuntu26.04-{DIGEST.decode()}.tar'
        self.legacy = self.cache / 'ubuntu26.04.tar'
        script = (ROOT / 'charts/build/install-seed.sh').read_text()
        self.script = script.replace('/input/', str(root / 'input') + '/').replace('/dev-cache', str(self.cache))

    def install(self, before='', data=None):
        # Model a large volume regardless of the test runner's available space.
        space = """stat() {
  if [[ $1 == -f ]]; then echo '80000000 1024'; else command stat "$@"; fi
}
"""
        return subprocess.run(['bash', '-c', space + before + self.script], input=data, capture_output=True)

    def test_reclaims_one_stale_file_only_after_lock(self):
        self.archive.write_bytes(b'old')
        self.legacy.write_bytes(b'legacy')
        self.tmp.write_bytes(b'partial')
        other = self.cache / '.ubuntu26.04.unrelated'
        other.write_bytes(b'keep')
        self.assertNotEqual(self.install('flock() { return 1; }\n').returncode, 0)
        self.assertEqual(self.tmp.read_bytes(), b'partial')
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, INSTALLED)
        self.assertEqual(self.archive.read_bytes(), b'seed')
        self.assertEqual(self.archive.stat().st_mode & 0o777, 0o444)
        self.assertFalse(self.tmp.exists())
        self.assertEqual(other.read_bytes(), b'keep')
        self.assertEqual(self.legacy.read_bytes(), b'legacy')

    def test_stream_verifies_exact_bytes_before_replacing_archive(self):
        self.archive.write_bytes(b'previous')
        for data, code in [(b'corrupt', 1), (b'seed', 0)]:
            with self.subTest(data=data):
                result = self.install(f'export EXPECTED={DIGEST.decode()}\n', data=data)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(self.archive.read_bytes(), b'previous' if code else data)
                self.assertFalse(self.tmp.exists())

    def test_caps_archives_without_removing_recently_superseded_seeds(self):
        archives = [self.cache / f'ubuntu26.04-{character * 64}.tar' for character in 'abc']
        unrelated = self.cache / 'ubuntu26.04-other.tar'
        now = time.time()
        for offset, archive in enumerate(archives):
            archive.write_bytes(b'prior')
            os.utime(archive, (now - offset, now - offset))
        unrelated.write_bytes(b'unrelated')
        self.assertNotEqual(self.install().returncode, 0)
        self.assertFalse(self.archive.exists())
        self.assertTrue(all(archive.is_file() for archive in archives))
        for offset, archive in enumerate(archives):
            old = now - 7200 - offset
            os.utime(archive, (old, old))
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.archive.exists())
        self.assertTrue(all(archive.is_file() for archive in archives[:2]))
        self.assertFalse(archives[2].exists())
        self.assertTrue(unrelated.is_file())

    def test_refuses_staging_and_destination_symlinks(self):
        other = self.cache / 'other'
        other.write_bytes(b'keep')
        for path in (self.tmp, self.archive):
            with self.subTest(path=path):
                path.symlink_to(other)
                self.assertNotEqual(self.install().returncode, 0)
                self.assertTrue(path.is_symlink())
                self.assertEqual(other.read_bytes(), b'keep')
                path.unlink()
