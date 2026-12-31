"""Exercise the stress runner with stand-ins for the build, load and CTest."""
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


VERIFY = Path(__file__).resolve().parents[1] / 'charts/build/verify.sh'
loader = SourceFileLoader('lab', str(VERIFY.parents[2] / 'lab'))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)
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

    def verify(self, names=NAMES, first='', status=0, target='', test='', first_status='run'):
        cases = ''.join(f'<testcase name="{name}" status="{first_status if i == 0 else "run"}">'
                        f'{first if i == 0 else ""}</testcase>'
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

    def test_a_finished_sdk_replaces_the_build_only_if_the_check_accepts_it(self):
        (self.root / 'tools/ci/provision-linux-sdk.sh').write_text('mkdir -p build/sdk; echo own > build/sdk/lib')
        script = self.root / 'verify.sh'
        script.write_text(VERIFY.read_text().replace('/sdk/build', str(self.root / 'finished/build')))
        shutil.copy(VERIFY.parent / 'stress-tests.txt', self.root)
        self.enterContext(patch.dict(globals(), VERIFY=script))

        def check(accepts):
            (self.root / 'tools/ci/sdk_cache.py').write_text(
                "import sys\nif sys.argv[1] == 'key': open('build/ci-sdk-environment.json', 'w'); print('k')\n"
                f"else: sys.exit(sys.argv[2:] != ['--key', 'k'] or not {accepts})")
            result = self.verify()
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout, (self.root / 'build/sdk/lib').read_text().strip()
        said, used = check(True)
        self.assertIn('== Building the pinned SDK: the lab has no finished one', said)
        self.assertEqual(used, 'own')
        shutil.rmtree(self.root / 'build')
        (self.root / 'finished/build/sdk').mkdir(parents=True)
        (self.root / 'finished/build/sdk/lib').write_text('finished')
        (self.root / 'finished/build/sdk-cache.json').write_text('{}')
        said, used = check(True)
        self.assertIn('== Using the finished SDK', said)
        self.assertNotIn('Building the pinned SDK', said)
        self.assertEqual(used, 'finished')
        shutil.rmtree(self.root / 'build')
        (self.root / 'finished/build/sdk/extra').write_text('finished')
        said, used = check(False)
        self.assertIn('== Building the pinned SDK: the lab has no finished one', said)
        self.assertEqual(used, 'own')
        self.assertFalse((self.root / 'build/sdk/extra').exists())
        self.assertEqual([path.name for path in (self.root / 'build').iterdir() if 'sdk' in path.name], ['sdk'])
        shutil.rmtree(self.root / 'build')
        (self.root / 'finished/build/sdk-cache.json').unlink()      # only half of it arrived
        said, used = check(True)
        self.assertEqual(used, 'own')
        self.assertFalse((self.root / 'build/sdk/extra').exists())

    def test_missing_extra_duplicate_skipped_or_failed(self):
        for names in (NAMES[1:], NAMES + ('extra',), NAMES[1:] + (NAMES[1],)):
            self.assertNotEqual(self.verify(names).returncode, 0)
        self.assertNotEqual(self.verify(first='<skipped/>').returncode, 0)
        self.assertEqual(self.verify(status=8).returncode, 8)

    def test_status_alone_can_skip_a_test(self):
        for status in ('skipped', 'notrun', 'disabled'):
            with self.subTest(status=status):
                result = self.verify(first_status=status)
                self.assertEqual(result.returncode, 1)
                self.assertIn('== Stress: skipped ' + NAMES[0], result.stdout)

    def test_dead_worker_invalidates_a_green_ctest(self):
        # Elect one worker to exit. Finish the fake CTest only once it is gone.
        (self.root / 'yes').write_text("""#!/bin/sh
if mkdir elected 2>/dev/null; then echo $$ > dead; exit 1; fi
exec /bin/sleep 15
""")
        (self.root / 'runuser').write_text("""#!/bin/sh
while [ ! -s dead ] || kill -0 "$(cat dead)" 2>/dev/null; do sleep 0.01; done
echo "$REPORT" > report.xml
""")
        result = self.verify()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('== Stress: load worker exited early', result.stdout)

    def test_scheduled_failure_survives_log_cleanup_without_raw_output(self):
        result = self.verify(NAMES[:-1] + ('private-text',), status=8,
                             first='<failure message="private-text">private-text</failure>')
        self.assertEqual(result.returncode, 8)
        skip = self.verify(first='<skipped/>')
        commit = 'a' * 40
        source = SimpleNamespace(commit=commit, private_input=(1, b'pack'))
        captured = io.StringIO()
        reports = []

        def follow(name, log, seen):
            for line in ('== private-text', '== Stress: failed private-text', '== Stress: load worker exited early',
                         *skip.stdout.splitlines()):
                self.assertFalse(seen(line))
            return False

        def refresh(name, log):
            log.write_text(result.stdout * 100 + '== Stress: failed ' + NAMES[0] + ' private-text\n')

        def run(*command, **kwargs):
            action, *args = command[len(lab.KUBECTL):]
            if action == 'exec':
                return b''
            if action == 'get':
                self.assertEqual(args[0], 'configmap')
                return b''
            self.assertEqual((action, args), ('create', ['-f', '-']))
            reports.append(json.loads(kwargs['input']))

        with tempfile.TemporaryDirectory() as logs, patch.object(lab, 'LOGS', Path(logs) / 'controller'), \
                patch.object(lab, 'Source', return_value=source), patch.object(lab, 'build_image', return_value='image'), \
                patch.object(lab, 'start'), patch.object(lab, 'pod', return_value='pod'), patch.object(lab, 'run', run), \
                patch.object(lab, 'follow', follow), patch.object(lab, 'refresh_log', refresh), \
                patch.object(lab.signal, 'signal'), patch.dict(os.environ, LAB_WEEKLY_STRESS='1'), \
                patch.object(sys, 'argv', ['lab', 'verify', 'stress', '--commit', commit]), \
                patch.object(sys, 'stdout', captured):
            self.assertEqual(lab.main(), 1)
        report, = reports
        self.assertEqual(report['kind'], 'ConfigMap')
        self.assertEqual(report['metadata']['name'], 'weekly-stress-failure-0')
        self.assertNotIn('ownerReferences', report['metadata'])
        self.assertNotIn('private-text', captured.getvalue() + json.dumps(report))
        self.assertEqual(report['data']['commit'], commit)
        self.assertEqual(report['data']['summary'].splitlines(), sorted([
            'failed ' + NAMES[0], 'skipped ' + NAMES[0], 'missing ' + NAMES[-1],
            'unexpected CTest name', 'load worker exited early', 'CTest failed']))

    def test_report_rotation_preserves_newest_and_refuses_unrelated_maps(self):
        def existing(day, app='weekly-stress'):
            return json.dumps(dict(metadata=dict(creationTimestamp=f'2026-12-{day}', labels=dict(app=app))))
        with patch.object(lab, 'run', side_effect=[existing(20), existing(13), b'', b'']) as run:
            lab.retain_stress_failure('a' * 40, {'CTest failed'})
            self.assertEqual(run.call_args_list[2].args[-4:],
                             ('delete', '--wait=false', 'configmap', 'weekly-stress-failure-1'))
            self.assertEqual(json.loads(run.call_args.kwargs['input'])['metadata']['name'], 'weekly-stress-failure-1')
        with patch.object(lab, 'run', return_value=existing(13, 'other')) as run, self.assertRaises(lab.Failed):
            lab.retain_stress_failure('a' * 40, {'CTest failed'})
        run.assert_called_once()

    def test_success_leaves_previous_failures_alone_and_errors_stay_private(self):
        args = SimpleNamespace(commit='a' * 40)
        with patch.object(lab, 'Source'), patch.object(lab, 'verify', return_value=0), \
                patch.object(lab, 'retain_stress_failure') as save:
            self.assertEqual(lab.weekly_stress(self.root, args), 0)
            save.assert_not_called()
        with patch.object(lab, 'Source', side_effect=lab.Failed('private-text')), \
                patch.object(lab, 'retain_stress_failure', side_effect=lab.Failed('private-text')) as save, \
                patch.object(sys, 'stdout', io.StringIO()) as captured:
            self.assertEqual(lab.weekly_stress(self.root, args), 2)
            save.assert_called_once_with(args.commit, {'verification controller failed'})
            self.assertNotIn('private-text', captured.getvalue())
            self.assertIn('could not retain', captured.getvalue())

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_rendered_private_cpu_limits(self):
        for suite, limit in [('stress', 6), ('unit', 10)]:
            with self.subTest(suite=suite):
                rendered = subprocess.check_output(['helm', 'template', 'trial', VERIFY.parent, '--set',
                                                    f'image=example,private=true,verify={suite}'], text=True)
                job = rendered.split('kind: Job')[-1]
                self.assertRegex(job, rf'limits:\s+memory: 20Gi\s+cpu: "{limit}"\s')

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_only_focused_unit_check_requests_less_capacity_and_builds_in_memory(self):
        focus = ',target=test_scroll_tracker,testName=scroll_opening'
        disk, ram = '{}', '{ medium: Memory, sizeLimit: 5Gi }'
        for suite, selectors, cpu, memory, limit, work, checked in [
            ('unit', '', '6', '8Gi', '20Gi', disk, '/work, /cache'),
            ('unit', focus, '2', '6Gi', '13Gi', ram, '/cache'),
            ('sanitizers', focus, '6', '8Gi', '20Gi', disk, '/work, /cache'),
        ]:
            with self.subTest(suite=suite, selectors=selectors):
                rendered = subprocess.check_output(['helm', 'template', 'trial', VERIFY.parent, '--set',
                                                    f'image=example,private=true,verify={suite}{selectors}'], text=True)
                job = rendered.split('kind: Job')[-1]
                self.assertIn(f'requests: {{ cpu: "{cpu}", memory: {memory} }}', job)
                self.assertRegex(job, rf'limits:\s+memory: {limit}\s+cpu: "10"\s')
                self.assertIn(f'- {{ name: work, emptyDir: {work} }}', job)
                self.assertIn('- { name: cache, emptyDir: {} }', job)
                # The lab66 guard wants 60 GiB free, which a folder in memory never has.
                self.assertIn(f'command: [sh, /lab/space.sh, {checked}]', job)

    def test_rejects_selectors_before_building(self):
        self.assertEqual(self.verify(target='test_local_ipc', test='local_ipc_contract').returncode, 2)
        self.assertFalse((self.root / 'build.log').exists())

    def test_schedule_stays_suspended_and_uses_only_the_agent_config(self):
        job = (VERIFY.parents[2] / 'terraform/cluster/weekly-stress.tf').read_text()
        compact = ' '.join(job.split())
        for setting in ('suspend = true', 'concurrency_policy = "Forbid"', 'backoff_limit = 0',
                        'active_deadline_seconds = 5400', 'automount_service_account_token = false',
                        'items { key = "kubeconfig" path = "kubeconfig" }', '--branch nightly --no-tags',
                        'export LAB_WEEKLY_STRESS=1', 'verify stress --commit "$(git rev-parse refs/remotes/origin/nightly)"'):
            self.assertIn(setting, compact)
        self.assertEqual(compact.count('volume_mount {'), 1)
        self.assertNotRegex(job, r'service_account_name|host_path|persistent_volume_claim|env_from')
