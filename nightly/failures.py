"""Keep the pictures, logs and result in the folder of every check that didn't pass, privately and for a few days.

They may show anything that was on a test desktop, so they never leave the results volume.
Nothing here may change a result or hold up a run: a process of its own does all of it, with a time limit.
What the driver itself printed lies beside a check's folder, in NAME.log. The harness doesn't search that for logins, so it isn't kept.
"""
import contextlib
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys

DAYS = 7
MOST = 3 * 10**9            # all folders together
FREE = 20 * 2**30           # left on the machine, or nothing is copied
SECONDS = 60                # for one desktop
TOGETHER = 240              # for all of them, the run has ten minutes left after its last check
NAME = re.compile(r'[0-9]{8}-[0-9]{6}-[a-z]+-v[0-9.]+(-nightly)?')


class TimeIsUp(Exception):
    """Not an OSError, or the handler around a read would take it for a damaged file and go on without a limit."""


def wanted(run):
    """(file, its place below the check's folder) of each check in the folder RUN that failed or couldn't run."""
    for row in json.loads((run / 'results.json').read_text())['results']:
        name = row['recipe']
        if row['result'] == 'passed' or not re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', name):
            continue
        folder = run / 'recipes' / name
        try:
            scan = json.loads((folder / 'receipt.json').read_text())['secret_scan']
        except (OSError, ValueError, KeyError):
            continue
        # The harness looks through these files for logins. Without its word none is kept.
        if scan.get('passed') is not True or scan.get('quarantine') or scan.get('findings'):
            continue
        for file in sorted(folder.rglob('*')):
            if (file.suffix in ('.png', '.log') or file == folder / 'receipt.json') and file.is_file() and not file.is_symlink():
                yield file, Path(name) / file.relative_to(folder)


def copy(files, target):
    for file, place in files:
        (target / place).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(file, target / place, follow_symlinks=False)


@contextlib.contextmanager
def limited(seconds):
    """Whatever happens inside ends after that time, also a read or write that is slow."""
    def over(*_):
        raise TimeIsUp
    before = signal.signal(signal.SIGALRM, over)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def size(folder):
    return sum(f.lstat().st_size for f in folder.rglob('*') if f.is_file() and not f.is_symlink())


class Store:
    """The folders made here, and only those: their names are in kept.json, and nothing else is ever deleted."""

    def __init__(self, root):
        self.root = Path(root)
        if self.root.is_symlink():
            raise OSError('the folder for pictures is a link')
        self.index = self.root / 'kept.json'
        names = json.loads(self.index.read_text()) if self.index.exists() else []
        self.names = [name for name in names if NAME.fullmatch(name)]

    def save(self):
        fresh = self.index.with_suffix('.tmp')
        fresh.write_text(json.dumps(self.names) + '\n')
        fresh.replace(self.index)

    def drop(self, name):
        folder = self.root / name
        if folder.is_symlink():
            raise OSError('a kept folder was replaced by a link')
        if folder.exists():
            shutil.rmtree(folder)       # deletes links, never what they point to
        self.names.remove(name)
        self.save()

    def add(self, name):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.names.append(name)         # before the folder exists, so that a run that is stopped leaves nothing unknown
        self.save()
        (self.root / name).mkdir(mode=0o700)
        return self.root / name


def fill(work, root, tag, tier, now):
    """Copy what didn't pass below WORK. Says in one line how it went."""
    store = Store(root)
    oldest = f'{now - datetime.timedelta(days=DAYS):%Y%m%d-%H%M%S}'
    for name in sorted(store.names):
        if name[:15] < oldest:
            store.drop(name)
    name = f'{now:%Y%m%d-%H%M%S}-{tier}-{tag}'
    if not NAME.fullmatch(name):
        raise ValueError('unexpected version')
    folder, late = None, 0
    sizes = {other: size(store.root / other) for other in store.names}
    sizes[name] = 0
    for desktop in sorted({results.parent.parent for results in Path(work).rglob('results.json')}):
        try:
            with limited(SECONDS):
                files = [found for results in sorted(desktop.glob('*/results.json')) for found in wanted(results.parent)]
                need = sum(file.stat().st_size for file, _ in files)
                if not files:
                    continue
                while sum(sizes.values()) + need > MOST and len(sizes) > 1:
                    first = min(sizes)
                    store.drop(first)
                    del sizes[first]
                if sum(sizes.values()) + need > MOST:
                    return 'Pictures of failed checks: stopped, there are too many'
                if shutil.disk_usage(store.root.parent).free - need < FREE:
                    return 'Pictures of failed checks: stopped, too little space is free'
                folder = folder or store.add(name)
                sizes[name] += need         # also if the copy ends early: rather too much than too little
                copy(files, folder / desktop.name)
        except (TimeIsUp, OSError, ValueError, KeyError, TypeError):      # too slow, or one damaged reply: it costs only its own pictures
            late += 1
    return f'Pictures of failed checks: kept {sizes[name] / 1e6:.0f} MB' + (f', {late} desktops incomplete' if late else '')


def keep(work, root, tag, tier):
    """In a process of its own, which ends with its time: the run goes on, whatever this one hangs on."""
    try:
        done = subprocess.run([sys.executable, '-B', __file__, str(work), str(root), tag, tier], timeout=TOGETHER,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except subprocess.TimeoutExpired:
        return 'Pictures of failed checks: stopped, it took too long'
    return done.stdout.strip() if done.returncode == 0 else 'Pictures of failed checks: none kept'


if __name__ == '__main__':
    os.umask(0o077)
    print(fill(*sys.argv[1:], datetime.datetime.now(datetime.timezone.utc)))
