"""Optional, separate record of synthetic crops from this scheduled matrix's public passes."""
import json
import os
from pathlib import Path
import re

import evidence
import screenshots
from screenshots import require
from tools.lab import nightly_desktops as putgd
from tools.lab.map_suite.api import recipe_version
from tools.lab.surface_driver.collect import require_terminal

# The matrix planner excludes outcomes.copy_text. New nightly scenes need separate review here.
FLOWS = ('edit_upload', 'recording_upload', 'window_recording', 'tray_menu')
RECIPES = {'outcomes.' + flow for flow in FLOWS}
BUDGET = 96 * 1024  # README and WebPs combined, before Git transport
MAP = (r'https://github\.com/putgd/put\.gd-evidence/blob/[0-9a-f]{40}/records/'
       r'([0-9]{4}-[0-9]{2}-[0-9]{2})-map-results-([0-9a-f]{10})/README\.md')


def regular(path):
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1)
    return path


def remember(work, cells, name, verdict):
    """Pin the frame index before export. The terminal proof itself covers only receipt and coverage."""
    if name not in RECIPES:
        return
    receipt = Path(verdict['receipt'])
    require(receipt.is_relative_to(work.resolve()))
    index = regular(receipt.with_name('frame-masks.json'))
    require(index.stat().st_size <= 1 << 20)
    cell = {k: verdict[k] for k in ('green', 'status', 'observedBuild', 'receipt', 'receiptSha256', 'terminal')}
    cells[name] = dict(cell, indexSha256=putgd.digest(index))


def eligible(work, desktop, package, flow, cell, tag, build, driver, public):
    """Join the original audited worker reply to the exact attempt admitted by the map exporter."""
    name = 'outcomes.' + flow
    profile = screenshots.PROFILES[desktop]['checks']
    require(cell['green'] is True and cell['observedBuild'] == build)
    receipt = regular(Path(cell['receipt']))
    batch, _, kind, recipe, filename = receipt.relative_to(work.resolve()).parts
    require(re.fullmatch(re.escape(f'{desktop}-{package}-') + '[a-f0-9]{4}', batch)
            and (kind, recipe, filename) == ('recipes', name, 'receipt.json'))
    out = receipt.parent
    run = out.parent.parent
    plan = json.loads(regular(run / 'run.json').read_bytes())
    require(plan['tag'] == tag and plan['commit'] == build and plan['desktop'] == profile
            and plan['host'] == plan['mode'] == 'container' and plan['red'] is False
            and not {'break', 'privateSource'} & plan.keys())
    done, = [r for r in json.loads(regular(run / 'results.json').read_bytes())['results'] if r['recipe'] == name]
    require(done['result'] == 'passed' and done['evidence'] == name and done['code'] == recipe_version(name)
            and not any(done.get(k) for k in ('older', 'red', 'breaks'))
            and done['source']['changed'] == [] and done['source']['commit'] == driver)
    expected = dict(recipe=name, at=done['at'], result='passed', desktop=profile, package=plan['package'],
                    placement='container', build=tag, commit=build, code=done['code'],
                    source=dict(done['source'], changed=False))
    require(any(not row.get('red') and expected.items() <= row.items() for row in public))

    # Verify the terminal proof still matches the one held since matrix.audit. The shared preview
    # rehashes the receipt and PNG, checks the frame index and rejects unknown pixel layouts.
    require(re.fullmatch('[0-9a-f]{64}', cell['indexSha256']))
    for file in ('terminal.json', 'coverage.json', 'frame-masks.json'):
        regular(out / file)
    require(require_terminal(out) == cell['terminal'])
    proof = json.loads(receipt.read_bytes())
    env = proof['environment']
    require(not any(env.get(k) for k in ('red_run', 'unresolved_live_cleanup', 'cleanup_errors', 'interrupted')))
    identity = dict(desktop=profile, host='container', placement='native', package=plan['package'],
                    build=build, destination='local')
    require(identity.items() <= env.items())
    for row in proof['interactions']:
        require(identity.items() <= row.items() and row['recipe'] == name and row['functional'] == 'passed')
        for frame in row['frames']:
            label = frame['label']
            if label in screenshots.SCENES[flow]:
                require(re.fullmatch(r'frames/' + re.escape(name) + r'/[0-9]{2}-' + re.escape(label) + r'\.png',
                                     frame['path']) and not frame.get('window') and not frame.get('reference'))
                regular(out / frame['path'])


def publish(work, args, driver, rows, results, proofs, verified):
    if (args.scheduled is not True or args.tier not in ('nightly', 'weekly') or args.desktop or args.recipe
            or os.getenv('E2E_TIER') != args.tier or os.getenv('NIGHTLY') != '/results/matrix'
            or any(os.getenv(k) != 'no' for k in ('NIGHTLY_LIVE', 'NIGHTLY_PUBLISH'))
            or not verified or not any(proofs)):
        return
    url, found = verified
    match = re.fullmatch(MAP, url)
    require(match and putgd.TAG.fullmatch(args.tag) and re.fullmatch(evidence.SHA, driver))
    public = [row for group in found.values() for row in group]
    build, = {row['commit'] for row in public}
    require(re.fullmatch(evidence.SHA, build) and all(row['build'] == args.tag for row in public))
    desktops = {}
    for (desktop, package, names), result, cells in zip(rows, results, proofs, strict=True):
        if not cells or 'batch_error' in result:
            continue
        for flow in FLOWS:
            name = 'outcomes.' + flow
            if name not in names or name not in cells or name in result['failed'] or name in result['unverified']:
                continue
            try:
                eligible(work, desktop, package, flow, cells[name], args.tag, build, driver, public)
            except (OSError, ValueError, RuntimeError, LookupError, TypeError, AttributeError):
                continue
            desktops.setdefault(desktop, {})[flow] = cells[name]

    # The same rotation selects the same mix even if the worker completion order changes.
    clean = dict(release=f'{args.tag}/{args.tier}/{args.seed}', build=build,
                 desktops=[dict(desktop=d, cells=desktops[d]) for d in sorted(desktops)])
    shots = screenshots.sample(work, clean)
    while shots:
        gallery, images = screenshots.gallery(clean, shots, putgd.LABELS)
        text = (f'# Matrix screenshots for {args.tag}\n\nBuild {build}\n\nHarness {driver}\n\n'
                f'[Automated {args.tier} results]({url})\n' + gallery)
        if len(text.encode()) + sum(map(len, images.values())) <= BUDGET:
            path = f'records/{match[1]}-matrix-screenshots-{match[2]}/README.md'
            print(evidence.add(path, text, images), flush=True)
            return
        shots.pop()
    print('No eligible matrix screenshots', flush=True)
