"""Repeat a fixed set of displayless integration checks in a disposable pod."""
from contextlib import ExitStack, suppress
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

ROOT = Path('/stress')
REVISION = 'edc6e9cc27e7b51043f36d7095159d9619727e91'
TREE = 'cfd5690e297460b4ffda4d649df4bf3e106a3439'
# CTest's integration label also admits live services and future additions.
# Keep the replay separate from the current binary and from its Xvfb registration.
TESTS = {
    'capture_early_exit': 'test_capture_early_exit',
    'capture_process_headless': 'test_capture_process',
    'capture_control_integration': 'test_capture_control',
    'session_client_integration': 'test_session_client',
    'ui_control_integration': 'test_ui_control',
    'local_ipc_contract': 'test_local_ipc',
    'config_reload_integration': 'test_config_reload',
    'page_history_integration': 'test_page_history',
    'storage_contract_integration': 'test_storage_contract',
}
ROUNDS = 10
# Keep both loops at CTest's inherited priority inside the one-CPU limit.
LOAD = """
import time
end = time.monotonic() + 1290
while time.monotonic() < end:
    pass
"""


def ready():
    manifest = json.loads((ROOT / 'build-info.json').read_text())
    binaries = (*TESTS.values(), 'test_capture_helper_fixture')
    return (manifest.get('gitCommit') == REVISION and manifest.get('gitTree') == TREE
            and manifest.get('sourceProvenance') == 'supplied'
            and (ROOT / 'share/putgd/strings/en.cat').stat().st_size > 0
            and all((ROOT / name).is_file() and os.access(ROOT / name, os.X_OK) for name in binaries))


def failures(report, code):
    results = {}
    for case in ElementTree.parse(report).iter('testcase'):
        name = case.get('name')
        status = case.get('status')
        if (name in results or status not in ('run', 'fail')
                or case.find('skipped') is not None or case.find('error') is not None):
            raise ValueError
        results[name] = status == 'fail' or case.find('failure') is not None
    failed = [name for name, bad in results.items() if bad]
    if results.keys() != TESTS.keys() or code != (8 if failed else 0):
        raise ValueError
    return failed


def attempt(folder):
    # Never discover CTests, load a build tree or accept a selector from the caller.
    registrations = ''.join(f'add_test({name} "/stress/{binary}")\n' for name, binary in TESTS.items())
    folder.joinpath('CTestTestfile.cmake').write_text(
        registrations
        + f'set_tests_properties({" ".join(TESTS)} PROPERTIES SKIP_REGULAR_EXPRESSION "SKIP +:")\n'
        + 'set_tests_properties(capture_process_headless capture_early_exit PROPERTIES '
          'ENVIRONMENT "QT_IMAGEIO_MAXALLOC=1")\n')
    report = folder / 'results.xml'
    # Leave 60 seconds for the other tests and JUnit even if the last test hangs.
    command = ['ctest', '--no-tests=error', '--parallel', '2', '--timeout', '60', '--output-junit', str(report)]
    env = dict(PATH='/usr/bin:/bin', HOME=str(folder), TMPDIR=str(folder),
               XDG_STATE_HOME=str(folder), PUTGD_TEST_TIME_SCALE='3')
    with subprocess.Popen(command, cwd=folder, env=env, start_new_session=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as ctest:
        try:
            code = ctest.wait(timeout=120)
        except subprocess.TimeoutExpired:
            # Kill the group before Popen reaps its leader and the round directory goes away.
            with suppress(ProcessLookupError):
                os.killpg(ctest.pid, signal.SIGKILL)
            raise
    return failures(report, code)


def ticks(process):
    # Linux utime and stime. Both loops must make progress during every round.
    fields = Path(f'/proc/{process.pid}/stat').read_text().rsplit(')', 1)[1].split()
    if process.poll() is not None:
        raise ValueError
    return int(fields[11]) + int(fields[12])


def run(folder, workers):
    if len(workers) != 2:
        raise ValueError
    counts = dict.fromkeys(TESTS, 0)
    for index in range(1, ROUNDS + 1):
        with tempfile.TemporaryDirectory(dir=folder, prefix='r.') as work:
            before = [ticks(worker) for worker in workers]
            failed = attempt(Path(work))
            if any(ticks(worker) <= start for worker, start in zip(workers, before)):
                raise ValueError
        for name in failed:
            counts[name] += 1
        print(json.dumps(dict(iteration=index, failures=counts)), flush=True)
    return int(any(counts.values()))


def main(args):
    if args != ['--run', REVISION]:
        return 2
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if not ready():
        return 2
    print(json.dumps(dict(revision=args[1], rounds=ROUNDS, loops=2, tests=len(TESTS))), flush=True)
    with ExitStack() as stack:
        folder = Path(tempfile.mkdtemp(dir='/tmp', prefix='p.'))
        workers = []
        for _ in range(2):
            worker = stack.enter_context(subprocess.Popen(
                [sys.executable, '-IB', '-c', LOAD], env={}, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            stack.callback(worker.kill)
            workers.append(worker)
        return run(folder, workers)


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception:
        # No paths, exception text, Qt output or JUnit in pod logs.
        print('Stress check incomplete', file=sys.stderr)
        sys.exit(2)
