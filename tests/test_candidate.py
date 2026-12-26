"""Disposable draft fixtures. No real packages, desktop, registry, GitHub or publishing clients."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


candidate = load('candidate', ROOT / 'accept_candidate.py')
desktop = load('desktop', ROOT / 'tests/candidate_desktop.py')
lab = candidate.lab
TAG = 'v26.1225.12345'
COMMIT = 'a' * 40
BUILD = dict(schemaVersion=1, version=TAG[1:], baseVersion=TAG[1:], packageVersion=TAG[1:],
             commitCount=12345, gitCommit=COMMIT, gitTree='b' * 40)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Candidate(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.assets = self.root / 'assets'
        self.assets.mkdir()
        self.names, names = candidate.inventory(TAG[1:])
        self.assertEqual(len(names), 18)
        for name in names:
            (self.assets / name).write_bytes(b'fixture\0' + name.encode())
        name = 'putgd-' + TAG[1:] + '-source.tar.gz'
        artifact = dict(sha256=sha(b'fixture'), bytes=7)
        sources = dict(tag='sources-' + TAG + '-files', gitCommit=COMMIT, repository='putgd/put.gd-desktop',
                       assets={name: artifact})
        (self.assets / 'source-delivery.json').write_text(json.dumps(sources))
        source = dict(identity=dict(BUILD, dirty=False, sourceProvenance='git'), format='source.tar.gz',
                      artifact=dict(artifact, file=name))
        rebuilt = dict(passed=True, archive=source['artifact'].copy(),
                       compiledBuild=dict(BUILD, dirty=None, sourceProvenance='supplied'))
        self.receipts = dict(source=source, sourceBuild=rebuilt)
        self.builds = dict(schemaVersion=2, assetLayout='installers-v2', sources=sources, receipts=self.receipts,
                           release=dict(BUILD, tag=TAG, channel='stable', prerelease=False))
        for label, name in self.names.items():
            data = (self.assets / name).read_bytes()
            manifest = dict(BUILD, dirty=False, sourceProvenance='git')
            if label == 'appimage':
                item = dict(file=name, sha256=sha(data), bytes=len(data))
                receipt = dict(build=manifest, artifact=item, format='AppImage', architecture='x86_64')
            else:
                fmt = 'PACMAN' if label == 'archlinux' else name.rsplit('.', 1)[1].upper()
                item = dict(name='putgd', format=fmt, architecture='amd64' if fmt == 'DEB' else 'x86_64',
                            version=TAG[1:] + ('-1' if fmt == 'PACMAN' else ''), sha256=sha(data), size=len(data))
                receipt = dict(manifest=manifest, package=item,
                               inventory=[dict(path=p, sha256=sha(p.encode())) for p in ('usr/bin/putgd', 'usr/bin/putgd-cli')])
            self.receipts[label] = receipt
        self.sums = self.assets / 'SHA256SUMS'
        self.seal()

    def seal(self):
        (self.assets / 'release-builds.json').write_text(json.dumps(self.builds))
        self.sums.write_text(''.join(f'{sha(p.read_bytes())}  {p.name}\n'
                                     for p in sorted(self.assets.iterdir()) if p != self.sums))
        self.pin = sha(self.sums.read_bytes())

    def verify(self):
        return candidate.verify(self.assets, TAG, COMMIT, self.pin)

    def test_all_seven_and_private_verification_only(self):
        self.assertEqual(set(self.verify()['installers']), set(self.names))
        with patch.object(lab, 'LOGS', self.root / 'unique'), patch.object(lab, 'run', side_effect=AssertionError):
            self.assertEqual(candidate.main(['--tag', TAG, '--commit', COMMIT, '--sums-sha256', self.pin,
                                             '--assets', str(self.assets)]), 0)
            self.assertEqual(lab.LOGS, self.root / 'candidates/unique')
            self.assertEqual(lab.LOGS.stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(lab.LOGS.iterdir()), [lab.LOGS / 'inputs.json'])

    def test_bad_pin_duplicate_unsafe_and_missing_entries(self):
        original = self.sums.read_bytes()
        for data in (original + original.splitlines(keepends=True)[0], original.replace(b'  ', b'  ../', 1),
                     original.split(b'\n', 1)[1], original.replace(b'  ', b' *', 1)):
            self.sums.write_bytes(data)
            self.pin = sha(data)
            with self.assertRaises(ValueError):
                self.verify()
        self.sums.write_bytes(original)
        with self.assertRaises(ValueError):
            self.verify()

    def test_file_replacement_link_and_extra(self):
        file = self.assets / self.names['ubuntu26.04']
        original = file.rename(self.root / 'saved')
        with self.assertRaises(ValueError):
            self.verify()
        file.symlink_to(original)
        with self.assertRaises(OSError):
            self.verify()
        file.unlink()
        file.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.verify()
        file.write_bytes(original.read_bytes())
        (self.assets / 'other.deb').touch()
        with self.assertRaises(ValueError):
            self.verify()

    def test_even_resealed_provenance_mismatches_are_rejected(self):
        receipt = self.receipts['fedora44']
        for field, change in [(self.builds['release'], dict(channel='nightly')),
                              (self.builds['release'], dict(prerelease=0)),
                              (self.builds['release'], dict(gitCommit='c' * 40)),
                              (self.builds['sources'], dict(gitCommit='c' * 40)),
                              (self.receipts['sourceBuild'], dict(passed=False)),
                              (self.receipts['sourceBuild']['archive'], dict(bytes=8)),
                              (self.receipts['sourceBuild']['compiledBuild'], dict(gitTree='e' * 40)),
                              (receipt['manifest'], dict(dirty=0)),
                              (receipt['manifest'], dict(gitTree='c' * 40)),
                              (receipt['package'], dict(sha256='0' * 64)),
                              (receipt['package'], dict(architecture='amd64')),
                              (self.receipts['appimage']['artifact'], dict(bytes=1)),
                              (receipt, dict(inventory=[]))]:
            with self.subTest(change=change), patch.dict(field, change):
                self.seal()
                with self.assertRaises(ValueError):
                    self.verify()

    def test_invalid_tag_and_duplicate_json(self):
        for tag in (TAG + '-nightly', 'v26.231.12345', 'v0.1.2', TAG + '-rc.1'):
            with self.assertRaises(ValueError):
                candidate.identity(tag, COMMIT, self.builds['release'])
        with self.assertRaises(ValueError):
            json.loads('{"a": 1, "a": 1}', object_pairs_hook=candidate.unique)

    def test_receive_requires_exact_bytes_before_ready(self):
        name = self.names['archlinux']
        data = (self.assets / name).read_bytes()
        for n, sent in enumerate((data, data[:-1], data + b'extra')):
            folder = self.root / str(n)
            job = subprocess.run(['sh', '-ec', candidate.RECEIVE, 'candidate', folder, name, sha(data)],
                                 input=sent, capture_output=True)
            self.assertEqual(job.returncode == 0, sent == data)
            self.assertEqual((folder / 'ready').exists(), sent == data)
            if sent == data:
                self.assertEqual((folder / 'putgd' / name).read_bytes(), data)

    def test_observation_checks_installed_bytes_and_resident(self):
        verified = self.verify()
        for label in ('ubuntu26.04', 'appimage'):
            folder = self.root / label
            item = verified['installers'][label]
            package = folder / 'putgd' / item['file']
            package.parent.mkdir(parents=True)
            shutil.copyfile(self.assets / item['file'], package)
            settings = dict(installer=item, build=verified['build'])
            if label == 'appimage':
                program = folder / 'home/lab/.local/bin/putgd.AppImage'
                program.parent.mkdir(parents=True)
                shutil.copyfile(package, program)
            else:
                for name in item['programs']:
                    program = folder / name
                    program.parent.mkdir(parents=True, exist_ok=True)
                    program.write_bytes(name.encode())
            with patch.object(desktop.shutil, 'which', return_value=str(folder / 'usr/bin/putgd-cli')), \
                    patch.object(desktop.subprocess, 'check_output') as call:
                call.return_value = json.dumps(dict(ok=True, result=dict(build=settings['build'])))
                self.assertEqual(desktop.observe(settings, folder), sha(json.dumps(settings, sort_keys=True).encode()))
                call.return_value = json.dumps(dict(ok=True, result=dict(build=dict(settings['build'], dirty=True))))
                with self.assertRaisesRegex(ValueError, 'resident'):
                    desktop.observe(settings, folder)
                program.write_bytes(b'other')
                with self.assertRaisesRegex(ValueError, 'Installed'):
                    desktop.observe(settings, folder)

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_rendered_job_is_private_and_preserves_driver_and_settings(self):
        verified = self.verify()
        logs = self.root / 'logs'
        logs.mkdir()
        # Render the real chart and stop before any kubectl call.
        def render(*args, **kwargs):
            if args[0] == 'helm':
                return subprocess.check_output(args)
            manifest = kwargs['input'].decode()
            self.assertIn('automountServiceAccountToken: false', manifest)
            self.assertIn('until [ -f /private/ready ]', manifest)
            self.assertNotIn('secret:', manifest)
            self.assertNotIn('reference:', manifest)
            data = dict(line.strip().split(': ', 1) for line in manifest.splitlines()
                        if line.startswith(('  run: ', '  settings.json: ')))
            settings = json.loads(json.loads(data['settings.json']))
            self.assertEqual(settings, json.loads((logs / 'request.json').read_text()))
            self.assertEqual(sha(json.loads(data['run']).encode()), settings['testSha256'])
            raise lab.Failed('rendered')

        with patch.object(lab, 'LOGS', logs), patch.object(lab, 'run', side_effect=render):
            with self.assertRaisesRegex(lab.Failed, 'rendered'):
                candidate.smoke(self.assets, verified, 'omarchy', False)

    def test_private_smoke_requires_job_and_matching_result(self):
        verified = self.verify()
        logs = self.root / 'logs'
        logs.mkdir()
        with patch.object(lab, 'LOGS', logs), patch.object(lab, 'start') as start, \
                patch.object(lab, 'pod', return_value='pod'), patch.object(lab, 'run') as transfer, \
                patch.object(lab, 'refresh_log'), patch.object(lab, 'follow') as follow:
            def end(name, log, callback):
                settings = start.call_args.args[2]['settings']
                line = 'CANDIDATE SMOKE ' + sha(json.dumps(settings, sort_keys=True).encode()) + '\n'
                log.write_text(line * copies)
                return success

            follow.side_effect = end
            for copies in (0, 2, 1):
                success = True
                if copies != 1:
                    with self.assertRaisesRegex(ValueError, 'smoke result'):
                        candidate.smoke(self.assets, verified, 'mint', False)
                    self.assertFalse((logs / 'smoke.json').exists())
                    continue
                self.assertEqual(candidate.smoke(self.assets, verified, 'mint', False), 0)
                request = start.call_args.args[2]
                self.assertTrue(request['private'])
                self.assertNotIn('putgd', request)
                self.assertNotIn('catalog', request)
                self.assertEqual(transfer.call_args.args[-2], self.names['ubuntu24.04'])
                self.assertEqual(sha(request['test'].encode()), request['settings']['testSha256'])
                compile(request['test'], 'driver', 'exec')
                success = False
                self.assertEqual(candidate.smoke(self.assets, verified, 'mint', True), 1)
                self.assertEqual(transfer.call_args.args[-2], self.names['appimage'])
                self.assertEqual(json.loads((logs / 'smoke.json').read_text())['smoke'], 'failed')
                self.assertEqual({p.name for p in logs.iterdir()}, {'request.json', 'smoke.json', 'desktop.log'})


if __name__ == '__main__':
    unittest.main()
