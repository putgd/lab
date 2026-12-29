#!/usr/bin/env python3
"""Keep private before and after pictures from one local recipe, without publishing anything.

Run from a clean test-harness checkout. By default the baseline is the local origin/nightly.
Normally the second check snapshots --source when it starts, including nonignored new files.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import signal
from subprocess import Popen, STDOUT, TimeoutExpired
import sys
import tarfile
import tempfile
import time

sys.dont_write_bytecode = True
from baseline import Baseline, SCOPE, encode, git_build, recipe as build_recipe, unique

loader = SourceFileLoader('compare_lab', str(Path(__file__).resolve().with_name('lab')))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
sys.modules[lab.__name__] = lab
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
    p.add_argument('--inventory-only', action='store_true',
                   help='render private candidate controls and text only. Requires --trusted-compiler. '
                        'Checks requesting reference pictures will stop.')
    p.add_argument('--compress', action='store_true',
                   help='use fast gzip for private package and catalog transfers')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--cold', action='store_true', help='rebuild both snapshots without either cache')
    mode.add_argument('--published-nightly', metavar='VERSION',
                      help='use the nearest local first-parent nightly tag, e.g. 26.1225.11794-nightly')
    p.add_argument('--package-sha256', help='independently verified digest of this exact published native asset')
    p.add_argument('--trusted-compiler', action='store_true',
                   help='trust the development branch and its build steps for pod-local ccache')
    p.add_argument('--compiler-seed', help='SHA-256 printed by prepare_seed.py for trusted Ubuntu 26.04 builds')
    p.add_argument('--overlap-build', action='store_true',
                   help='authorize sending and building the current trusted branch before the published desktop '
                        'is audited. Only the candidate desktop waits for that audit. Requires --node lab71.')
    p.add_argument('--edit', action='store_true',
                   help='wait for explicit rebuild authorization to compare a second edit in the same compiler pod')
    p.add_argument('--desktop', required=True, choices=desktops)
    p.add_argument('--recipe', required=True, help='one exact local recipe ID')
    p.add_argument('--node', choices=['lab66', 'lab71', 'lab74'],
                   help='worker for both desktops (default lab71)')
    p.add_argument('--frame', help='exact shared filename, e.g. 01-folder.png (default last picture of a failed '
                                   'interaction and its counterpart, otherwise first shared action)')
    args = p.parse_args(argv)
    if args.inventory_only and not args.trusted_compiler:
        p.error('--inventory-only requires --trusted-compiler')
    if args.overlap_build and not (args.trusted_compiler and args.compiler_seed and args.published_nightly
                                   and args.node == 'lab71'):
        p.error('--overlap-build requires --trusted-compiler --compiler-seed --published-nightly --node lab71')
    args.node = args.node or 'lab71'
    if (args.published_nightly is None) != (args.package_sha256 is None) or (
            args.published_nightly is not None and (
                not re.fullmatch(r'[2-9][0-9][.][1-9][0-9]{2,3}[.][1-9][0-9]*-nightly', args.published_nightly)
                or not re.fullmatch('[0-9a-f]{64}', args.package_sha256))):
        p.error('supply a nightly version and its verified native --package-sha256 together')
    if args.cold and args.trusted_compiler or args.edit and not args.trusted_compiler:
        p.error('--edit requires --trusted-compiler, which is incompatible with --cold')
    if args.compiler_seed is not None and (not args.trusted_compiler
            or lab.CONFIG['desktops'][args.desktop]['package'] != 'ubuntu26.04'
            or not re.fullmatch('[0-9a-f]{64}', args.compiler_seed)):
        p.error('--compiler-seed needs --trusted-compiler, Ubuntu 26.04 and a verified SHA-256')
    if args.recipe == 'auto' or not re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]*', args.recipe):
        p.error('choose one exact local recipe ID')
    if args.frame is not None and not FRAME.fullmatch(args.frame):
        p.error('expected a numbered frame filename, e.g. 01-folder.png')
    return args


def pinned(commit):
    if (lab.git('rev-parse', 'HEAD') != commit
            or lab.git('status', '--porcelain', '--untracked-files=all')):
        raise lab.Failed('Keep the test-harness checkout clean and at the same commit.')


def history(args):
    return partial(lab.git, cwd=args.source, env=dict(os.environ, GIT_NO_REPLACE_OBJECTS='1', GIT_NO_LAZY_FETCH='1'))


def revisions(args):
    git = history(args)
    tip = git('rev-parse', '--verify', 'refs/remotes/origin/nightly^{commit}')
    if not args.published_nightly:
        return tip, tip, 0
    tag = 'v' + args.published_nightly
    nearest = git('describe', '--tags', '--first-parent', '--abbrev=0', '--match', 'v[0-9]*-nightly', tip)
    if nearest != tag:
        raise lab.Failed(f'Expected the nearest local first-parent nightly tag {nearest}, got {tag}.')
    base = git('rev-parse', '--verify', f'refs/tags/{tag}^{{commit}}')
    git('merge-base', '--is-ancestor', base, tip)
    distance = int(git('rev-list', '--first-parent', '--count', base + '..' + tip))
    if git('rev-parse', '--verify', f'{tip}~{distance}') != base:
        raise lab.Failed('Published tag is not on the first-parent history.')
    return tip, base, distance


def branch_distance(args, report):
    """Compare the published tag with the fork of the tested head, even if HEAD has since moved."""
    git = history(args)
    head, tip = report['after']['snapshot']['head'], report['nightlyTip']
    tag = report['publishedTag']
    report.update(branchBase=None, branchBaseFirstParentBehind=None)

    def unavailable(reason):
        report['branchBaseProblem'] = reason
        lab.say('before', f'{tag}, distance to branch base unavailable ({reason})')

    try:
        shallow = Path(git('rev-parse', '--path-format=absolute', '--git-path', 'shallow'))
        if shallow.exists():
            roots = git('rev-list', '--max-parents=0', head, tip).splitlines()
            if set(roots).intersection(shallow.read_text().splitlines()):
                return unavailable('incomplete history')
        bases = git('merge-base', '--all', head, tip).splitlines()
        if len(bases) != 1:
            return unavailable('multiple merge bases')
        fork, = bases
        offset = int(git('rev-list', '--first-parent', '--count', fork + '..' + tip))
        on_chain = git('rev-parse', '--verify', f'{tip}~{offset}') == fork
    except (lab.Failed, OSError):
        return unavailable('cannot establish common history')
    report['branchBase'] = fork
    if not on_chain:
        return unavailable(f'{fork} is outside the first-parent history of origin/nightly')
    gap = report['firstParentBehind'] - offset
    if gap < 0:
        report['branchBaseFirstParentAhead'] = -gap
        direction = 'ahead of'
    else:
        report['branchBaseFirstParentBehind'] = gap
        direction = 'behind'
    unit = 'commit' if abs(gap) == 1 else 'commits'
    lab.say('before', f'{tag}, {abs(gap)} first-parent {unit} {direction} branch base {fork}')


def published_inputs(args, report, work):
    source = lab.Source(work, args.source, report['baseline'])
    if source.base != report['nightlyTip'] or source.commit != report['baseline']:
        raise lab.Failed('Nightly moved while preparing the comparison.')
    package = report['package']
    fmt = lab.CONFIG['packages'][package]['format']
    count = int(lab.git('rev-list', '--count', source.commit, cwd=source.root, env=source.env))
    dev = git_build(lab, source, count)
    if args.published_nightly != dev['baseVersion'] + '-nightly':
        raise lab.Failed('Nightly version differs from the Git UTC date and commit count.')
    build = dict(dev, version=args.published_nightly, packageVersion=dev['baseVersion'] + '~nightly')
    pin = dict(build=build, package=package, format=fmt, catalogBuild=dev, catalogScope=SCOPE,
               file=f'putgd-{args.published_nightly}-{package}-x86_64.{fmt.lower()}',
               packageSha256=args.package_sha256)
    identity = dict(source.identity, comparisonTheme=THEME)
    return identity, pin


def published_check(harness, args, report, work, record, *, session):
    identity, pin = published_inputs(args, report, work)
    record.update(cache='published-nightly', artifact=pin, packageSeconds=0,
                  origin=dict(tag='v' + args.published_nightly, commit=identity['commit']))
    return lab.checks(harness, args.desktop, None, args.recipe, report['package'], args.node, 60, False,
                      identity=identity, comparison=pin, session=session)


class SessionExpired(BaseException):
    """Interrupt even helpers that recover from ordinary build or evidence errors."""


class ComparisonJobs(lab.SessionJobs):
    def __init__(self):
        super().__init__()
        self.expired = False

    def expire(self, *_):
        self.expired = True
        self.require_active()

    def require_active(self):
        if self.expired:
            raise SessionExpired('Comparison compiler session expired.')

    def start(self, name, chart, values):
        # A secondary I/O error on unwind could turn an interrupted cache
        # lookup into a miss. Never launch the fallback build in that case.
        self.require_active()
        super().start(name, chart, values)


class Compiler:
    """A private pair can reuse only the cache seeded by its own trusted branch."""
    def __init__(self):
        self.jobs = ComparisonJobs()
        self.name = 'session-' + secrets.token_hex(12)
        self.pod = None
        self.selection = None
        self.authorized = None

    def authorize_edit(self, args):
        # The next baseline desktop can take minutes. Bind the edit at the
        # prompt so later, unreviewed work cannot enter the second build.
        with tempfile.TemporaryDirectory(prefix='putgd-lab-') as tmp:
            self.authorized = lab.Source(Path(tmp), args.source).identity

    def prepare(self, harness, args, report, work, record):
        package = report['package']
        source = lab.Source(work, args.source)
        if source.base != report['nightlyTip'] or source.commit == report['baseline']:
            raise lab.Failed('Expected a development snapshot distinct from the unchanged baseline.')
        lab.private_recipes(harness, lab.CONFIG['desktops'][args.desktop]['checks'], args.recipe,
                            source.identity, **inventory_mode(args))
        selection = lab.trusted_selection(source, package)
        image = selection[-1]
        stage = 'build' if self.pod else 'seed'
        record.update(compiler=dict(job=self.name, stage=stage, cache='pod-local', image=image,
                                    log=f'{stage}-{package}.log'), snapshot=source.identity)
        seed = getattr(args, 'compiler_seed', None)
        if seed:
            record['compiler']['seedSha256'] = seed
        lab.say(stage, f'{len(source.private_input[1])} bytes of private source')
        if stage == 'seed':
            self.selection = selection
            self.jobs.start(self.name, 'build', dict(lab.CONFIG['packages'][package], package=package, image=image,
                                                    private=True, compilerSession=True, sourceKind='worktree',
                                                    **({'compilerSeed': seed} if seed else {})))
        elif self.selection != selection or self.authorized != source.identity:
            raise lab.Failed('The authorized edit, branch, baseline or build image changed.')
        self.pod = lab.session_container(self.name, stage, self.pod,
                                         **({'seeded': True} if seed and stage == 'seed' else {}))
        record['compiler']['podUid'] = self.pod[1]
        self.jobs.require_active()
        return source, stage, image

    def check(self, harness, args, report, work, record):
        started = time.monotonic()
        package = report['package']
        source, stage, image = self.prepare(harness, args, report, work, record)
        archive = lab.session_build(source, package, image, stage, self.pod[0], work, record=record,
                                    compress=args.compress, **inventory_mode(args))
        record['packageSeconds'] = round(time.monotonic() - started, 3)
        if stage == 'build' or not args.edit:
            self.jobs.remove(self.name)
        pinned(harness.commit)
        return lab.checks(harness, args.desktop, None, args.recipe, package, args.node, 15, False,
                          identity=dict(source.identity, comparisonTheme=THEME), archive=archive, session=self.jobs,
                          compress=args.compress, **inventory_delivery(args, record))


def inventory_mode(args):
    return {'inventory_only': True} if getattr(args, 'inventory_only', False) else {}


def inventory_delivery(args, record):
    return {'inventory': record['artifact']} if inventory_mode(args) else {}


class Overlap:
    """Only kubectl runs concurrently. All session state and validation stay in the parent."""
    def __init__(self, compiler, report):
        self.compiler = compiler
        self.jobs = compiler.jobs
        self.process = None
        self.record = report['overlapBuild'] = dict(status='preparing')

    def recheck(self, harness, args, report):
        with tempfile.TemporaryDirectory(prefix='putgd-lab-') as tmp:
            current = lab.Source(Path(tmp), args.source)
            if (current.identity != self.record['snapshot']
                    or lab.trusted_selection(current, report['package']) != self.compiler.selection):
                raise lab.Failed('The overlapping snapshot, branch, baseline or build image changed.')
        pinned(harness.commit)
        if revisions(args) != (report['nightlyTip'], report['baseline'], report['firstParentBehind']):
            raise lab.Failed('The selected nightly changed.')
        self.jobs.require_active()

    def start(self, harness, args, report, root, save):
        self.started = time.monotonic()
        logs = root / 'compiler'
        logs.mkdir(mode=0o700)
        lab.RUN, lab.LOGS = secrets.token_hex(6), logs
        with tempfile.TemporaryDirectory(prefix='putgd-lab-') as tmp:
            work = Path(tmp)
            # Still reject inconsistent local version metadata before touching the compiler.
            published_inputs(args, report, work)
            branch = history(args)('symbolic-ref', 'HEAD')
            source, self.stage, image = self.compiler.prepare(harness, args, report, work, self.record)
            if self.compiler.selection[1] != branch:
                raise lab.Failed('The trusted branch changed while preparing the snapshot.')
            self.inputs = build_recipe(lab, source, report['package'], image)
            command = lab.session_command(source, self.stage, self.compiler.pod[0], **inventory_mode(args))
            info = self.record['compiler']
            log = logs / info['log']
            info['log'] = str(log.relative_to(root))
            # A regular, anonymous input file needs no writer thread or pipe draining.
            with tempfile.TemporaryFile(dir=work) as pack, log.open('xb') as output:
                pack.write(source.private_input[1])
                pack.seek(0)
                self.recheck(harness, args, report)
                lab.session_container(self.compiler.name, self.stage, self.compiler.pod)
                self.jobs.require_active()
                self.record['status'] = 'launching'
                save()
                lab.say(self.stage, f'building {source.commit} before published audit, log {log}')
                # Keep the handle reachable even if a stop arrives during spawn.
                with lab.defer_session_stop():
                    self.process = Popen(command, stdin=pack, stdout=output, stderr=STDOUT,
                                         start_new_session=True)
                    self.record['status'] = 'submitted'
        save()

    def check(self, harness, args, report, work, record):
        if report['before']['result'] not in ('passed', 'failed'):
            raise lab.Failed('Published baseline unverified.')
        record.update(snapshot=self.record['snapshot'], compiler=self.record['compiler'])
        self.jobs.require_active()
        code = self.process.wait()
        self.record['execExitCode'] = code
        if code:
            raise lab.Failed(f"Compiler session failed during {self.stage}. See {record['compiler']['log']}.")
        self.jobs.require_active()
        pod = self.compiler.pod
        lab.session_container(self.compiler.name, self.stage, pod)
        archive = lab.session_collect(self.inputs, self.stage, pod[0], work, self.started, record,
                                      compress=args.compress, **inventory_mode(args))
        # Includes time waiting for the published audit and archive collection.
        record['packageSeconds'] = self.record['secondsToValidatedArchive'] = round(time.monotonic() - self.started, 3)
        self.record['status'] = 'validated'
        if self.stage == 'build' or not args.edit:
            self.jobs.remove(self.compiler.name)
        self.recheck(harness, args, report)
        return lab.checks(harness, args.desktop, None, args.recipe, report['package'], args.node, 15, False,
                          identity=dict(record['snapshot'], comparisonTheme=THEME), archive=archive, session=self.jobs,
                          compress=args.compress, **inventory_delivery(args, record))

    def close(self):
        if self.record['status'] != 'validated':
            self.record['status'] = 'discarded' if self.process is not None else 'error'
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            try:
                self.record['execExitCode'] = self.process.wait(timeout=5)
            except TimeoutExpired as error:
                raise lab.Failed('Could not reap the compiler upload process.') from error


@contextmanager
def check(harness, args, report, commit, directory, record, compiler, baselines):
    """The private branch of lab checks --source, with fresh job names and output per invocation."""
    directory.mkdir(mode=0o700)
    lab.RUN, lab.LOGS = secrets.token_hex(6), directory
    package = report['package']
    request = argparse.Namespace(source=args.source, commit=commit, pr=None, recipes=args.recipe,
                                 desktop=[args.desktop], package=package, node=args.node, minutes=60, red=False)
    session = compiler.jobs if compiler is not None else None
    baseline = None
    try:
        with tempfile.TemporaryDirectory(prefix='putgd-lab-') as tmp, ThreadPoolExecutor(1) as pool:
            if commit is not None and args.published_nightly:
                yield published_check(harness, args, report, Path(tmp), record, session=session)
                return
            if commit is None and compiler is not None:
                yield compiler.check(harness, args, report, Path(tmp), record)
                return
            if commit is not None:
                baseline = Baseline(lab, baselines, commit, harness.commit, record, cold=args.cold)
            rows, = lab.private_checks(harness, request, Path(tmp), pool, baseline=baseline, timings=record,
                                       comparison_theme=THEME, session=session, compress=args.compress)
            yield rows
            # Only retain a build once the installed package and driver evidence have passed inspection.
            if baseline is not None and record['result'] in ('passed', 'failed'):
                baseline.store()
    finally:
        lab.remove(*list(lab.jobs))


def read(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 16 * 1024**2:
        raise lab.Failed('Missing or unsafe receipt.')
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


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
    if 'compiler' in record or record.get('cache') == 'published-nightly':
        artifact = record['artifact']
        if (plan.get('sha256') != artifact['packageSha256'] or plan.get('mode') != 'container'
                or plan.get('host') != 'container' or source['tree'] != artifact['build']['gitTree']):
            raise lab.Failed('Comparison package or host mismatch.')
    if side == 'after' or record.get('cache') == 'published-nightly':
        if side == 'after':
            expected = record['snapshot']
        else:
            expected = dict(kind='commit', head=report['baseline'], commit=report['baseline'],
                            tree=artifact['build']['gitTree'], dirty=False)
            proof = plan['publishedProof']
            if (encode(settings['publishedNightly']) != encode(artifact)
                    or encode(plan['publishedNightly']) != encode(artifact)
                    or encode(proof['catalogBuild']) not in (encode(artifact['catalogBuild']), encode(artifact['build']))
                    or any(not re.fullmatch('[a-f0-9]{64}', proof[k])
                           for k in ('catalogManifestSha256', 'releaseBuildsSha256', 'sumsSha256'))):
                raise lab.Failed('Unverified published inputs.')
            record['publishedProof'] = proof
        if encode(source) != encode(dict(expected, comparisonTheme=THEME, harness=harness.commit, package=report['package'])):
            raise lab.Failed('Comparison snapshot mismatch.')
    native = NATIVE[lab.CONFIG['packages'][report['package']]['format']]
    if (done.get('evidence') != args.recipe or done.get('red') or done.get('older')
            or plan['package'] != native or plan['asset'] != f"{report['package']}-x86_64.{native}"):
        raise lab.Failed('Unexpected driver attempt.')
    pinned(harness.commit)
    receipt = read(out / 'receipt.json')
    terminal = read(out / 'terminal.json')
    if side == 'after' and inventory_mode(args):
        import inventory_proof
        inventory_proof.verify(lab, harness, settings, record['artifact'], plan, done, receipt, terminal)
    elif 'inventory' in settings or any('inventorySha256' in r for r in (plan, done, receipt['environment'], terminal)):
        raise lab.Failed('Unexpected inventory in a full comparison.')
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


def compare(args, root, compiler=None, *, baselines=None):
    started = time.monotonic()
    if args.trusted_compiler != (compiler is not None):
        raise lab.Failed('Expected the requested compiler mode.')
    if baselines is None:
        baselines = root.parent / 'private-baselines'
    commit = lab.git('rev-parse', 'HEAD')
    pinned(commit)
    harness = lab.Harness()
    if harness.commit != commit:
        raise lab.Failed('Harness changed while creating the bundle.')
    tip, base, distance = revisions(args)
    package = lab.CONFIG['desktops'][args.desktop]['package']
    report = dict(private=True, baseline=base, harness=harness.commit, desktop=args.desktop,
                  package=package, node=args.node, recipe=args.recipe, requested=args.frame, theme=THEME)
    report.update(nightlyTip=tip, firstParentBehind=distance, desktopImage=lab.CONFIG['desktops'][args.desktop]['image'],
                  cold=args.cold, trustedCompiler=args.trusted_compiler)
    if args.published_nightly:
        report['publishedTag'] = 'v' + args.published_nightly
        lab.say('baseline', f"{report['publishedTag']} {base}, {distance} first-parent commits behind origin/nightly {tip}")
    if inventory_mode(args):
        report['candidateCatalog'] = 'private-inventory-v1'
    if args.compress:
        report['privateTransfer'] = 'gzip-1'
    manifest = root / 'manifest.json'

    def save():
        pending = root / 'manifest.tmp'
        pending.write_text(json.dumps(report, indent=2) + '\n')
        pending.replace(manifest)

    # Reject a gated or unknown recipe before either job starts.
    lab.private_recipes(harness, lab.CONFIG['desktops'][args.desktop]['checks'], args.recipe,
                        dict(kind='commit', commit=base), **inventory_mode(args))
    print(f'Private comparison manifest at {manifest}', flush=True)
    if not args.overlap_build:
        return run_sides(harness, args, report, root, compiler, baselines, save)

    overlap = Overlap(compiler, report)
    try:
        save()
        try:
            overlap.start(harness, args, report, root, save)
        except (lab.Failed, OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
            report['problem'] = str(error) if isinstance(error, lab.Failed) else 'Could not prepare overlapping build.'
            print(report['problem'], file=sys.stderr)
            return 2
        return run_sides(harness, args, report, root, overlap, baselines, save)
    finally:
        with lab.defer_session_stop():
            try:
                overlap.close()
            finally:
                if sys.exc_info()[0] is not None:
                    report['problem'] = 'Comparison interrupted or cleanup failed.'
                    for side in SIDES:
                        if report.get(side, {}).get('result') == 'running':
                            report[side]['result'] = 'error'
                report['wallSeconds'] = round(time.monotonic() - started, 3)
                save()


def run_sides(harness, args, report, root, compiler, baselines, save):
    tip, base, distance = report['nightlyTip'], report['baseline'], report['firstParentBehind']
    candidates = []
    for side, commit in zip(SIDES, (base, None)):
        record = report[side] = dict(result='running')
        # Overlapping side intervals must not be summed. wallSeconds measures the pair.
        started = compiler.started if args.overlap_build and side == 'after' else time.monotonic()
        save()
        try:
            pinned(harness.commit)
            if args.published_nightly and revisions(args) != (tip, base, distance):
                raise lab.Failed('The selected nightly changed.')
            with check(harness, args, report, commit, root / side, record, compiler, baselines) as rows:
                if len(rows) != 1:
                    raise lab.Failed('Expected one check result.')
                record['reported'] = rows[0]['result']
                record['recipeSeconds'] = rows[0]['seconds']
                choices = frames(harness, args, report, side, root / side, rows)
                if args.overlap_build and record['reported'] not in ('passed', 'failed'):
                    raise lab.Failed('No completed desktop attempt.')
                if args.published_nightly and revisions(args) != (tip, base, distance):
                    raise lab.Failed('The selected nightly changed.')
                record['result'] = record['reported']
        except SessionExpired as error:
            record.update(result='error', problem=str(error))
            save()
            raise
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
        # A failed build or transfer can still have a known local snapshot.
        # Never infer the fork from an unverified desktop response.
        if args.published_nightly and side == 'after' and 'snapshot' in record:
            branch_distance(args, report)
        if compiler is not None:
            compiler.jobs.require_active()
        record['elapsedSeconds'] = round(time.monotonic() - started, 3)
        candidates.append(choices)
        save()
        print(side, record['result'], record.get('problem', ''), flush=True)
        if side == 'before' and record['result'] == 'error' and (args.published_nightly or compiler is not None):
            # Return to the session owner for cleanup before another build can
            # compete with a baseline pod still waiting for collection.
            report['problem'] = ('Published baseline unverified. No candidate desktop started.' if args.overlap_build
                                 else 'Published baseline unverified. No branch build started.' if args.published_nightly
                                 else 'Private baseline unverified. No branch build started.')
            save()
            return 2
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
        signal.signal(stop, lab.stop_session if args.trusted_compiler else lab.stopped)
    cache = lab.LOGS.parent
    cache.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='compare-', dir=cache)).resolve()
    baselines = cache / 'private-baselines'
    if not args.trusted_compiler:
        return compare(args, root, baselines=baselines)

    compiler = Compiler()
    previous = signal.signal(signal.SIGALRM, compiler.jobs.expire)
    try:
        signal.alarm(6300 if args.compiler_seed else 4500)
        result = compare(args, root, compiler, baselines=baselines)
        if not args.edit or result == 2:
            return result
        first = read(root / 'manifest.json')
        if any(first[side]['result'] not in ('passed', 'failed') for side in SIDES):
            return result
        lab.say('session', 'Review edits and new files. Type rebuild within ten minutes to send the next snapshot, '
                           'or stop to finish.')
        if lab.session_decision() == 'stop':
            return result
        compiler.authorize_edit(args)
        pinned(first['harness'])
        if revisions(args)[:2] != (first['nightlyTip'], first['baseline']):
            raise lab.Failed('Comparison baseline changed between snapshots.')
        second = root / 'edit'
        second.mkdir(mode=0o700)
        return max(result, compare(args, second, compiler, baselines=baselines))
    finally:
        with lab.defer_session_stop():
            signal.alarm(0)
            unwinding = sys.exc_info()[0] is not None
            try:
                compiler.jobs.remove()
            except (lab.Failed, OSError) as error:
                if not unwinding:
                    raise
                print(error, file=sys.stderr)
            finally:
                signal.signal(signal.SIGALRM, previous)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (SessionExpired, lab.Failed, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
