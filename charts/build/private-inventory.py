#!/usr/bin/env python3
"""Produce a fresh widget inventory for a trusted private comparison."""
from concurrent.futures import ThreadPoolExecutor
import datetime
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path('/work/src')
BINARY = ROOT / 'build/release/putgd-ui-catalog'
OUTPUT = Path('/work/catalog')
TREE_HASH = 'find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum'


def build_info():
    commit = os.environ['COMMIT']
    stamp = subprocess.check_output(['git', 'show', '-s', '--format=%ct', 'HEAD'])
    day = datetime.datetime.fromtimestamp(int(stamp), datetime.timezone.utc)
    count = int(os.environ['COMMIT_COUNT'])
    base = f'{day.year - 2000}.{day.month * 100 + day.day}.{count}'
    suffix = 'dev+g' + commit[:12]
    return dict(schemaVersion=1, gitCommit=commit, gitTree=os.environ['SOURCE_TREE'],
                sourceProvenance='git', dirty=False, commitCount=count, baseVersion=base,
                version=base + '-' + suffix, packageVersion=base + '~' + suffix)


def check_sidecars(inv, folder, stem, capture):
    inv.check_controls(folder, stem, capture)
    controls = inv.read(folder / (stem + '.controls.json'))
    inv.require(controls.keys() == {'width', 'height', 'class', 'controls', 'keys'})
    inv.require(all(key.keys() == {'keys', 'enabled', 'context', 'name', 'text'}
                    for key in controls['keys']))
    if stem in inv.MENUS:
        inv.require(not controls['keys'] and all(c['kind'] == 'menu-item' for c in controls['controls']))
        return
    # The app checks paths, visibility, and class. Check the actual values
    # too, including hidden strings, combo items and tab labels.
    doc = inv.read(folder / (stem + '.text.json'))
    inv.require(doc.keys() == {'class', 'widgets'})
    for widget in doc['widgets']:
        for key in widget.keys() - {'path', 'class', 'visible'}:
            value = widget[key]
            if key == 'items':
                inv.require(isinstance(value, list) and value and all(isinstance(v, str) for v in value))
            elif key == 'tabs':
                inv.require(isinstance(value, list) and value)
                for tab in value:
                    inv.require(tab.keys() <= {'text', 'toolTip'} and all(isinstance(v, str) for v in tab.values()))
            else:
                inv.require(isinstance(value, str) and key in {
                    'text', 'title', 'placeholderText', 'windowTitle', 'toolTip', 'statusTip',
                    'whatsThis', 'accessibleName', 'accessibleDescription', 'iconText',
                })


def selected_files(inv, merged, build):
    files = inv.scan(merged)
    manifest = inv.read(merged / 'manifest.json')
    captures = manifest['captures']
    inv.require(isinstance(captures, list) and captures
                and re.fullmatch(r'6\.[0-9]+\.[0-9]+', manifest['qtVersion']))
    expected = dict(kind='synthetic-ui-inventory', build=build, qtVersion=manifest['qtVersion'],
                    platform='offscreen', scope=inv.full.FULL_SCOPE, images=[], captures=captures,
                    skippedCaptures=[], sourceReads=0, networkActions=0, desktopAcceptance=False,
                    credentialFixture='synthetic session only')
    inv.require(inv.same(manifest, expected), 'invalid merged inventory')

    # Nested controls are declared in the child ledger only. Project each
    # ledger back into the parent and require exact dimensions and order.
    declared = {inv.TRAY: None}
    seen = {inv.TRAY}

    def declare(row, prefix=''):
        name = row['file']
        inv.require(inv.IMAGE.fullmatch(name) and '/' not in name)
        stem = prefix + name[:-4]
        inv.require(stem not in seen and all(type(row[k]) is int and row[k] > 0
                                             for k in ('width', 'height')))
        seen.add(stem)
        fields = {'file', 'width', 'height'}
        if stem not in inv.PIXELS_ONLY:
            fields.add('controls')
            inv.require(row['controls'] == name[:-4] + '.controls.json')
            declared[stem] = row
        inv.require(row.keys() == fields)

    roots = [row for row in captures if '/' not in row['file']]
    for row in roots:
        declare(row)
    inv.require(inv.MENUS <= declared.keys() and {
        '01-history-list', '05-settings-advanced', 'settings-b2-stepper-1060',
        'history-pages', '20-editor-redact', '46a-capture-countdown', 'about',
        'settings-add-credentials-focus', '06c-settings-shortcuts-recording',
        '46-region-entire-display', '47-record-entire-display',
    } <= declared.keys(), 'missing required states')
    projected = list(roots)
    selected = {'manifest.json'}
    widths = {}
    for folder, ledger in inv.CHILDREN.items():
        name = f'{folder}/{ledger}'
        selected.add(name)
        rows = inv.read(merged / name)
        inv.require(isinstance(rows, list) and len(rows) == (19 if folder == 'large-text' else 52))
        if folder.startswith('widths'):
            widths[folder] = [row['file'] for row in rows]
        for row in rows:
            declare(row, folder + '/')
            projected.append(dict(file=folder + '/' + row['file'], width=row['width'], height=row['height']))
    inv.require(widths['widths'] == widths['widths-large-text'] and inv.same(projected, captures),
                'nested inventories disagree')

    inv.require({s for s in inv.PIXELS_ONLY if s.startswith('large-text/')} <= seen)
    for stem, row in declared.items():
        selected.add(stem + '.controls.json')
        if stem not in inv.MENUS:
            selected.add(stem + '.text.json')
        check_sidecars(inv, merged, stem, row)
    inv.exact_files(selected, files - inv.AUX)
    inv.require(sum((merged / name).stat().st_size for name in selected) <= 256 * 1024**2,
                'inventory too large')
    pill = inv.read(merged / '46a-capture-countdown.controls.json')
    inv.require(any(c['name'] == 'captureCountdown' and c['kind'] == 'button' and c['enabled']
                    and c['rect'] == [0, 0, pill['width'], pill['height']] for c in pill['controls']),
                'incomplete countdown control')
    return selected


def produce(inv):
    build = build_info()
    inv.check_build(build, os.environ['COMMIT'])
    inv.require(inv.same(build, inv.read(ROOT / 'build/release-packages/build-info.json')),
                'expected a clean development package from this checkout')
    inv.require(not os.path.lexists(OUTPUT), 'catalog already exists')
    inv.require(len(inv.GROUPS) == 6 and sorted(p for g in inv.GROUPS for p in g) == sorted(inv.PARTS),
                'unexpected shard groups')
    with tempfile.TemporaryDirectory(dir=OUTPUT.parent, prefix='inv-') as tmp:
        work = Path(tmp)
        shards = [work / str(i) for i in range(len(inv.GROUPS))]
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            jobs = [pool.submit(inv.render, BINARY, folder, parts)
                    for folder, parts in zip(shards, inv.GROUPS)]
            for job in jobs:
                job.result()
        for folder, parts in zip(shards, inv.GROUPS):
            inv.scan(folder)
            shard = inv.read(folder / 'manifest.json')
            inv.require(shard['scope']['parts'] == list(parts) and shard['kind'] == inv.KIND
                        and re.fullmatch('[0-9a-f]{64}', shard['inventoryShardSha256']),
                        'wrong inventory shard')
        # Native merge verifies digests, ownership, sequence and complete coverage.
        merged = work / 'merged'
        merged.mkdir()
        inv.invoke([BINARY, '--merge', merged, *shards], inv.environment())

        ready = work / 'ready'
        ready.mkdir()
        for name in sorted(selected_files(inv, merged, build)):
            dest = ready / name
            dest.parent.mkdir(exist_ok=True)
            (merged / name).rename(dest)

        # Same relative paths, bytes and GNU checksum format as qualification.
        # Hash before the single same-filesystem rename so failures expose nothing.
        result = subprocess.run(['bash', '-o', 'pipefail', '-c', TREE_HASH], cwd=ready,
                                check=True, capture_output=True)
        digest = result.stdout.decode('ascii').removesuffix('  -\n')
        inv.require(re.fullmatch('[0-9a-f]{64}', digest), 'invalid inventory digest')
        inv.require(not os.path.lexists(OUTPUT), 'catalog already exists')
        ready.rename(OUTPUT)
        return digest


def main():
    os.umask(0o077)
    if (os.environ.get('PUTGD_PRIVATE_INVENTORY') != '1' or os.environ.get('PRIVATE') != 'true'
            or os.environ.get('COMPILER_SESSION') != 'worktree'
            or os.environ.get('COMPILER_STAGE') not in ('seed', 'build')
            or any(os.environ[k] for k in ('VERIFY', 'TAG', 'BASE'))
            or os.environ.get('PREPARE_SEED', 'false') != 'false' or Path.cwd() != ROOT):
        raise SystemExit('Expected a private comparison compiler')
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD', 'HEAD^{tree}']).decode().splitlines()
    if (head != [os.environ['COMMIT'], os.environ['SOURCE_TREE']]
            or subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'])):
        raise SystemExit('Private inventory requires the clean exported snapshot')
    sys.path.insert(0, str(ROOT / 'tools/ci'))
    try:
        import check_catalog_inventory as inv
    except ImportError:
        raise SystemExit('Private inventory checker unavailable') from None
    try:
        digest = produce(inv)
    except inv.Invalid as error:
        raise SystemExit(f'Private inventory rejected ({error})') from None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, LookupError,
            AttributeError, RecursionError, SystemExit):
        raise SystemExit('Private inventory failed') from None
    print(f'inventoryTreeSha256={digest}')


if __name__ == '__main__':
    main()
