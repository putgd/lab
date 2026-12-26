"""Synthetic reports and offline rendering only. Never start CTest or a load worker."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from charts.stress import runner

CHART = Path(runner.__file__).parent
REV = 'edc6e9cc27e7b51043f36d7095159d9619727e91'
TREE = 'cfd5690e297460b4ffda4d649df4bf3e106a3439'
DIGEST = 'sha256:' + 'b' * 64
EXPECTED = {
    'capture_early_exit': 'test_capture_early_exit',
    'capture_process_headless': 'test_capture_process',
    'capture_control_integration': 'test_capture_control',
    'session_client_integration': 'test_session_client',
    'ui_control_integration': 'test_ui_control',
    'local_ipc_contract': 'test_local_ipc',
    'config_reload_integration': 'test_config_reload',
    'page_history_integration': 'test_page_history',
    'storage_contract_integration': 'test_storage_contract',
}
EARLY = '<testcase name="capture_early_exit" status="run"><system-out>private</system-out></testcase>'
FAIL = '<testcase name="capture_early_exit" status="fail"><failure>private</failure></testcase>'
REST = ''.join(f'<testcase name="{name}" status="run"/>' for name in EXPECTED if name != 'capture_early_exit')
PASS = EARLY + REST


class Repetition(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.command = self.enterContext(patch.object(runner.subprocess, 'Popen'))
        self.process = self.command.return_value.__enter__.return_value
        self.process.pid = 4321
        self.process.wait.side_effect = self.ctest
        self.killpg = self.enterContext(patch.object(runner.os, 'killpg'))
        self.enterContext(patch.object(runner, 'ticks', side_effect=range(100)))
        self.reports = [(PASS, 0)] * 10

    def ctest(self, *, timeout):
        (command,), options = self.command.call_args
        self.assertTrue(options['start_new_session'])
        self.assertNotIn('preexec_fn', options)
        self.assertEqual(options['stdin'], subprocess.DEVNULL)
        self.assertEqual(options['stdout'], subprocess.DEVNULL)
        self.assertEqual(options['stderr'], subprocess.DEVNULL)
        self.assertEqual(timeout, 120)
        self.assertEqual(command[:-1], ['ctest', '--no-tests=error', '--parallel', '2',
                                        '--timeout', '60', '--output-junit'])
        self.assertEqual(set(options['env']), {'PATH', 'HOME', 'TMPDIR', 'XDG_STATE_HOME', 'PUTGD_TEST_TIME_SCALE'})
        self.assertEqual(options['env']['PUTGD_TEST_TIME_SCALE'], '3')
        tests = (options['cwd'] / 'CTestTestfile.cmake').read_text().splitlines()
        self.assertEqual(tests[:-2], [f'add_test({name} "/stress/{binary}")' for name, binary in EXPECTED.items()])
        self.assertIn('SKIP_REGULAR_EXPRESSION "SKIP +:"', tests[-2])
        self.assertEqual(tests[-1], 'set_tests_properties(capture_process_headless capture_early_exit '
                                    'PROPERTIES ENVIRONMENT "QT_IMAGEIO_MAXALLOC=1")')
        cases, code = self.reports.pop(0)
        Path(command[-1]).write_text(f'<testsuite>{cases}</testsuite>')
        return code

    def test_all_rounds_required(self):
        self.assertEqual(runner.run(self.root, [1, 2]), 0)
        self.assertEqual(self.command.call_count, 10)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertNotIn('private', self.log.getvalue())

    def test_one_failure_survives_later_passes(self):
        self.reports[3] = (FAIL + REST, 8)
        self.assertEqual(runner.run(self.root, [1, 2]), 1)
        self.assertNotIn('private', self.log.getvalue())
        counts = dict.fromkeys(EXPECTED, 0)
        counts['capture_early_exit'] = 1
        self.assertEqual(json.loads(self.log.getvalue().splitlines()[-1]),
                         dict(iteration=10, failures=counts))

    def test_last_test_timeout_is_counted_and_rounds_continue(self):
        name = 'storage_contract_integration'
        cases = PASS.replace(f'<testcase name="{name}" status="run"/>',
                             f'<testcase name="{name}" status="fail"><failure message="Timeout"/></testcase>')
        self.reports[0] = (cases, 8)
        self.assertEqual(runner.run(self.root, [1, 2]), 1)
        counts = dict.fromkeys(EXPECTED, 0)
        counts[name] = 1
        self.assertEqual(json.loads(self.log.getvalue().splitlines()[-1]),
                         dict(iteration=10, failures=counts))
        self.killpg.assert_not_called()

    def test_invalid_incomplete_skipped_or_inconsistent(self):
        for cases, code in [('', 0), (REST, 0), (PASS + EARLY, 0),
                            (PASS.replace('run', 'disabled', 1), 0),
                            (PASS.replace('system-out', 'skipped'), 0),
                            (PASS.replace('capture_process_headless', 'unknown'), 0),
                            (PASS, 8), (FAIL + REST, 0), (PASS, -9)]:
            with self.subTest(cases=cases, code=code), self.assertRaises(ValueError):
                runner.failures(io.StringIO(f'<testsuite>{cases}</testsuite>'), code)

    def test_missing_ctest_cannot_pass(self):
        self.command.side_effect = FileNotFoundError
        with self.assertRaises(FileNotFoundError):
            runner.attempt(self.root)
        self.killpg.assert_not_called()
        self.assertEqual(self.log.getvalue(), '')

    def test_missing_report_cannot_pass(self):
        self.process.wait.side_effect = None
        self.process.wait.return_value = 0
        with self.assertRaises(FileNotFoundError):
            runner.attempt(self.root)
        self.assertEqual(self.log.getvalue(), '')

    def test_round_timeout_kills_group_before_cleanup_and_aborts(self):
        def kill_group(pid, sig):
            self.assertTrue(self.command.call_args.kwargs['cwd'].is_dir())
            self.command.return_value.__exit__.assert_not_called()

        self.killpg.side_effect = kill_group
        self.process.wait.side_effect = subprocess.TimeoutExpired('ctest', 120)
        with self.assertRaises(subprocess.TimeoutExpired):
            runner.run(self.root, [1, 2])
        self.process.wait.assert_called_once_with(timeout=120)
        self.killpg.assert_called_once_with(self.process.pid, signal.SIGKILL)
        self.command.return_value.__exit__.assert_called_once()
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.log.getvalue(), '')

    def test_group_exiting_at_deadline_still_times_out(self):
        self.process.wait.side_effect = subprocess.TimeoutExpired('ctest', 120)
        self.killpg.side_effect = ProcessLookupError
        with self.assertRaises(subprocess.TimeoutExpired):
            runner.attempt(self.root)
        self.killpg.assert_called_once_with(self.process.pid, signal.SIGKILL)
        self.assertEqual(self.log.getvalue(), '')

    def test_both_workers_inherit_ctest_priority(self):
        with patch.object(runner.os, 'umask'), patch.object(runner.resource, 'setrlimit'), \
                patch.object(runner, 'ready', return_value=True), \
                patch.object(runner.tempfile, 'mkdtemp', return_value=str(self.root)), \
                patch.object(runner, 'run', return_value=0):
            self.assertEqual(runner.main(['--run', REV]), 0)
        self.assertEqual(self.command.call_count, 2)
        for (command,), options in self.command.call_args_list:
            self.assertEqual(command, [runner.sys.executable, '-IB', '-c', runner.LOAD])
            self.assertNotIn('preexec_fn', options)
        self.assertNotRegex(runner.LOAD, r'\b(nice|setpriority)\b')
        self.assertIn('time.monotonic() + 1290', runner.LOAD)

    def test_load_must_advance(self):
        with patch.object(runner, 'ticks', side_effect=[1, 1, 2, 1]), self.assertRaises(ValueError):
            runner.run(self.root, [1, 2])
        self.assertEqual(self.log.getvalue(), '')

    def test_disabled_wrong_revision_and_extra_arguments_start_nothing(self):
        with patch.object(runner.subprocess, 'Popen') as start, patch.object(runner.os, 'umask'), \
                patch.object(runner.resource, 'setrlimit'), patch.object(runner, 'ready', return_value=False) as ready:
            for args in ([], ['--disabled', REV], ['--run', 'nightly'], ['--run', 'c' * 40],
                         ['--run', REV, '-R', '.*']):
                self.assertEqual(runner.main(args), 2)
            ready.assert_not_called()
            self.assertEqual(runner.main(['--run', REV]), 2)
            ready.assert_called_once_with()
            start.assert_not_called()

    def test_private_build_and_helper_required(self):
        manifest = self.root / 'build-info.json'
        catalog = self.root / 'share/putgd/strings/en.cat'
        catalog.parent.mkdir(parents=True)
        catalog.write_bytes(b'fixture')
        for name in EXPECTED.values():
            (self.root / name).touch(mode=0o700)
        helper = self.root / 'test_capture_helper_fixture'
        identity = dict(gitCommit=REV, gitTree=TREE, sourceProvenance='supplied')
        manifest.write_text(json.dumps(identity))
        with patch.object(runner, 'ROOT', self.root), patch.object(runner.os, 'access', return_value=True):
            self.assertFalse(runner.ready())
            helper.touch(mode=0o700)
            self.assertTrue(runner.ready())
            for changes in (dict(gitCommit='d' * 40), dict(gitTree='e' * 40), dict(sourceProvenance='unknown')):
                manifest.write_text(json.dumps(identity | changes))
                self.assertFalse(runner.ready())

    def test_image_copies_only_the_reviewed_payload(self):
        recipe = (CHART / 'Containerfile').read_text().replace('\\\n', ' ')
        copies = [line.split()[2:] for line in recipe.splitlines() if line.startswith('COPY ')]
        self.assertEqual(len(copies), 2)
        self.assertEqual(copies[0][-1], '/stress/')
        self.assertCountEqual(copies[0][:-1], [*EXPECTED.values(), 'test_capture_helper_fixture',
                                              'build-info.json', 'runner.py'])
        self.assertEqual(copies[1], ['share/putgd/strings/en.cat', '/stress/share/putgd/strings/en.cat'])
        self.assertIn('CMD ["--disabled"]', recipe)


@unittest.skipUnless(shutil.which('helm'), 'needs Helm')
class Schedule(unittest.TestCase):
    def render(self, **values):
        return subprocess.run(['helm', 'template', 'trial', CHART, '-f', '-'], text=True,
                              input=json.dumps(dict({'digest': DIGEST, 'revision': REV}, **values)),
                              capture_output=True, check=True).stdout

    def test_offline_and_suspended_even_for_manual_trials(self):
        for values, mode in [({}, '--disabled'), (dict(enabled=True), '--run')]:
            chart = self.render(**values)
            for text in ('kind: CronJob', 'suspend: true', 'schedule: "0 3 * * 3"', 'timeZone: Etc/UTC',
                         'concurrencyPolicy: Forbid', 'backoffLimit: 0',
                         'activeDeadlineSeconds: 1350', 'policyTypes: [Ingress, Egress]',
                         'requests: { cpu: "1",', 'limits: { cpu: "1",',
                         'automountServiceAccountToken: false', 'readOnlyRootFilesystem: true',
                         'emptyDir: { medium: Memory, sizeLimit: 64Mi }', '@' + DIGEST,
                         f'args: ["{mode}", "{REV}"]'):
                self.assertIn(text, chart)
            for text in ('secret', 'persistentVolumeClaim', 'hostPath', 'hostNetwork', 'initContainers'):
                self.assertNotIn(text, chart)

    def test_refuse_unpinned_inputs_or_string_switch(self):
        for values in (dict(digest='latest'), dict(revision='nightly'), dict(enabled='false')):
            with self.assertRaises(subprocess.CalledProcessError):
                self.render(**values)
