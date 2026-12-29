"""Check the run admission and the in-container archive verifier."""

import hashlib
import io
import importlib.util
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import ci_artifacts

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'charts/desktop/ci-artifact.py'
spec = importlib.util.spec_from_file_location('ci_artifact_guest', SCRIPT)
guest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guest)

COMMIT = 'a' * 40
TREE = 'b' * 40
FILE = 'putgd-26.1228.1dev.ga1-1-x86_64.pkg.tar.zst'
BUILD = dict(gitCommit=COMMIT, gitTree=TREE, dirty=False, sourceProvenance='git')
REQUEST = dict(commit=COMMIT, tree=TREE, package='archlinux')
IMAGE = 'ghcr.io/putgd/putgd-ci:native-archlinux-2026w53-example@sha256:' + '0' * 64


class RunAdmission(unittest.TestCase):
    def artifact(self, name, **change):
        return dict(name=name, expired=False, id=42, size_in_bytes=123, digest='sha256:' + '1' * 64,
                    workflow_run=dict(id=5, repository_id=ci_artifacts.REPO_ID, head_sha=COMMIT,
                                      head_repository_id=ci_artifacts.REPO_ID)) | change

    def run_metadata(self, **change):
        repo = dict(id=ci_artifacts.REPO_ID)
        return dict(id=5, head_sha=COMMIT, repository=repo, head_repository=repo, path='.github/workflows/ci.yml',
                    event='workflow_dispatch', status='completed', conclusion='success',
                    created_at='2026-12-29T00:00:00Z') | change

    def test_private_ci_accepts_only_desktops_with_the_standard_entrypoint(self):
        lab = runpy.run_path(str(ROOT / 'lab'))
        config = lab['CONFIG']['desktops']
        for desktop in ('neon', 'neon-unstable', 'nixos-plasma', 'nixos-hyprland'):
            with self.subTest(desktop=desktop), patch.object(ci_artifacts, 'Artifacts') as artifacts:
                self.assertFalse(lab['supports_ci_artifacts'](config[desktop]))
                with self.assertRaisesRegex(lab['Failed'], 'does not support private CI artifacts'):
                    lab['github_artifacts'](desktop, None)
                artifacts.assert_not_called()
        for desktop in ('omarchy', 'mint', 'aurora'):
            with self.subTest(desktop=desktop):
                self.assertTrue(lab['supports_ci_artifacts'](config[desktop]))

    def test_exact_finished_run_yields_immutable_archive_digests(self):
        replies = [self.run_metadata(), {'tree': {'sha': TREE}},
                   {'artifacts': [self.artifact('release-native-archlinux')]},
                   {'artifacts': [self.artifact('ui-catalog')]}]
        with patch.object(ci_artifacts, 'api', side_effect=replies):
            result = ci_artifacts.Artifacts(5, COMMIT, 'archlinux')
        self.assertEqual(result.identity['tree'], TREE)
        self.assertEqual(result.archives['package'], dict(id=42, bytes=123, sha256='1' * 64))

    def test_refuses_other_commit_repository_or_failed_run(self):
        for mismatch in (dict(head_sha='c' * 40), dict(head_repository={'id': 99}), dict(head_repository=None),
                         dict(repository={'id': 99}), dict(conclusion='failure'), dict(status='in_progress')):
            with self.subTest(mismatch=mismatch), patch.object(ci_artifacts, 'api', return_value=self.run_metadata(**mismatch)):
                with self.assertRaisesRegex(ci_artifacts.Rejected, 'successful manual CI run'):
                    ci_artifacts.Artifacts(5, COMMIT, 'archlinux')

    def test_refuses_missing_github_digest(self):
        artifact = self.artifact('release-native-archlinux', digest=None)
        with patch.object(ci_artifacts, 'api', side_effect=[self.run_metadata(), {'tree': {'sha': TREE}},
                                                          {'artifacts': [artifact]}]):
            with self.assertRaisesRegex(ci_artifacts.Rejected, 'metadata does not match'):
                ci_artifacts.Artifacts(5, COMMIT, 'archlinux')


class PackageArchive(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = b'test package'
        self.digest = hashlib.sha256(self.data).hexdigest()

    def archive(self, **changes):
        path = self.root / 'artifact.zip'
        with ZipFile(path, 'w') as archive:
            receipt = dict(size=len(self.data), file=FILE, sha256=self.digest,
                           architecture='x86_64', format='PACMAN') | changes
            archive.writestr('native-audit.json', json.dumps(dict(manifest=BUILD, package=receipt)))
            archive.writestr('build-info.json', json.dumps(BUILD))
            archive.writestr('arch-builder.json', json.dumps(dict(image=IMAGE, versions={
                'qt6-base': '6.12.1-2', 'layer-shell-qt': '6.8.4-1', 'gstreamer': '1.28.10-3'})))
            archive.writestr(FILE, self.data)
        return path

    def test_real_arch_suffix_and_checksum_are_preserved(self):
        with ZipFile(self.archive()) as archive:
            out = self.root / 'putgd'
            guest.package(archive, {entry.filename: entry for entry in archive.infolist()}, REQUEST, out)
            self.assertEqual((out / FILE).read_bytes(), self.data)
            self.assertEqual((out / 'SHA256SUMS').read_text(), f'{self.digest}  {FILE}\n')

    def test_package_audit_cannot_reference_another_path(self):
        with ZipFile(self.archive(file='../' + FILE)) as archive:
            with self.assertRaisesRegex(ValueError, 'one audited package'):
                guest.package(archive, {entry.filename: entry for entry in archive.infolist()}, REQUEST, self.root / 'putgd')

    def test_archive_digest_mismatch_stops_delivery(self):
        data = b'changed bytes'
        response = io.BytesIO(data)
        response.status = 200
        with patch.object(guest.urllib.request, 'build_opener', return_value=Mock(open=Mock(return_value=response))):
            with self.assertRaisesRegex(ValueError, 'checksum or size mismatch'):
                guest.download('https://productionresultssa32.blob.core.windows.net/test', self.root / 'artifact',
                               dict(bytes=len(data), sha256='0' * 64))

    def test_downloads_are_https_only_and_never_follow_redirects(self):
        self.assertIsNone(guest.NoRedirect().redirect_request(None, None, 302, '', {}, ''))
        with patch.object(guest.urllib.request, 'build_opener') as opener:
            for url in ('http://productionresultssa32.blob.core.windows.net/test',
                        'https://productionresultssa32.blob.core.windows.net/test\n'):
                with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'Unexpected artifact download URL'):
                    guest.download(url, self.root / 'artifact', {})
            opener.assert_not_called()

    def test_catalog_paths_are_relative_and_use_only_expected_directories(self):
        for name in ('/picture.png', '../picture.png', 'widths/nested/picture.png'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'Unexpected UI catalog path'):
                guest.catalog_path(self.root, name)
        self.assertEqual(guest.catalog_path(self.root, 'widths/middle.png'), self.root / 'widths/middle.png')

    def test_extract_enforces_the_actual_number_of_bytes(self):
        from types import SimpleNamespace

        for data in (b'abc', b'abcde'):
            with self.subTest(data=data):
                archive = Mock(open=Mock(return_value=io.BytesIO(data)))
                path = self.root / data.decode()
                with self.assertRaisesRegex(ValueError, 'declared size|Incomplete'):
                    guest.extract(archive, SimpleNamespace(file_size=4), path)
