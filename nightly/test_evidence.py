"""Privacy, retry and retention contracts for scheduled evidence."""
import datetime
import io
import json
import os
from pathlib import Path
from subprocess import CalledProcessError, run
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
        self.assertIn(f"Release: **v{self.version}** · {self.result['date']}\n\n### Kubernetes desktop checks", text)
        self.assertIn('🔴 → 🟢', text)
        self.assertNotIn('private-text', text)
        for key, val in [('scheduled', False), ('driver', 'private-text'), ('build', None), ('date', 'invalid')]:
            with patch.dict(self.result, {key: val}), self.assertRaises(ValueError):
                self.clean()
        with patch.dict(self.result['desktops'][0], desktop='private (text)'), self.assertRaises(ValueError):
            self.clean()
        with patch.dict(self.result['providers']['imgur'], reasonCode='failed'), self.assertRaises(ValueError):
            self.clean()

    def test_mcp_tests(self):
        before = evidence.render(self.clean(), self.local, self.labels)
        self.assertNotIn('MCP', before)  # an older pending record stays as it was
        for status, mark in report.MARK.items():
            self.result['mcp'] = dict(status=status, assertion='private-text', log='private-text', observedBuild='a' * 40)
            clean = self.clean()
            self.assertEqual(clean['mcp'], dict(status=status))
            text = evidence.render(clean, self.local, self.labels)
            self.assertIn(f"\n#### Tools for AI helpers (MCP)\n\n- {mark} put.gd's own tests, on Kubuntu\n", text)
            self.assertNotIn('private-text', text)
        self.result['mcp'] = dict(status='private-text')
        with self.assertRaises(ValueError):
            self.clean()

    def test_keep_the_log_of_failed_mcp_tests(self):
        work = self.root / 'work'
        work.mkdir()
        log = work / 'test-kubuntu-mcp_tools.log'
        log.write_text('private-text')
        self.result['desktops'][0]['cells']['region'].pop('attempts')
        for status, kept in (('green', 0), ('red', 1)):
            self.result['mcp'] = dict(status=status, log=str(log))
            evidence.keep_failures(self.root, work, self.version, self.result)
            self.assertEqual(len(list((self.root / 'failures').rglob('*.log'))), kept)

    def test_publication_and_tested_commit(self):
        published = '2026-12-24T23:45:00Z'
        self.result['published_at'] = published
        clean = self.clean()
        for text in (report.summary(clean, self.local, self.labels), evidence.render(clean, self.local, self.labels)):
            self.assertIn('Published ' + published, text)
            self.assertIn('Tested commit `' + self.result['build'] + '`', text)
            self.assertNotIn('private-text', text)
        for key, value in [('published_at', None), ('published_at', published + '\nprivate-text'),
                           ('published_at', '2026-02-30T00:00:00Z'), ('build', 'a' * 40 + '\nprivate-text')]:
            with self.subTest(key=key, value=value), patch.dict(self.result, {key: value}):
                with self.assertRaises(ValueError):
                    self.clean()
                with self.assertRaises(ValueError):
                    report.summary(self.result, self.local, self.labels)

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

    def test_flushes_a_pending_report_from_before_b2_and_gcs(self):
        queued = self.clean()
        del queued['providers']['b2'], queued['providers']['gcs']
        pending = self.root / 'pending.json'
        evidence.save(pending, queued)
        version = '26.1225.11795-nightly'
        run = Mock(return_value=dict(self.result, release='v' + version))
        with patch.object(evidence, 'read', return_value=None), patch.object(evidence, 'add', return_value='verified') as add, \
             patch.object(report, 'publish'):
            evidence.scheduled(self.root, version, self.rows, self.local, self.labels, run)
        old, new = add.call_args_list
        self.assertEqual(old.args[0], evidence.record(self.version))
        self.assertIn('🟢 S3', old.args[1])
        self.assertNotIn('Backblaze B2', old.args[1])
        self.assertEqual(new.args[0], evidence.record(version))
        self.assertIn('🟢 Backblaze B2', new.args[1])
        self.assertIn('🟢 Google Cloud Storage', new.args[1])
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

    def test_duplicate_reports_last_tested_release_without_running_desktops(self):
        body = evidence.render(self.clean(), self.local, self.labels)
        run = Mock()
        with patch.object(evidence, 'read', return_value=body), patch.object(datetime, 'datetime') as clock, \
                patch.object(private, 'run', return_value={'imgur': 'passed'}) as provider, patch('builtins.print') as output:
            clock.now.return_value.date.return_value = datetime.date(2026, 12, 26)
            evidence.scheduled(self.root, self.version, self.rows, self.local, self.labels, run)
        output.assert_any_call('no new nightly, last tested v' + self.version)
        provider.assert_called_once_with(self.version, 'imgur', self.result['build'])
        run.assert_not_called()

    def test_same_version_requires_the_published_build_before_canary(self):
        body = evidence.render(self.clean(), self.local, self.labels)
        run = Mock()
        args = self.root, self.version, self.rows, self.local, self.labels, run
        with patch.object(evidence, 'read', return_value=body), patch.object(datetime, 'datetime') as clock, \
                patch.object(private, 'run', return_value={'imgur': 'passed'}) as provider:
            clock.now.return_value.date.return_value = datetime.date(2026, 12, 26)
            with self.assertRaisesRegex(ValueError, 'previously tested build'):
                evidence.scheduled(*args, expected='b' * 40)
            provider.assert_not_called()
            self.assertFalse((self.root / 'canary.json').exists())
            evidence.scheduled(*args, expected=self.result['build'])
            provider.assert_called_once_with(self.version, 'imgur', self.result['build'])
        run.assert_not_called()

    def test_canary_failure(self):
        with patch.object(private, 'run', return_value={'imgur': 'challenge'}), patch.object(evidence, 'add', return_value='verified') as add:
            with self.assertRaises(RuntimeError):
                evidence.canary(self.root, self.version, evidence.render(self.clean(), self.local, self.labels),
                                datetime.date(2026, 12, 26))
            self.assertIn('person check', add.call_args.args[1])


class AppendRace(unittest.TestCase):
    path = 'records/2026-12-26-new/README.md'
    other = 'records/2026-12-26-other/README.md'
    original = 'records/2026-12-25-old/README.md'

    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = dict(PATH=os.environ['PATH'], HOME=str(self.repo), GIT_CONFIG_NOSYSTEM='1',
                        GIT_ALLOW_PROTOCOL='file')
        self.git('init', '-q', '-b', 'writer')
        self.git('config', 'uploadpack.allowFilter', 'true')
        self.git('config', 'uploadpack.allowAnySHA1InWant', 'true')
        for n in range(9):
            self.write('index.txt', str(n))
        self.base = self.write(self.original, 'old')
        self.git('branch', 'main')
        self.fetches = self.pushes = 0
        self.log = self.enterContext(patch('sys.stderr', new_callable=io.StringIO))
        self.enterContext(patch.object(evidence.subprocess, 'run', self.intercept))
        self.enterContext(patch.object(evidence, 'api', side_effect=AssertionError('Unexpected API call')))

    def git(self, *args):
        return run(['git', *args], cwd=self.repo, env=self.env, check=True, capture_output=True).stdout.decode().strip()

    def write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        self.git('add', path)
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'Append')
        return self.git('rev-parse', 'HEAD')

    def intercept(self, cmd, **kwargs):
        # The only allowed transport is file, even if a future publisher changes the remote.
        kwargs['env'] = self.env
        if cmd[1] == 'remote':
            cmd = [*cmd[:-1], str(self.repo)]
        if cmd[1] == 'fetch':
            self.fetches += 1
            self.assertIn('--depth=1' if self.fetches == 1 else '--depth=8', cmd)
            self.assertIn('--filter=tree:0', cmd)
        if cmd[1] == 'push':
            self.pushes += 1
            self.assertLessEqual(self.pushes, 2)
            self.assertEqual(cmd[2:-1], ['--porcelain', 'origin'])
            self.assertRegex(cmd[-1], r'^[a-f0-9]{40}:refs/heads/main$')
            if self.pushes == 1 and not (self.repo / '.git/hooks/pre-receive').exists():
                self.git('update-ref', 'refs/heads/main', 'writer', self.base)
            if self.failures:
                status, message = self.failures.pop(0)
                output = f'!\t{cmd[-1]}\t{status}\n'.encode() if status else b''
                raise CalledProcessError(1, cmd, output=output, stderr=message.encode())
        return run(cmd, **kwargs)

    def test_late_lock_race_preserves_both_records_and_reads_back_new_commit(self):
        self.write('index.txt', 'unrelated')
        winner = self.write(self.other, 'other')
        message = f"remote: error: cannot lock ref 'refs/heads/main': is at {winner} but expected {self.base}"
        self.failures = [('[remote rejected] (failed to update ref)', message)]
        image = 'mint-copy_text.webp'
        blob = self.git('hash-object', self.other)
        with patch.object(evidence, 'read', side_effect=[None, 'new']) as read, \
                patch.object(evidence, 'api', return_value=[dict(type='file', name=image, sha=blob)]) as api:
            url = evidence.add(self.path, 'new', {image: b'other'})
        head = self.git('rev-parse', 'main')
        self.assertEqual((self.fetches, self.pushes), (2, 2))
        self.assertEqual(self.git('rev-parse', 'main^'), winner)
        folder = self.path.rsplit('/', 1)[0]
        self.assertEqual(self.git('diff', '--name-only', winner, head).splitlines(), [self.path, folder + '/' + image])
        self.assertEqual(self.git('show', 'main:' + self.path), 'new')
        self.assertEqual(self.git('rev-parse', 'main:' + folder + '/' + image), blob)
        read.assert_called_with(self.path, head)
        api.assert_called_once_with('/contents/' + folder + '?ref=' + head)
        self.assertIn('/blob/' + head + '/', url)

    def test_real_stale_push_deepens_and_preserves_the_other_append(self):
        winner = self.write(self.other, 'other')
        self.failures = []
        commit = evidence.push(self.path, 'new', {})
        self.assertEqual((self.fetches, self.pushes), (2, 2))
        self.assertEqual(self.git('rev-parse', 'main^'), winner)
        self.assertEqual(self.git('diff', '--name-only', winner, commit), self.path)
        self.assertEqual(self.log.getvalue(), '')

    def test_unrelated_history_even_with_identical_records_is_not_an_append(self):
        self.git('checkout', '-q', '--orphan', 'unrelated')
        winner = self.write('index.txt', 'replacement')
        self.git('branch', '-M', 'writer')
        self.assertEqual(self.git('rev-parse', 'writer:records'), self.git('rev-parse', 'main:records'))
        self.failures = []
        with self.assertRaisesRegex(ValueError, 'Expected an append'):
            evidence.push(self.path, 'new', {})
        self.assertEqual((self.fetches, self.pushes), (2, 1))
        self.assertEqual(self.git('rev-parse', 'main'), winner)

    def test_ancestry_beyond_the_depth_limit_is_not_assumed(self):
        for n in range(9):
            winner = self.write(self.other, str(n))
        self.failures = []
        with self.assertRaisesRegex(ValueError, 'Expected an append'):
            evidence.push(self.path, 'new', {})
        self.assertEqual((self.fetches, self.pushes), (2, 1))
        self.assertEqual(self.git('rev-parse', 'main'), winner)

    def test_receive_pack_loses_a_real_race_after_advertising_main(self):
        winner = self.write(self.other, 'other')
        self.failures = []
        hook = self.repo / '.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\nset -eu\n'
                        'unset GIT_QUARANTINE_PATH GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES\n'
                        f'git update-ref refs/heads/main {winner} {self.base}\n'
                        'mv "$0" "$0.done"\n')
        hook.chmod(0o700)
        commit = evidence.push(self.path, 'new', {})
        self.assertEqual((self.fetches, self.pushes), (2, 2))
        self.assertEqual(self.git('rev-parse', 'main'), commit)
        self.assertEqual(self.git('rev-parse', 'main^'), winner)
        self.assertEqual(self.git('diff', '--name-only', winner, commit), self.path)

    def test_git_rejects_stale_push_and_winner_owns_folder(self):
        winner = self.write(self.path, 'winner')
        self.failures = []  # Let the local Git server reject the stale push.
        with self.assertRaisesRegex(ValueError, 'Existing record directory'):
            evidence.push(self.path, 'new', {})
        self.assertEqual((self.fetches, self.pushes), (2, 1))
        self.assertEqual(self.git('rev-parse', 'main'), winner)

    def test_changed_record_is_not_an_append(self):
        self.write(self.original, 'changed')
        self.failures = [('[rejected] (non-fast-forward)', '')]
        with self.assertRaisesRegex(ValueError, 'Expected an append'):
            evidence.push(self.path, 'new', {})
        self.assertEqual((self.fetches, self.pushes), (2, 1))

    def test_second_race_is_final(self):
        winner = self.write(self.other, 'other')
        self.failures = [('[rejected] (fetch first)', '')] * 2
        with self.assertRaises(CalledProcessError):
            evidence.push(self.path, 'new', {})
        self.assertEqual((self.fetches, self.pushes), (2, 2))
        self.assertIn('another writer advanced main twice', self.log.getvalue())
        self.assertEqual(self.git('rev-parse', 'main'), winner)

    def test_no_retry_against_unchanged_tip(self):
        self.failures = [('[rejected] (fetch first)', '')]
        with self.assertRaisesRegex(ValueError, 'Expected an append'):
            evidence.push(self.path, 'new', {})
        self.assertEqual((self.fetches, self.pushes), (2, 1))

    def test_unrelated_failures_are_final_even_if_main_moved(self):
        wrong = "cannot lock ref 'refs/heads/main': is at " + '1' * 40 + ' but expected ' + '2' * 40
        for status, message in [('', 'Permission denied'), ('', 'Connection reset'),
                                ('[remote rejected] (failed to update ref)', 'cannot lock ref'),
                                ('[remote rejected] (failed to update ref)', wrong),
                                ('[remote rejected] (pre-receive hook declined)', '')]:
            with self.subTest(message=message, status=status):
                self.fetches = self.pushes = 0
                self.base = self.git('rev-parse', 'main')
                self.write('index.txt', status + message)
                self.log.seek(0)
                self.log.truncate()
                self.failures = [(status, message + ' private diagnostic')]
                with self.assertRaises(CalledProcessError):
                    evidence.push(self.path, 'new', {})
                self.assertIn('attempt 1', self.log.getvalue())
                self.assertIn('remote rejected' if status else message.lower(), self.log.getvalue())
                self.assertNotIn('private diagnostic', self.log.getvalue())
                self.assertEqual((self.fetches, self.pushes), (1, 1))
