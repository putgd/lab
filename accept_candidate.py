#!/usr/bin/env python3
"""Verify a local stable draft. With --desktop, smoke-test one original installer in a fresh pod.

Supply the commit and SHA-256 of SHA256SUMS from an independent trusted draft record.
This writes private observations only. It does not issue an acceptance receipt.
"""
import argparse
import datetime
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys

loader = SourceFileLoader('lab', str(Path(__file__).resolve().with_name('lab')))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)

# put.gd tools/releases/support_assets.py, installers-v2
FORMATS = {'ubuntu24.04': 'deb', 'ubuntu26.04': 'deb', 'debian13': 'deb',
           'fedora44': 'rpm', 'fedora45': 'rpm', 'archlinux': 'pkg.tar.zst', 'appimage': 'AppImage'}
# The private chart starts lab-init directly. NixOS and Neon require different entrypoints.
DESKTOPS = {key: cfg for key, cfg in lab.CONFIG['desktops'].items()
            if cfg['package'] in FORMATS and cfg['image'].split(':')[0] != 'neon'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'Duplicate JSON field')
    return obj


def regular(path):
    file = open(path, 'rb', opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK))
    if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
        file.close()
        raise ValueError(f'Expected a regular file: {path.name}')
    return file


def metadata(path, expected):
    with regular(path) as file:
        data = file.read(32 * 1024**2 + 1)
    require(len(data) <= 32 * 1024**2 and hashlib.sha256(data).hexdigest() == expected,
            f'Wrong digest or oversized {path.name}')
    return data


def inventory(version):
    names = {label: f'putgd-{version}-{label}-x86_64.{ext}' for label, ext in FORMATS.items()}
    names['appimage'] = f'putgd-{version}-x86_64.AppImage'
    return names, {*names.values(), names['appimage'] + '.zsync',
                   *(f'putgd-{version}-{label}.cdx.json' for label in names),
                   'release-builds.json', 'source-delivery.json', 'proton-source-catalog.json'}


def identity(tag, commit, release):
    match = re.fullmatch(r'v(2[6-9]|[3-9][0-9])\.([1-9][0-9]{2,3})\.([1-9][0-9]*)', tag)
    require(match and re.fullmatch('[0-9a-f]{40}', commit), 'Expected a stable calendar tag and full commit')
    year, day, count = map(int, match.groups())
    datetime.date(2000 + year, day // 100, day % 100)
    version = tag[1:]
    require(re.fullmatch('[0-9a-f]{40}', release['gitTree']), 'Missing Git tree')
    common = dict(schemaVersion=1, version=version, baseVersion=version, packageVersion=version,
                  gitCommit=commit, gitTree=release['gitTree'], commitCount=count)
    expected = dict(common, tag=tag, channel='stable', prerelease=False)
    require(json.dumps(release, sort_keys=True) == json.dumps(expected, sort_keys=True),
            'Release identity differs from the requested stable draft')
    return dict(common, dirty=False, sourceProvenance='git')


def matches(manifest, build):
    return all(k in manifest and manifest[k] == v and type(manifest[k]) is type(v) for k, v in build.items())


def source_binding(builds, sources, build, tag):
    source = builds['receipts']['source']
    rebuilt = builds['receipts']['sourceBuild']
    archive = source['artifact']
    name = f"putgd-{build['version']}-source.tar.gz"
    delivered = sources['assets'][name]
    require(builds['sources'] == sources and sources['gitCommit'] == build['gitCommit']
            and sources['tag'] == 'sources-' + tag + '-files' and sources['repository'] == 'putgd/put.gd-desktop'
            and matches(source['identity'], build) and source['format'] == 'source.tar.gz'
            and re.fullmatch('[0-9a-f]{64}', delivered['sha256'])
            and type(delivered['bytes']) is int and delivered['bytes'] > 0
            and archive == dict(delivered, file=name) and rebuilt['archive'] == archive
            and rebuilt['passed'] is True and matches(rebuilt['compiledBuild'], dict(
                gitCommit=build['gitCommit'], gitTree=build['gitTree'], commitCount=build['commitCount'],
                sourceProvenance='supplied', dirty=None)), 'Missing or mismatched source provenance')


def installer(label, name, receipt, build, digest, size):
    appimage = label == 'appimage'
    manifest = receipt['build' if appimage else 'manifest']
    require(matches(manifest, build), f'Wrong compiled identity for {label}')
    files = {}
    if appimage:
        item = receipt['artifact']
        require(receipt['format'] == 'AppImage' and receipt['architecture'] == 'x86_64'
                and item['file'] == name, 'Wrong AppImage receipt')
    else:
        item = receipt['package']
        fmt = 'PACMAN' if label == 'archlinux' else FORMATS[label].upper()
        require(item['name'] == 'putgd' and item['format'] == fmt
                and item['architecture'] == ('amd64' if fmt == 'DEB' else 'x86_64')
                and item['version'] == build['version'] + ('-1' if fmt == 'PACMAN' else ''),
                f'Wrong package metadata for {label}')
        for entry in receipt['inventory']:
            path = entry['path']
            if re.fullmatch('usr/bin/putgd(-[a-z0-9-]+)?', path):
                require(path not in files and re.fullmatch('[0-9a-f]{64}', entry['sha256']),
                        f'Invalid program inventory for {label}')
                files[path] = entry['sha256']
        require({'usr/bin/putgd', 'usr/bin/putgd-cli'} <= files.keys(), f'Missing programs for {label}')
    length = item['bytes' if appimage else 'size']
    require(item['sha256'] == digest and type(length) is int and length == size > 0,
            f'Installer differs from receipt for {label}')
    return dict(package=label, file=name, sha256=digest, bytes=size, programs=files)


def verify(assets, tag, commit, sums_sha256):
    require(assets.resolve() == assets.absolute(), 'Use a direct path to the draft')
    raw = metadata(assets / 'SHA256SUMS', sums_sha256)
    sums = {}
    for line in raw.decode('ascii').splitlines():
        match = re.fullmatch('([a-f0-9]{64})  ([a-zA-Z0-9_.-]+)', line)
        require(match and match[2] not in sums, 'Malformed or duplicate SHA256SUMS entry')
        sums[match[2]] = match[1]
    names, expected = inventory(tag[1:])
    require(sums.keys() == expected and {p.name for p in assets.iterdir()} == expected | {'SHA256SUMS'},
            'Expected exactly the stable installers-v2 inventory')

    def read(name):
        return json.loads(metadata(assets / name, sums[name]), object_pairs_hook=unique)

    builds = read('release-builds.json')
    require(builds['schemaVersion'] == 2 and builds['assetLayout'] == 'installers-v2', 'Wrong release layout')
    build = identity(tag, commit, builds['release'])
    source_binding(builds, read('source-delivery.json'), build, tag)
    receipts = builds['receipts']
    sizes = {}
    for name in sorted(expected - {'release-builds.json', 'source-delivery.json'}):
        with regular(assets / name) as file:
            sizes[name] = os.fstat(file.fileno()).st_size
            require(sizes[name] and hashlib.file_digest(file, 'sha256').hexdigest() == sums[name],
                    f'Empty or changed asset: {name}')
    installers = {label: installer(label, name, receipts[label], build, sums[name], sizes[name])
                  for label, name in names.items()}
    return dict(tag=tag, build=build, sumsSha256=sums_sha256, digests=sums, installers=installers)


# The chart waits for ready before installing. There is no tar extraction or registry tag for the package.
RECEIVE = """
umask 022
mkdir "$1"
mkdir "$1/putgd" "$1/catalog"
cd "$1/putgd"
cat > "$2"
printf '%s  %s\\n' "$3" "$2" | sha256sum -c -
touch ../ready
"""


def smoke(assets, verified, desktop, appimage):
    cfg = DESKTOPS[desktop]
    installer = verified['installers']['appimage' if appimage else cfg['package']]
    name = 'candidate-' + secrets.token_hex(8)
    driver = (lab.LAB / 'tests/candidate_desktop.py').read_text()
    script = (lab.LAB / 'tests/smoke.py').read_text()
    test = driver + '\n' + script + '\nprint("CANDIDATE SMOKE " + candidate_proof, flush=True)\n'
    settings = dict(job=name, desktop=desktop, image=cfg['image'], build=verified['build'], installer=installer,
                    sumsSha256=verified['sumsSha256'], testSha256=hashlib.sha256(test.encode()).hexdigest())
    log = lab.LOGS / 'desktop.log'
    (lab.LOGS / 'request.json').write_text(json.dumps(settings, indent=2) + '\n')
    lab.start(name, 'desktop', dict(image=cfg['image'], test=test, private=True, settings=settings,
                                    title=f'Private candidate smoke on {desktop}'))
    pod = lab.pod(name, desktop)
    with regular(assets / installer['file']) as data:
        lab.run(*lab.KUBECTL, 'exec', '-i', pod, '--', 'sh', '-ec', RECEIVE, 'candidate',
                '/private', installer['file'], installer['sha256'], stdin=data, timeout=lab.TRANSFER_SECONDS)
    completed = lab.follow(name, log, lambda line: False)
    lab.refresh_log(name, log)
    proof = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    lines = [line for line in log.read_text(errors='replace').splitlines() if line.startswith('CANDIDATE SMOKE ')]
    if completed:
        require(lines == ['CANDIDATE SMOKE ' + proof], 'Missing, duplicate or inconsistent smoke result')
    result = dict(job=name, pod=pod, desktop=desktop, image=cfg['image'], requestSha256=proof,
                  tag=verified['tag'], commit=verified['build']['gitCommit'], sumsSha256=verified['sumsSha256'],
                  file=installer['file'], sha256=installer['sha256'],
                  scope='private-container-smoke', smoke='passed' if completed else 'failed',
                  logSha256=hashlib.sha256(log.read_bytes()).hexdigest())
    (lab.LOGS / 'smoke.json').write_text(json.dumps(result, indent=2) + '\n')
    return 0 if completed else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--assets', required=True, type=Path)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--sums-sha256', required=True)
    parser.add_argument('--desktop', choices=DESKTOPS, help='run the smoke test after verification')
    parser.add_argument('--appimage', action='store_true', help='use the AppImage on a native desktop')
    args = parser.parse_args(argv)
    if args.appimage and not args.desktop:
        parser.error('--appimage requires --desktop')
    verified = verify(args.assets, args.tag, args.commit, args.sums_sha256)
    lab.LOGS = lab.LOGS.parent / 'candidates' / lab.LOGS.name
    lab.LOGS.mkdir(parents=True, mode=0o700)
    (lab.LOGS / 'inputs.json').write_text(json.dumps(verified, indent=2) + '\n')
    print(f'Verified local files for {args.tag}. Private output in {lab.LOGS}', flush=True)
    if not args.desktop:
        return 0
    for stop in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(stop, lab.stopped)
    try:
        return smoke(args.assets, verified, args.desktop, args.appimage)
    finally:
        lab.remove(*list(lab.jobs))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (lab.Failed, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError,
            subprocess.TimeoutExpired) as problem:
        print('Candidate check incomplete:', problem, file=sys.stderr)
        sys.exit(2)
