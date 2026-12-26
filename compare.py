#!/usr/bin/env python3
"""Keep private before and after pictures from one local recipe, without publishing anything.

Run from a clean test-harness checkout. The baseline is the local origin/nightly.
The second check snapshots --source when it starts, including nonignored new files.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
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
THEME = 'dark'


def options(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    desktops = {d: c for d, c in lab.CONFIG['desktops'].items()
                if c.get('checks') and lab.CONFIG['packages'].get(c['package'], {}).get('format') in NATIVE}
    p.add_argument('--source', required=True, type=Path)
    p.add_argument('--desktop', required=True, choices=desktops)
    p.add_argument('--recipe', required=True, help='one exact local recipe ID')
    p.add_argument('--node', choices=['lab66', 'lab71', 'lab74'], default='lab71',
                   help='worker for both desktops (default lab71)')
    p.add_argument('--frame', help='exact shared filename, e.g. 01-folder.png (default last picture of a failed '
                                   'interaction and its counterpart, otherwise first shared action)')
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
            rows, = lab.private_checks(harness, request, Path(tmp), pool, baseline=baseline, timings=record,
                                       comparison_theme=THEME)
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


@dataclass(frozen=True)
class Picture:
    path: Path
    digest: str
    moment: tuple  # label, window and catalog reference
    appearance: dict | None


@dataclass
class Run:
    pictures: dict
    interactions: dict
    steps: list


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
    comparison = env.get('comparison', {})
    if source.get('comparisonTheme') != THEME or comparison.get('theme') != THEME:
        raise lab.Failed('Missing or incorrect comparison theme. Use a harness with comparison support.')
    record['theme'] = comparison['theme']
    appearances = {}
    for observed_frame in comparison['frames']:
        path = observed_frame['path']
        if path in appearances:
            raise lab.Failed('Ambiguous frame theme.')
        appearances[path] = observed_frame
    masks = read(out / 'frame-masks.json')['frames']
    found, interactions = {}, {}
    for entry in receipt['interactions']:
        if entry['recipe'] != args.recipe:
            raise lab.Failed('Wrong recipe in driver receipt.')
        interaction = entry.get('interaction')
        if interaction in interactions:
            raise lab.Failed('Ambiguous interaction.')
        names = []
        for frame in entry.get('frames', []):
            # An unavailable last frame must not silently select an earlier picture.
            names.append(None)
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
            moment = (label, frame.get('window'), frame.get('reference'))
            proof = appearances.get(frame['path'])
            if proof and proof['sha256'] != info['sha256']:
                raise lab.Failed('Frame hash differs from the theme receipt.')
            appearance = dict(theme=proof['theme'], source=proof['source']) if proof else None
            value = Picture(path, info['sha256'], moment, appearance)
            if found.setdefault(name, value) != value:
                raise lab.Failed('Ambiguous frame.')
            names[-1] = name
        interactions[interaction] = (entry['functional'], names)
    steps = comparison['steps']
    if not isinstance(steps, list):
        raise lab.Failed('Invalid comparison steps.')
    for step in steps:
        if not re.fullmatch('[a-f0-9]{64}', step['step']) or step['result'] not in ('shown', 'missed'):
            raise lab.Failed('Invalid comparison step.')
        if step['path'] is not None and step['path'] != f"frames/{args.recipe}/{Path(step['path']).name}":
            raise lab.Failed('Unexpected step picture path.')
    record['receipt'] = str((out / 'receipt.json').relative_to(directory.parent))
    return Run(found, interactions, steps)


class NoMatch(lab.Failed):
    pass


def failure_pair(failed, passed):
    # If the passing recipe continued, its final picture belongs to a later
    # assertion. Use the frame the driver recorded for this assertion instead.
    earlier = captured = None
    if failed.steps and failed.steps[-1]['result'] == 'missed':
        matches = [s for s in passed.steps if s['result'] == 'shown' and s['step'] == failed.steps[-1]['step']]
        if len(matches) != 1:
            raise NoMatch('No unique passing observation for the failed step. Choose an exact --frame.')
        if failed.steps[-1]['path'] and matches[0]['path']:
            captured = Path(failed.steps[-1]['path']).name
            earlier = Path(matches[0]['path']).name
        elif matches[0] != passed.steps[-1]:
            if not matches[0]['path']:
                raise NoMatch('No picture for the corresponding step. Choose an exact --frame.')
            earlier = Path(matches[0]['path']).name
    elif failed.steps or passed.steps:
        raise NoMatch('No audited assertion identifies the failure. Choose an exact --frame.')

    # The driver may repeat the same frames under several interaction IDs.
    pairs = set()
    for key, (result, names) in failed.interactions.items():
        if result != 'failed':
            continue
        _, other = passed.interactions.get(key, (None, []))
        if not failed.steps and names != other:
            raise NoMatch('The frame sequences differ. Choose an exact --frame.')
        a = names[-1] if names else None
        b = other[-1] if other else None
        if captured:
            a = captured if captured in names else None
        if earlier:
            b = earlier if earlier in other else None
        if not a or not b:
            raise NoMatch('No matching audited picture for the failed interaction. Choose an exact --frame.')
        left, right = failed.pictures[a].moment, passed.pictures[b].moment
        if not captured and (left[0] != 'after' or any(
                s['path'] and Path(s['path']).name == a for s in failed.steps[:-1])):
            raise NoMatch('The failure has no final picture. Choose an exact --frame.')
        if left[1:] != right[1:] or (not earlier and left[0] != right[0]):
            raise NoMatch('The pictures show different steps or windows. Choose an exact --frame.')
        pairs.add((a, b))
    if len(pairs) != 1:
        raise NoMatch('No unique picture pair for the failed interaction. Choose an exact --frame.')
    return pairs.pop()


def frame_steps(run, name):
    # An explicit filename can identify different observations in two builds.
    # The final screenshot can follow a missed assertion with no picture.
    direct = [s['step'] for s in run.steps if s['path'] and Path(s['path']).name == name]
    if direct or not run.steps:
        return direct
    if any(names and names[-1] == name for _, names in run.interactions.values()):
        return [run.steps[-1]['step']]
    return []


def select(report, candidates, requested):
    before, after = candidates
    if requested is None:
        results = tuple(report[side]['result'] for side in SIDES)
        if results == ('failed', 'passed'):
            return failure_pair(before, after)
        if results == ('passed', 'failed'):
            failed, passed = failure_pair(after, before)
            return passed, failed
        if 'failed' in results and results.count('failed') == 1:
            raise NoMatch('No completed counterpart for the failed check.')
    common = [name for name in before.pictures.keys() & after.pictures.keys()
              if before.pictures[name].moment == after.pictures[name].moment]
    if requested is None:
        actions = [name for name in common if before.pictures[name].moment[0] not in ('before', 'after')]
        requested = min(actions, key=lambda name: (int(FRAME.fullmatch(name)[1]), name), default=None)
    if requested not in common:
        raise NoMatch('No matching audited action. Use --frame to choose an exact shared filename.')
    if frame_steps(before, requested) != frame_steps(after, requested):
        raise NoMatch('The selected frames have different audited assertions.')
    return requested, requested


def pair(root, report, candidates, requested):
    names = select(report, candidates, requested)
    pictures = [run.pictures[name] for run, name in zip(candidates, names)]
    # Verify both byte copies before exposing either. Never change the original receipts.
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        for side, frame in zip(SIDES, pictures):
            path, digest = frame.path, frame.digest
            try:
                if frame.appearance not in (dict(theme=THEME, source='ui.viewState'), dict(theme=THEME, source='settings')):
                    raise lab.Failed(f'Cannot verify the {THEME} theme for {side} {path.name}.')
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
        if pictures[0].appearance != pictures[1].appearance:
            raise lab.Failed('Only one picture has a running UI to confirm the theme.')
        for side, frame in zip(SIDES, pictures):
            path, digest = frame.path, frame.digest
            picture = root / (side + '.png')
            os.link(Path(tmp) / side, picture)
            report[side].update(picture=picture.name, original=str(path.relative_to(root)), sha256=digest,
                                frame=path.name, appearance=frame.appearance)
    report['frame'] = names[0] if names[0] == names[1] else dict(zip(SIDES, names))


def compare(args, root):
    commit = lab.git('rev-parse', 'HEAD')
    pinned(commit)
    harness = lab.Harness()
    if harness.commit != commit:
        raise lab.Failed('Harness changed while creating the bundle.')
    base = lab.git('rev-parse', '--verify', 'refs/remotes/origin/nightly^{commit}', cwd=args.source)
    package = lab.CONFIG['desktops'][args.desktop]['package']
    report = dict(private=True, baseline=base, harness=harness.commit, desktop=args.desktop,
                  package=package, node=args.node, recipe=args.recipe, requested=args.frame, theme=THEME)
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
            choices = Run({}, {}, [])
        candidates.append(choices)
        save()
        print(side, record['result'], record.get('problem', ''), flush=True)
    try:
        if any(report[side]['result'] == 'error' for side in SIDES):
            raise NoMatch('Cannot pair pictures because a check ended in error.')
        pair(root, report, candidates, args.frame)
        print(f"Matched {report['before']['frame']} and {report['after']['frame']} in {root}/before.png and {root}/after.png")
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
