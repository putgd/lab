#!/usr/bin/env python3
"""Download and verify one CI artifact inside a waiting desktop container."""

import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import urllib.request
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

PENDING = Path('/private')
LIMIT = 1024**3
SMALL = 16 * 1024**2
FORMATS = {'archlinux': ('PACMAN', '.pkg.tar.zst', 'x86_64'), 'appimage': ('AppImage', '.AppImage', 'x86_64'),
           'debian13': ('DEB', '.deb', 'amd64'), 'ubuntu24.04': ('DEB', '.deb', 'amd64'),
           'ubuntu26.04': ('DEB', '.deb', 'amd64'), 'fedora44': ('RPM', '.rpm', 'x86_64'),
           'fedora45': ('RPM', '.rpm', 'x86_64')}
CATALOG_SUBDIRS = {'large-text', 'widths', 'widths-large-text'}
DOWNLOAD = re.compile(r'https://productionresultssa[0-9]+\.blob\.core\.windows\.net/[!-~]+')


class ArtifactProblem(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ArtifactProblem(message)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def download(url, archive, expected):
    require(DOWNLOAD.fullmatch(url), 'Unexpected artifact download URL.')
    digest = hashlib.sha256()
    remaining = expected['bytes']
    require(0 < remaining <= LIMIT, 'Artifact size exceeds the transfer limit.')
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(url, timeout=30) as response, archive.open('xb') as stream:
        require(response.status == 200, 'Unexpected artifact download response.')
        while chunk := response.read(min(1024**2, remaining + 1)):
            remaining -= len(chunk)
            require(remaining >= 0, 'Artifact exceeds the expected size.')
            digest.update(chunk)
            stream.write(chunk)
    require(remaining == 0 and digest.hexdigest() == expected['sha256'], 'GitHub artifact checksum or size mismatch.')


def manifest(archive, name, files):
    require(name in files and 0 < files[name].file_size <= SMALL, 'Missing or oversized build metadata.')
    entry = files[name]
    with archive.open(entry) as stream:
        data = stream.read(SMALL + 1)
    require(len(data) == entry.file_size, 'Unexpected build metadata size.')
    return json.loads(data)


def extract(archive, entry, path, digest=None):
    remaining = entry.file_size
    require(0 <= remaining <= LIMIT, 'Artifact member exceeds the expanded size limit.')
    with archive.open(entry) as source, path.open('xb') as dest:
        while chunk := source.read(min(1024**2, remaining + 1)):
            remaining -= len(chunk)
            require(remaining >= 0, 'Artifact member exceeds its declared size.')
            if digest is not None:
                digest.update(chunk)
            dest.write(chunk)
    require(remaining == 0, 'Incomplete artifact member.')


def build_matches(build, request):
    return (build.get('gitCommit') == request['commit'] and build.get('gitTree') == request['tree']
            and build.get('dirty') is False and build.get('sourceProvenance') == 'git')


def package(archive, files, request, out):
    target = request['package']
    form, suffix, architecture = FORMATS[target]
    build = manifest(archive, 'build-info.json', files)
    require(build_matches(build, request), 'Package build metadata does not match the requested source.')
    if target == 'appimage':
        audit = manifest(archive, 'appimage-build.json', files)
        payload = audit['artifact']
        size = payload['bytes']
        require(audit['build'] == build and audit['format'] == form and audit['architecture'] == architecture,
                'AppImage audit does not match the requested build.')
    else:
        audit = manifest(archive, 'native-audit.json', files)
        payload = audit['package']
        size = payload['size']
        require(audit['manifest'] == build and payload['format'] == form and payload['architecture'] == architecture,
                'Native audit does not match the requested build.')
    name = payload['file']
    require(re.fullmatch(r'putgd[._+~a-zA-Z0-9-]*' + re.escape(suffix), name)
            and name in files and 0 < size <= LIMIT and files[name].file_size == size
            and [key for key in files if key.endswith(suffix)] == [name], 'Expected one audited package.')
    out.mkdir(mode=0o755)
    package_digest = hashlib.sha256()
    extract(archive, files[name], out / name, package_digest)
    digest = package_digest.hexdigest()
    require(digest == payload['sha256'], 'Package checksum differs from its build audit.')
    (out / 'SHA256SUMS').write_text(f'{digest}  {name}\n')
    (out / 'build-info.json').write_text(json.dumps(build) + '\n')
    if target == 'archlinux':
        builder = manifest(archive, 'arch-builder.json', files)
        require(re.fullmatch(r'ghcr\.io/putgd/putgd-ci:native-archlinux-[a-zA-Z0-9._-]+@sha256:[a-f0-9]{64}', builder['image'])
                and set(builder['versions']) == {'qt6-base', 'layer-shell-qt', 'gstreamer'}
                and all(re.fullmatch(r'[a-zA-Z0-9.+:_~-]{1,100}', v) for v in builder['versions'].values()),
                'Missing or invalid Arch builder receipt.')
        (out / 'arch-builder.json').write_text(json.dumps(builder) + '\n')


def catalog(archive, files, request, out):
    data = manifest(archive, 'manifest.json', files)
    require(data.get('kind') == 'synthetic-ui-catalog' and data.get('platform') == 'offscreen'
            and build_matches(data['build'], request), 'The UI catalog belongs to a different build.')
    out.mkdir(mode=0o755)
    for name, entry in files.items():
        target = catalog_path(out, name)
        target.parent.mkdir(exist_ok=True)
        extract(archive, entry, target)


def catalog_path(out, name):
    parent, separator, leaf = name.rpartition('/')
    require((not separator or parent in CATALOG_SUBDIRS)
            and (re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*\.(png|json)', leaf)
                 or (not separator and leaf == 'tray-native-layout.txt')), 'Unexpected UI catalog path.')
    return out / name


def receive(kind, url, request, pending):
    pending.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=pending) as temp:
        temp = Path(temp)
        path = temp / 'download.zip'
        download(url, path, request['archives'][kind])
        with ZipFile(path) as archive:
            entries = archive.infolist()
            files = {entry.filename: entry for entry in entries if not entry.is_dir()}
            require(len(entries) <= 50_000 and len({e.filename for e in entries}) == len(entries)
                    and all(e.compress_type in (ZIP_STORED, ZIP_DEFLATED) for e in entries)
                    and sum(e.file_size for e in entries) <= LIMIT, 'Unexpected artifact members or expanded size.')
            if kind == 'package':
                package(archive, files, request, temp / 'putgd')
                (temp / 'putgd').rename(pending / 'putgd')
            else:
                catalog(archive, files, request, temp / 'catalog')
                (temp / 'catalog').rename(pending / 'catalog')
    if (pending / 'catalog').is_dir() and (pending / 'putgd').is_dir():
        build = json.loads((pending / 'putgd/build-info.json').read_bytes())
        ui = json.loads((pending / 'catalog/manifest.json').read_bytes())
        require(ui['build'] == build, 'The package and catalog build identities differ.')
        (pending / 'ready').touch(exist_ok=False)


if __name__ == '__main__':
    try:
        settings = json.loads(Path('/lab-test/settings.json').read_bytes())['ciArtifacts']
        receive(sys.argv[1], sys.stdin.read(16_384), settings, PENDING)
    except ArtifactProblem as error:
        print(f'CI artifact rejected. {error}', file=sys.stderr)
        sys.exit(2)
    except Exception as error:
        # Network and ZIP errors must never echo the short-lived download URL.
        print(f'CI artifact download or verification failed ({type(error).__name__}).', file=sys.stderr)
        sys.exit(2)
