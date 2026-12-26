"""One private, replaceable package + catalog per native target, for compare.py only."""
from contextlib import ExitStack
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
import time

MAX_AGE = 24 * 3600
HEADER = 16 * 1024
SCOPE = dict(review=True, recordOnly=False, editorOnly=False, handshake=False)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError('Duplicate metadata field.')
    return result


def digest(stream, size=None):
    checksum = hashlib.sha256()
    while size is None or size:
        data = stream.read(1024**2 if size is None else min(size, 1024**2))
        if not data:
            if size:
                raise ValueError('Short file.')
            break
        checksum.update(data)
        if size is not None:
            size -= len(data)
    return checksum.hexdigest()


def controller_digest(lab):
    files = [lab.LAB / 'lab', lab.LAB / 'baseline.py', lab.LAB / 'compare.py']
    files.extend(p for p in (lab.LAB / 'charts/build').rglob('*') if p.is_file())
    hashes = {str(p.relative_to(lab.LAB)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    return hashlib.sha256(encode(hashes)).hexdigest()


def git_build(lab, source, count):
    stamp = lab.git('show', '-s', '--format=%ct', source.commit, cwd=source.root, env=source.env)
    day = datetime.datetime.fromtimestamp(int(stamp), datetime.timezone.utc)
    base = f'{day.year - 2000}.{day.month * 100 + day.day}.{count}'
    suffix = 'dev+g' + source.commit[:12]
    return dict(schemaVersion=1, gitCommit=source.commit, gitTree=source.tree, dirty=False,
                sourceProvenance='git', commitCount=count, baseVersion=base,
                version=base + '-' + suffix, packageVersion=base + '~' + suffix)


def recipe(lab, source, package, image):
    """Identify the actual private job, including the Git-derived CalVer and immutable builder."""
    build = git_build(lab, source, source.private_input[0])
    return dict(schema=1, build=build, package=package, settings=dict(lab.CONFIG['packages'][package]),
                image=image, controllerAndChartSha256=controller_digest(lab))


def inspect_build(lab, path, inputs):
    """Read only a sanitized take_private_build archive. Never extract or run its contents."""
    build, package = inputs['build'], inputs['package']
    version = build['packageVersion']
    if inputs['settings']['format'] == 'DEB':
        filename = f'putgd_{version}_amd64.deb'
    else:
        filename = f'putgd-{version}-1.fc{package.removeprefix("fedora")}.x86_64.rpm'
    metadata = {}
    images = set()
    package_hash = None
    with path.open('rb') as stream:
        for member in lab.private_members(stream, build=True):
            name = member.name
            if name in ('putgd/SHA256SUMS', 'putgd/build-info.json', 'catalog/manifest.json'):
                if member.size > 16 * 1024**2:
                    raise ValueError('Oversized metadata.')
                metadata[name] = stream.read(member.size)
            elif name == 'putgd/' + filename:
                package_hash = digest(stream, member.size)
            else:
                end = stream.tell() + member.size
                if name.endswith('.png'):
                    if member.size < 8 or stream.read(8) != b'\x89PNG\r\n\x1a\n':
                        raise ValueError('Invalid catalog image.')
                    images.add(name.removeprefix('catalog/'))
                stream.seek(end)
        stream.seek(0)
        archive_hash = digest(stream)
    info = json.loads(metadata['putgd/build-info.json'], object_pairs_hook=unique)
    manifest = metadata['catalog/manifest.json']
    catalog = json.loads(manifest, object_pairs_hook=unique)
    if (not package_hash or metadata['putgd/SHA256SUMS'] != f'{package_hash}  {filename}\n'.encode()
            or encode(info) != encode(build) or encode(catalog['build']) != encode(build)):
        raise ValueError('Package, catalog or Git build identity mismatch.')
    if (catalog['kind'] != 'synthetic-ui-catalog' or catalog['platform'] != 'offscreen'
            or encode(catalog['scope']) != encode(SCOPE) or catalog['skippedCaptures'] != []
            or encode(catalog['sourceReads']) != b'0' or not isinstance(catalog['images'], list)
            or not catalog['images'] or not isinstance(catalog['captures'], list) or not catalog['captures']
            or not set(catalog['images']) <= images
            or any(capture['file'] not in images for capture in catalog['captures'])):
        raise ValueError('Incomplete private catalog.')
    return dict(build=build, file=filename, packageSha256=package_hash, archiveSha256=archive_hash,
                catalogManifestSha256=hashlib.sha256(manifest).hexdigest())


def private_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o077 and info.st_nlink == 1)


def open_slot(name, flags):
    return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def new_archive(path, cleanup):
    """Only discard a file we created. Keep cleanup armed through close and verification or rename."""
    output = open(path, 'xb', opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW, 0o600))
    cleanup.callback(path.unlink, missing_ok=True)
    return output


class Baseline:
    def __init__(self, lab, directory, commit, harness, record, *, cold=False):
        self.lab, self.directory, self.commit, self.harness = lab, directory, commit, harness
        self.record = record
        self.cold = cold
        self.pending = None
        self.slot = None

    def status(self, state):
        self.record['cache'] = state
        self.lab.say('baseline', state)

    def restore(self, source, package, image, temporary):
        lab = self.lab
        if (source.commit != self.commit or source.base != self.commit
                or source.identity != dict(kind='commit', head=self.commit, commit=self.commit,
                                           tree=source.tree, dirty=False)):
            raise lab.Failed('Expected the exact clean origin/nightly baseline.')
        if not re.search(r'@sha256:[0-9a-f]{64}$', image):
            self.status('bypass-unpinned-image')
            return None
        self.inputs = recipe(lab, source, package, image)
        self.record['inputs'] = self.inputs
        if self.cold:
            self.status('cold')
            return None
        path = temporary / 'restored.tar'
        try:
            parent = self.directory.parent.lstat()
            if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o022:
                self.status('bypass-unsafe-parent')
                return None
            self.directory.mkdir(mode=0o700, exist_ok=True)
            info = self.directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                self.status('bypass-unsafe-directory')
                return None
            self.slot = self.directory / (package + '.bundle')
            if not private_file(self.slot.lstat()):
                self.slot = None
                self.status('bypass-unsafe-file')
                return None
            with ExitStack() as cleanup:
                with open(self.slot, 'rb', opener=open_slot) as stream:
                    info = os.fstat(stream.fileno())
                    if not private_file(info):
                        self.slot = None
                        self.status('bypass-unsafe-file')
                        return None
                    line = stream.readline(HEADER)
                    checksum, raw = line.split(b' ', 1)
                    if not line.endswith(b'\n') or hashlib.sha256(raw).hexdigest().encode() != checksum:
                        raise ValueError('Damaged header.')
                    header = json.loads(raw, object_pairs_hook=unique)
                    if encode(header['inputs']) != encode(self.inputs):
                        self.status('miss-inputs')
                        return None
                    origin = header['origin']
                    if (set(origin) != {'job', 'harness', 'created'}
                            or not re.fullmatch('build-[0-9a-f]{12}-' + re.escape(package), origin['job'])
                            or not re.fullmatch('[0-9a-f]{40}', origin['harness'])
                            or type(origin['created']) is not int):
                        raise ValueError('Invalid build provenance.')
                    if not 0 <= time.time() - origin['created'] < MAX_AGE:
                        self.status('miss-expired')
                        return None
                    offset = stream.tell()
                    if (info.st_size - offset > lab.BUILD_BYTES
                            or digest(stream) != header['artifact']['archiveSha256']):
                        raise ValueError('Damaged archive.')
                    stream.seek(offset)
                    # Even on a hit, send only a new sanitized copy to a new desktop.
                    with new_archive(path, cleanup) as output:
                        lab.take_private_build(stream, output, package)
                artifact = inspect_build(lab, path, self.inputs)
                if encode(artifact) != encode(header['artifact']):
                    raise ValueError('Damaged private build.')
                cleanup.pop_all()
        except FileNotFoundError:
            self.status('miss')
            return None
        except (lab.Failed, OSError, EOFError, tarfile.TarError, ValueError, TypeError, LookupError,
                RecursionError, OverflowError):
            self.status('miss-invalid')
            return None
        self.record.update(artifact=artifact, origin=origin)
        self.status('hit')
        return path

    def built(self, archive, job):
        if self.slot is None and not (self.cold and 'inputs' in self.record):
            return
        try:
            artifact = inspect_build(self.lab, archive, self.inputs)
        except (ValueError, TypeError, LookupError, RecursionError, OverflowError) as error:
            raise self.lab.Failed('Private baseline package or catalog failed verification.') from error
        origin = dict(job=job, harness=self.harness, created=int(time.time()))
        self.record.update(artifact=artifact, origin=origin)
        if not self.cold:
            self.pending = archive

    def store(self):
        if self.pending is None:
            return
        header = encode(dict(inputs=self.inputs, origin=self.record['origin'], artifact=self.record['artifact'])) + b'\n'
        # A single bounded staging file also covers interrupted writers. Readers open the old or new inode.
        staging = self.directory / 'writing'
        try:
            if (controller_digest(self.lab) != self.inputs['controllerAndChartSha256']
                    or len(header) + 65 > HEADER or self.pending.stat().st_size > self.lab.BUILD_BYTES):
                self.record['stored'] = False
                return
            fd = os.open(self.directory, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if staging.exists():
                    if not private_file(staging.lstat()):
                        raise OSError('Unsafe staging file.')
                    staging.unlink()
                with ExitStack() as cleanup:
                    with new_archive(staging, cleanup) as output, self.pending.open('rb') as stream:
                        output.write(hashlib.sha256(header).hexdigest().encode() + b' ' + header)
                        shutil.copyfileobj(stream, output)
                    staging.replace(self.slot)
                    cleanup.pop_all()
            finally:
                os.close(fd)
        except OSError:
            self.record['stored'] = False
        else:
            self.record['stored'] = True
