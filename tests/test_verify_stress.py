"""Exercise the stress runner with stand-ins for the build, load and CTest."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


VERIFY = Path(__file__).resolve().parents[1] / 'charts/build/verify.sh'
NAMES = ('capture_process_integration', 'capture_control_integration', 'session_client_integration',
         'ui_control_integration', 'local_ipc_contract', 'config_reload_integration',
         'page_history_integration', 'storage_contract_integration', 'ui_endpoints_integration')


class Stress(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / 'python3').symlink_to(sys.executable)
        for path in ('tools/ci/provision-linux-sdk.sh', 'tools/proton/provision_runtime.py', 'tools/ci/ctest_preflight.py'):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).touch()
        for name, body in {
            'cmake': 'echo "$@" >> build.log',
            'chown': 'exit 0',
            'mktemp': 'echo "$PWD"',
            'yes': 'exec /bin/sleep 15',
            'runuser': 'echo "$@" > command.log; echo "$REPORT" > report.xml; exit "$STATUS"',
        }.items():
            script = self.root / name
            script.write_text('#!/bin/sh\n' + body + '\n')
            script.chmod(0o700)

    def verify(self, names=NAMES, first='', status=0, target='', test=''):
        cases = ''.join(f'<testcase name="{name}">{first if i == 0 else ""}</testcase>'
                        for i, name in enumerate(names))
        return subprocess.run(['/bin/bash', VERIFY], cwd=self.root, text=True, capture_output=True, timeout=5,
                              env=dict(PATH=str(self.root) + ':/usr/bin', TARGET=target, TEST_NAME=test,
                                       VERIFY='stress', REPORT=f'<testsuite>{cases}</testsuite>', STATUS=str(status)))

    def test_exact_repeats_on_full_dev_build(self):
        result = self.verify(reversed(NAMES))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--build --preset dev --parallel 8\n', (self.root / 'build.log').read_text())
        command = (self.root / 'command.log').read_text()
        self.assertIn('ctest --preset dev --parallel 4 --no-tests=error', command)
        self.assertIn('--repeat until-fail:10 -R ^(' + '|'.join(NAMES) + ')$', command)

    def test_missing_extra_duplicate_skipped_or_failed(self):
        for names in (NAMES[1:], NAMES + ('extra',), NAMES[1:] + (NAMES[1],)):
            self.assertNotEqual(self.verify(names).returncode, 0)
        self.assertNotEqual(self.verify(first='<skipped/>').returncode, 0)
        self.assertEqual(self.verify(status=8).returncode, 8)

    def test_rejects_selectors_before_building(self):
        self.assertEqual(self.verify(target='test_local_ipc', test='local_ipc_contract').returncode, 2)
        self.assertFalse((self.root / 'build.log').exists())

    def test_schedule_stays_suspended_and_uses_only_the_agent_config(self):
        job = (VERIFY.parents[2] / 'terraform/cluster/weekly-stress.tf').read_text()
        compact = ' '.join(job.split())
        for setting in ('suspend = true', 'concurrency_policy = "Forbid"', 'backoff_limit = 0',
                        'active_deadline_seconds = 5400', 'automount_service_account_token = false',
                        'items { key = "kubeconfig" path = "kubeconfig" }', '--branch nightly --no-tags',
                        'verify stress --commit "$(git rev-parse refs/remotes/origin/nightly)"'):
            self.assertIn(setting, compact)
        self.assertEqual(compact.count('volume_mount {'), 1)
        self.assertNotRegex(job, r'service_account_name|host_path|persistent_volume_claim|env_from')
