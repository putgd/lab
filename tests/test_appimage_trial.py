"""Inert controller inputs only. No desktop, cluster, signer, network or executable package."""
import copy
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    loader = SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


pair = load('appimage_trial', ROOT / 'appimage_trial.py')
lab = load('lab', ROOT / 'lab')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fake(inputs, original):
    record = copy.deepcopy(original)
    tag, name, build = record['tag'], record['name'], record['build']
    folder = inputs / tag
    folder.mkdir()
    image = tag.encode()
    url = f'https://pkg.put.gd/releases/{tag}/{name}'
    header = (f'zsync: 0.6.2\nFilename: {name}\nURL: {url}\nBlocksize: 512\nHash-Lengths: 1,2,3\n'
              f'Length: {len(image)}\nSHA-1: {hashlib.sha1(image).hexdigest()}\n\n')
    data = {name: image, name + '.zsync': header.encode() + b'12345'}
    record['sizes'] = {key: len(value) for key, value in data.items()}

    def asset(key):
        return dict(file=key, bytes=len(data[key]), sha256=sha(data[key]))
    common = {k: v for k, v in build.items() if k not in ('dirty', 'sourceProvenance')}
    update = dict(information='zsync|https://app.put.gd/dl/nightly/appimage.zsync',
                  zsync=dict(asset(name + '.zsync'), url=url))
    receipt = dict(schemaVersion=1, format='AppImage', architecture='x86_64', build=build, artifact=asset(name), update=update)
    data[pair.BUILDS] = pair.canonical(dict(schemaVersion=2, assetLayout='installers-v2',
                                            release=dict(common, tag=tag, channel='nightly', prerelease=True),
                                            receipts=dict(appimage=receipt)))
    data[pair.SUMS] = ''.join(f'{sha(v)}  {k}\n' for k, v in data.items()).encode()
    data[pair.SIG] = f'comment\nfake\ntrusted comment: put.gd {tag} nightly\nfake\n'.encode()
    record['pins'] = {key: sha(value) for key, value in data.items()}
    for key, value in data.items():
        (folder / key).write_bytes(value)
    return record


class Trial(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.inputs = self.root / 'in'
        self.inputs.mkdir()
        self.scratch = self.root / 'scratch'
        self.scratch.mkdir()
        for name in ('OLD', 'NEW'):
            self.enterContext(patch.object(pair, name, fake(self.inputs, getattr(pair, name))))
        self.verifier = self.enterContext(patch.object(pair.subprocess, 'run'))
        self.catalog()

    def catalog(self, unsafe=False, **overrides):
        path = self.inputs / 'ui-catalog.zip'
        with zipfile.ZipFile(path, 'w') as archive:
            doc = dict(build=dict(pair.OLD['build'], **overrides), images=['picture.png'],
                       kind='synthetic-ui-catalog', sourceReads=0, platform='offscreen')
            archive.writestr('manifest.json', pair.canonical(doc))
            archive.writestr('picture.png', b'inert')
            if unsafe:
                archive.writestr('../escape', b'bad')
        self.enterContext(patch.object(pair, 'CATALOG', pair.digest(path)))

    def stage(self):
        return pair.prepare(self.inputs, self.scratch)

    def test_both_signed_inputs_only_pinned_files_sent(self):
        (self.inputs / pair.NEW['tag'] / 'unrelated').write_bytes(b'ignore')
        path, pin = self.stage()
        self.assertEqual(pair.digest(path), pin)
        self.assertEqual(self.verifier.call_count, 2)
        for args, kwargs in self.verifier.call_args_list:
            self.assertEqual(args[0][:4], ['minisign', '-V', '-P', pair.KEY])
            self.assertIs(kwargs['check'], True)
        with tarfile.open(path) as archive:
            raw = archive.extractfile('pair/bundle.json').read()
            self.assertEqual(sha(raw), pair.profile()['updates']['bundleSha256'])
            doc = json.loads(raw)
            new, = doc['releases']
            self.assertEqual(doc['current']['path'], str(pair.BASE / 'x86_64.AppImage' / pair.OLD['name']))
            self.assertEqual(doc['current']['build'], pair.OLD['build'])
            self.assertEqual(new['build'], pair.NEW['build'])
            wanted = {'pair/bundle.json', 'catalog/manifest.json', 'catalog/picture.png',
                      *('putgd/' + k for k in (pair.OLD['name'], pair.SUMS, pair.SIG, pair.BUILDS))}
            self.assertEqual(len(new['assets']), 4)
            for item in new['assets']:
                file = str(Path(item['path']).relative_to('/home/lab'))
                self.assertEqual(sha(archive.extractfile(file).read()), item['sha256'])
                wanted.add(file)
            self.assertEqual({entry.name for entry in archive if entry.isfile()}, wanted)
            self.assertTrue(all(e.mode == 0o444 for e in archive if e.isfile()))
        send = Mock()
        pair.transfer((path, pin), send, ['exec'])
        command = send.call_args.args[-1]
        self.assertIn(pin, command)
        self.assertLess(command.index('sha256sum -c'), command.index('tar -xf'))
        self.assertLess(command.index('chown'), command.index('touch ready'))

    def test_second_signature_failure_stops_staging(self):
        self.verifier.side_effect = [None, subprocess.CalledProcessError(1, 'minisign')]
        with self.assertRaises(subprocess.CalledProcessError):
            self.stage()
        self.assertFalse((self.scratch / 'inputs.tar').exists())

    def test_bad_input(self):
        for record in (pair.OLD, pair.NEW):
            for name in record['pins']:
                with self.subTest(name=name), tempfile.TemporaryDirectory() as scratch:
                    path = self.inputs / record['tag'] / name
                    raw = path.read_bytes()
                    path.write_bytes(raw + b'x')
                    with self.assertRaises(ValueError):
                        pair.prepare(self.inputs, Path(scratch))
                    path.write_bytes(raw)

    def test_symlink(self):
        path = self.inputs / pair.OLD['tag'] / pair.SIG
        path.symlink_to(path.rename(self.root / 'other'))
        with self.assertRaises(ValueError):
            self.stage()

    def test_wrong_catalog(self):
        for options in ({'dirty': True}, {'gitCommit': 'a' * 40}, {'gitTree': 'b' * 40}, {'unsafe': True}):
            self.catalog(**options)
            with self.subTest(options=options), tempfile.TemporaryDirectory() as scratch, self.assertRaises(ValueError):
                pair.prepare(self.inputs, Path(scratch))

    def test_semantics_even_with_mock_verifier(self):
        folder = self.inputs / pair.NEW['tag']
        for name, old, new in [(pair.SIG, b' nightly', b' stable'), (pair.SUMS, b'', (folder / pair.SUMS).read_bytes()),
                               (pair.BUILDS, b'"dirty":false', b'"dirty":true'),
                               (pair.NEW['name'] + '.zsync', b'Filename: ', b'Filename: other')]:
            with self.subTest(name=name):
                file = folder / name
                raw = file.read_bytes()
                file.write_bytes(raw.replace(old, new, 1))
                with self.assertRaises(ValueError):
                    pair.verify(folder, pair.NEW)
                file.write_bytes(raw)

    def test_requires_exact_committed_profile(self):
        for profile in (pair.profile(), {'updates': {'bundleSha256': '0' * 64}}):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode='w:gz') as bundle:
                for name in [pair.FRAGMENT, *(f'tools/lab/surface_driver/{d}/appimage_update.py'
                                              for d in ('recipes', 'fixtures'))]:
                    entry = tarfile.TarInfo(name)
                    raw = pair.canonical(profile)
                    entry.size = len(raw)
                    bundle.addfile(entry, io.BytesIO(raw))
            harness = SimpleNamespace(bundle=buffer.getvalue())
            if profile == pair.profile():
                pair.check_harness(harness)
            else:
                with self.assertRaises(ValueError):
                    pair.check_harness(harness)

    def test_routing(self):
        self.enterContext(patch.dict(sys.modules, appimage_trial=pair))
        start = self.enterContext(patch.object(lab, 'start'))
        self.enterContext(patch.object(lab, 'LOGS', self.root))
        self.enterContext(patch.object(lab, 'pod', return_value='pod'))
        send = self.enterContext(patch.object(pair, 'transfer', side_effect=lab.Failed('stop before harness')))
        for recipe, trial in [(pair.TRIALS[0], None), ('appimage_update.*', True), (','.join(pair.TRIALS), True)]:
            with self.assertRaises(lab.Failed):
                lab.checks(None, 'kubuntu', pair.OLD['build']['version'], recipe, 'appimage', '', 75, trial=trial)
        start.assert_not_called()
        for recipe in pair.TRIALS:
            with self.assertRaisesRegex(lab.Failed, 'stop before harness'):
                lab.checks(None, 'kubuntu', pair.OLD['build']['version'], recipe, 'appimage', '', 75, trial=True)
            values = start.call_args.args[2]
            self.assertTrue(values['private'])
            self.assertNotIn('putgd', values)
            self.assertNotIn('catalog', values)
            self.assertNotIn('privateSource', values['settings'])
            self.assertEqual(values['settings']['updates'], pair.profile()['updates'])
        self.assertEqual(send.call_count, 2)

    def test_evidence_binds_one_leg_both_builds_and_restart(self):
        plan = dict(commit=pair.OLD['build']['gitCommit'], sha256=pair.OLD['pins'][pair.OLD['name']],
                    asset='x86_64.AppImage', catalog=str(pair.BASE / 'catalog'))
        (self.root / 'private-plan.json').write_bytes(pair.canonical(plan))
        for recipe in pair.TRIALS:
            rows = [dict(recipe=recipe, result='passed')]
            out = self.root / 'recipes' / recipe
            frames = out / 'frames' / recipe
            frames.mkdir(parents=True)

            def write(name, data):
                (out / (name + '.json')).write_bytes(pair.canonical(data))

            interactions = [dict(interaction='settings.update-' + k, recipe=recipe, functional='passed')
                            for k in ('install', 'restart')]
            export = dict(published=True, scanned_before_copy=True, copy_scan_passed=True)
            env = dict(observed_build=pair.OLD['build'], destination='local', coverage_export=export)
            write('receipt', dict(interactions=interactions, environment=env, secret_scan=dict(passed=True)))
            write('coverage', {})
            write('terminal', dict(schemaVersion=1, exit_code=0, secret_scan=True, coverage_export=True,
                                   files={k: pair.digest(out / k) for k in ('receipt.json', 'coverage.json')}))
            index = {}
            for label in ('offered', 'installing', 'installed', 'updated'):
                path = frames / ('01-' + label + '.png')
                path.write_bytes(b'inert')
                index[str(path.relative_to(out))] = dict(visible_pixels=True, sha256=pair.digest(path))
            write('frame-masks', dict(frames=index))
            name = pair.NEW['name']
            target = pair.NEW['pins'][name]
            before = dict(pid=12, runtime=11, mount='one', mountId='1', fd1023='one', kind='fuse',
                          mode=0o700, uid=1000, gid=1000, inode=[1, 2], build=pair.OLD['build'], sha256=plan['sha256'])
            disk = dict(mode=0o700, uid=1000, gid=1000, inode=[1, 3], sha256=target)
            after = dict(disk, build=pair.NEW['build'], pid=22, runtime=21, kind='fuse', mount='two',
                         mountId='2', fd1023='two')
            write('baseline', dict(before=before, asset=target, target=pair.NEW['build'],
                                   bundle=pair.profile()['updates']['bundleSha256']))
            write('pending', before)
            write('restart', dict(before=before, after=after))
            requests = [[k, False, 200] for k in ('nightly.json', pair.SUMS, pair.SIG, name + '.zsync')]
            whole = recipe.endswith('.whole')
            requests += [[name, True, 200], [name, False, 200]] if whole else [[name, True, 206]]
            requests = [[sha(file.encode()), partial, code] for file, partial, code in requests]
            installed = dict(before=before, disk=disk, channel='nightly', requests=requests,
                             trustedCommentSha256=sha(f"put.gd {pair.NEW['tag']} nightly".encode()),
                             method='whole' if whole else 'zsync', reusedBytes=0 if whole else 12,
                             receivedBytes=pair.NEW['sizes'][name] if whole else 3,
                             fallback='range_refused' if whole else None)
            write('installed', installed)
            pair.attest(self.root, recipe, rows)
            for change in [dict(requests=requests[:-1]), dict(requests=requests[1:]),
                           dict(requests=requests + [['0' * 64, False, 200]]),
                           dict(trustedCommentSha256='0' * 64), dict(disk=dict(disk, sha256='0' * 64)),
                           dict(receivedBytes=0), dict(method='zsync' if whole else 'whole')]:
                write('installed', dict(installed, **change))
                with self.assertRaises(ValueError):
                    pair.attest(self.root, recipe, rows)
            write('installed', installed)
            write('restart', dict(before=before, after=dict(after, runtime=before['runtime'])))
            with self.assertRaises(ValueError):
                pair.attest(self.root, recipe, rows)
            write('restart', dict(before=before, after=after))
            (frames / '01-updated.png').unlink()
            with self.assertRaises(ValueError):
                pair.attest(self.root, recipe, rows)

    def test_raw_pass_cannot_publish_or_issue_a_controller_receipt(self):
        self.enterContext(patch.dict(sys.modules, appimage_trial=pair))
        self.enterContext(patch.object(lab, 'LOGS', self.root))
        self.enterContext(patch.object(lab, 'pod', return_value='pod'))
        self.enterContext(patch.object(lab, 'run'))
        self.enterContext(patch.object(lab, 'remove'))
        self.enterContext(patch.object(pair, 'transfer'))
        start = self.enterContext(patch.object(lab, 'start'))
        recipe = pair.TRIALS[0]

        def logs(name, log, step):
            settings = start.call_args.args[2]['settings']
            step('RESULTS ' + settings['resultsId'] + ' {}')
            return True

        def results(command, staging, *args):
            folder = staging / 'run'
            folder.mkdir(parents=True)
            (folder / 'run.json').write_bytes(b'{}')
            return folder, [dict(recipe=recipe, result='passed', reason='', seconds=1)]

        self.enterContext(patch.object(lab, 'follow', side_effect=logs))
        self.enterContext(patch.object(lab, 'published_results', side_effect=results))
        harness = SimpleNamespace(bundle=b'fixture', commit='a' * 40)
        with self.assertRaises(KeyError):
            lab.checks(harness, 'kubuntu', pair.OLD['build']['version'], recipe, 'appimage', '', 75,
                       trial=(None, '0' * 64))
        self.assertEqual(len(list(self.root.rglob('private-plan.json'))), 1)
        self.assertFalse(list(self.root.rglob('private-trial.json')))
        self.assertFalse(list(self.root.rglob('run.json')))
