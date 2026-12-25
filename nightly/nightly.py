#!/usr/bin/env python3
"""The nightly: put.gd's own checks for the newest nightly release, on every desktop listed under "nightly" in lab.json.

    nightly/nightly.py [VERSION]        in a put.gd checkout, for example with 26.1224.11720-nightly

What doesn't pass gets a second try on a fresh desktop. put.gd's own nightly_desktops.py reads the receipts and makes the
table. Results, receipts and pictures are kept in $NIGHTLY/VERSION, and a version that is there already isn't run again.
"""
import concurrent.futures
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.request

LAB = pathlib.Path(__file__).resolve().parents[1]
RELEASES = 'https://api.github.com/repos/putgd/put.gd-desktop/releases'
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader('lab', str(LAB / 'lab'))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)
sys.path.insert(0, os.getcwd())
from tools.lab import nightly_desktops as putgd  # noqa: E402


def newest():
    headers = {'Authorization': f"Bearer {os.environ['GH_TOKEN']}"} if os.environ.get('GH_TOKEN') else {}
    request = urllib.request.Request(RELEASES + '?per_page=50', headers=headers)
    with urllib.request.urlopen(request, timeout=60) as reply:
        return putgd.select_release(json.load(reply))['tag_name'][1:]


def attempt(source, version, desktop, package, flows):
    """One fresh desktop. A verdict for each flow, read from the receipt that put.gd's driver left."""
    try:
        recipes = ','.join(f'outcomes.{flow}' for flow in flows)
        results = {r['recipe']: r for r in lab.checks(source, desktop, version, recipes, package, '', 90)}
    except lab.Failed as problem:
        return {flow: putgd.cell(assertion=str(problem)[-500:]) for flow in flows}
    cells = {}
    for flow in flows:
        recipe = f'outcomes.{flow}'
        receipts = [path for path in lab.LOGS.glob(f'*/*/recipes/{recipe}') if str(path).startswith(results.get(recipe, {}).get('folder', '-'))]
        cells[flow] = putgd.verdict(receipts[0], recipe) if receipts else putgd.cell(assertion='the desktop ended before this check')
        cells[flow]['seconds'] = results.get(recipe, {}).get('seconds', 0)
    return cells


def row(source, version, desktop, package):
    began, cells = time.monotonic(), attempt(source, version, desktop, package, putgd.LOCAL)
    again = [flow for flow, cell in cells.items() if not cell['green']]
    if again:
        lab.say(desktop, f'second try on a fresh desktop: {", ".join(again)}')
        for flow, second in attempt(source, version, desktop, package, again).items():
            cells[flow] = {**second, 'attempts': [cells[flow], dict(second)]}
    return {'desktop': f'{desktop} ({package})', 'host': 'k3s', 'cells': cells, 'evidence': str(lab.LOGS),
            'seconds': time.monotonic() - began}


def main():
    version = sys.argv[1] if len(sys.argv) > 1 else newest()
    lab.LOGS = pathlib.Path(os.environ.get('NIGHTLY', lab.LOGS)) / version
    if (lab.LOGS / 'results.json').exists():
        print(f'{version} is done already: {lab.LOGS}')
        return
    lab.LOGS.mkdir(parents=True, exist_ok=True)
    rows = lab.CONFIG['nightly']
    formats = {package for _, package in rows} | {'catalog'}
    missing = [f for f in formats if not lab.has_image(f"http://{lab.CONFIG['registry']}/v2/putgd/manifests/{version}-{f}")]
    if missing:
        subprocess.run([LAB / 'images/putgd.sh', version, *missing], check=True)
    result = {'release': f'v{version}', 'date': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    with tempfile.TemporaryDirectory() as temporary, concurrent.futures.ThreadPoolExecutor(len(rows)) as pool:
        source = lab.Source(pathlib.Path(temporary))
        result['driver'] = source.commit
        result['desktops'] = list(pool.map(lambda r: row(source, version, *r), rows))
    result['build'] = next((c['observedBuild'] for r in result['desktops'] for c in r['cells'].values() if c.get('observedBuild')), None)
    (lab.LOGS / 'results.md').write_text(f"{result['release']} · {result['date']}\n\n{putgd.table(result)}")
    (lab.LOGS / 'results.json').write_text(json.dumps(result, indent=1))
    print((lab.LOGS / 'results.md').read_text())


if __name__ == '__main__':
    try:
        main()
    finally:
        lab.remove(*list(lab.jobs))
