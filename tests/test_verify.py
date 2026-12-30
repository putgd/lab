"""Exercise the actual verification script offline, without apt, network or root."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

VERIFY = Path(__file__).resolve().parents[1] / 'charts/build/verify.sh'
OLD = 'tools/lab/surface_map/harness.py'
NEW = 'tools/maintenance/harness.py'
STAGE = 'tools/ci/harness_tree.py'

RUNNER = """
import json, os, shutil, sys
from pathlib import Path

def suite_command(name):
    return [sys.executable, name]

def suites(group, root):
    assert (root / 'tests/desktop/test_removed.py').is_file()
    if group == 'surface':
        return ['tests/desktop/test_a.py', 'tests/desktop/test_b.py']
    assert group == 'lab'
    return ['tests/desktop/test_removed.py']

if __name__ == '__main__':
    assert os.environ['USER'] == 'putgd-ci' and 'PUTGD_MAP_HARNESS' not in os.environ
    assert 'GIT_NO_LAZY_FETCH' not in os.environ
    group, *args = sys.argv[1:]
    print('call', group, *args)
    output = Path('build/contracts')
    output.mkdir(parents=True, exist_ok=True)
    failure = os.environ['FAIL']
    if group == 'surface':
        assert os.environ['CI'] == 'true'
        sleep = Path(shutil.which('sleep'))
        assert sleep == Path(args[-1]).parent / 'bin/sleep' and sleep.resolve().name == 'gnusleep'
        if failure != 'missing reports':
            xml = {'corrupt reports': '<testsuite>', 'empty surface': '<testsuite/>',
                   'skipped surface': '<testsuite><testcase><skipped/></testcase></testsuite>'}
            good = '<testsuite><testcase/></testsuite>'
            if failure == 'one report':
                (output / 'surface-tests.xml').write_text(good)
            else:
                (output / 'surface-tests').mkdir(exist_ok=True)
                (output / 'surface-tests/test_a.xml').write_text(good)
                if failure != 'lost surface':
                    (output / 'surface-tests/test_b.xml').write_text(xml.get(failure, good))
    if group == 'lab' and args:
        part = '::Case::test_one' if failure == 'parts' else ''
        rows = [] if failure == 'omitted' else [dict(command=['tests/desktop/test_removed.py' + part])]
        if failure != 'missing reports':
            report = '{' if failure == 'corrupt reports' else json.dumps(dict(suites=rows))
            (output / 'lab-contracts.json').write_text(report)
            (output / 'lab-contracts.log').write_text('' if failure == 'corrupt reports' else failure or 'OK')
    sys.exit(group == os.environ['FAIL'])
"""

HELPER = """
import os, sys
from pathlib import Path
assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
assert os.environ['USER'] == 'putgd-ci' and 'PUTGD_MAP_HARNESS' not in os.environ
pin, = sys.argv[1:]
print('call', Path(__file__).relative_to(Path.cwd()), pin)
if os.environ['FAIL'] == 'pin':
    sys.exit(1)
folder = Path(pin) / 'tests/desktop'
folder.mkdir(parents=True)
for name in ('removed', 'changed', 'same'):
    (folder / f'test_{name}.py').write_text('original')
"""


class VerifyContracts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.pin = str(self.root / 'tmp/test-harness')
        # Only these real commands can run. All other names are private doubles.
        for name in ('bash', 'cat', 'env', 'grep', 'ln', 'mkdir', 'nproc', 'rm'):
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / 'python3').symlink_to(sys.executable)
        self.command('chown', 'exit 0')
        self.command('gnusleep', 'exit 1')
        self.command('mktemp', 'echo "$PWD/tmp"')
        self.system = self.root / 'system'
        (self.system / 'etc/apt/sources.list.d').mkdir(parents=True)
        self.command('curl', """
echo "download $*"
while [[ $# -gt 0 && $1 != -o ]]; do shift; done
echo key > "$2"
[[ $FAIL != chrome ]]
""")
        self.command('runuser', """
[[ $1 == -u && $2 == putgd-ci && $3 == -- ]] || exit 2
export USER=$2
shift 3
exec "$@"
""")
        self.write('tools/ci/install-packages.sh', """
echo "packages $*"
if [[ $2 == google-chrome-stable ]]; then
    echo "bounds $PUTGD_PKG_ATTEMPTS $PUTGD_PKG_BACKOFF $PUTGD_PKG_TIMEOUT $PUTGD_PKG_STALL"
    [[ -s $PUTGD_VERIFY_ROOT/usr/share/keyrings/putgd-chrome.asc ]] || exit 1
    sources=$PUTGD_VERIFY_ROOT/etc/apt/sources.list.d
    cat "$sources/putgd-chrome.sources" || exit 1
    echo added > "$sources/google-chrome.list"
    [[ $FAIL != chrome-install ]]
fi
""")
        self.write('tools/ci/contracts.py', RUNNER)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def command(self, name, body):
        self.write('bin/' + name, '#!/bin/bash\n' + body + '\n').chmod(0o700)

    def staged(self):
        self.write(OLD, HELPER)
        self.write('tools/ci/contracts.py', '# --harness\n' + RUNNER)
        self.write(STAGE, """
class harness:
    def verify(pin):
        assert (pin / 'tests/desktop/test_removed.py').read_text() == 'original'
MAP_TESTS = ('tests/desktop/test_surface_map.py',)
""")
        self.write('pytest.py', """
import os, sys
from pathlib import Path
assert os.environ['USER'] == 'putgd-ci'
print('call provenance', os.environ['PUTGD_MAP_HARNESS'])
assert 'tests/desktop/test_surface_harness.py' in sys.argv
assert any(arg.endswith('::GatePinProvenance') for arg in sys.argv)
assert any('::Machines::test_the_nightlys_whole_code' in arg for arg in sys.argv)
report, = [s.split('=', 1)[1] for s in sys.argv if s.startswith('--junitxml=')]
skip = '<skipped/>' if os.environ['FAIL'] in ('skipped', 'corrupt reports') else ''
if os.environ['FAIL'] != 'missing reports':
    Path(report).write_text(f'<testsuite><testcase>{skip}</testcase></testsuite>')
sys.exit(os.environ['FAIL'] == 'provenance')
""")
        for name in ('same', 'surface_map', 'surface_harness'):
            self.write(f'tests/desktop/test_{name}.py', 'original')
        for name in ('changed', 'new'):
            self.write(f'tests/desktop/test_{name}.py', f"""
import os, shutil, sys
from pathlib import Path
assert os.environ['PUTGD_MAP_HARNESS'] == str(Path.cwd() / 'tmp/test-harness')
assert os.environ['CI'] == 'true'
sleep = Path(shutil.which('sleep'))
assert sleep == Path.cwd() / 'tmp/bin/sleep' and sleep.resolve().name == 'gnusleep'
assert str(Path.cwd() / 'tmp') not in os.environ['PATH'].split(os.pathsep)
print('call {name}', flush=True)
if '{name}' == 'changed':
    print(os.environ['DESKTOP_OUTPUT'])
sys.exit(os.environ['FAIL'] == '{name}')
""")

    def verify(self, expected, fail='', status=0, desktop_output=''):
        result = subprocess.run(['bash', VERIFY], cwd=self.root, text=True, capture_output=True,
                                env=dict(PATH=str(self.bin), TARGET='', TEST_NAME='', VERIFY='contracts',
                                         PUTGD_VERIFY_ROOT=str(self.system), PUTGD_MAP_HARNESS='stale',
                                         FAIL=fail, DESKTOP_OUTPUT=desktop_output))
        log = result.stdout + result.stderr
        self.assertEqual(result.returncode, status, log)
        self.assertEqual([line[5:] for line in result.stdout.splitlines() if line.startswith('call ')], expected, log)
        return log

    def calls(self, helper):
        return ['release', f'{helper} {self.pin}', f'lab --harness {self.pin}', f'surface --harness {self.pin}',
                f'provenance {self.pin}', 'changed', 'new', 'proton', 'evidence']

    def test_pre_pin_and_registry_only_stay_offline_and_attempt_all_groups(self):
        expected = ['release', 'lab', 'proton', 'evidence']
        self.assertNotIn('download', self.verify(expected))
        self.write(OLD, HELPER)
        self.assertNotIn('download', self.verify(expected, 'release', 1))

    def test_staged_groups_and_changed_tests(self):
        self.staged()
        log = self.verify(self.calls(OLD))
        self.assertIn('--proto =https --retry 3 --max-time 30 --retry-max-time 90', log)
        self.assertIn('https://dl.google.com/linux/linux_signing_key.pub', log)
        self.assertNotIn('.deb', log)
        self.assertIn('packages --no-install-recommends google-chrome-stable', log)
        self.assertIn('bounds 3 5 180 90', log)
        self.assertIn('URIs: https://dl.google.com/linux/chrome/deb/', log)
        self.assertIn(f'Signed-By: {self.system}/usr/share/keyrings/putgd-chrome.asc '
                      'EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796\n', log)
        self.assertFalse(any(p.is_file() for p in self.system.rglob('*')))
        self.assertIn('ffmpeg', log)
        self.assertIn('fonts-noto-core', log)

    def test_parts_of_a_suite_and_a_single_surface_report_are_accepted(self):
        self.staged()
        for output in ('parts', 'one report'):
            with self.subTest(output=output):
                self.verify(self.calls(OLD), output)
                shutil.rmtree(self.root / 'tmp')
                shutil.rmtree(self.root / 'build')

    def test_chrome_failures_remove_sources_and_never_fall_back_to_a_direct_install(self):
        self.staged()
        for failure in ('chrome', 'chrome-install'):
            with self.subTest(failure=failure):
                log = self.verify(self.calls(OLD), failure, 1)
                self.assertIn('Failed to install Chrome', log)
                self.assertEqual('packages --no-install-recommends google-chrome-stable' in log,
                                 failure == 'chrome-install')
                self.assertNotIn('.deb', log)
                self.assertFalse(any(p.is_file() for p in self.system.rglob('*')))
                shutil.rmtree(self.root / 'tmp')

    def test_relocated_pin_wins_and_its_failure_never_retries_the_old_helper(self):
        self.staged()
        self.write(NEW, HELPER)
        self.verify(self.calls(NEW))
        self.verify(['release', f'{NEW} {self.pin}', 'proton', 'evidence'], 'pin', 1)

    def test_missing_stage_or_helper_never_falls_back_to_local_lab(self):
        self.staged()
        (self.root / OLD).unlink()
        self.verify(['release', 'proton', 'evidence'], status=1)
        self.write(OLD, HELPER)
        (self.root / STAGE).unlink()
        self.verify(['release', 'proton', 'evidence'], status=1)

    def test_each_failure_is_visible_and_does_not_stop_later_groups(self):
        self.staged()
        for failure in ('release', 'lab', 'surface', 'provenance', 'changed', 'omitted',
                        'empty surface', 'skipped surface', 'skipped', 'OK (skipped=1)', '11 passed, 1 skipped in 0.20s'):
            with self.subTest(failure=failure):
                self.verify(self.calls(OLD), failure, 1)
                shutil.rmtree(self.root / 'tmp')

    def test_bad_reports_are_all_diagnosed_even_when_the_runners_exit_zero(self):
        self.staged()
        for failure, surface in (('missing reports', 'surface-tests.xml'), ('corrupt reports', 'surface-tests/test_b.xml')):
            with self.subTest(failure=failure):
                log = self.verify(self.calls(OLD), failure, 1)
                for name in ('lab-contracts.json', 'lab-contracts.log', surface, 'desktop-provenance.xml'):
                    self.assertIn('Invalid or missing ' + name, log)
                self.assertNotIn('Traceback', log)
                shutil.rmtree(self.root / 'tmp')

    def test_one_lost_surface_report_fails_beside_the_others(self):
        self.staged()
        log = self.verify(self.calls(OLD), 'lost surface', 1)
        self.assertIn('Invalid or missing surface-tests/test_b.xml', log)
        self.assertNotIn('Invalid or missing surface-tests/test_a.xml', log)

    def test_desktop_unittest_skip_on_stderr_fails_even_with_green_provenance(self):
        self.staged()
        self.write('tests/desktop/test_changed.py', """
import unittest

class Desktop(unittest.TestCase):
    @unittest.skip('fixture')
    def test_skipped(self):
        pass

print('call changed', flush=True)
unittest.main()
""")
        log = self.verify(self.calls(OLD), status=1)
        self.assertIn('OK (skipped=1)', log)
        self.assertIn('Skipped desktop contracts in tests/desktop/test_changed.py', log)
        self.assertNotIn('Skipped lab contracts', log)

    def test_pytest_skips_fail_independently_in_lab_and_desktop_copies(self):
        self.staged()
        for summary in ('11 passed, 1 skipped in 0.20s',
                        '11 passed, 1 subtests skipped in 0.20s',
                        '1 passed, 2 subtests passed, 1 skipped in 0.20s'):
            with self.subTest(lab=summary):
                log = self.verify(self.calls(OLD), summary, 1)
                self.assertIn('Skipped lab contracts: ' + summary, log)
                self.assertNotIn('Skipped desktop contracts', log)
                shutil.rmtree(self.root / 'tmp')
            with self.subTest(desktop=summary):
                log = self.verify(self.calls(OLD), status=1, desktop_output=summary)
                self.assertIn(summary, log)
                self.assertIn('Skipped desktop contracts in tests/desktop/test_changed.py', log)
                self.assertNotIn('Skipped lab contracts', log)
                shutil.rmtree(self.root / 'tmp')

    def test_passing_subtests_and_mentions_of_skips_are_not_skip_summaries(self):
        self.staged()
        output = '11 passed, 2 subtests passed in 0.20s\nfixture mentions 1 skipped test'
        log = self.verify(self.calls(OLD), output, desktop_output=output)
        self.assertIn(output, log)
