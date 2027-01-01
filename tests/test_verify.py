"""Exercise the actual verification script offline, without apt, network or root."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

VERIFY = Path(__file__).resolve().parents[1] / 'charts/build/verify.sh'

RUNNER = """
import os, sys

assert os.environ['USER'] == 'putgd-ci' and 'PUTGD_MAP_HARNESS' not in os.environ
assert 'GIT_NO_LAZY_FETCH' not in os.environ
assert os.environ.get('PYTHONDONTWRITEBYTECODE') == '1'
group, *args = sys.argv[1:]
print('call', group, *args)
sys.exit(group == os.environ['FAIL'])
"""


class VerifyContracts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        # Only these real commands can run. All other names are private doubles.
        for name in ('bash',):
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / 'python3').symlink_to(sys.executable)
        self.command('chown', 'exit 0')
        self.command('runuser', """
[[ $1 == -u && $2 == putgd-ci && $3 == -- ]] || exit 2
export USER=$2
shift 3
exec "$@"
""")
        self.write('tools/ci/install-packages.sh', """
echo "packages $*"
[[ $FAIL != packages ]]
""")
        self.write('tools/ci/contracts.py', RUNNER)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def command(self, name, body):
        self.write('bin/' + name, '#!/bin/bash\n' + body + '\n').chmod(0o700)

    def verify(self, expected, fail='', status=0):
        result = subprocess.run(['bash', VERIFY], cwd=self.root, text=True, capture_output=True,
                                env=dict(PATH=str(self.bin), TARGET='', TEST_NAME='', VERIFY='contracts',
                                         PUTGD_MAP_HARNESS='stale', FAIL=fail))
        log = result.stdout + result.stderr
        self.assertEqual(result.returncode, status, log)
        self.assertEqual([line[5:] for line in result.stdout.splitlines() if line.startswith('call ')], expected, log)
        return log

    def test_runs_release_and_proton_groups_offline(self):
        log = self.verify(['release', 'proton'])
        self.assertIn('packages --no-install-recommends dwz python3-pytest zstd', log)

    def test_each_failure_is_visible_and_does_not_stop_later_groups(self):
        for failure in ('packages', 'release', 'proton'):
            with self.subTest(failure=failure):
                self.verify(['release', 'proton'], failure, 1)
