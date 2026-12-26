"""Offline inputs for two private Settings trials. As a script, print the one harness profile fragment."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import zipfile

TRIALS = ('appimage_update.zsync', 'appimage_update.whole')
PROFILE = 'kubuntu-kde-wayland'
FRAGMENT = f'tools/lab/surface_driver/profiles/{PROFILE}.d/zz-private-update.json'
KEY = 'RWS7rjnkpQ9EcSKAfhPmpsB9HLqrzXJx13H3nB/u0Z208V3JOU9+C0n7'
CATALOG = '55bb6816a5f6a8885f27552f65b08a7c832c49ce7314eaa937c7f2d704340ee0'  # Actions 17816657894
SUMS, SIG, BUILDS = 'SHA256SUMS', 'SHA256SUMS.minisig', 'release-builds.json'
BUNDLE = Path('/home/lab/pair/bundle.json')


def release(number, commit, tree, image, control, sums, signature, builds):
    base = f'26.1225.{number}'
    version = base + '-nightly'
    build = dict(schemaVersion=1, version=version, baseVersion=base, packageVersion=base + '~nightly',
                 gitCommit=commit, gitTree=tree, commitCount=number, dirty=False, sourceProvenance='git')
    name = f'putgd-{version}-x86_64.AppImage'
    return dict(build=build, tag='v' + version, name=name, sizes={name: 208845304, name + '.zsync': 357225},
                pins={name: image, name + '.zsync': control, SUMS: sums, SIG: signature, BUILDS: builds})


OLD = release(11792, 'b0d6bbc4a58f986d7400365a6b99a15703f74f50', '76fcc8154eda619d03bc01843a5f4e45a0b9469a',
              'c20ed539f74efd70e23a9802bc7b64897d5898c7748531fff0814c91e908141b',
              'ad3be2a74bc00803f21f5957488d0c8b474c64bca5f8e0d1c4d89a4accac4c35',
              '6ee9ea33f9d41a33ed9a144ab4af7165792a4a06d531bbc9a933bfc9c58b1a39',
              'bc454e2a914f321d8ce865f87cf70094d5806999be0b93a197c19b7b38286f53',
              'f23dcd86a159eda1452856153b7adf0a01973987fb41e339b5eeebe74766ea5b')
NEW = release(11794, '8dd91cc1a5889030fa2eb70e3f60c8d0f8a58033', 'c346e5eb1d3f09c458cb35556b285daeadc435d0',
              'ecf6b3a8a808225a6b5d8e8300250d1975b6dd50aafb63316300a2d7ac51ab6a',
              '1a716c236e6bce8f56cde0e1a97683c64e9b6d4c5df1c4f2f943af9f925b676f',
              '2d63c6b308c6a8f6144eb71a7f34b5ca0894b8e8beec78db2d2e4ea5933173c1',
              '395cff554d481d2e6371444750ec1e4c53c17776afd093dc18074e086104997f',
              '4805275d5c6338ac0cdc93320e5fcc02c51243b192d9c647be2efa654968382d')
BASE = Path('/home/lab/work/map-suite/builds') / OLD['tag']


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), 'Duplicate field')
    return dict(pairs)


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def manifest():
    # Construct solely from independent release records. The suite copies /putgd before launching.
    current = dict(build=OLD['build'], tag=OLD['tag'], sha256=OLD['pins'][OLD['name']],
                   path=str(BASE / 'x86_64.AppImage' / OLD['name']))
    assets = [dict(name=name, sha256=value, path=str(BUNDLE.parent / NEW['tag'] / name))
              for name, value in NEW['pins'].items() if name != BUILDS]
    return canonical(dict(current=current, releases=[dict(channel='nightly', version=NEW['build']['version'],
                                                         tag=NEW['tag'], build=NEW['build'], assets=assets)]))


def profile():
    return dict(updates=dict(bundle=str(BUNDLE), bundleSha256=hashlib.sha256(manifest()).hexdigest()))


def digest(path, algorithm='sha256'):
    with path.open('rb') as file:
        return hashlib.file_digest(file, algorithm).hexdigest()


def snapshot(path, dest, expected, size=None, *, limit_bytes=16 * 1024**2):
    # A passing hash covers exactly the private copy later packed, even if the cache changes.
    require(path.resolve(strict=True) == path, 'Supply absolute input paths without links')
    with open(path, 'rb', opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as src:
        info = os.fstat(src.fileno())
        limit = size or limit_bytes
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit, 'Expected bounded regular input')
        with dest.open('xb') as out:
            left = info.st_size
            while left:
                chunk = src.read(min(left, 1024**2))
                require(chunk, 'Truncated input')
                out.write(chunk)
                left -= len(chunk)
            require(not src.read(1), 'Input grew during copy')
    require((size is None or info.st_size == size) and digest(dest) == expected, 'Unexpected bytes for ' + path.name)


def control(image, url):
    data = image.with_suffix('.AppImage.zsync').read_bytes()
    head, separator, blocks = data.partition(b'\n\n')
    fields = unique([line.split(': ', 1) for line in head.decode('ascii').splitlines()])
    block = int(fields['Blocksize'])
    seq, weak, strong = map(int, fields['Hash-Lengths'].split(','))
    length = image.stat().st_size
    require(separator and fields['zsync'] == '0.6.2' and fields['Filename'] == image.name and fields['URL'] == url
            and int(fields['Length']) == length and fields['SHA-1'].lower() == digest(image, 'sha1')
            and block > 0 and min(seq, weak, strong) > 0 and len(blocks) == -(-length // block) * (weak + strong),
            'Control does not describe the pinned image')


def verify(folder, record):
    tag, name, pins = record['tag'], record['name'], record['pins']
    subprocess.run(['minisign', '-V', '-P', KEY, '-m', str(folder / SUMS), '-x', str(folder / SIG)],
                   check=True, timeout=30, capture_output=True)
    lines = (folder / SIG).read_text().splitlines()
    require(len(lines) == 4 and lines[2] == f'trusted comment: put.gd {tag} nightly', 'Wrong trusted comment')
    sums = {}
    for line in (folder / SUMS).read_text().splitlines():
        row = re.fullmatch(r'([0-9a-f]{64}) [ *]([^/\s]+)', line)
        require(row and row[2] not in sums, 'Malformed or duplicate checksum')
        sums[row[2]] = row[1]
    for key in (name, name + '.zsync', BUILDS):
        require(sums.get(key) == pins[key], 'Incorrect signed checksum for ' + key)

    builds = read(folder / BUILDS)
    receipt = builds['receipts']['appimage']
    shared = {k: v for k, v in record['build'].items() if k not in ('dirty', 'sourceProvenance')}
    identity = dict(shared, tag=tag, channel='nightly', prerelease=True)
    require(builds['schemaVersion'] == 2 and builds['assetLayout'] == 'installers-v2' and receipt['schemaVersion'] == 1
            and canonical(builds['release']) == canonical(identity)
            and receipt['format'] == 'AppImage' and receipt['architecture'] == 'x86_64'
            and canonical(receipt['build']) == canonical(record['build']), 'Release identity mismatch')
    url = f'https://pkg.put.gd/releases/{tag}/{name}'
    update = receipt['update']
    require(update['information'] == 'zsync|https://app.put.gd/dl/nightly/appimage.zsync'
            and update['zsync']['url'] == url, 'Unexpected release URLs')
    for entry, filename in ((receipt['artifact'], name), (update['zsync'], name + '.zsync')):
        require(entry['file'] == filename and entry['sha256'] == pins[filename]
                and entry['bytes'] == record['sizes'][filename], 'AppImage receipt mismatch')
    control(folder / name, url)


def catalog(source, dest):
    dest.mkdir()
    with zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        require(len(entries) <= 50000 and sum(item.file_size for item in entries) <= 1024**3, 'Oversized catalog')
        seen = set()
        for item in entries:
            name = item.filename.rstrip('/')
            path = dest / name
            kind = stat.S_IFMT(item.external_attr >> 16)
            require(name not in seen and all(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]*', s) for s in name.split('/'))
                    and kind in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG), 'Unsafe catalog entry')
            seen.add(name)
            if not item.is_dir():
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as src, path.open('xb') as out:
                    shutil.copyfileobj(src, out)
    # CI renders with the dev preset at the tagged commit. Compare source identity here.
    doc = read(dest / 'manifest.json')
    build = doc['build']
    require(doc['kind'] == 'synthetic-ui-catalog' and doc['sourceReads'] == 0 and doc['platform'] == 'offscreen'
            and build['dirty'] is False and build['gitCommit'] == OLD['build']['gitCommit']
            and build['gitTree'] == OLD['build']['gitTree'] and doc['images']
            and all(name in seen and (dest / name).is_file() for name in doc['images']), 'Wrong baseline catalog')


def prepare(inputs, scratch):
    root = scratch / 'payload'
    pair = root / 'pair'
    pair.mkdir(parents=True)
    for record, folder in ((OLD, root / 'putgd'), (NEW, pair / NEW['tag'])):
        folder.mkdir()
        for name, pin in record['pins'].items():
            snapshot(inputs / record['tag'] / name, folder / name, pin, record['sizes'].get(name))
        verify(folder, record)
    # The suite infers package type from a single putgd-* file. Send only the four served target assets.
    (root / 'putgd' / (OLD['name'] + '.zsync')).unlink()
    (pair / NEW['tag'] / BUILDS).unlink()
    (pair / BUNDLE.name).write_bytes(manifest())
    zipped = scratch / 'catalog.zip'
    snapshot(inputs / 'ui-catalog.zip', zipped, CATALOG, limit_bytes=512 * 1024**2)
    catalog(zipped, root / 'catalog')
    archive = scratch / 'inputs.tar'
    with tarfile.open(archive, 'w') as tar:
        for path in sorted(root.rglob('*')):
            item = tar.gettarinfo(str(path), str(path.relative_to(root)))
            item.uid = item.gid = 0
            item.uname = item.gname = ''
            if item.isdir():
                item.mode = 0o755
                tar.addfile(item)
            else:
                require(item.isfile(), 'Non-regular payload')
                item.mode = 0o444
                with path.open('rb') as file:
                    tar.addfile(item, file)
    return archive, digest(archive)


def check_harness(harness):
    # Leave the committed tree and its source.json intact. The profile pin is public metadata.
    with tarfile.open(fileobj=io.BytesIO(harness.bundle), mode='r:gz') as bundle:
        for name in (FRAGMENT, 'tools/lab/surface_driver/recipes/appimage_update.py',
                     'tools/lab/surface_driver/fixtures/appimage_update.py'):
            require(bundle.getmember(name).isfile(), 'Missing committed trial file')
        require(json.load(bundle.extractfile(FRAGMENT), object_pairs_hook=unique) == profile(),
                'Commit the exact private profile from appimage_trial.py')


def transfer(archive, run, command):
    path, sha = archive
    require(re.fullmatch('[0-9a-f]{64}', sha), 'Missing transfer pin')
    # The private chart waits for ready before lab-init can install or run the first image.
    script = f"""set -eu
mkdir -m 700 /private
cd /private
cat > inputs.tar
echo '{sha}  inputs.tar' | sha256sum -c -
tar -xf inputs.tar
rm -- inputs.tar
chmod 500 pair pair/{NEW['tag']}
chown -R 1000:1000 pair
test ! -e /home/lab/pair && test ! -L /home/lab/pair || exit 1
mv pair /home/lab/pair
touch ready"""
    with path.open('rb') as stream:
        run(*command, 'sh', '-ec', script, stdin=stream, timeout=600)


def fingerprint(text):
    """Match the private receipt against the exact public release text."""
    return hashlib.sha256(text.encode()).hexdigest()


def attest(folder, recipe, rows):
    plan = read(folder / 'private-plan.json')
    require(recipe in TRIALS and [r['recipe'] for r in rows] == [recipe]
            and plan['commit'] == OLD['build']['gitCommit'] and plan['sha256'] == OLD['pins'][OLD['name']]
            and plan['asset'] == 'x86_64.AppImage' and plan['catalog'] == str(BASE / 'catalog'),
            'Unexpected trial plan')
    if rows[0]['result'] != 'passed':
        return
    out = folder / 'recipes' / recipe
    terminal = read(out / 'terminal.json')
    receipt = read(out / 'receipt.json')
    interactions = receipt['interactions']
    env = receipt['environment']
    require(terminal['schemaVersion'] == 1 and type(terminal['exit_code']) is int and terminal['exit_code'] == 0
            and terminal['secret_scan'] is True and terminal['coverage_export'] is True
            and terminal['files'] == {name: digest(out / name) for name in ('receipt.json', 'coverage.json')}
            and receipt['secret_scan']['passed'] is True and not env.get('cleanup_errors')
            and all(env['coverage_export'][k] is True for k in ('published', 'scanned_before_copy', 'copy_scan_passed'))
            and env['observed_build'] == OLD['build'] and env['destination'] == 'local' and len(interactions) == 2
            and {row['interaction'] for row in interactions} == {'settings.update-install', 'settings.update-restart'}
            and all(row['functional'] == 'passed' and row['recipe'] == recipe for row in interactions),
            'Missing audited Settings interactions')
    baseline, installed, pending, restart = [read(out / (s + '.json')) for s in ('baseline', 'installed', 'pending', 'restart')]
    before, after = baseline['before'], restart['after']
    target = NEW['pins'][NEW['name']]
    require(baseline['bundle'] == profile()['updates']['bundleSha256'] and baseline['asset'] == target
            and baseline['target'] == after['build'] == NEW['build'] and before['build'] == OLD['build']
            and before['sha256'] == OLD['pins'][OLD['name']] and installed['before'] == before
            and restart['before'] == pending and installed['disk']['sha256'] == after['sha256'] == target
            and installed['channel'] == 'nightly'
            and installed['trustedCommentSha256'] == fingerprint(f"put.gd {NEW['tag']} nightly"),
            'Missing signed replacement evidence')
    for key in ('pid', 'runtime', 'mount', 'mountId', 'inode'):
        require(before[key] == pending[key] and before[key] != after[key], 'Stale restart witness')
    for witness in (before, after):
        require(witness['mode'] == 0o700 and witness['uid'] == 1000 and witness['fd1023'] == witness['mount']
                and witness['kind'].split('.')[0] == 'fuse', 'Missing private FUSE witness')
    for key in ('inode', 'mode', 'uid', 'gid'):
        require(installed['disk'][key] == after[key] and (key == 'inode' or before[key] == after[key]),
                'Installed image changed across restart')
    size = NEW['sizes'][NEW['name']]
    requests = installed['requests']
    metadata = {fingerprint(file) for file in ('nightly.json', SUMS, SIG, NEW['name'] + '.zsync')}
    image = fingerprint(NEW['name'])
    require(all([key, False, 200] in requests for key in metadata)
            and all(key in metadata or key == image for key, _, _ in requests),
            'Missing update metadata requests')
    traffic = [(partial, code) for key, partial, code in requests if key == image]
    if recipe == 'appimage_update.zsync':
        require(installed['method'] == 'zsync' and 0 < installed['receivedBytes'] * 2 < size
                and installed['reusedBytes'] > 0 and set(traffic) == {(True, 206)}, 'Missing zsync transfer')
    else:
        require(installed['method'] == 'whole' and installed['fallback'] == 'range_refused'
                and installed['receivedBytes'] >= size and traffic[:1] == [(True, 200)]
                and (False, 200) in traffic[1:], 'Missing full transfer')
    frames = read(out / 'frame-masks.json')['frames']
    for label in ('offered', 'installing', 'installed', 'updated'):
        paths = list((out / 'frames' / recipe).glob('*-' + label + '.png'))
        require(len(paths) == 1, 'Expected one Settings frame for ' + label)
        entry = frames[str(paths[0].relative_to(out))]
        require(entry['visible_pixels'] is True and entry['sha256'] == digest(paths[0]), 'Invalid Settings frame')


if __name__ == '__main__':
    print(json.dumps(profile(), indent=2))
