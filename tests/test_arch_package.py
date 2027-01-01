"""Offline Arch image tests. No GitHub access, registry or desktop."""
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
VERSION = '26.1225.1-nightly'
PACKAGE = f'putgd-{VERSION}-archlinux-x86_64.pkg.tar.zst'
CHART = ROOT / 'charts/desktop'


class ArchPackage(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source, self.stage = self.root / 'source', self.root / 'stage'
        self.source.mkdir()
        self.stage.mkdir()

    def copy(self):
        return subprocess.run(['sh', ROOT / 'charts/desktop/stage-arch.sh', self.source, self.stage, PACKAGE],
                              capture_output=True).returncode

    def test_cached_root_only_package(self):
        package = self.source / PACKAGE
        package.write_bytes(b'original')
        package.chmod(0o600)
        self.assertEqual(self.copy(), 0)
        self.assertEqual(package.stat().st_mode & 0o777, 0o600)
        copy = self.stage / PACKAGE
        self.assertEqual(copy.stat().st_mode & 0o777, 0o444)
        self.assertEqual(copy.read_bytes(), package.read_bytes())

    def test_reject_wrong_name_links_and_extra_files(self):
        other = self.source / 'other.pkg.tar.zst'
        other.write_bytes(b'wrong')
        self.assertNotEqual(self.copy(), 0)
        link = self.source / PACKAGE
        link.symlink_to(other.rename(self.root / 'outside'))
        self.assertNotEqual(self.copy(), 0)
        link.unlink()
        link.write_bytes(b'original')
        other.touch()
        self.assertNotEqual(self.copy(), 0)
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_the_release_lists_come_along(self):
        for name in (PACKAGE, 'SHA256SUMS', 'release-builds.json'):
            (self.source / name).write_text(name)
        self.assertEqual(self.copy(), 0)
        self.assertEqual({p.name: p.read_text() for p in self.stage.iterdir()},
                         {n: n for n in (PACKAGE, 'SHA256SUMS', 'release-builds.json')})

    def test_the_release_lists_alone_are_refused(self):
        (self.source / 'SHA256SUMS').touch()
        self.assertNotEqual(self.copy(), 0)
        self.assertEqual(list(self.stage.iterdir()), [])

    def assemble(self, corrupt=False, version=VERSION, package=PACKAGE, form='archlinux'):
        images = self.root / 'images'
        images.mkdir()
        shutil.copy(ROOT / 'images/putgd.sh', images)
        (images / 'lib.sh').write_text('''
umask 077
gh() {
  local dir=${!#}
  mkdir -p "$dir"
  (cd "$dir"
   echo original > "$PACKAGE"
   echo builds > release-builds.json
   sha256sum "$PACKAGE" release-builds.json > SHA256SUMS
   if [ "$CORRUPT" = yes ]; then echo changed > "$PACKAGE"; fi)
}
crane() { cp "$5" layer.tar.gz; }
''')
        return subprocess.run(['bash', images / 'putgd.sh', version, form], capture_output=True,
                              env={'PACKAGE': package, 'CORRUPT': 'yes' if corrupt else 'no'}).returncode

    def test_restrictive_download_umask(self):
        self.assertEqual(self.assemble(), 0)
        with tarfile.open(self.root / 'layer.tar.gz') as layer:
            self.assertEqual(layer.getmember('.').mode, 0o755)
            self.assertEqual(layer.getmember('./' + PACKAGE).mode, 0o644)
            self.assertEqual(layer.extractfile('./' + PACKAGE).read(), b'original\n')
            self.assertEqual(sorted(layer.getnames()), ['.', './' + PACKAGE])

    def test_a_stable_image_carries_the_release_lists(self):
        # A draft can't be downloaded without a login, and no desktop has one. Any package, under a strict umask.
        package = 'putgd-26.1225.1-fedora45-x86_64.rpm'
        self.assertEqual(self.assemble(version='26.1225.1', package=package, form='fedora45'), 0)
        with tarfile.open(self.root / 'layer.tar.gz') as layer:
            self.assertEqual({m.name: m.mode for m in layer}, {'.': 0o755, './SHA256SUMS': 0o644, './' + package: 0o644,
                                                               './release-builds.json': 0o644})
            self.assertEqual(layer.extractfile('./release-builds.json').read(), b'builds\n')

    def test_bad_release_checksum_still_blocks_the_push(self):
        self.assertNotEqual(self.assemble(corrupt=True), 0)
        self.assertFalse((self.root / 'layer.tar.gz').exists())


class ArchRepository(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / 'usr/share/putgd/repo/putgd-nightly.conf'
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b'[putgd-nightly]\n# from the package\n')
        self.source.chmod(0o600)
        self.repo = self.root / 'etc/pacman.d/putgd.conf'
        self.repo.parent.mkdir(parents=True)
        self.config = self.root / 'etc/pacman.conf'
        self.config.write_text('[options]\n# Include = /etc/pacman.d/putgd.conf\n')

    def configure(self):
        return subprocess.run(['sh', CHART / 'arch-repo.sh', self.root], capture_output=True).returncode

    def test_installs_the_bundled_file_once(self):
        before = self.config.read_text()
        for _ in range(2):
            self.assertEqual(self.configure(), 0)
            self.assertEqual(self.repo.read_bytes(), self.source.read_bytes())
            self.assertEqual(self.repo.stat().st_mode & 0o777, 0o644)
            self.assertEqual(self.config.read_text(), before + '\nInclude = /etc/pacman.d/putgd.conf\n')

    def test_keeps_an_existing_channel_and_include(self):
        self.repo.write_text('[putgd-stable]\n')
        self.repo.chmod(0o600)
        original = '[options]\nInclude=/etc/pacman.d/putgd.conf\n'
        self.config.write_text(original)
        self.assertEqual(self.configure(), 0)
        self.assertEqual(self.repo.read_text(), '[putgd-stable]\n')
        self.assertEqual(self.repo.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.config.read_text(), original)

    def test_missing_bundle_or_link_does_not_change_pacman(self):
        before = self.config.read_text()
        self.source.unlink()
        self.assertNotEqual(self.configure(), 0)
        self.assertFalse(self.repo.exists())
        self.source.write_text('[putgd-nightly]\n')
        self.repo.symlink_to(self.config)
        self.assertNotEqual(self.configure(), 0)
        self.assertEqual(self.config.read_text(), before)

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_hook_only_for_omarchy_nightly_package_checks(self):
        def render(package=VERSION + '-archlinux', profile='omarchy-hyprland-wayland', name='checks-trial'):
            return subprocess.check_output(['helm', 'template', name, CHART, '--set',
                                            f'image=omarchy,test=driver,settings.profile={profile},putgd=putgd:{package}'],
                                           text=True)

        job = render()
        self.assertIn('mountPath: /etc/pacman.d/hooks/putgd-repo.hook, subPath: putgd-repo.hook', job)
        self.assertIn('putgd-nightly.conf', job)
        self.assertIn('Operation = Install', job)
        self.assertIn('Target = putgd', job)
        self.assertIn('When = PostTransaction', job)
        self.assertIn('Exec = /bin/sh /lab-test/arch-repo.sh /', job)
        for other in (render(VERSION + '-appimage'), render('26.1225.1-archlinux'),
                      render(profile='another-desktop'), render(name='test-trial')):
            self.assertNotIn('putgd-repo.hook', other)
            self.assertNotIn('arch-repo.sh', other)


if __name__ == '__main__':
    unittest.main()
