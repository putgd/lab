"""Local-only map checks. Run from a pinned test-harness checkout with the lab kubeconfig.

    python3 -B /path/to/lab/nightly/matrix.py v26.1225.11794-nightly --desktop mint --tier weekly --seed 123

Only the scheduled controller selects the latest release and publishes to the map.
"""
import argparse
import concurrent.futures
import contextlib
import datetime
from itertools import islice
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import traceback

STATE = Path('/results/matrix')
BATCH = 40
WORKERS = 6
MINUTES = 60
# Leave time for startup and teardown inside the CronJob deadlines.
BUDGET = {'nightly': 270, 'weekly': 570}
LOCK = 'e2e-matrix-controller'

# These checks change session state or reserve input. Each needs a fresh
# checks pod, outside the rotating pool. Enabling a tier requires a reviewed
# change here mapping it to (full harness commit, tuple of exact names).
# Never take this selection from a worker, a replay argument or the environment.
DEDICATED_SCHEDULE = {}
DEBIAN = ('debian', 'debian-kde-wayland', 'debian13')
MINT = ('mint', 'mint-cinnamon-x11', 'ubuntu24.04')
DEDICATED = {
    'monitors.display_changed': (DEBIAN, ('two-monitors',), 'event.display-changed'),
    'monitors.drag_across': (DEBIAN, ('two-monitors',), 'region.multi-display'),
    'monitors.tab_between': (DEBIAN, ('two-monitors',), 'region.key-tab'),
    'events.panel_theme_changed': (MINT, (), 'event.panel-theme-changed'),
    'editor.mouse_pan': (MINT, ('image',), 'editor.mouse-pan'),
    'editor.tool_line': (MINT, ('image',), 'editor.tool-line'),
}

# Hints only. The suite's reason, the auditor's assertion and the lab's log
# tail can all contain desktop text. Never return a match or an input field.
REASONS = (
    ('shell', ('graphics chip was reset',)),    # it goes before what the check itself had said
    ('guest.held-keys', ('physical held keys require input-agent scoped cleanup',)),
    ('cleanup', ('cleanup',)),
    ('build', ('not the published build', 'clean build was not verified')),
    ('receipt', ('without a receipt', 'receipt missing or invalid', 'no assertion receipt')),
    ('evidence', ('before its evidence was checked', 'no evidence')),
    ('shell', ('shell crashed',)),
    # Specific, reviewed signatures precede the broad window and control buckets.
    ('guest.file-dialog', ('a stand-in file dialog needs a disposable guest',)),
    ('geometry.witness', ('no compositor window witness',)),
    ('geometry.popup', ('compositor popup window for pid',)),
    ('geometry.unplaced', ('wayland window cannot be placed', 'owned live control has no desktop placement')),
    ('geometry.no-window', ('live window match is missing or ambiguous (0 matches)',)),
    ('geometry.ambiguous', ('live window match is missing or ambiguous (',)),
    ('geometry.wait', ('no unambiguous live geometry after waiting',)),
    ('input.obscured', ('is obscured by',)),
    ('input.unverified', ('could not be verified on screen',)),
    ('control.tray', ('desktop tray icon selector',)),
    ('control.clipped', ('owned live control is clipped',)),
    ('control.missing', ('owned live control is missing, hidden, disabled or ambiguous (0 matches)',)),
    ('control.ambiguous', ('owned live control is missing, hidden, disabled or ambiguous (',)),
    ('resident.start', ('isolated resident did not answer capabilities',)),
    ('input', ('obscured', 'no focused window', 'input target')),
    ('window', ('window', 'compositor witness')),
    ('control', ('accessibility', 'at-spi', 'control', 'selector')),
    ('dependency', ('not installed', 'there is no browser', 'command not found')),
    ('resource', ('too little', 'no space left', 'out of memory', 'host was busy')),
    ('timeout', ('deadline exceeded', 'timed out', 'timeout', 'exceeded its')),
    ('driver', ('driver error', 'the runner failed')),
    ('expectation', ('expected:',)),
)


def reason_code(reason):
    sample = reason[:512].lower() if isinstance(reason, str) else ''
    return next((code for code, markers in REASONS if any(m in sample for m in markers)), 'other')


def error_code(error):
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        return 'timeout'
    if isinstance(error, OSError):
        return 'io'
    if isinstance(error, subprocess.SubprocessError):
        return 'subprocess'
    # lab.Failed wraps startup and transfer failures in a single message.
    message = error.args[0] if error.args else None
    if isinstance(message, str):
        if message.startswith(('copying results from ', 'tar -xz ')):
            return 'transfer'
        if ' does not start: ' in message[:128]:
            return 'startup'
        if message.startswith('kubectl '):
            return 'kubectl'
        if message.startswith('helm '):
            return 'helm'
    return 'error'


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
        if not all(re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}', value) for value in (desktop, package)):
            raise ValueError('Invalid desktop or package key')
        rows.append((desktop, package, names))
    if not rows:
        raise ValueError('No matching desktop with a checks profile')
    # Give every desktop a turn before starting a second batch anywhere.
    return [(desktop, package, names[i:i+BATCH])
            for i in range(0, max(len(names) for _, _, names in rows), BATCH)
            for desktop, package, names in rows if i < len(names)]


def dedicated_batches(config, args, source, rows):
    if not args.scheduled or args.tier not in DEDICATED_SCHEDULE:
        return []

    import map_publish
    from tools.lab.surface_driver import run

    revision, names = DEDICATED_SCHEDULE[args.tier]
    if (args.tier not in BUDGET or args.desktop is not None or args.recipe
            or not re.fullmatch('[0-9a-f]{40}', revision)
            or revision != source.commit or revision != map_publish.reviewed()):
        raise ValueError('Expected the reviewed scheduled harness for dedicated checks')
    rotating = {name for _, _, batch in rows for name in batch}
    if (not names or len(set(names)) != len(names) or set(names) - DEDICATED.keys()
            or rotating.intersection(DEDICATED)):
        raise ValueError('Expected distinct dedicated checks outside the rotation')

    targets = {(desktop, package) for desktop, package, _ in rows}
    extra = []
    for name in names:
        (desktop, profile, package), needs, action = DEDICATED[name]
        if ((desktop, package) not in targets or config['desktops'][desktop]['checks'] != profile
                or config['packages'][package]['format'] != 'DEB'):
            raise ValueError('Unexpected desktop or package for dedicated checks')
        recipe, = run.discover(name)
        if (recipe.name != name or recipe.destinations != ('local',) or recipe.needs != needs
                or recipe.interactions != (action,) or recipe.checks):
            raise ValueError('Unexpected dedicated recipe declaration')
        extra.append((desktop, package, [name]))
    return extra


def sync(lab, version, rows):
    base = f"http://{lab.CONFIG['registry']}/v2/putgd/manifests/{version}-"
    formats = {'catalog'} | {package for _, package, _ in rows}
    missing = [fmt for fmt in sorted(formats) if not lab.has_image(base + fmt)]
    if missing:
        subprocess.run([lab.LAB / 'images/putgd.sh', version, *missing], check=True, timeout=900,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not all(lab.has_image(base + fmt) for fmt in missing):
            raise RuntimeError('Missing package after sync')


def audit(putgd, item, name, cells=None, work=None, delivery=None):
    folder = Path(item['folder'])
    if delivery is not None and (delivery.run is None or folder != delivery.run.parent):
        return 'audit.mismatch'
    receipts = list(islice(folder.glob(f'*/recipes/{name}'), 2))
    if len(receipts) != 1:
        return 'audit.multiple' if receipts else 'audit.missing'
    if delivery is not None and receipts[0] != delivery.run / 'recipes' / name:
        return 'audit.mismatch'
    verdict = putgd.verdict(receipts[0], name)
    if verdict['green'] is not True:
        return 'audit.' + reason_code(verdict.get('assertion'))
    if cells is not None and name.startswith('outcomes.'):
        # An unavailable frame index disqualifies the preview only.
        try:
            import matrix_samples
            matrix_samples.remember(work, cells, name, verdict)
        except Exception:
            pass
    return None


def check(lab, putgd, source, version, row, deadline, cells=None, delivery=None, logs=None):
    desktop, package, names = row
    result = dict(desktop=desktop, package=package, planned=len(names), passed=0, failed=[], unverified=names)
    minutes = min(MINUTES, int((deadline - time.monotonic()) / 60))
    if minutes < 5:
        return dict(result, batch_error='budget.exhausted')
    try:
        recipes = ','.join(names)
        options = {} if delivery is None else {'delivery': delivery}
        if logs is not None:
            options['logs'] = logs
        replies = lab.checks(source, desktop, version, recipes, package, '', minutes, **options)
    except Exception as error:
        return dict(result, batch_error='worker.' + error_code(error))

    # lab.checks appends one synthetic reply for the entire request if the
    # desktop ended early. As with duplicate or foreign IDs, trust no passes.
    if not isinstance(replies, list) or len(replies) > len(names) + 1:
        return dict(result, batch_error='reply.invalid')
    by_name = {}
    for item in replies:
        if not isinstance(item, dict):
            return dict(result, batch_error='reply.invalid')
        name = item.get('recipe')
        if len(names) > 1 and name == recipes and item.get('result') == 'couldnt-run':
            return dict(result, batch_error='couldnt-run.' + reason_code(item.get('reason')))
        if name not in names or name in by_name:
            return dict(result, batch_error='reply.invalid')
        by_name[name] = item

    passed, failed, unverified, diagnosis = 0, [], [], {}
    for name in names:
        item = by_name.get(name, {})
        status = item.get('result')
        if status == 'passed':
            try:
                code = audit(putgd, item, name, cells, lab.LOGS, delivery)
            except Exception as error:
                return dict(result, batch_error='audit.' + error_code(error))
            if code is None:
                passed += 1
                continue
        elif status == 'failed':
            code = 'failed.' + reason_code(item.get('reason'))
        elif status == 'couldnt-run':
            code = 'couldnt-run.' + reason_code(item.get('reason'))
        else:
            code = 'reply.invalid' if item else 'reply.missing'
        (failed if status == 'failed' else unverified).append(name)
        # Only repeat bounded IDs from the plan. The original lists stay complete.
        if len(diagnosis) < BATCH and len(name) <= 128:
            diagnosis[name] = code
    result.update(passed=passed, failed=failed, unverified=unverified)
    if delivery is not None:
        delivery.audited = set(names).difference(failed, unverified)
    if diagnosis:
        result['diagnosis'] = diagnosis
    omitted = len(failed) + len(unverified) - len(diagnosis)
    if omitted:
        result['diagnosis_omitted'] = omitted
    return result


def save(root, report, suffix=''):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / (report['tier'] + suffix + '.json')
    temporary = path.with_suffix('.tmp')
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        json.dump(report, stream, indent=1)
        stream.write('\n')
    temporary.replace(path)


def summarize(report, rows, results, deliveries):
    # Do not log or persist provisional passes before validating the deliveries.
    report['rows'] = results
    for (desktop, package, names), row, delivery in zip(rows, results, deliveries, strict=True):
        label = f'{desktop} ({package})'
        if delivery is not None:
            # A transport failure leaves the validated record in the queue.
            error = report.get('export_error')
            reason = delivery.rejection or (error if error != 'transport' else None)
            if reason:
                # Keep known failures and worker diagnostics. Revoke all other credit.
                row.update(delivery='not delivered', delivery_error=reason, passed=0,
                           unverified=[name for name in names if name not in row['failed']])
                if delivery.rejection == 'missing' and delivery.termination:
                    row['termination'] = delivery.termination
                print(f"{label}: not delivered ({reason})", flush=True)
                continue
            if error == 'transport':
                row['delivery'] = 'queued'
        # A check names the issue when it shows a fault that is already known. It still failed.
        expected = getattr(delivery, 'expected', {})     # no map delivery, or none that could be staged
        known = {name: expected[name]['issue'] for name in row['failed'] if 'issue' in expected.get(name, {})}
        if known:
            row['known'] = known
        print(f"{label}: {row['passed']}/{row['planned']} verified passes, "
              f"{len(row['failed'])} failed" + (f" ({len(known)} known)" if known else '')
              + f", {len(row['unverified'])} unverified", flush=True)


def finished(results):
    """Whether every desktop gave results and they were delivered. A check that failed is a result, and the report and the map have it."""
    return all('batch_error' not in row and row.get('delivery') != 'not delivered' and (row['passed'] or row['failed']) for row in results)


def run(lab, putgd, args, root, deadline):
    import suite_plan

    if args.scheduled:
        import map_publish
        try:
            map_publish.flush(root / 'pending-map')
        except map_publish.TransportError:
            # Stage this rotation even during an outage. Publication retries the backlog.
            print('Map transport unavailable, retrying after checks', flush=True)
    source = lab.Harness()
    version = args.tag[1:]
    rows = batches(lab.CONFIG, args, suite_plan.plan)
    rows.extend(dedicated_batches(lab.CONFIG, args, source, rows))
    report = dict(tag=args.tag, tier=args.tier, seed=args.seed, harness=source.commit, stage='sync')
    save(root, report)
    sync(lab, version, rows)
    report['stage'] = 'checks'
    save(root, report)
    with tempfile.TemporaryDirectory(prefix='matrix-') as tmp:
        work = Path(tmp) / 'checks'
        unpublished = Path(tmp) / 'unpublished'
        work.mkdir(mode=0o700)
        unpublished.mkdir(mode=0o700)
        previous, lab.LOGS = lab.LOGS, work
        try:
            # Keep the auditor's original receipt hashes in memory only, separate from the report.
            deliveries = [map_publish.dispatch(lab.CONFIG, *row, args.tag)
                          if args.scheduled and lab.CONFIG['desktops'][row[0]].get('publishChecks', True)
                          else None for row in rows]
            proofs = [{} if item is not None else None for item in deliveries]
            public = [item for item in deliveries if item is not None]
            # lab.say includes text from the worker on failure. Only print counts below.
            with open(os.devnull, 'w') as quiet, contextlib.redirect_stdout(quiet), contextlib.redirect_stderr(quiet), \
                    concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
                results = list(pool.map(lambda row, cells, delivery:
                                        check(lab, putgd, source, version, row, deadline - 600, cells, delivery,
                                              unpublished if args.scheduled and delivery is None else None),
                                        rows, proofs, deliveries))
            if public:
                report['stage'] = 'export'
                save(root, report)
                try:
                    verified = map_publish.publish(lab.LOGS, public, source)
                except Exception as error:
                    if isinstance(error, map_publish.ProvenanceError):
                        report['export_error'] = 'provenance'
                    elif isinstance(error, map_publish.TransportError):
                        report['export_error'] = 'transport'
                    else:
                        report['export_error'] = 'export'
                    summarize(report, rows, results, deliveries)
                    save(root, report)
                    save(root, report, '-last-failure')
                    raise
            summarize(report, rows, results, deliveries)
            if public and not any(item.rejection for item in public):
                # An optional gallery must never affect the map queue or its verdict.
                try:
                    import matrix_samples
                    matrix_samples.publish(lab.LOGS, args, source.commit, rows, results, proofs, verified)
                except Exception:
                    print('Matrix screenshots skipped', flush=True)
        finally:
            lab.LOGS = previous
            if args.scheduled:
                save(root, report)      # before the pictures, which must never cost a result
                try:
                    import failures
                    report['pictures'] = failures.keep(tmp, root / 'failures', args.tag, args.tier)
                except Exception:
                    report['pictures'] = 'Pictures of failed checks: none kept'
                print(report['pictures'], flush=True)
    passed = all(row['passed'] == row['planned'] for row in results)
    report['stage'] = 'passed' if passed else 'incomplete'
    save(root, report)
    if not passed:
        save(root, report, '-last-failure')
    return passed or args.scheduled and finished(results)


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
        print(f'{args.tag} {args.tier} seed {args.seed}', flush=True)
        if not run(lab, putgd, args, root, time.monotonic() + seconds):
            raise SystemExit(1)
    except Exception as error:
        if args.scheduled:      # the pod and its log are deleted after some hours. This text may name a machine, so only here.
            with contextlib.suppress(OSError):
                root.mkdir(mode=0o700, parents=True, exist_ok=True)
                (root / (args.tier + '-error.txt')).write_text(traceback.format_exc())
        raise SystemExit(f'Matrix stopped ({error_code(error)})') from None
    finally:
        try:
            cleanup()
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)


if __name__ == '__main__':
    from nightly import lab, newest, putgd
    main(lab, newest, putgd)
