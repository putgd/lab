#!/usr/bin/env python3
"""Build fresh desktop images on a worker. Emit a patch only after private smoke passes."""
import argparse
import datetime
import difflib
import functools
import hashlib
import json
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DIGEST = r'sha256:[0-9a-f]{64}'


def output(*args, **kwargs):
    return subprocess.check_output(args, cwd=ROOT, text=True, **kwargs).strip()


def worker(command, **kwargs):
    return output('bash', '-ec', '. images/lib.sh; "${on_worker[@]}" "$1"', 'worker', command, **kwargs)


def available():
    now = datetime.datetime.now(datetime.timezone.utc)
    if 735 <= now.hour * 60 + now.minute < 790:
        raise RuntimeError('Nightly window, retry after 13:10 UTC')
    jobs = json.loads(output('kubectl', '--context', 'lab', '-n', 'nightly', 'get', 'jobs', '-o', 'json'))
    if any(j.get('status', {}).get('active') or not j.get('status', {}).get('conditions')
           for j in jobs['items']):
        raise RuntimeError('Nightly jobs active')


def nightly():
    releases = json.loads(output('gh', 'release', 'list', '-R', 'putgd/put.gd-desktop',
                                 '--exclude-drafts', '--json', 'tagName,publishedAt'))
    return max((r for r in releases if re.fullmatch(r'v[0-9.]+-nightly', r['tagName'])),
               key=lambda r: r['publishedAt'])['tagName'][1:]


@functools.cache
def resolve(ref):
    remote = ref if '/' in ref else 'docker.io/library/' + ref
    digest = worker('set -eo pipefail; skopeo inspect --raw ' + shlex.quote('docker://' + remote)
                    + ' | sha256sum').split()[0]
    if not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError(ref)
    return ref + '@sha256:' + digest


def update_lock(folder, builder):
    available()
    lock = worker('podman run --rm -i --pull=always --entrypoint sh ' + shlex.quote(builder) +
                  """ -ec 'mkdir /src; cd /src; tar xf -; nix --extra-experimental-features "nix-command flakes" flake update nixpkgs >&2; cat flake.lock'""",
                  input=subprocess.check_output(['tar', '-C', folder, '-cf', '-', '.']))
    json.loads(lock)['nodes']['nixpkgs']['locked']['rev']
    (folder / 'flake.lock').write_text(lock + '\n')


def prepare(folder, desktop, version):
    file = folder / 'Containerfile'
    recipe = file.read_text()
    args = []
    if 'ARG PUTGD_VERSION' in recipe:
        args.append('PUTGD_VERSION=' + version)
    if folder.name in ('gnome', 'budgie', 'neon'):
        if folder.name == 'neon':
            ref = 'invent-registry.kde.org/neon/docker-images/plasma:' + (
                'unstable' if desktop == 'neon-unstable' else 'user')
        else:
            release = '44' if desktop.endswith('44') else '45'
            args.append(('FEDORA_VERSION=' if folder.name == 'gnome' else 'FEDORA=') + release)
            ref = 'registry.fedoraproject.org/fedora:' + release
        base = resolve(ref)
        args.append('BASE=' + base)
        (folder / (desktop + '.base')).write_text(base + '\n')
        if desktop == 'neon':
            recipe = re.sub('^ARG BASE=.*', 'ARG BASE=' + resolve(ref.split(':')[0] + ':user'),
                            recipe, flags=re.M)
    recipe = re.sub(r'^FROM ([^@\s$]+)(?:@' + DIGEST + r')?(?=\s|$)',
                    lambda m: m[0] if m[1] == 'scratch' else 'FROM ' + resolve(m[1]), recipe, flags=re.M)
    file.write_text(recipe)
    if folder.name == 'nixos':
        args.append('DESKTOP=' + desktop.split('-')[1])
    return args


def tags(repo):
    return json.loads(worker('skopeo list-tags --tls-verify=false docker://localhost:30500/' +
                             shlex.quote(repo)))['Tags']


def build(images, repo, live, args):
    stamp = secrets.token_hex(16)
    image = repo + ':' + hashlib.sha256(stamp.encode()).hexdigest()[:12]
    if image in live or image.split(':')[1] in tags(repo):
        raise RuntimeError('Tag already exists: ' + image)
    available()
    print('Building', image, *args, flush=True)
    options = ['--pull=always', '--no-cache', '--label', 'refresh=' + stamp]
    for arg in args + ['REFRESH=' + stamp]:
        options.extend(['--build-arg', arg])
    archive = subprocess.check_output(['tar', '-C', images, '-cf', '-', '.'])
    subprocess.run(['bash', '-euo', 'pipefail', '-c',
                    '. images/lib.sh; FILE="$1/Containerfile" build_and_push "$2" "$3"',
                    'build', repo, image, shlex.join(options)], input=archive, cwd=ROOT, check=True)
    return image


PROBE = r"""
set -e
. /etc/os-release
echo "OS $PRETTY_NAME"
if command -v dpkg-query >/dev/null; then
    dpkg-query -W -f='${Package} ${Version}\n'
elif command -v pacman >/dev/null; then
    pacman -Q
else
    rpm -qa --qf '%{NAME} %{VERSION}-%{RELEASE}\n'
fi
"""
PACKAGES = re.compile(r'OS|gnome-shell|mutter(?:-common)?|libmutter-\d+-\d+|budgie-desktop(?:-environment)?|'
                      r'budgie-core|labwc|magpie|plasma-workspace|kwin(?:-wayland|-x11|-common)?|'
                      r'cinnamon|muffin(?:-common)?|hyprland|omarchy|mesa(?:-dri-drivers)?|libgl1-mesa-dri|'
                      r'qt6-qtbase|qt6-base|libqt6core6t?64|libqt6core6|qtbase', re.I)


def versions(image):
    ref = shlex.quote('localhost:30500/' + image)
    pull = 'podman pull -q --tls-verify=false ' + ref + ' >/dev/null; '
    if image.startswith('nixos:'):
        # No activated /bin/sh or /etc until NixOS boots.
        lines = worker('set -e; ' + pull + 'podman unshare bash -ec ' + shlex.quote(
            'root=$(podman image mount "$1"); trap \'podman image unmount "$1" >/dev/null\' EXIT; '
            'ls "$root/nix/store"') + ' _ ' + ref)
        lines = re.sub(r'^[a-z0-9]{32}-(.+?)-(\d.*)$', r'\1 \2', lines, flags=re.M)
        lines = re.sub(r'^nixos-system-\S+ ', 'OS ', lines, flags=re.M)
    else:
        lines = worker('set -e; ' + pull + 'podman run --rm --network=none --entrypoint /bin/sh '
                       + ref + ' -c ' + shlex.quote(PROBE))
    result = sorted({row for row in lines.splitlines() if PACKAGES.fullmatch(row.split(' ')[0])})
    if not any(row.startswith('OS ') for row in result) or len(result) < 3:
        raise ValueError('Incomplete inventory for ' + image)
    return result


def smoke(tree, name, candidate, package):
    available()
    config = tree / 'lab.json'
    original = config.read_text()
    data = json.loads(original)
    data['desktops'][name]['image'] = candidate
    config.write_text(json.dumps(data))
    try:
        subprocess.run([tree / 'lab', 'test', '--desktop', name, '--putgd', package], cwd=tree, check=True)
    finally:
        config.write_text(original)


def refresh(tree, names, version, report):
    config = tree / 'lab.json'
    text = config.read_text()
    desktops = json.loads(text)['desktops']
    live = {d['image'] for d in desktops.values()}
    packages = tags('putgd')
    locked = False
    for name in names:
        available()
        row = desktops[name]
        package = version + '-' + row.get('checksPackage', row['package'])
        if package not in packages:
            raise RuntimeError('Stage with images/putgd.sh ' + version + ' ' + package[len(version)+1:])
        old = row['image']
        repo = old.split(':')[0]
        folder = tree / 'images' / repo
        args = prepare(folder, name, version)
        if repo == 'nixos' and not locked:
            update_lock(folder, (folder / 'Containerfile').read_text().split('FROM ')[1].split()[0])
            locked = True
        candidate = build(tree / 'images', repo, live, args)
        before, after = versions(old), versions(candidate)
        diff = list(difflib.unified_diff(before, after, old, candidate, lineterm=''))
        print('\n'.join(diff) or 'No version changes', flush=True)
        receipt = report / (name + '.json')
        record = dict(desktop=name, live=old, candidate=candidate, package=package,
                      before=before, after=after, diff=diff, args=args, passed=False)
        receipt.write_text(json.dumps(record, indent=2) + '\n')
        smoke(tree, name, candidate, 'putgd:' + package)
        record['passed'] = True
        receipt.write_text(json.dumps(record, indent=2) + '\n')
        text = text.replace('"' + old + '"', '"' + candidate + '"')
    config.write_text(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('desktop', help='desktop name or all')
    parser.add_argument('report', type=Path, help='new private output directory')
    args = parser.parse_args()
    if output('git', 'status', '--porcelain'):
        parser.error('Commit the lab checkout first')
    available()
    version = nightly()
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp)
        subprocess.run(['tar', 'xf', '-', '-C', tree], check=True,
                       input=subprocess.check_output(['git', 'archive', 'HEAD'], cwd=ROOT))
        desktops = json.loads((tree / 'lab.json').read_text())['desktops']
        names = list(desktops) if args.desktop == 'all' else [args.desktop]
        if not set(names) <= desktops.keys():
            parser.error('Unknown desktop')
        args.report.mkdir(mode=0o700)
        refresh(tree, names, version, args.report)
        patch = []
        for path in [tree / 'lab.json', *sorted((tree / 'images').rglob('*'))]:
            if path.is_file() and path.name in ('Containerfile', 'lab.json', 'flake.lock') or path.suffix == '.base':
                rel = str(path.relative_to(tree))
                old = ROOT / rel
                patch.extend(difflib.unified_diff(old.read_text().splitlines(True) if old.exists() else [],
                                                  path.read_text().splitlines(True),
                                                  'a/' + rel if old.exists() else '/dev/null', 'b/' + rel))
        (args.report / 'promotion.patch').write_text(''.join(patch))


if __name__ == '__main__':
    main()
