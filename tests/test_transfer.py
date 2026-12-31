"""Offline desktop exports. Only the fake sender opens a pipe."""
import contextlib
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

loader = SourceFileLoader('lab', str(Path(__file__).resolve().parents[1] / 'lab'))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)

# Stand in for kubectl exec. Record each requested offset before doing anything that could block.
SENDER = '''
from pathlib import Path
import sys, time
root = Path(__file__).parent
offset = int(sys.argv[-1].split('--export ')[1])
trace = root / 'trace'
with trace.open('a') as log:
    print(offset, file=log)
step = (root / 'actions').read_text().split()[len(trace.read_text().split()) - 1]
data = (root / 'bytes').read_bytes()[offset:]
if step == 'noisy':
    sys.stderr.buffer.write(b'x' * 1024**2)
if step == 'hang':
    time.sleep(20)
if step == 'short-hang':
    import os
    sys.stdout.buffer.write(data[:13])
    sys.stdout.buffer.flush()
    os.close(1)
    time.sleep(20)
if step.isdigit():
    sys.stdout.buffer.write(data[:int(step)])
    sys.exit(1 if offset else 0)
sys.stdout.buffer.write(data)
if step == 'wait':
    sys.stdout.buffer.flush()
    import os
    os.close(1)
    time.sleep(20)
sys.exit(int(step == 'error'))
'''


class Published(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.logs = self.root / 'logs'
        self.logs.mkdir()
        self.run_dir = self.root / 'runs/one'
        self.run_dir.mkdir(parents=True)
        self.harness = SimpleNamespace(commit='a' * 40, bundle=b'harness')
        self.row = dict(recipe='example.capture', result='passed', reason='ok', seconds=4)
        self.plan = dict(tag='v1.2.3-nightly', desktop='mint-cinnamon-x11', package='deb',
                         host='container', mode='container', recipes=[dict(name=self.row['recipe'])], red=False)
        self.attempt = dict(self.row, source=dict(commit=self.harness.commit, changed=[]))
        self.trace = self.root / 'trace'
        self.sender = self.root / 'sender.py'
        self.sender.write_text(SENDER)
        self.enterContext(patch.object(lab, 'KUBECTL', [sys.executable, str(self.sender)]))
        self.enterContext(patch.object(lab, 'LOGS', self.logs))
        self.enterContext(patch.object(lab.time, 'sleep'))  # skip retry backoff, never the sender's sleep
        self.start = self.enterContext(patch.object(lab, 'start'))
        self.enterContext(patch.object(lab, 'pod', return_value='one-pod'))
        self.remove = self.enterContext(patch.object(lab, 'remove'))
        self.run = self.enterContext(patch.object(lab, 'run'))
        self.enterContext(patch.object(lab, 'follow', side_effect=self.logs_for_job))
        self.duplicate = False
        self.data = os.urandom(192 * 1024)
        (self.run_dir / 'picture').write_bytes(self.data)
        self.prepare()

    def export(self, offset=0):
        return subprocess.check_output([sys.executable, '-I', lab.LAB / 'tests/checks.py', '--export', str(offset)],
                                       cwd=self.run_dir.parent)

    def prepare(self):
        (self.run_dir / 'run.json').write_text(json.dumps(self.plan))
        (self.run_dir / 'results.json').write_text(json.dumps(dict(results=[self.attempt])))
        self.payload(self.export())

    def payload(self, data):
        (self.root / 'bytes').write_bytes(data)
        self.reply = dict(size=len(data), sha256=hashlib.sha256(data).hexdigest(), results=[self.row.copy()])

    def logs_for_job(self, name, log, step):
        log.write_text('desktop\n')
        settings = self.start.call_args.args[2]['settings']
        self.assertGreater(settings['collectionSeconds'], lab.EXPORT_SECONDS + lab.ACK_SECONDS * lab.ACK_TRIES)
        line = 'RESULTS ' + settings['resultsId'] + ' ' + json.dumps(self.reply)
        step('RESULTS []')
        step('suite: ' + line)
        self.assertFalse(self.trace.exists())
        step(line)
        self.assertFalse(list(self.logs.rglob('run.json')))
        if self.duplicate:
            step(line)
        return self.row['result'] == 'passed'

    def collect(self, actions, *, recipes='example.*', gpu=None, delivery=None):
        (self.root / 'actions').write_text(actions)
        self.trace.unlink(missing_ok=True)
        return lab.checks(self.harness, 'mint', '1.2.3-nightly', recipes, 'ubuntu24.04', '', 60,
                          gpu=gpu, delivery=delivery)

    def test_delivery_uses_the_original_dispatch_and_verified_archive(self):
        delivery = Mock(announced=False, requested=('example.capture',))
        self.run.side_effect = lambda *a, **kw: setattr(self.harness, 'commit', 'b' * 40)
        result, = self.collect('ok', recipes='example.capture', delivery=delivery)
        self.assertIs(delivery.announced, True)
        self.assertEqual(delivery.archive_sha256, self.reply['sha256'])
        delivery.bind.assert_called_once_with(Path(result['folder']) / 'one', 'a' * 40, b'harness')
        self.assertFalse(any('get' in call.args for call in self.run.call_args_list))

    def test_failed_job_without_handoff_reads_only_its_desktop_before_cleanup(self):
        def lookup(*args, **kwargs):
            if 'get' not in args:
                return
            self.remove.assert_not_called()
            self.assertEqual(args, (*lab.KUBECTL, 'get', 'pod', 'one-pod', '-o', 'json'))
            self.assertEqual(kwargs, dict(timeout=5))
            owner = dict(controller=True, kind='Job', name=self.start.call_args.args[0])
            other = dict(name='other', state=dict(terminated=dict(exitCode=0, reason='Completed')))
            ended = dict(reason='OOMKilled', exitCode=137, message='private-output')
            desktop = dict(name='desktop', state=dict(terminated=ended))
            return json.dumps(dict(metadata=dict(name='one-pod', ownerReferences=[owner]),
                                   status=dict(reason='private-output', containerStatuses=[other, desktop])))

        def failed(name, log, step):
            log.write_text('worker stopped')
            return False

        self.run.side_effect = lookup
        delivery = Mock(announced=False)
        with patch.object(lab, 'follow', side_effect=failed):
            row, = self.collect('', delivery=delivery)
        self.assertEqual(delivery.termination, dict(exit_code=137, reason='OOMKilled'))
        self.assertFalse(delivery.announced)
        delivery.bind.assert_not_called()
        self.assertEqual(row['result'], 'couldnt-run')
        self.remove.assert_called_once_with(self.start.call_args.args[0])

    def test_termination_omits_unknown_text_invalid_codes_and_foreign_pods(self):
        owner = dict(controller=True, kind='Job', name='job')
        ended = dict(exitCode=137, reason='private-output')
        status = dict(containerStatuses=[dict(name='desktop', state=dict(terminated=ended))])
        metadata = dict(name='one-pod', ownerReferences=[owner])
        self.run.side_effect = lambda *args, **kwargs: json.dumps(dict(metadata=metadata, status=status))
        self.assertEqual(lab.desktop_termination('job', 'one-pod'), dict(exit_code=137))
        self.assertIsNone(lab.desktop_termination('other', 'one-pod'))
        self.assertIsNone(lab.desktop_termination('job', 'other-pod'))
        for code in (True, -1, 256, 'private-output'):
            ended['exitCode'] = code
            self.assertIsNone(lab.desktop_termination('job', 'one-pod'))
        status.clear()
        status['reason'] = 'Evicted'
        self.assertEqual(lab.desktop_termination('job', 'one-pod'), dict(pod_reason='Evicted'))

    def test_termination_lookup_is_optional(self):
        self.run.side_effect = [lab.Failed('gone'), subprocess.TimeoutExpired('kubectl', 5), b'bad json', b'{}']
        for _ in range(4):
            self.assertIsNone(lab.desktop_termination('job', 'one-pod'))

    def test_wrong_worker_commit_leaves_an_incomplete_delivery(self):
        delivery = Mock(announced=False, requested=('example.capture',))
        self.attempt['source']['commit'] = 'b' * 40
        self.prepare()
        with self.assertRaises(lab.Failed):
            self.collect('ok', recipes='example.capture', delivery=delivery)
        self.assertIs(delivery.announced, True)
        delivery.bind.assert_not_called()
        self.assertEqual(self.acks(), [])

    def test_self_consistent_worker_cannot_replace_or_shorten_a_scheduled_dispatch(self):
        for request, sent in [('example.other', 'example.other'),
                              ('example.capture,example.other', 'example.capture,example.other'),
                              ('example.other', 'example.capture')]:
            delivery = Mock(announced=False, requested=tuple(request.split(',')))
            with self.subTest(request=request, sent=sent), self.assertRaisesRegex(lab.Failed, 'scheduled recipes'):
                self.collect('ok', recipes=sent, delivery=delivery)
            self.assertIs(delivery.announced, True)
            delivery.bind.assert_not_called()
            self.assertEqual(self.acks(), [])
            self.assertFalse(list(self.logs.rglob('run.json')))

    def test_scheduled_dispatch_accepts_registry_order_and_blocked_attempts(self):
        delivery = Mock(announced=False, requested=('example.other', 'example.capture'))
        self.row['result'] = self.attempt['result'] = 'couldnt-run'
        self.plan['recipes'].append(dict(name='example.other'))
        (self.run_dir / 'run.json').write_text(json.dumps(self.plan))
        attempts = [self.attempt, dict(self.attempt, recipe='example.other', result='passed')]
        (self.run_dir / 'results.json').write_text(json.dumps(dict(results=attempts)))
        self.payload(self.export())
        self.reply['results'].append(dict(self.row, recipe='example.other', result='passed'))
        rows = self.collect('ok', recipes=','.join(delivery.requested), delivery=delivery)
        self.assertEqual([r['result'] for r in rows], ['couldnt-run', 'passed'])
        delivery.bind.assert_called_once()
        self.assertEqual(len(self.acks()), 1)

    def acks(self):
        return [call for call in self.run.call_args_list if call.args[-1] == 'touch ~/results-taken']

    def test_published_gpu_checks_validate_device_and_graphics_before_promotion(self):
        self.run.return_value = b'lab71'
        name = 'outcomes.window_recording'
        self.plan['recipes'][0]['name'] = self.row['recipe'] = self.attempt['recipe'] = name
        device = dict(vendor='amd', vendorId='0x1002', renderNode='/dev/dri/renderD128')
        gpu = self.run_dir / 'gpu.json'
        receipt = self.run_dir / 'recipes' / name / 'receipt.json'
        receipt.parent.mkdir(parents=True)
        renderer = dict(mode='hardware', vendor='amd', probe='Qt GL_RENDERER', protocol='x11')
        clip = dict(device, recordingId='clip', backend='vaapi', encoder='vah264enc', framesEncoded=10)
        graphics = dict(requestedVendor='amd', renderer=renderer, recordings=[clip])

        def collect(pod, **changes):
            gpu.write_text(json.dumps(dict(device, requested='amd', pod=pod)))
            receipt.write_text(json.dumps(dict(environment=dict(graphics=graphics | changes))))
            self.prepare()
            return self.collect('ok', recipes=name, gpu='amd')

        for pod, changes, error in [('other', {}, 'Expected amd on one-pod'),
                                    ('one-pod', dict(renderer=dict(renderer, mode='software')), 'hardware rendering'),
                                    ('one-pod', dict(recordings=[]), 'missing recording evidence')]:
            with self.subTest(error=error):
                with self.assertRaisesRegex(lab.Failed, error):
                    collect(pod, **changes)
                self.assertEqual(list(self.logs.rglob('*.json')), [])
                self.assertEqual(list(self.root.glob('.collect-*')), [])

        result, = collect('one-pod')
        self.assertEqual(result['result'], 'passed')
        published = Path(result['folder']) / 'one'
        self.assertEqual((published / 'gpu.json').read_bytes(), gpu.read_bytes())
        self.assertEqual((published / receipt.relative_to(self.run_dir)).read_bytes(), receipt.read_bytes())

    def test_resume_exact_bytes_after_clean_and_failed_short_writes(self):
        self.assertGreater(lab.EXPORT_SECONDS, 300)
        self.assertEqual(self.export(32001), (self.root / 'bytes').read_bytes()[32001:])
        result, = self.collect('1 32000 noisy')
        self.assertEqual(self.trace.read_text().split(), ['0', '1', '32001'])
        folder = Path(result.pop('folder'))
        self.assertEqual(result, self.row)
        self.assertEqual(folder.parent, self.logs)
        self.assertEqual((folder / 'one/picture').read_bytes(), self.data)
        self.assertEqual(json.loads((folder / 'one/results.json').read_text()), dict(results=[self.attempt]))
        self.start.assert_called_once()
        self.remove.assert_called_once_with(self.start.call_args.args[0])
        ack, = self.acks()
        self.assertEqual(ack.kwargs['timeout'], lab.ACK_SECONDS)

    def private(self, actions):
        def logs(name, log, step):
            log.write_text('desktop\n')
            step('RESULTS ' + self.start.call_args.args[2]['settings']['resultsId'] + ' ' + json.dumps(self.reply))
            return True

        (self.root / 'actions').write_text(actions)
        self.trace.unlink(missing_ok=True)
        package = self.root / 'package.tar'
        package.touch()
        with patch.object(lab, 'follow', side_effect=logs), patch.object(lab, 'say') as self.say:
            return lab.checks(self.harness, 'mint', None, 'example.capture', 'ubuntu24.04', '', 60, archive=package,
                              identity=dict(commit='c' * 40))

    def test_private_results_survive_a_connection_that_is_cut_halfway(self):
        self.plan.update(commit='c' * 40, tag='private-' + 'c' * 40,
                         privateSource=dict(commit='c' * 40, package='ubuntu24.04', harness=self.harness.commit))
        self.prepare()
        half = self.reply['size'] // 2

        def taken(*args, **kwargs):
            if args[-1] == 'touch ~/results-taken':    # the desktop may only go once all of it is here and checked
                self.assertEqual(self.trace.read_text().split(), ['0', str(half)])
                self.assertEqual(len(list(self.logs.glob('*/runs/one/picture'))), 1)

        self.run.side_effect = taken
        result, = self.private(f'{half} ok')
        folder = Path(result['folder'])
        self.assertEqual((folder / 'runs/one/picture').read_bytes(), self.data)
        self.assertEqual(json.loads((folder / 'runs/one/results.json').read_text()), dict(results=[self.attempt]))
        self.assertFalse((folder / 'incomplete-runs').exists())
        self.assertEqual(len(self.acks()), 1)
        self.say.assert_any_call('results', f"the download broke off at {half} of {self.reply['size']} bytes, trying again")

    def test_private_results_that_never_arrive_are_told_and_not_taken_for_whole(self):
        for actions, checksum, error in (('7 7 7 7 7', self.reply['sha256'], f"stopped at 35 of {self.reply['size']} bytes"),
                                         ('ok', '0' * 64, 'checksum mismatch')):
            self.reply['sha256'] = checksum
            lab.time.sleep.reset_mock()
            with self.subTest(error=error), self.assertRaisesRegex(lab.Failed, 'copying results from mint failed: .*' + error):
                self.private(actions)
            tries = len(actions.split())
            self.assertEqual(len(self.trace.read_text().split()), tries)
            pauses = [call.args[0] for call in lab.time.sleep.call_args_list if call.args[0] >= 1]     # subprocess has shorter ones
            self.assertEqual(pauses, [1, 2, 4, 8][:tries - 1])
            self.assertEqual(self.acks(), [])
            self.assertEqual(list(self.logs.glob('*/runs')), [])

    def test_private_desktop_announces_size_and_checksum(self):
        source = (lab.LAB / 'tests/checks.py').read_text()
        names, out = {}, io.StringIO()
        exec(source[:source.index('if sys.argv[1:]')], names)
        names.update(SUITE=self.root, HOME=self.root, private=True, settings=dict(resultsId='id'),
                     suite=SimpleNamespace(returncode=0), wait=lambda *_: None)
        for kept in (True, False):      # a private suite that ended early hands over what it has
            if not kept:
                (self.run_dir / 'results.json').unlink()
                self.payload(self.export())
                self.reply['results'] = []
            with self.subTest(kept=kept), contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as end:
                exec(source[source.index('runs = list('):], names)
            self.assertEqual(json.loads(out.getvalue().splitlines()[-1].removeprefix('RESULTS id ')), self.reply)
            self.assertEqual(end.exception.code, 0 if kept else 1)

    def test_stalled_stdout_and_final_wait_are_bounded(self):
        start = time.monotonic()
        with patch.object(lab, 'EXPORT_IDLE', 0.4):
            self.collect('hang wait ok')
        self.assertEqual(self.trace.read_text().split(), ['0', '0', str(self.reply['size'])])
        self.assertLess(time.monotonic() - start, 5)

    def test_short_eof_reconnects_without_waiting_for_sender_exit(self):
        start = time.monotonic()
        with patch.object(lab, 'EXPORT_IDLE', 10):
            self.collect('short-hang ok')
        self.assertEqual(self.trace.read_text().split(), ['0', '13'])
        self.assertLess(time.monotonic() - start, 5)

    def test_unfinished_public_suite_keeps_its_error_without_announcing_a_transfer(self):
        # Exercise the guest after the suite exits, without booting a desktop.
        source = (lab.LAB / 'tests/checks.py').read_text()
        finish = source[source.index('runs = list('):]
        for results in (None, [], [self.attempt]):
            with self.subTest(results=results):
                self.plan['recipes'] = [dict(name=self.row['recipe']), dict(name='example.other')]
                self.prepare()
                result = self.run_dir / 'results.json'
                if results is None:
                    result.unlink()
                else:
                    result.write_text(json.dumps(dict(results=results)))
                with self.assertRaises(SystemExit) as error:
                    exec(finish, dict(SUITE=self.root, private=False, settings={}, json=json, sys=sys))
                self.assertEqual(error.exception.code, 1)

    def test_retry_ack_without_repeating_the_export(self):
        self.run.side_effect = [None, lab.Failed('disconnected'), subprocess.TimeoutExpired('touch', 20), None]
        self.collect('ok')
        self.assertEqual(self.trace.read_text().split(), ['0'])
        self.assertEqual(len(self.acks()), 3)
        self.start.assert_called_once()

    def test_unconfirmed_ack_never_promotes(self):
        self.run.side_effect = [None] + [lab.Failed('disconnected')] * 3
        with self.assertRaisesRegex(lab.Failed, 'copying results from mint failed: Could not acknowledge'):
            self.collect('ok')
        self.assertEqual(len(self.acks()), 3)
        self.assertEqual(list(self.logs.rglob('*.json')), [])
        self.remove.assert_called_once()

    def test_wall_clock_deadline_is_shared(self):
        start = time.monotonic()
        with patch.object(lab, 'EXPORT_SECONDS', 0.4), self.assertRaisesRegex(lab.Failed, 'timed out'):
            self.collect('hang hang hang')
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(self.trace.read_text().split(), ['0'])
        self.assertEqual(self.acks(), [])

    def rejected(self, actions='ok'):
        with self.assertRaises(lab.Failed):
            self.collect(actions)
        self.assertEqual(list(self.logs.rglob('*.json')), [])
        self.assertEqual(list(self.root.glob('.collect-*')), [])
        self.assertEqual(self.acks(), [])

    def test_never_promote_or_ack_incomplete_or_unverified_bytes(self):
        self.rejected('120000 5 5 5 5')
        self.assertEqual(self.trace.read_text().split(), ['0', '120000', '120005', '120010', '120015'])
        self.rejected('error error error error error')
        self.reply['sha256'] = '0' * 64
        self.rejected()
        archive = self.export()
        for bad in (archive[:-1], archive + b'foreign'):
            self.payload(bad)
            self.rejected()
        self.payload(archive)
        self.reply['size'] -= 1
        self.rejected()

    def test_invalid_manifests_and_unsafe_archives(self):
        for change in (dict(size=True), dict(size=lab.RESULT_BYTES + 1), dict(sha256='x' * 64),
                       dict(results=[dict(self.row, seconds=True)]), dict(results=[self.row, self.row])):
            with patch.dict(self.reply, change):
                self.rejected()
                self.assertFalse(self.trace.exists())
        (self.run_dir / 'link').symlink_to('../outside')
        self.prepare()
        self.rejected()

    def test_no_extra_receipts_in_the_exporters_search_tree(self):
        nested = self.run_dir / 'recipes/another'
        nested.mkdir(parents=True)
        for name in ('run.json', 'results.json'):
            (nested / name).write_bytes((self.run_dir / name).read_bytes())
        self.prepare()
        self.rejected()

    def test_bind_summary_to_exact_plan_attempts_and_harness(self):
        self.reply['results'][0]['reason'] = 'different'
        self.rejected()
        for change in (dict(tag='vother'), dict(package='rpm'), dict(desktop='other'), dict(red=0),
                       dict(privateSource={}), dict(recipes=[dict(name='example.other')])):
            with patch.dict(self.plan, change):
                self.prepare()
                self.rejected()
        self.attempt['source']['commit'] = 'b' * 40
        self.prepare()
        self.rejected()

    def test_duplicate_message_never_promotes(self):
        self.duplicate = True
        with self.assertRaisesRegex(lab.Failed, 'Duplicate'):
            self.collect('ok')
        self.assertEqual(self.trace.read_text().split(), ['0'])
        self.assertEqual(len(self.acks()), 1)
        self.assertEqual(list(self.logs.rglob('*.json')), [])

    def test_complete_failures_keep_their_evidence(self):
        self.row['result'] = self.attempt['result'] = 'failed'
        self.prepare()
        result, = self.collect('ok')
        self.assertEqual(result['result'], 'failed')
        self.assertTrue((Path(result['folder']) / 'one/run.json').is_file())
