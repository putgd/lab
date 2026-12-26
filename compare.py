#!/usr/bin/env python3
"""Keep private before and after pictures from one local recipe, without publishing anything.

Run from a clean test-harness checkout. The baseline is the local origin/nightly.
The second check snapshots --source when it starts, including nonignored new files.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True
from baseline import Baseline, encode

loader = SourceFileLoader('lab', str(Path(__file__).resolve().with_name('lab')))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)

FRAME = re.compile(r'([0-9]{2,6})-([a-zA-Z0-9_.-]{1,80})\.png')
NATIVE = {'DEB': 'deb', 'RPM': 'rpm'}
SIDES = ('before', 'after')


def options(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    desktops = {d: c for d, c in lab.CONFIG['desktops'].items()
                if c.get('checks') and lab.CONFIG['packages'].get(c['package'], {}).get('format') in NATIVE}
    p.add_argument('--source', required=True, type=Path)
    p.add_argument('--desktop', required=True, choices=desktops)
    p.add_argument('--recipe', required=True, help='one exact local recipe ID')
    p.add_argument('--node', choices=['lab66', 'lab71', 'lab74'], default='lab71',
                   help='worker for both desktops (default lab71)')
    p.add_argument('--frame', help='exact filename, e.g. 01-folder.png (default first shared action)')
    args = p.parse_args(argv)
    if args.recipe == 'auto' or not re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]*', args.recipe):
        p.error('choose one exact local recipe ID')
    if args.frame is not None and not FRAME.fullmatch(args.frame):
        p.error('expected a numbered frame filename, e.g. 01-folder.png')
    return args


def pinned(commit):
    if (lab.git('rev-parse', 'HEAD') != commit
            or lab.git('status', '--porcelain', '--untracked-files=all')):
        raise lab.Failed('Keep the test-harness checkout clean and at the same commit.')


@contextmanager
def check(harness, args, package, commit, directory, record):
    """The private branch of lab checks --source, with fresh job names and output per invocation."""
    directory.mkdir(mode=0o700)
    lab.RUN, lab.LOGS = secrets.token_hex(6), directory
    request = argparse.Namespace(source=args.source, commit=commit, pr=None, recipes=args.recipe,
                                 desktop=[args.desktop], package=package, node=args.node, minutes=60, red=False)
    baseline = None
    if commit is not None:
        baseline = Baseline(lab, directory.parent.parent / 'private-baselines', commit, harness.commit, record)
    try:
        with tempfile.TemporaryDirectory(prefix='putgd-lab-') as tmp, ThreadPoolExecutor(1) as pool:
            rows, = lab.private_checks(harness, request, Path(tmp), pool, baseline=baseline, timings=record)
            yield rows
            # Only retain a build once the installed package and driver evidence have passed inspection.
            if baseline is not None and record['result'] in ('passed', 'failed'):
                baseline.store()
    finally:
        lab.remove(*list(lab.jobs))


def read(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 16 * 1024**2:
        raise lab.Failed('Missing or unsafe receipt.')
    return json.loads(path.read_bytes())


def frames(harness, args, report, side, directory, rows):
    """Use only the folder returned by this check, including for a failed assertion."""
    row, = rows
    folder = Path(row['folder'])
    if folder.parent != directory or folder.resolve() != folder:
        raise lab.Failed('Unexpected check folder.')
    settings = read(folder / 'source.json')
    source = settings['privateSource']
    profile = lab.CONFIG['desktops'][args.desktop]['checks']
    if (settings['recipes'] != args.recipe or settings['profile'] != profile
            or source['package'] != report['package'] or source['harness'] != harness.commit
            or source['kind'] != ('commit' if side == 'before' else 'worktree')
            or (side == 'before' and source['commit'] != report['baseline'])):
        raise lab.Failed('Unexpected source or check settings.')
    record = report[side]
    record.update(source=source, settings=str((folder / 'source.json').relative_to(directory.parent)))
    run, = (folder / 'runs').iterdir()
    out = run / 'recipes' / args.recipe
    plan = read(run / 'run.json')
    done, = read(run / 'results.json')['results']
    record.update(plan=str((run / 'run.json').relative_to(directory.parent)),
                  results=str((run / 'results.json').relative_to(directory.parent)))
    # lab itself checks successful jobs. Require the same binding on failures too.
    lab.check_private_receipt(folder, settings, rows)
    native = NATIVE[lab.CONFIG['packages'][report['package']]['format']]
    if (done.get('evidence') != args.recipe or done.get('red') or done.get('older')
            or plan['package'] != native or plan['asset'] != f"{report['package']}-x86_64.{native}"):
        raise lab.Failed('Unexpected driver attempt.')
    pinned(harness.commit)
    receipt = read(out / 'receipt.json')
    terminal = read(out / 'terminal.json')
    read(out / 'coverage.json')
    # Use the pinned driver's terminal audit, including scan and receipt digests.
    try:
        lab.run(sys.executable, '-B', '-c',
                'import sys; from tools.lab.surface_driver.collect import require_terminal; require_terminal(sys.argv[1])',
                str(out), cwd=harness.root)
    except lab.Failed as error:
        raise lab.Failed('Driver terminal audit failed.') from error
    env = receipt['environment']
    observed = env['observed_build']
    if 'artifact' in record and (encode(observed) != encode(record['artifact']['build'])
                                 or source['tree'] != observed['gitTree']):
        raise lab.Failed('Installed build differs from the private baseline.')
    identity = dict(build=source['commit'], desktop=profile, package=plan['package'], host='container', destination='local')
    if (observed['gitCommit'] != source['commit'] or observed['dirty'] is not False or env.get('red_run')
            or any(item.get(k) != v for item in [env, *receipt['interactions']] for k, v in identity.items())):
        raise lab.Failed('Driver identity mismatch.')
    if not receipt['interactions']:
        raise lab.Failed('Empty driver receipt.')
    if done['result'] == 'passed' and (
            terminal['exit_code'] != 0 or env.get('blocked') or env.get('cleanup_errors')
            or any(entry.get('functional') != 'passed' for entry in receipt['interactions'])):
        raise lab.Failed('The driver did not confirm the reported pass.')
    masks = read(out / 'frame-masks.json')['frames']
    found = {}
    for entry in receipt['interactions']:
        if entry['recipe'] != args.recipe:
            raise lab.Failed('Wrong recipe in driver receipt.')
        for frame in entry.get('frames', []):
            name = Path(frame['path']).name
            match = FRAME.fullmatch(name)
            if not match or frame['path'] != f'frames/{args.recipe}/{name}':
                continue
            info = masks.get(frame['path'], {})
            if info.get('visible_pixels') is not True:
                continue
            path = out / frame['path']
            label = frame['label']
            if match[2] != (re.sub('[^a-zA-Z0-9_.-]', '_', label)[:80] or 'frame'):
                raise lab.Failed('Frame label mismatch.')
            value = (label, path, info['sha256'])
            if found.setdefault(name, value) != value:
                raise lab.Failed('Ambiguous frame.')
    record['receipt'] = str((out / 'receipt.json').relative_to(directory.parent))
    return found


class NoMatch(lab.Failed):
    pass


def pair(root, report, candidates, requested):
    before, after = candidates
    common = [name for name in before.keys() & after.keys() if before[name][0] == after[name][0]]
    if requested is None:
        actions = [name for name in common if before[name][0] not in ('before', 'after')]
        requested = min(actions, key=lambda name: (int(FRAME.fullmatch(name)[1]), name), default=None)
    if requested not in common:
        raise NoMatch('No matching audited action. Use --frame to choose an exact shared filename.')
    # Verify both byte copies before exposing either. Never change the original receipts.
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        for side, choices in zip(SIDES, candidates):
            _, path, digest = choices[requested]
            try:
                if path.resolve() != path or not path.is_file() or not 0 < path.stat().st_size <= 64 * 1024**2:
                    raise lab.Failed('Unsafe or missing frame.')
                checksum = hashlib.sha256()
                with path.open('rb') as source, (Path(tmp) / side).open('xb') as dest:
                    header = source.read(8)
                    if header != b'\x89PNG\r\n\x1a\n':
                        raise lab.Failed('Expected PNG evidence.')
                    checksum.update(header)
                    dest.write(header)
                    while chunk := source.read(65536):
                        checksum.update(chunk)
                        dest.write(chunk)
                if checksum.hexdigest() != digest:
                    raise lab.Failed('Frame hash mismatch.')
            except (OSError, lab.Failed):
                report[side]['result'] = 'error'
                raise
        for side, choices in zip(SIDES, candidates):
            _, path, digest = choices[requested]
            picture = root / (side + '.png')
            os.link(Path(tmp) / side, picture)
            report[side].update(picture=picture.name, original=str(path.relative_to(root)), sha256=digest)
    report['frame'] = requested


def compare(args, root):
    commit = lab.git('rev-parse', 'HEAD')
    pinned(commit)
    harness = lab.Harness()
    if harness.commit != commit:
        raise lab.Failed('Harness changed while creating the bundle.')
    base = lab.git('rev-parse', '--verify', 'refs/remotes/origin/nightly^{commit}', cwd=args.source)
    package = lab.CONFIG['desktops'][args.desktop]['package']
    report = dict(private=True, baseline=base, harness=harness.commit, desktop=args.desktop,
                  package=package, node=args.node, recipe=args.recipe, requested=args.frame)
    manifest = root / 'manifest.json'

    def save():
        pending = root / 'manifest.tmp'
        pending.write_text(json.dumps(report, indent=2) + '\n')
        pending.replace(manifest)

    # Reject a gated or unknown recipe before either job starts.
    lab.private_recipes(harness, lab.CONFIG['desktops'][args.desktop]['checks'], args.recipe,
                        dict(kind='commit', commit=base))
    print(f'Private comparison manifest at {manifest}', flush=True)
    candidates = []
    for side, commit in zip(SIDES, (base, None)):
        record = report[side] = dict(result='running')
        save()
        try:
            pinned(harness.commit)
            with check(harness, args, package, commit, root / side, record) as rows:
                if len(rows) != 1:
                    raise lab.Failed('Expected one check result.')
                record['reported'] = rows[0]['result']
                record['recipeSeconds'] = rows[0]['seconds']
                choices = frames(harness, args, report, side, root / side, rows)
                record['result'] = record['reported']
        except (lab.Failed, OSError, ValueError, LookupError, TypeError, AttributeError,
                RecursionError, tarfile.TarError) as error:
            record['result'] = 'error'
            if isinstance(error, lab.Failed):
                record['problem'] = str(error)
            elif 'reported' in record:
                record['problem'] = 'Missing or malformed evidence.'
            else:
                record['problem'] = f'Could not start or collect the check ({type(error).__name__}).'
            choices = {}
        candidates.append(choices)
        save()
        print(side, record['result'], record.get('problem', ''), flush=True)
    try:
        pair(root, report, candidates, args.frame)
        print(f"Matched {report['frame']} in {root}/before.png and {root}/after.png")
    except (lab.Failed, OSError) as error:
        if not isinstance(error, NoMatch):
            report['integrity_error'] = True
        report['problem'] = str(error)
        print(error, file=sys.stderr)
    save()
    if report.get('integrity_error') or any(report[side]['result'] == 'error' for side in SIDES):
        return 2
    if any(report[side]['result'] != 'passed' for side in SIDES):
        return 1
    return 0 if 'frame' in report else 2


def main():
    args = options(sys.argv[1:])
    os.umask(0o077)
    for stop in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(stop, lab.stopped)
    cache = lab.LOGS.parent
    cache.mkdir(parents=True, exist_ok=True)
    return compare(args, Path(tempfile.mkdtemp(prefix='compare-', dir=cache)).resolve())


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (lab.Failed, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
