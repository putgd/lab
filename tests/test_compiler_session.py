"""Offline contracts for two private builds in one disposable Pod."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import baseline
if __package__:
    from .test_baseline import build_reply, fixture, lab
else:
    from test_baseline import build_reply, fixture, lab

IMAGE = 'ghcr.io/putgd/putgd-ci:native-ubuntu26.04-2026w50-' + 'a' * 16 + '@sha256:' + 'b' * 64
PACKAGE = 'ubuntu26.04'
RECIPE = 'settings_folders.config_file'


def snapshot(commit):
    return SimpleNamespace(root=Path('/fixture'), base='a' * 40, commit=commit * 40, tree=commit * 40,
                           env={}, private_input=(17, commit.encode()),
                           identity=dict(kind='worktree', head='c' * 40, commit=commit * 40,
                                         tree=commit * 40, dirty=True))


class Session(unittest.TestCase):
    def pipe(self, data, *, keep_open=False):
        reader, writer = os.pipe()
        stream = self.enterContext(os.fdopen(reader))
        output = self.enterContext(os.fdopen(writer, 'wb', buffering=0))
        output.write(data)
        if not keep_open:
            output.close()
        self.enterContext(patch.object(sys, 'stdin', stream))
        return output

    def kubectl(self, *args, **options):
        verb, resource = args[len(lab.KUBECTL):][:2]
        self.assertTrue(options['start_new_session'])
        self.assertLessEqual(options['timeout'], 30)
        if verb == 'create':
            name, _, values = self.start.call_args.args
            for kind in ('job', 'configmap'):
                self.objects[f'{kind}/{name}'] = values['sessionOwner'].encode()
        elif verb == 'get':
            self.assertIn('--ignore-not-found', args)
            return self.objects.get(resource, b'')
        elif verb == 'delete':
            self.assertIn('--wait=false', args)
            self.deleted.append(resource)
            del self.objects[resource]
        else:
            self.fail(verb)

    def assert_removed(self):
        self.assertEqual(self.objects, {})
        self.assertCountEqual(self.deleted, [f'{kind}/{c.args[0]}' for c in self.start.call_args_list
                                             for kind in ('job', 'configmap')])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(sys.modules, {lab.__name__: lab}))
        self.enterContext(patch.object(lab, 'LOGS', self.root))
        self.enterContext(patch.object(lab, 'jobs', set()))
        self.enterContext(patch.object(baseline, 'Baseline', side_effect=AssertionError('baseline cache')))
        self.enterContext(patch.object(lab, 'build', side_effect=AssertionError('ordinary build')))
        self.enterContext(patch.object(lab, 'Harness', return_value=SimpleNamespace(root=self.root, commit='pin')))
        self.enterContext(patch.object(lab, 'private_recipes', return_value=RECIPE))
        self.enterContext(patch.object(lab, 'check_private_receipt'))
        self.enterContext(patch.object(lab, 'read_receipt', return_value={}))
        self.pipe(b'rebuild\n')
        self.git = self.enterContext(patch.object(lab, 'git', side_effect=lambda cmd, *a, **k: {
            'symbolic-ref': 'refs/heads/fix', 'rev-parse': 'pin', 'status': '', 'show': '1767225600'}[cmd]))
        self.objects, self.deleted = {}, []
        self.start = self.enterContext(patch.object(lab, 'render', return_value=b'manifest'))
        self.run = self.enterContext(patch.object(lab, 'run', side_effect=self.kubectl))
        self.enterContext(patch.object(lab, 'start', side_effect=AssertionError('ordinary start')))
        self.enterContext(patch.object(lab, 'remove', side_effect=AssertionError('ordinary delete')))
        self.source = self.enterContext(patch.object(lab, 'Source', side_effect=[snapshot('d'), snapshot('e')]))
        self.image = self.enterContext(patch.object(lab, 'build_image', return_value=IMAGE))
        self.real_checks = lab.checks
        self.checks = self.enterContext(patch.object(lab, 'checks', return_value=[dict(folder='x', result='passed')]))
        self.args = SimpleNamespace(source=Path('/fixture'), desktop='kubuntu', recipe=RECIPE)

    def test_two_snapshots_single_job_and_fresh_desktops(self):
        with patch.object(lab, 'session_container', return_value=('pod', 'uid')) as container, \
                patch.object(lab, 'session_build', side_effect=['one', 'two']) as build:
            self.assertEqual(lab.trusted_session(self.args, self.root), 0)
        self.start.assert_called_once()
        job, chart, values = self.start.call_args.args
        self.assertEqual(chart, 'build')
        self.assertTrue(values['private'] and values['compilerSession'])
        self.assertEqual(values['sourceKind'], 'worktree')
        self.assertEqual(values['image'], IMAGE)
        self.assertEqual(container.call_args.args, (job, 'build', ('pod', 'uid')))
        self.assertEqual([c.args[3:5] for c in build.call_args_list], [('seed', 'pod'), ('build', 'pod')])
        self.assertEqual([c.kwargs['archive'] for c in self.checks.call_args_list], ['one', 'two'])
        self.assertEqual([c.kwargs['identity']['commit'] for c in self.checks.call_args_list], ['d'*40, 'e'*40])
        self.assert_removed()

    def test_changed_image_aborts_before_second_upload(self):
        self.image.side_effect = [IMAGE, IMAGE[:-1] + 'c']
        with patch.object(lab, 'session_container', return_value=('pod', 'uid')), \
                patch.object(lab, 'session_build') as build, self.assertRaisesRegex(lab.Failed, 'changed'):
            lab.trusted_session(self.args, self.root)
        build.assert_called_once()
        self.assert_removed()

    def test_changed_head_cannot_join_a_running_session(self):
        changed = snapshot('d')
        changed.identity['head'] = 'f' * 40
        self.source.side_effect = [snapshot('d'), changed]
        with patch.object(lab, 'session_container', return_value=('pod', 'uid')), \
                patch.object(lab, 'session_build') as build, self.assertRaisesRegex(lab.Failed, 'changed'):
            lab.trusted_session(self.args, self.root)
        build.assert_called_once()
        self.assert_removed()

    def test_deadline_during_build_removes_only_the_session(self):
        lab.jobs.add('unrelated')
        def expire(*args):
            lab.signal.getsignal(lab.signal.SIGALRM)()
        with patch.object(lab, 'session_container', return_value=('pod', 'uid')), \
                patch.object(lab, 'session_build', side_effect=expire), self.assertRaisesRegex(lab.Failed, 'expired'):
            lab.trusted_session(self.args, self.root)
        self.assertEqual(lab.jobs, {'unrelated'})
        self.assert_removed()
        self.checks.assert_not_called()

    def test_explicit_trust_required_again_and_a_failed_check_stays_failed(self):
        self.checks.return_value = [dict(folder='x', result='failed')]
        self.pipe(b'stop\r\n')
        with patch.object(lab, 'session_container', return_value=('pod', 'uid')), patch.object(lab, 'session_build'):
            self.assertEqual(lab.trusted_session(self.args, self.root), 1)
        self.source.assert_called_once()
        self.assert_removed()

    def test_closed_input_cannot_report_a_successful_pair(self):
        self.pipe(b'')
        with patch.object(lab, 'session_container', return_value=('pod', 'uid')), \
                patch.object(lab, 'session_build'), self.assertRaisesRegex(lab.Failed, 'incomplete'):
            lab.trusted_session(self.args, self.root)
        self.source.assert_called_once()
        self.assert_removed()

    def test_open_pipe_without_newline_times_out_and_removes_session(self):
        writer = self.pipe(b'rebuild', keep_open=True)
        # A regression to blocking readline must fail without hanging the suite.
        watchdog = threading.Timer(3, writer.close)
        watchdog.start()
        try:
            with patch.object(lab, 'SESSION_INPUT_SECONDS', 0.1), \
                    patch.object(lab, 'session_container', return_value=('pod', 'uid')), \
                    patch.object(lab, 'session_build') as build, self.assertRaisesRegex(lab.Failed, 'ten minutes'):
                lab.trusted_session(self.args, self.root)
            self.assertFalse(writer.closed)
            self.assertTrue(os.get_blocking(sys.stdin.fileno()))
        finally:
            watchdog.cancel()
            watchdog.join()
        self.source.assert_called_once()
        build.assert_called_once()
        self.assert_removed()

    def test_each_byte_uses_remaining_time_and_late_newline_is_rejected(self):
        self.pipe(b'stop\n')
        # Each byte is ready, but the newline arrives after the original deadline.
        with patch.object(lab.time, 'monotonic', side_effect=[0, 0, 100, 100, 200, 200, 300, 300, 599, 599, 601]), \
                patch.object(lab.select, 'select', wraps=lab.select.select) as wait, \
                self.assertRaisesRegex(lab.Failed, 'ten minutes'):
            lab.session_decision()
        self.assertEqual([call.args[-1] for call in wait.call_args_list], [600, 500, 400, 300, 1])

    def test_partial_eof_invalid_or_overlong_commands_are_incomplete(self):
        for command in (b'rebuild', b'stop', b'yes\n', b'\xff\n', b' ' * 64 + b'rebuild\n'):
            with self.subTest(command=command), self.assertRaisesRegex(lab.Failed, 'incomplete'):
                self.pipe(command)
                lab.session_decision()

    def test_interrupted_decision_restores_input_and_removes_compiler(self):
        with patch.object(lab, 'session_container', return_value=('pod', 'uid')), \
                patch.object(lab, 'session_build') as build, \
                patch.object(lab.select, 'select', side_effect=lab.stop_session), self.assertRaises(SystemExit):
            lab.trusted_session(self.args, self.root)
        self.assertTrue(os.get_blocking(sys.stdin.fileno()))
        self.source.assert_called_once()
        build.assert_called_once()
        self.assert_removed()

    def test_create_timeout_with_only_a_configmap(self):
        def timeout(*args, **options):
            if 'create' in args:
                name, _, values = self.start.call_args.args
                self.objects['configmap/' + name] = values['sessionOwner'].encode()
                raise subprocess.TimeoutExpired(args, 30)
            return self.kubectl(*args, **options)

        self.run.side_effect = timeout
        with self.assertRaisesRegex(lab.Failed, 'Timed out creating'):
            lab.trusted_session(self.args, self.root)
        self.assertEqual(self.objects, {})
        self.assertEqual(self.deleted, ['configmap/' + self.start.call_args.args[0]])
        self.checks.assert_not_called()

    def test_partial_create_does_not_delete_a_foreign_job(self):
        def collide(*args, **options):
            if 'create' in args:
                self.kubectl(*args, **options)
                self.objects['job/' + self.start.call_args.args[0]] = b'another-owner'
                raise lab.Failed('already exists')
            return self.kubectl(*args, **options)

        self.run.side_effect = collide
        with self.assertRaisesRegex(lab.Failed, 'already exists'):
            lab.trusted_session(self.args, self.root)
        name = self.start.call_args.args[0]
        self.assertEqual(self.objects, {'job/' + name: b'another-owner'})
        self.assertEqual(self.deleted, ['configmap/' + name])
        self.checks.assert_not_called()

    def test_interrupted_desktop_create_cleans_both_jobs_and_retries_delete(self):
        def interrupt(*args, **options):
            if 'delete' in args and not failures:
                failures.append(args)
                raise subprocess.TimeoutExpired(args, 5)
            reply = self.kubectl(*args, **options)
            if 'create' in args and self.start.call_args.args[1] == 'desktop':
                lab.stop_session()
            return reply

        failures = []
        self.run.side_effect = interrupt
        self.checks.side_effect = self.real_checks
        with patch.object(lab, 'session_container', return_value=('pod', 'uid')), \
                patch.object(lab, 'session_build', return_value=self.root / 'private.tar'), \
                patch.object(lab.time, 'sleep'), self.assertRaises(SystemExit) as interrupted:
            lab.trusted_session(self.args, self.root)
        self.assertEqual(interrupted.exception.code, 130)
        self.assertEqual([c.args[1] for c in self.start.call_args_list], ['build', 'desktop'])
        self.assertEqual(len(failures), 1)
        self.assert_removed()

    def test_cleanup_reports_persistent_failure_and_still_deletes_peer(self):
        def unavailable(*args, **options):
            if 'delete' in args and 'job/test' in args:
                raise lab.Failed('unreachable')
            return self.kubectl(*args, **options)

        self.run.side_effect = unavailable
        session = lab.SessionJobs()
        session.start('test', 'build', {})
        with patch.object(lab.time, 'sleep'), self.assertRaisesRegex(lab.Failed, 'job/test'):
            session.remove()
        self.assertEqual(session.pending, {'job/test'})
        self.assertEqual(self.deleted, ['configmap/test'])

    def test_baseline_pr_and_unpinned_image_cannot_start(self):
        pr = snapshot('e')
        pr.identity['kind'] = 'pr'
        self.source.side_effect = [snapshot('a'), pr, snapshot('e')]
        self.image.return_value = IMAGE.split('@')[0]
        for i in range(3):
            work = self.root / str(i)
            work.mkdir()
            with self.assertRaises(lab.Failed):
                lab.trusted_session(self.args, work)
        self.start.assert_not_called()

    def test_no_revision_or_release_switches(self):
        for extra in (['--pr', '42'], ['--commit', 'a'*40], ['--red'], ['nightly'], ['--package', 'appimage']):
            with patch.object(sys, 'argv', ['lab', 'trusted-session', '--source', '.', '--desktop', 'kubuntu',
                                            RECIPE, *extra]), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                lab.main()
        self.start.assert_not_called()

    def test_cannot_switch_pods_or_continue_after_init_failure(self):
        item = dict(metadata=dict(name='pod', uid='uid'), status=dict(phase='Pending', initContainerStatuses=[
            dict(name='seed', state=dict(running={}))]))
        with patch.object(lab, 'run', side_effect=lambda *a, **k: json.dumps(dict(items=[item]))):
            self.assertEqual(lab.session_container('job', 'seed', None), ('pod', 'uid'))
            with self.assertRaisesRegex(lab.Failed, 'changed'):
                lab.session_container('job', 'build', ('pod', 'other'))
            item['status']['initContainerStatuses'][0]['state'] = dict(terminated=dict(exitCode=1))
            with self.assertRaisesRegex(lab.Failed, 'stopped'):
                lab.session_container('job', 'build', ('pod', 'uid'))

    def test_container_timeout_includes_scheduling_or_waiting_reason(self):
        for reason, detail in [
            ('Insufficient memory', dict(conditions=[dict(type='PodScheduled', status='False',
                                                          reason='Unschedulable', message='Insufficient memory')])),
            ('ImagePullBackOff', dict(initContainerStatuses=[
                dict(name='seed', state=dict(waiting=dict(reason='ImagePullBackOff')))])),
        ]:
            item = dict(metadata=dict(name='pod', uid='uid'), status=dict(phase='Pending', **detail))
            with patch.object(lab.time, 'monotonic', side_effect=[0, 1, 901]), patch.object(lab.time, 'sleep'), \
                    patch.object(lab, 'run', return_value=json.dumps(dict(items=[item]))), \
                    self.assertRaisesRegex(lab.Failed, reason):
                lab.session_container('job', 'seed', None)

    def test_seeded_wait_reports_capacity_and_keeps_waiting_past_fifteen_minutes(self):
        status = dict(phase='Pending', conditions=[dict(type='PodScheduled', status='False',
                                                        reason='Unschedulable', message='Insufficient memory')])
        pending = dict(metadata=dict(name='pod', uid='uid'), status=status)
        with patch.object(lab.time, 'monotonic', side_effect=[0, 59, 60, 61, 901, 2700]), \
                patch.object(lab.time, 'sleep'), patch.object(lab, 'say') as report, \
                patch.object(lab, 'run', return_value=json.dumps(dict(items=[pending]))) as lookup, \
                self.assertRaisesRegex(lab.Failed, '45 minutes: Unschedulable Insufficient memory'):
            lab.session_container('job', 'seed', None, seeded=True)
        self.assertEqual(report.call_count, 2)
        report.assert_called_with('job', 'waiting for compiler container seed: Unschedulable Insufficient memory')
        self.assertEqual(lookup.call_args.kwargs['timeout'], 1799)

    def test_stalled_pod_lookup_is_bounded_by_remaining_startup_time(self):
        with patch.object(lab.time, 'monotonic', side_effect=[0, 897]), \
                patch.object(lab, 'run', side_effect=subprocess.TimeoutExpired('get', 3)) as lookup, \
                self.assertRaisesRegex(lab.Failed, 'query timed out'):
            lab.session_container('job', 'seed', None)
        self.assertEqual(lookup.call_args.kwargs['timeout'], 3)

    def test_short_chunk_retries_in_the_same_container_without_resending_source(self):
        def transfer(command, consume, *, deadline, cancelled):
            ack.assert_not_called()
            self.assertEqual(command[:len(prefix) + 1], [*prefix, '--'])
            deadlines.add(deadline)
            if 'dd' in command:
                offsets.append(next(arg for arg in command if arg.startswith('skip=')))
                if len(offsets) == 2:
                    return consume(io.BytesIO(b'short'))
            return build_reply(command, consume, raw)

        for stage, source in [('seed', snapshot('d')), ('build', snapshot('e'))]:
            prefix = [*lab.KUBECTL, 'exec', 'pod', '-c', stage]
            inputs = baseline.recipe(lab, source, PACKAGE, IMAGE)
            raw = fixture(inputs['build']).getvalue()
            offsets, deadlines, record = [], set(), {}
            with self.subTest(stage=stage), patch.object(lab, 'BUILD_CHUNK', 4096), \
                    patch.object(subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as execute, \
                    patch.object(lab, 'private_transfer', transfer), patch.object(lab, 'run') as ack:
                archive = lab.session_build(source, PACKAGE, IMAGE, stage, 'pod', self.root, record=record)
                execute.assert_called_once()
                self.assertEqual(execute.call_args.kwargs['input'], source.private_input[1])
                command = execute.call_args.args[0]
                self.assertEqual(command[:len(prefix) + 2], [*prefix, '-i', '--'])
                self.assertIn('COMMIT=' + source.commit, command)
                self.assertIn('SOURCE_TREE=' + source.tree, command)
                self.assertEqual(offsets, ['skip=0', 'skip=4096', 'skip=4096', 'skip=8192'])
                self.assertEqual(len(deadlines), 1)
                self.assertEqual(record['inputs'], inputs)
                self.assertEqual(record['artifact'], baseline.inspect_build(lab, archive, inputs))
                ack.assert_called_once_with(*prefix, '--', 'touch', '/work/collected')

    def test_incomplete_corrupt_or_stale_archive_never_acknowledged(self):
        def transfer(command, consume, **options):
            if fault == 'truncated':
                return build_reply(command, consume, raw[:513])
            if 'dd' in command:
                if fault == 'short':
                    return consume(io.BytesIO(b'short'))
                if fault == 'checksum':
                    return consume(io.BytesIO(b'X' * len(raw)))
            return build_reply(command, consume, raw)

        for fault, message in [('short', 'Short private build chunk'), ('checksum', 'checksum mismatch'),
                               ('truncated', 'during a tar member'), ('stale', 'Invalid package')]:
            source = snapshot('e')
            built = snapshot('d') if fault == 'stale' else source
            raw = fixture(baseline.recipe(lab, built, PACKAGE, IMAGE)['build']).getvalue()
            work = self.root / fault
            work.mkdir()
            record = {}
            with self.subTest(fault=fault), patch.object(lab, 'LOGS', work), \
                    patch.object(subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as execute, \
                    patch.object(lab, 'private_transfer', side_effect=transfer) as read, patch.object(lab, 'run') as ack:
                with self.assertRaisesRegex(lab.Failed, message):
                    lab.session_build(source, PACKAGE, IMAGE, 'build', 'pod', work, record=record)
                execute.assert_called_once()
                self.assertEqual(read.call_count, 1 + (lab.BUILD_TRIES if fault == 'short' else 1))
                ack.assert_not_called()
                self.assertEqual(record, {})
                if fault != 'stale':
                    self.assertFalse((work / 'build.tar').exists())

    def test_failed_exec_or_transfer_never_advances(self):
        with patch.object(subprocess, 'run', return_value=SimpleNamespace(returncode=1)) as execute, \
                patch.object(lab, 'private_transfer', side_effect=lab.Failed('interrupted')) as transfer, \
                patch.object(lab, 'run') as ack:
            with self.assertRaisesRegex(lab.Failed, 'failed during seed'):
                lab.session_build(snapshot('d'), PACKAGE, IMAGE, 'seed', 'pod', self.root)
            transfer.assert_not_called()
            execute.return_value.returncode = 0
            with self.assertRaisesRegex(lab.Failed, 'interrupted'):
                lab.session_build(snapshot('e'), PACKAGE, IMAGE, 'build', 'pod', self.root)
            ack.assert_not_called()


class Chart(unittest.TestCase):
    def test_runtime_refuses_unbounded_storage_and_clears_inherited_settings(self):
        script = (lab.LAB / 'charts/build/build.sh').read_text()
        setup = script.split('exec bash /lab/verify.sh\nfi', 1)[1].split('# made NAME KEY', 1)[0]
        code = '''set -euo pipefail
git() { echo fixture; }
stat() { if [[ $3 == %T ]]; then echo "$FS"; else echo "$BLOCKS 4096"; fi; }
mkdir() { [[ $3 == /compiler/tmp ]]; }
ccache() {
  [[ $1 == --zero-stats && -z ${CCACHE_DISABLE-} && -z ${CCACHE_REMOTE_STORAGE-} &&
     $CMAKE_CXX_COMPILER_LAUNCHER == ccache && $CCACHE_DIR == /compiler &&
     $CCACHE_NODIRECT == 1 && $CCACHE_COMPILERCHECK == content && $CCACHE_CONFIGPATH == /dev/null ]]
  echo enabled
}
''' + setup
        for fs, blocks, ok in [('tmpfs', '524288', True), ('tmpfs', '524289', False), ('tmpfs', '524287', False),
                               ('tmpfs', '0', False), ('ext4', '524288', False)]:
            env = dict(COMPILER_SESSION='worktree', COMMIT='fixture', SOURCE_TREE='fixture',
                       CCACHE_DISABLE='1', CCACHE_REMOTE_STORAGE='forbidden', FS=fs, BLOCKS=blocks)
            run = subprocess.run(['bash', '-c', code], env=env, text=True, capture_output=True)
            self.assertEqual(run.returncode == 0, ok, run.stderr)
            self.assertEqual(run.stdout.strip(), 'enabled' if ok else '')

    def render(self, **changes):
        values = dict(private=True, compilerSession=True, sourceKind='worktree',
                      image=IMAGE, package=PACKAGE, format='DEB')
        return subprocess.run(['helm', 'template', 'trial', lab.LAB / 'charts/build', '-f', '-'],
                              input=json.dumps(values | changes), text=True, capture_output=True)

    def test_only_the_two_builders_mount_bounded_memory(self):
        rendered = self.render()
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        job = rendered.stdout.split('kind: Job')[-1]
        self.assertIn('emptyDir: { medium: Memory, sizeLimit: 2Gi }', job)
        self.assertEqual(job.count('mountPath: /compiler'), 2)
        self.assertIn('activeDeadlineSeconds: 4500', job)
        self.assertIn('activeDeadlineSeconds: 3600', job)
        self.assertIn('automountServiceAccountToken: false', job)
        init, main = job.split('      containers:')
        self.assertIn('name: work, mountPath: /work }', init.split('- name: seed')[1])
        self.assertIn('name: cache, mountPath: /work }', main)
        self.assertNotRegex(job, 'hostPath|persistentVolumeClaim|secretName|/login|/crane')
        ordinary = self.render(compilerSession=False)
        self.assertEqual(ordinary.returncode, 0, ordinary.stderr)
        self.assertNotIn('/compiler', ordinary.stdout.split('kind: Job')[-1])

    def test_seed_mount_is_invisible_to_both_source_builders(self):
        for key, value, stage in [('prepareSeed', True, 'install'), ('compilerSeed', 'a' * 64, 'restore')]:
            with self.subTest(stage=stage):
                rendered = self.render(**{key: value})
                self.assertEqual(rendered.returncode, 0, rendered.stderr)
                job = rendered.stdout.split('kind: Job')[-1]
                self.assertEqual(job.count('mountPath: /dev-cache'), 1)
                if stage == 'restore':
                    self.assertIn('values: [lab66, lab71]', job)
                    self.assertIn('activeDeadlineSeconds: 6300', job)
                    self.assertIn('activeDeadlineSeconds: 3600', job)
                    self.assertIn('requests: { cpu: "6", memory: 10Gi }', job)
                    self.assertIn('limits:\n              memory: 10Gi\n              cpu: "6"', job)
                else:
                    self.assertIn('kubernetes.io/hostname: lab66', job)
                    self.assertIn('activeDeadlineSeconds: 4500', job)
                self.assertNotRegex(job, 'secretName|/login|/crane')
                worker = job.split('- name: ' + stage, 1)[1].split('\n        - name:', 1)[0]
                mount = next(line for line in worker.splitlines() if 'mountPath: /dev-cache' in line)
                self.assertIn('subPath: dev', mount)
                self.assertEqual('readOnly: true' in mount, stage == 'restore')
                for change in [dict(private=False), dict(sourceKind='pr'), dict(compilerSession=False),
                               dict(verify='unit'), dict(format='RPM')]:
                    self.assertNotEqual(self.render(**{key: value}, **change).returncode, 0)
        for invalid in [dict(prepareSeed='true'), dict(compilerSeed='abc'),
                        dict(prepareSeed=True, compilerSeed='b' * 64)]:
            self.assertNotEqual(self.render(**invalid).returncode, 0)

    def test_seed_replica_rejects_conflicting_build_values(self):
        values = dict(image=IMAGE, replicateSeed='a' * 64, sessionOwner='test-owner')
        for change in ({}, dict(replicateSeed=True), dict(prepareSeed=True), dict(compilerSession=True),
                       dict(compilerSeed='b' * 64), dict(private=True), dict(sessionOwner='')):
            with self.subTest(change=change):
                rendered = subprocess.run(['helm', 'template', 'trial', lab.LAB / 'charts/build', '-f', '-'],
                                          input=json.dumps(values | change), text=True, capture_output=True)
                self.assertEqual(rendered.returncode == 0, not change, rendered.stderr)
                if not change:
                    self.assertIn('kubernetes.io/hostname: lab71', rendered.stdout)
                    self.assertEqual(rendered.stdout.count('kind: Job'), 1)

    def test_cleanup_marker_is_on_both_objects_only_for_session_runs(self):
        for owner in ('trial-owner', ''):
            build = self.render(sessionOwner=owner)
            desktop = subprocess.run(['helm', 'template', 'checks-trial', lab.LAB / 'charts/desktop', '-f', '-'],
                                     input=json.dumps(dict(image='test', test='true', private=True,
                                                           sessionOwner=owner)), text=True, capture_output=True)
            for rendered in (build, desktop):
                self.assertEqual(rendered.returncode, 0, rendered.stderr)
                config, job = rendered.stdout.split('kind: Job\n', 1)
                for metadata in (config.split('\ndata:', 1)[0], job.split('\nspec:', 1)[0]):
                    self.assertEqual('lab.put.gd/session: "trial-owner"' in metadata, bool(owner))

    def test_invalid_sessions_do_not_render(self):
        for changes in [dict(private=False), dict(sourceKind='pr'), dict(sourceKind='commit'), dict(verify='unit'),
                        dict(tag='publish'), dict(image=IMAGE.split('@')[0]), dict(compilerSession='true')]:
            with self.subTest(changes=changes):
                self.assertNotEqual(self.render(**changes).returncode, 0)
