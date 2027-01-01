#!/usr/bin/env python3
"""The nightly: put.gd's own checks for the newest nightly release, on every desktop listed under "nightly" in lab.json.

    nightly/nightly.py [VERSION]        in a test-harness checkout, for example with 26.1224.11720-nightly

What doesn't pass gets a second try on a fresh desktop. put.gd's own nightly_desktops.py reads the receipts and makes the
table. Scheduled runs keep a public summary. Private trials keep their own results in $NIGHTLY/VERSION.
"""
import concurrent.futures
import contextlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.request

LAB = pathlib.Path(__file__).resolve().parents[1]
MCP_LIMIT = 900
RELEASES = 'https://api.github.com/repos/putgd/put.gd-desktop/releases'
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader('lab', str(LAB / 'lab'))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)
import daily_cut, evidence, private, report
sys.path.insert(0, os.getcwd())
from tools.lab import nightly_desktops as putgd  # noqa: E402


def newest():
    headers = {'Authorization': f"Bearer {os.environ['GH_TOKEN']}"} if os.environ.get('GH_TOKEN') else {}
    request = urllib.request.Request(RELEASES + '?per_page=50', headers=headers)
    with urllib.request.urlopen(request, timeout=60) as reply:
        return putgd.select_release(json.load(reply))['tag_name'][1:]


def attempt(source, version, desktop, package, flows, node=""):
    """One fresh desktop. A verdict for each flow, read from the receipt that put.gd's driver left."""
    try:
        names = {f: 'recording_long.whole_monitor' if f == 'long_recording' else 'outcomes.' + f for f in flows}
        recipes = ','.join(names.values())
        results = {r['recipe']: r for r in lab.checks(source, desktop, version, recipes, package, node, 90)}
    except lab.Failed as problem:
        return {flow: putgd.cell(assertion=str(problem)[-500:]) for flow in flows}
    cells = {}
    for flow in flows:
        recipe = names[flow]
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


def recording(source, version, desktop, node):
    cells = attempt(source, version, desktop, 'appimage', ['long_recording'], node)
    return dict(desktop=desktop + ' (appimage)', host=node, cells=cells, evidence=str(lab.LOGS))


class McpTests(threading.Thread):
    """put.gd's own tests of its MCP tools, once, with the published package, beside the other desktops. The report
    never waits for them longer than MCP_LIMIT after their start, whatever the lab does. main() removes their job."""
    def __init__(self, version):
        super().__init__(daemon=True)
        self.version, self.late, self.verdict = version, threading.Event(), None
        self.ends = time.monotonic() + MCP_LIMIT
        self.start()

    def run(self):
        self.verdict = mcp(self.version, self.late)

    def result(self):
        self.join(max(0, self.ends - time.monotonic()))
        self.late.set()
        return self.verdict or putgd.cell(assertion='the tests did not end in time')


def mcp(version, late):
    """The verdict of the tests. A second try only when they couldn't run."""
    verdict = putgd.cell(assertion='the tests did not run')
    for _ in range(2):
        if late.is_set():
            break
        try:
            passed = lab.test('kubuntu', f'putgd:{version}-ubuntu26.04', LAB / 'tests/mcp_tools.py', '', version)
            log = lab.LOGS / 'test-kubuntu-mcp_tools.log'
            ends = re.findall(r'^MCP tests (passed|failed) at ([0-9a-f]{40})$', log.read_text(errors='replace'), re.M)
        except (lab.Failed, OSError, subprocess.SubprocessError) as problem:
            verdict = putgd.cell(assertion=str(problem)[-500:])
            continue
        verdict['log'] = str(log)
        if ends:
            word, build = ends[-1]
            return {**verdict, **putgd.cell('green' if passed and word == 'passed' else 'red', observedBuild=build)}
    return verdict


def providers(version, commit):
    live = os.environ.get('NIGHTLY_LIVE') == 'yes'
    checks = {}
    for lane, names in private.LANES.items():
        codes = private.run(version, lane, commit) if live and commit else dict.fromkeys(names, 'disabled' if not live else 'unavailable')
        for name, code in codes.items():
            checks[name] = putgd.cell(*private.STATUS[code], reasonCode=code)
    return checks


def main():
    if os.environ.get('E2E_TIER'):
        import matrix
        return matrix.main(lab, newest, putgd)
    release = None
    if len(sys.argv) == 1 and os.environ.get('WAIT_FOR_DAILY_CUT') == 'yes':
        release = daily_cut.desktop_release()
        report.publication_time(release.published_at)
        version = release.version
    else:
        version = sys.argv[1] if len(sys.argv) > 1 else newest()
    if not re.fullmatch(r'\d+\.\d+\.\d+-nightly', version):
        raise ValueError('Invalid nightly version')
    root = pathlib.Path(os.environ.get('NIGHTLY', lab.LOGS))
    if os.environ.get('NIGHTLY_PUBLISH') == 'yes':
        if len(sys.argv) != 1 or str(root) != '/results/cluster' or os.environ.get('NIGHTLY_LIVE') != 'yes':
            raise ValueError('Only scheduled live results can be published')
        daily_cut.remind_harness_pin((LAB / 'nightly/harness.rev').read_text().strip())
        evidence.scheduled(root, version, lab.CONFIG['nightly'], putgd.LOCAL, putgd.LABELS,
                           lambda selected, folder: run(selected, folder, release), expected=release.sha if release else None)
        return
    lab.LOGS = root / version
    if (lab.LOGS / 'results.json').exists():
        previous = json.loads((lab.LOGS / 'results.json').read_text())
        if 'providers' in previous:
            report.publish(lab.LOGS, previous, putgd.LOCAL, putgd.LABELS)
        print(f'{version} is done already: {lab.LOGS}')
        return
    lab.LOGS.mkdir(parents=True, exist_ok=True)
    result = run(version, lab.LOGS, release)
    (lab.LOGS / 'results.md').write_text(f"{result['release']} · {result['date']}\n\n{putgd.table(result)}")
    temporary = lab.LOGS / 'results.tmp'
    temporary.write_text(json.dumps(result, indent=1))
    temporary.replace(lab.LOGS / 'results.json')
    report.publish(lab.LOGS, result, putgd.LOCAL, putgd.LABELS)
    print((lab.LOGS / 'report.md').read_text())


def run(version, folder, release=None):
    lab.LOGS = folder
    rows = lab.CONFIG['nightly']
    formats = {package for _, package in rows} | {'catalog'}
    missing = [f for f in formats if not lab.has_image(f"http://{lab.CONFIG['registry']}/v2/putgd/manifests/{version}-{f}")]
    if release and 'catalog' in missing:
        daily_cut.wait_catalog(release.sha)
    if missing:
        subprocess.run([LAB / 'images/putgd.sh', version, *missing], check=True)
    result = {'scheduled': len(sys.argv) == 1, 'release': f'v{version}', 'date': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    with concurrent.futures.ThreadPoolExecutor(len(rows)) as pool:
        source = lab.Harness()
        result['driver'] = source.commit
        tools = McpTests(version)
        result['desktops'] = list(pool.map(lambda r: row(source, version, *r), rows))
        # Both tests load the processor. Start them after the suite, one on each GPU vendor.
        result['desktops'].extend(pool.map(lambda r: recording(source, version, *r),
                                            [('kubuntu', 'lab71'), ('aurora', 'lab66')]))
    result['mcp'] = tools.result()
    builds = {c['observedBuild'] for r in result['desktops'] for c in r['cells'].values() if c.get('observedBuild')}
    if len(builds) > 1:
        raise lab.Failed('The receipts disagree about the build')
    result['build'] = next(iter(builds), None)
    if result['mcp'].get('observedBuild') not in (None, result['build']):
        result['mcp'] = {**result['mcp'], **putgd.cell(assertion='the tests ran with another build')}
    if release:
        if result['build'] != release.sha:
            raise lab.Failed('The receipts do not identify the published nightly commit')
        result['published_at'] = release.published_at
    result['providers'] = providers(version, result['build'])
    return result


def keep_error(error):
    """The pod of a scheduled run and its log are deleted after some hours. This text may name a machine, so it stays on the private volume."""
    folder, tier = os.environ.get('NIGHTLY'), os.environ.get('E2E_TIER')
    if not folder or isinstance(error, SystemExit) and error.code in (None, 0, 1):      # 1: the run's own report says it all
        return
    with contextlib.suppress(OSError):
        folder = pathlib.Path(folder)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        text = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}: {error}\n"
        while error:        # also what came before a "from None", the newest first
            text += '\n' + ''.join(traceback.format_exception(error, chain=False))
            error = error.__cause__ or error.__context__
        (folder / (f'{tier}-error.txt' if tier else 'error.txt')).write_text(text)


if __name__ == '__main__':
    try:
        main()
    except (Exception, SystemExit) as error:
        keep_error(error)
        raise
    finally:
        lab.remove(*list(lab.jobs))
