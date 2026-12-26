"""Local-only map checks. Run from a pinned test-harness checkout with the lab kubeconfig.

    python3 -B /path/to/lab/nightly/matrix.py v26.1225.11794-nightly --desktop mint --tier weekly --seed 123

Only the scheduled controller selects the latest release and publishes to the map.
"""
import argparse
import concurrent.futures
import contextlib
import datetime
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

STATE = Path('/results/matrix')
BATCH = 40
WORKERS = 6
MINUTES = 60
# Leave time for startup and teardown inside the CronJob deadlines.
BUDGET = {'nightly': 270, 'weekly': 570}
LOCK = 'e2e-matrix-controller'


def rotation(now, tier):
    # Consecutive decimal seeds walk the planner's entire pool, even on repeated releases.
    days = now.date().toordinal()
    return str(days // 7 if tier == 'weekly' else days)


def options(argv, newest, putgd, now):
    if any(os.getenv(name) == 'yes' for name in ('NIGHTLY_LIVE', 'NIGHTLY_PUBLISH')):
        raise ValueError('The map controller cannot run live checks or publish the nightly report')
    tier = os.getenv('E2E_TIER')
    if tier is not None:
        if argv or tier not in BUDGET or os.getenv('NIGHTLY') != str(STATE):
            raise ValueError('Invalid scheduled matrix invocation')
        tag = 'v' + newest()
        if not putgd.TAG.fullmatch(tag):
            raise ValueError('Expected a published nightly')
        return argparse.Namespace(tag=tag, tier=tier, seed=rotation(now, tier), desktop=None, recipe=[], scheduled=True)

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('tag', help='published vYY.MDD.N[-nightly] tag')
    parser.add_argument('--desktop', required=True, help='one desktop key from lab.json')
    parser.add_argument('--tier', choices=(*BUDGET, 'pr', 'commit', 'stable'))
    parser.add_argument('--seed', help='rotation seed from the original run')
    parser.add_argument('--recipe', action='append', default=[], help='exact planned recipe, repeat to select several')
    args = parser.parse_args(argv)
    stable = putgd.STABLE_TAG.fullmatch(args.tag)
    if not stable and not putgd.TAG.fullmatch(args.tag):
        parser.error('expected a nightly or stable release tag')
    args.tier = args.tier or ('stable' if stable else 'nightly')
    args.seed = args.seed or rotation(now, args.tier)
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', args.seed):
        parser.error('expected a short seed made of letters, digits, dot, underscore or dash')
    args.scheduled = False
    return args


def batches(config, args, plan):
    packages = dict(config['nightly'])
    rows = []
    for desktop, spec in config['desktops'].items():
        if not spec.get('checks') or (args.desktop is not None and desktop != args.desktop):
            continue
        # In particular, the container suite consumes the AppImage on NixOS.
        package = spec.get('checksPackage') or packages.get(desktop, spec['package'])
        names = plan(spec['checks'], args.tier, args.seed)
        if (not names or len(set(names)) != len(names)
                or any(not re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', name)
                       or ('live' in re.split('[._]', name) and name != 'selectors.region_mode_live') for name in names)):
            raise ValueError('Expected distinct, exact local recipes')
        if args.recipe:
            if not set(args.recipe) <= set(names):
                raise ValueError('Recipe outside the selected plan')
            names = [name for name in names if name in args.recipe]
        rows.append((desktop, package, names))
    if not rows:
        raise ValueError('No matching desktop with a checks profile')
    # Give every desktop a turn before starting a second batch anywhere.
    return [(desktop, package, names[i:i+BATCH])
            for i in range(0, max(len(names) for _, _, names in rows), BATCH)
            for desktop, package, names in rows if i < len(names)]


def sync(lab, version, rows):
    base = f"http://{lab.CONFIG['registry']}/v2/putgd/manifests/{version}-"
    formats = {'catalog'} | {package for _, package, _ in rows}
    missing = [fmt for fmt in sorted(formats) if not lab.has_image(base + fmt)]
    if missing:
        subprocess.run([lab.LAB / 'images/putgd.sh', version, *missing], check=True, timeout=900,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not all(lab.has_image(base + fmt) for fmt in missing):
            raise RuntimeError('Missing package after sync')


def check(lab, putgd, source, version, row, deadline):
    desktop, package, names = row
    result = dict(desktop=desktop, package=package, planned=len(names), passed=0, failed=[], unverified=names)
    minutes = min(MINUTES, int((deadline - time.monotonic()) / 60))
    if minutes < 5:
        return result
    try:
        replies = lab.checks(source, desktop, version, ','.join(names), package, '', minutes)
        by_name = {item['recipe']: item for item in replies}
        if len(by_name) != len(replies) or not by_name.keys() <= set(names):
            return result
        unverified = []
        for name in names:
            item = by_name.get(name, {})
            if item.get('result') == 'failed':
                result['failed'].append(name)
            elif item.get('result') == 'passed':
                receipts = list(Path(item['folder']).glob(f'*/recipes/{name}'))
                if len(receipts) == 1 and putgd.verdict(receipts[0], name)['green']:
                    result['passed'] += 1
                else:
                    unverified.append(name)
            else:
                unverified.append(name)
        result['unverified'] = unverified
    except Exception:
        # Worker and audit exceptions may contain raw output. Keep the other desks running.
        result.update(passed=0, failed=[], unverified=names)
    return result


def save(root, report, suffix=''):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / (report['tier'] + suffix + '.json')
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(report, indent=1) + '\n')
    temporary.replace(path)


def run(lab, putgd, args, root, deadline):
    import suite_plan

    if args.scheduled:
        import map_publish
        map_publish.flush(root / 'pending-map')
    source = lab.Harness()
    version = args.tag[1:]
    rows = batches(lab.CONFIG, args, suite_plan.plan)
    report = dict(tag=args.tag, tier=args.tier, seed=args.seed, harness=source.commit, stage='sync')
    save(root, report)
    sync(lab, version, rows)
    report['stage'] = 'checks'
    save(root, report)
    with tempfile.TemporaryDirectory(prefix='matrix-') as tmp:
        previous, lab.LOGS = lab.LOGS, Path(tmp)
        try:
            # lab.say includes text from the worker on failure. Only print counts below.
            with open(os.devnull, 'w') as quiet, contextlib.redirect_stdout(quiet), \
                    concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
                results = list(pool.map(lambda row: check(lab, putgd, source, version, row, deadline - 600), rows))
            report['rows'] = results
            report['stage'] = 'export' if args.scheduled else 'trial'
            save(root, report)
            for row in results:
                print(f"{row['desktop']} ({row['package']}): {row['passed']}/{row['planned']} verified passes, "
                      f"{len(row['failed'])} failed, {len(row['unverified'])} unverified", flush=True)
            if args.scheduled:
                import map_publish
                try:
                    map_publish.publish(lab.LOGS)
                except Exception:
                    save(root, report, '-last-failure')
                    raise
        finally:
            lab.LOGS = previous
    passed = all(row['passed'] == row['planned'] for row in results)
    report['stage'] = 'passed' if passed else 'incomplete'
    save(root, report)
    if not passed:
        save(root, report, '-last-failure')
    return passed


def main(lab, newest, putgd, argv=None):
    now = datetime.datetime.now(datetime.timezone.utc)
    args = options(sys.argv[1:] if argv is None else argv, newest, putgd, now)
    # The existing nightly starts at 12:30 UTC, with up to one hour of delay and four hours of work.
    start = now.replace(hour=12, minute=15, second=0, microsecond=0)
    if start <= now < start.replace(hour=17, minute=45):
        raise SystemExit('Reserved for the nightly controller')
    if now >= start:
        start += datetime.timedelta(days=1)
    budget = BUDGET[args.tier] if args.scheduled else 90
    seconds = min(budget * 60, int((start - now).total_seconds()))
    if seconds < 900:
        raise SystemExit('Too close to the nightly window')
    root = STATE if args.scheduled else lab.LOGS
    # Forbid only serializes one CronJob. This also excludes weekly and manual copies
    # on other hosts. Check for a dead controller before retiring a stale lock.
    try:
        lab.run(*lab.KUBECTL, 'create', 'configmap', LOCK, '--from-literal=owner=' + lab.RUN, timeout=30)
    except Exception:
        raise SystemExit('Could not acquire the matrix controller lock') from None

    handlers = {}

    def cleanup():
        signal.alarm(0)
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, signal.SIG_IGN)
        lab.remove(*list(lab.jobs))
        try:
            lab.run(*lab.KUBECTL, 'delete', 'configmap', LOCK, '--wait=false', timeout=15)
        except Exception:
            raise SystemExit('Could not release the matrix controller lock') from None

    def stop(*_):
        # A desktop can still be waiting in lab.pod, before its own timer starts.
        try:
            cleanup()
        finally:
            os._exit(130)

    try:
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM):
            handlers[sig] = signal.signal(sig, stop)
        signal.alarm(seconds)
        print(f'{args.tag} {args.tier} seed {args.seed}, private summary in {root}', flush=True)
        if not run(lab, putgd, args, root, time.monotonic() + seconds):
            raise SystemExit(1)
    except Exception as error:
        raise SystemExit(f'Matrix stopped ({type(error).__name__})') from None
    finally:
        try:
            cleanup()
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)


if __name__ == '__main__':
    from nightly import lab, newest, putgd
    main(lab, newest, putgd)
