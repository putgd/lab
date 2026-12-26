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

    def assemble(self, corrupt=False):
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
   sha256sum "$PACKAGE" > SHA256SUMS
   if [ "$CORRUPT" = yes ]; then echo changed > "$PACKAGE"; fi)
}
crane() { cp "$5" layer.tar.gz; }
''')
        return subprocess.run(['bash', images / 'putgd.sh', VERSION, 'archlinux'], capture_output=True,
                              env={'PACKAGE': PACKAGE, 'CORRUPT': 'yes' if corrupt else 'no'}).returncode

    def test_restrictive_download_umask(self):
        self.assertEqual(self.assemble(), 0)
        with tarfile.open(self.root / 'layer.tar.gz') as layer:
            self.assertEqual(layer.getmember('.').mode, 0o755)
            self.assertEqual(layer.getmember('./' + PACKAGE).mode, 0o644)
            self.assertEqual(layer.extractfile('./' + PACKAGE).read(), b'original\n')

    def test_bad_release_checksum_still_blocks_the_push(self):
        self.assertNotEqual(self.assemble(corrupt=True), 0)
        self.assertFalse((self.root / 'layer.tar.gz').exists())


if __name__ == '__main__':
    unittest.main()
