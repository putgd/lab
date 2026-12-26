"""Offline comparison cache tests, using synthetic native packages and catalog data."""
from contextlib import redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import baseline
import compare

lab = compare.lab
COMMIT = 'a' * 40
TREE = 'b' * 40
PIN = 'c' * 40
IMAGE = 'ghcr.io/putgd/putgd-ci:native-example@sha256:' + 'd' * 64
PNG = b'\x89PNG\r\n\x1a\nfixture'
DEB = 'ubuntu26.04'


def fixture(build, package=DEB, fault=None):
    version = build['packageVersion']
    name = f'putgd_{version}_amd64.deb' if package == DEB else f'putgd-{version}-1.fc45.x86_64.rpm'
    data = b'private fixture'
    sha = hashlib.sha256(data).hexdigest()
    catalog = dict(kind='synthetic-ui-catalog', platform='offscreen', build=build,
                   sourceReads=0, scope=baseline.SCOPE, images=['a.png'],
                   captures=[dict(file='a.png')], skippedCaptures=[])
    if fault == 'catalog':
        catalog['build'] = dict(build, gitTree='f' * 40)
    if fault == 'image':
        catalog['captures'] = [dict(file='missing.png')]
    if fault == 'skip':
        catalog['skippedCaptures'] = [dict(state='omitted')]
    files = {'putgd/' + name: data + (b'!' if fault == 'checksum' else b''),
             'putgd/SHA256SUMS': f'{sha}  {name}\n'.encode(),
             'putgd/build-info.json': json.dumps(build).encode(),
             'catalog/manifest.json': json.dumps(catalog).encode(),
             'catalog/a.png': PNG}
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w', format=tarfile.GNU_FORMAT) as tar:
        for name, content in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            tar.addfile(entry, io.BytesIO(content))
    raw.seek(0)
    return raw


def build_reply(command, consume, raw):
    """Model the pod replies without passing any commands to a real cluster."""
    args = command[command.index('--') + 1:]
    if args[0] == 'sh':
        metadata = f'{len(raw)}\n{hashlib.sha256(raw).hexdigest()}  -\n'
        return consume(io.BytesIO(metadata.encode()))
    if args[0] != 'dd' or 'if=/work/private.tar' not in args:
        raise AssertionError('Unexpected private build command.')
    options = dict(arg.split('=', 1) for arg in args[1:])
    start, count = int(options['skip']), int(options['count'])
    return consume(io.BytesIO(raw[start:start + count]))


class Baselines(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / 'private-baselines'
        self.source = SimpleNamespace(commit=COMMIT, base=COMMIT, tree=TREE, root=self.tmp, env={},
                                      private_input=(123, b'pack'), identity=dict(kind='commit', head=COMMIT,
                                      commit=COMMIT, tree=TREE, dirty=False))
        self.enterContext(patch.object(lab, 'git', return_value='1767225600'))
        self.enterContext(patch.object(lab, 'RUN', '1' * 12))
        self.resolve = lab.build_image
        self.enterContext(patch.object(lab, 'build_image', return_value=IMAGE))
        self.start = self.enterContext(patch.object(lab, 'start'))
        self.enterContext(patch.object(lab, 'pod', return_value='fixture'))
        self.enterContext(patch.object(lab, 'run'))
        self.enterContext(patch.object(lab, 'follow', return_value=True))
        self.enterContext(patch.object(lab, 'remove'))
        self.enterContext(patch.object(lab, 'has_image', side_effect=AssertionError('public package lookup')))

    def lookup(self, package=DEB, image=IMAGE):
        cache = baseline.Baseline(lab, self.root, COMMIT, PIN, {})
        directory = Path(tempfile.mkdtemp(dir=self.tmp))
        result = cache.restore(self.source, package, image, directory)
        return cache, result

    def build(self, package=DEB, fault=None):
        cache = baseline.Baseline(lab, self.root, COMMIT, PIN, {})
        directory = Path(tempfile.mkdtemp(dir=self.tmp))

        def transfer(command, consume, **options):
            info = cache.inputs['build']
            if isinstance(fault, dict):
                info = dict(info, **fault)
            return build_reply(command, consume, fixture(info, package, fault).getvalue())

        with patch.object(lab, 'private_transfer', transfer):
            archive = lab.build(self.source, package, private=directory, baseline=cache)
        return cache, archive

    def test_cold_then_hit_only_after_audit(self):
        for package in (DEB, 'fedora45'):
            self.start.reset_mock()
            cold, original = self.build(package)
            self.assertEqual(cold.record['cache'], 'miss')
            self.assertEqual(cold.inputs['build']['baseVersion'], '26.101.123')
            self.assertEqual(self.start.call_args.args[2]['image'], IMAGE)
            self.assertFalse(cold.slot.exists())
            cold.store()
            self.assertTrue(cold.record['stored'])
            self.assertEqual(cold.slot.stat().st_mode & 0o777, 0o600)
            warm, copy = self.build(package)
            self.assertEqual(warm.record['cache'], 'hit')
            self.assertEqual(warm.record['origin'], cold.record['origin'])
            self.assertEqual(warm.record['artifact'], cold.record['artifact'])
            self.assertEqual(original.read_bytes(), copy.read_bytes())
            self.assertNotEqual(original, copy)
            self.start.assert_called_once()

    def test_default_ranges_combine_two_old_reads_and_retry_from_their_start(self):
        half = 4 * 1024**2
        raw = b'a' * half + b'b' * half + b'end'
        output = io.BytesIO()
        ranges = []

        def transfer(command, consume, **options):
            if 'dd' in command:
                ranges.append([arg for arg in command if arg.startswith(('skip=', 'count='))])
                if len(ranges) == 1:
                    return consume(io.BytesIO(raw[:half]))
                if len(ranges) == 2:
                    self.assertEqual(output.getvalue(), b'')
            return build_reply(command, consume, raw)

        with patch.object(lab, 'private_transfer', transfer):
            lab.fetch_build('fixture', output, deadline=float('inf'))
        self.assertEqual(ranges, [['skip=0', 'count=8388608']] * 2 + [['skip=8388608', 'count=3']])
        self.assertEqual(output.tell(), 0)
        self.assertEqual(output.read(), raw)

    def test_failed_desktop_upload_does_not_replay_or_dispatch_the_harness(self):
        archive = self.tmp / 'private.tar'
        archive.write_bytes(b'sanitized fixture')
        harness = SimpleNamespace(commit=PIN, bundle=b'harness')

        def interrupt(*command, stdin):
            self.assertEqual(stdin.read(), archive.read_bytes())
            raise lab.Failed('disconnected')

        with patch.object(lab, 'LOGS', self.tmp), patch.object(lab, 'run', side_effect=interrupt) as send, \
                patch.object(lab, 'follow') as follow, self.assertRaisesRegex(lab.Failed, 'disconnected'):
            lab.checks(harness, 'kubuntu', None, 'one', DEB, '', 30, archive=archive, identity=self.source.identity)
        send.assert_called_once()
        follow.assert_not_called()

    def test_short_and_failed_reads_retry_only_the_same_offset_without_rebuilding(self):
        cache = baseline.Baseline(lab, self.root, COMMIT, PIN, {})
        attempts = []
        deadlines = set()

        def transfer(command, consume, *, deadline, cancelled):
            deadlines.add(deadline)
            self.assertEqual(command[:len(lab.KUBECTL) + 3], [*lab.KUBECTL, 'exec', 'fixture', '--'])
            raw = fixture(cache.inputs['build']).getvalue()
            if 'dd' in command:
                attempts.append(command)
                if len(attempts) == 2:
                    return consume(io.BytesIO(b'short'))
                if len(attempts) == 3:
                    consume(io.BytesIO(b'x' * 4096))
                    raise lab.InterruptedTransfer('nonzero exit')
            return build_reply(command, consume, raw)

        with patch.object(lab, 'private_transfer', transfer), patch.object(lab, 'BUILD_CHUNK', 4096):
            archive = lab.build(self.source, DEB, private=self.tmp, baseline=cache)
        self.start.assert_called_once()
        self.assertEqual(len(deadlines), 1)
        self.assertEqual(len(attempts), 5)
        self.assertEqual(attempts[1:4], [attempts[1]] * 3)
        for call, offset, count in zip(attempts[::2], (0, 4096, 8192), (4096, 4096, 2048)):
            self.assertIn(f'skip={offset}', call)
            self.assertIn(f'count={count}', call)
        expected = io.BytesIO()
        lab.take_private_build(fixture(cache.inputs['build']), expected, DEB)
        self.assertEqual(archive.read_bytes(), expected.getvalue())
        self.assertFalse(cache.slot.exists())

    def test_collection_errors_never_seed_or_leak_private_details(self):
        def short(command, consume, **options):
            if 'dd' in command:
                return consume(io.BytesIO(b'short'))
            return build_reply(command, consume, fixture(cache.inputs['build']).getvalue())

        def malformed(command, consume, **options):
            return build_reply(command, consume, b'X' * 512)

        def truncated(command, consume, **options):
            return build_reply(command, consume, fixture(cache.inputs['build']).read(513))

        full = OSError(errno.ENOSPC, 'private detail', '/private/path')
        for fault, count, message in ((short, 1 + lab.BUILD_TRIES, 'Short private build chunk'),
                                      (malformed, 2, 'Invalid private archive'), (truncated, 2, 'during a tar member'),
                                      (full, 1, r'collecting the private build \(ENOSPC\)')):
            cache = baseline.Baseline(lab, self.root, COMMIT, PIN, {})
            with self.subTest(message=message), tempfile.TemporaryDirectory(dir=self.tmp) as tmp, \
                    patch.object(lab, 'private_transfer', side_effect=fault) as transfer:
                with self.assertRaisesRegex(lab.Failed, message) as raised:
                    lab.build(self.source, DEB, private=Path(tmp), baseline=cache)
                self.assertNotIn('private detail', str(raised.exception))
                self.assertNotIn('/private/path', str(raised.exception))
                self.assertEqual(transfer.call_count, count)
                self.assertIsNone(cache.pending)
                self.assertNotIn('artifact', cache.record)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_exhausted_deadline_does_not_start_a_second_transfer(self):
        def late(*args, **kwargs):
            clock.return_value = lab.TRANSFER_SECONDS
            raise lab.InterruptedTransfer('short')

        with patch.object(lab.time, 'monotonic', return_value=0) as clock, \
                patch.object(lab, 'private_transfer', side_effect=late) as transfer:
            with self.assertRaisesRegex(lab.Failed, 'timed out'):
                lab.collect_build('fixture', self.tmp / 'archive', DEB)
        transfer.assert_called_once()

    def test_wrong_identity_checksum_or_partial_render_cannot_seed(self):
        for fault in ('catalog', 'checksum', 'image', 'skip', dict(gitTree='d' * 40),
                      dict(gitCommit=COMMIT[:12] + 'e'*28), dict(dirty=True),
                      dict(commitCount=124), dict(sourceProvenance='supplied')):
            with self.subTest(fault=fault), self.assertRaises(lab.Failed):
                self.build(fault=fault)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_changed_inputs_and_expiry(self):
        cache, _ = self.build()
        cache.store()
        self.assertIsNone(self.lookup(image=IMAGE[:-1] + 'e')[1])
        self.assertIsNone(self.lookup(image='mutable:tag')[1])
        with patch.dict(lab.CONFIG['packages'][DEB], options='different'):
            self.assertIsNone(self.lookup()[1])
        with patch.object(baseline, 'controller_digest', return_value='f' * 64):
            self.assertIsNone(self.lookup()[1])
        other = 'e' * 40
        with patch.object(self.source, 'commit', other), patch.object(self.source, 'base', other), \
                patch.dict(self.source.identity, head=other, commit=other):
            same_tree = baseline.Baseline(lab, self.root, other, PIN, {})
            self.assertIsNone(same_tree.restore(self.source, DEB, IMAGE, self.tmp))
            self.assertEqual(same_tree.record['cache'], 'miss-inputs')
        with patch.object(self.source, 'private_input', (124, b'other')):
            self.assertIsNone(self.lookup()[1])
        with patch.object(self.source, 'tree', 'f' * 40), patch.dict(self.source.identity, tree='f' * 40):
            self.assertIsNone(self.lookup()[1])
        created = cache.record['origin']['created']
        for now in (created - 1, created + baseline.MAX_AGE):
            with self.subTest(now=now), patch.object(baseline.time, 'time', return_value=now):
                self.assertEqual(self.lookup()[0].record['cache'], 'miss-expired')
        for kind in ('pr', 'worktree'):
            with patch.dict(self.source.identity, kind=kind), self.assertRaises(lab.Failed):
                self.lookup()
        with patch.object(self.source, 'base', 'f' * 40), self.assertRaises(lab.Failed):
            self.lookup()

    def test_corruption_rebuilds_and_replaces_one_slot(self):
        cache, _ = self.build()
        cache.store()
        raw = cache.slot.read_bytes()
        line, body = raw.split(b'\n', 1)
        # Valid JSON and checksum, but no newline within the header limit.
        padded = line.split(b' ', 1)[1].ljust(baseline.HEADER - 65)
        unterminated = hashlib.sha256(padded).hexdigest().encode() + b' ' + padded + body
        for damaged in (b'incomplete', unterminated, raw[:-512], raw.replace(PNG, PNG[:-1] + b'!'),
                        raw.replace(b'private fixture', b'PRIVATE fixture'), raw + b'\0' * 512):
            cache.slot.write_bytes(damaged)
            self.assertEqual(self.lookup()[0].record['cache'], 'miss-invalid')
        replacement, _ = self.build()
        replacement.store()
        self.assertEqual(self.lookup()[0].record['cache'], 'hit')
        self.assertEqual(list(self.root.iterdir()), [cache.slot])

    def test_cache_contention_and_changed_chart_preserve_previous_entry(self):
        first, _ = self.build()
        second, _ = self.build()
        first.store()
        fd = os.open(self.root, os.O_DIRECTORY)
        try:
            baseline.fcntl.flock(fd, baseline.fcntl.LOCK_EX)
            second.store()
            self.assertFalse(second.record['stored'])
        finally:
            os.close(fd)
        with patch.object(baseline, 'controller_digest', return_value='changed'):
            second.store()
            self.assertFalse(second.record['stored'])
        self.assertEqual(self.lookup()[0].record['cache'], 'hit')

    def test_failed_store_discards_only_its_own_staging_file(self):
        first, _ = self.build()
        second, _ = self.build()
        first.store()
        original = first.slot.read_bytes()
        staging = self.root / 'writing'

        def full(stream, output):
            output.write(stream.read(512))
            output.flush()
            raise OSError(errno.ENOSPC, 'No space left')

        for failure in (patch.object(baseline.shutil, 'copyfileobj', full),
                        patch.object(Path, 'replace', side_effect=OSError('Rename failed'))):
            with failure:
                second.store()
            self.assertFalse(second.record['stored'])
            self.assertFalse(staging.exists())
            self.assertEqual(first.slot.read_bytes(), original)
        staging.symlink_to(first.slot)
        second.store()
        self.assertFalse(second.record['stored'])
        self.assertTrue(staging.is_symlink())
        self.assertEqual(self.lookup()[0].record['cache'], 'hit')

    def test_malformed_archive_discards_partial_restore(self):
        cache, _ = self.build()
        cache.store()
        for error in (EOFError(), tarfile.ReadError(), OSError(errno.ENOSPC, 'No space left')):
            def interrupted(stream, output, package):
                output.write(stream.read(512))
                raise error

            with self.subTest(error=error), patch.object(lab, 'take_private_build', interrupted):
                attempt = baseline.Baseline(lab, self.root, COMMIT, PIN, {})
                self.assertIsNone(attempt.restore(self.source, DEB, IMAGE, self.tmp))
                self.assertEqual(attempt.record['cache'], 'miss-invalid')
                self.assertFalse((self.tmp / 'restored.tar').exists())
        existing = self.tmp / 'restored.tar'
        existing.write_bytes(b'existing')
        self.assertIsNone(attempt.restore(self.source, DEB, IMAGE, self.tmp))
        self.assertEqual(existing.read_bytes(), b'existing')

    def test_rechecks_package_even_with_an_updated_archive_hash(self):
        cache, _ = self.build()
        cache.store()
        line, body = cache.slot.read_bytes().split(b'\n', 1)
        header = json.loads(line.split(b' ', 1)[1])
        body = body.replace(b'private fixture', b'PRIVATE fixture')
        header['artifact']['archiveSha256'] = hashlib.sha256(body).hexdigest()
        raw = baseline.encode(header) + b'\n'
        cache.slot.write_bytes(hashlib.sha256(raw).hexdigest().encode() + b' ' + raw + body)
        self.start.reset_mock()

        def check_cleanup(*args):
            self.assertEqual(list(self.tmp.rglob('restored.tar')), [])

        self.start.side_effect = check_cleanup
        replacement, archive = self.build()
        self.start.assert_called_once()
        self.assertEqual(replacement.record['cache'], 'miss-invalid')
        self.assertTrue(archive.is_file())
        replacement.store()
        self.assertEqual(self.lookup()[0].record['cache'], 'hit')

    def test_unsafe_permissions_and_links_do_not_get_used_or_overwritten(self):
        cache, _ = self.build()
        cache.store()
        cache.slot.chmod(0o644)
        self.assertEqual(self.lookup()[0].record['cache'], 'bypass-unsafe-file')
        target = cache.slot.rename(self.tmp / 'outside')
        cache.slot.symlink_to(target)
        blocked, _ = self.build()
        blocked.store()
        self.assertTrue(cache.slot.is_symlink())
        self.root.chmod(0o755)
        self.assertEqual(self.lookup()[0].record['cache'], 'bypass-unsafe-directory')

    def test_image_resolution_pins_only_a_valid_digest(self):
        # Call the real resolver outside the build mock.
        with patch.object(lab.urllib.request, 'urlopen', side_effect=lambda *a, **kw: io.BytesIO(b'{"token":""}')), \
                patch.object(lab, 'image_tags', return_value=['native-example']), \
                patch.object(lab, 'image_digest', return_value=IMAGE.split('@')[1]) as digest:
            self.assertEqual(self.resolve(self.source, DEB, pin=True), IMAGE)
            self.assertEqual(self.resolve(self.source, DEB), IMAGE.split('@')[0])
            digest.return_value = 'bad'
            self.assertEqual(self.resolve(self.source, DEB, pin=True), IMAGE.split('@')[0])
