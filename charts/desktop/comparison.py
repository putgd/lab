"""Private, single-recipe use of the installed published package. Runs only in the desktop."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError('Duplicate metadata field.')
    return dict(items)


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def same(left, right):
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def digest(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        while data := stream.read(1024**2):
            checksum.update(data)
    return checksum.hexdigest()


def verify_mount(pin, mounted=Path('/putgd')):
    package, = mounted.iterdir()
    if (package.name != pin['file'] or not package.is_file() or package.is_symlink()
            or digest(package) != pin['packageSha256']):
        raise ValueError('Nightly image differs from the pinned release package.')


def verify_release(pin, package, installed, catalog):
    """The published catalog is built with the dev preset from the same clean Git tree."""
    build = pin['build']
    manifest = catalog / 'manifest.json'
    doc = read(manifest)
    builds = package.parent / 'release-builds.json'
    release = read(builds)
    receipt = release['receipts'][pin['package']]
    native = receipt['package']
    shared = {k: v for k, v in build.items() if k not in ('dirty', 'sourceProvenance')}
    expected = dict(shared, tag='v' + build['version'], channel='nightly', prerelease=True)
    if (not same(release['release'], expected) or not same(receipt['manifest'], build)
            or native['name'] != 'putgd' or native['format'] != pin['format']
            or native['version'] != build['packageVersion']
            or native['architecture'] != ('amd64' if pin['format'] == 'DEB' else 'x86_64')
            or native['sha256'] != pin['packageSha256'] or native['size'] != package.stat().st_size
            or package.name != pin['file'] or digest(package) != pin['packageSha256']
            or not same(read(installed), build)):
        raise ValueError('Release, package or installed build mismatch.')
    if (not same(doc['build'], pin['catalogBuild']) and not same(doc['build'], build)
            or doc['kind'] != 'synthetic-ui-catalog' or doc['platform'] != 'offscreen'
            or not same(doc['scope'], pin['catalogScope']) or not same(doc['sourceReads'], 0)
            or doc['skippedCaptures'] != [] or not doc['images'] or not doc['captures']):
        raise ValueError('Unexpected nightly catalog.')
    for name in set(doc['images'] + [item['file'] for item in doc['captures']]):
        image = catalog / name
        if (not re.fullmatch(r'[A-Za-z0-9_./-]+\.png', name) or Path(name).is_absolute()
                or image.resolve() != image
                or not image.is_relative_to(catalog) or not image.is_file()):
            raise ValueError('Missing or unsafe nightly catalog image.')
        with image.open('rb') as stream:
            if stream.read(8) != b'\x89PNG\r\n\x1a\n':
                raise ValueError('Invalid nightly catalog image.')
    return dict(catalogBuild=doc['build'], catalogManifestSha256=digest(manifest),
                releaseBuildsSha256=digest(builds), sumsSha256=digest(package.parent / 'SHA256SUMS'))


def run(settings, pin):
    sys.path.insert(0, str(Path.cwd()))
    from tools.lab.map_suite import suite

    source = settings['privateSource']
    driver = suite.source.now()
    tag = 'v' + pin['build']['version']
    if (settings['red'] is not False or driver['commit'] != source['harness'] or driver['changed'] != []
            or source['comparisonTheme'] != 'dark' or not suite.desktop_lock.in_container()):
        raise ValueError('Expected a clean private comparison in a container.')
    # Keep the original release and catalog intact. Use the published planner for
    # SHA256SUMS and release-builds.json, then create only a private run.
    (suite.BASE / 'builds' / tag).mkdir()
    (suite.BASE / 'builds' / tag / 'catalog').symlink_to('/catalog')
    plan = suite.plan_run(argparse.Namespace(tag=tag, desktop=settings['profile'], recipes=settings['recipes'],
                                           package=pin['format'].lower(), missing_since=None, red=False, parked=True))
    recipe, = plan['recipes']
    package, commit = suite.published(tag, plan['asset'])
    if (plan['host'] != 'container' or plan['mode'] != 'container' or plan['commit'] != commit
            or commit != source['commit'] or plan['sha256'] != pin['packageSha256']
            or plan['asset'] != pin['package'] + '-x86_64.' + pin['format'].lower()
            or recipe['name'] != settings['recipes']):
        raise ValueError('Wrong nightly plan.')
    proof = verify_release(pin, package, Path('/usr/share/putgd/build-info.json'), Path('/catalog'))
    plan.update(tag='private-' + commit, privateSource=source, publishedNightly=pin, publishedProof=proof)
    trial = suite.Run.create(plan)
    # execute() selects a package by tag, and the private archive path requires
    # identical dev version strings. Here the verified file is a release instead.
    with suite.this_desktop(trial, package, 0) as place:
        if place.lost:
            raise ValueError('Comparison desktop lost.')
        with place.job(recipe) as job:
            result = suite.attempt(trial, recipe, place, job)
            if result['result'] == suite.PASSED:
                place.passed()
        trial.add(result)
    return 0 if result['result'] == suite.PASSED else 1


if __name__ == '__main__':
    settings = read(Path('/lab-test/settings.json'))
    pin = settings['publishedNightly']
    if sys.argv[1:] == ['verify']:
        verify_mount(pin)
    elif sys.argv[1:] == ['run']:
        sys.exit(run(settings, pin))
    else:
        sys.exit(2)
