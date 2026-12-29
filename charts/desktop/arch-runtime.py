#!/usr/bin/env python3
"""Check relocations against Omarchy's runtime, including optional host symbols."""

import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

VERSIONS = ('qt6-base', 'layer-shell-qt', 'gstreamer')
HOSTS = {
    '/usr/lib/caja/extensions-2.0/libputgd-caja.so': ('caja', 'libcaja-extension.so.1'),
    '/usr/lib/nautilus/extensions-4/libputgd-nautilus.so': ('libnautilus-extension', 'libnautilus-extension.so.4'),
}
LINK_ERROR = re.compile(r'not found|undefined symbol|relocation error')


def dynamic_elf(path):
    with path.open('rb') as stream:
        header = stream.read(64)
        if not header.startswith(b'\x7fELF'):
            return False
        endian = {1: '<', 2: '>'}[header[5]]
        if header[4] == 2:
            offset, = struct.unpack_from(endian + 'Q', header, 32)
            entry, count = struct.unpack_from(endian + 'HH', header, 54)
        elif header[4] == 1:
            offset, = struct.unpack_from(endian + 'I', header, 28)
            entry, count = struct.unpack_from(endian + 'HH', header, 42)
        else:
            raise ValueError(f'Unsupported ELF header in {path}')
        if count and entry < 4:
            raise ValueError(f'Bad program headers in {path}')
        for i in range(count):
            stream.seek(offset + i * entry)
            kind, = struct.unpack(endian + 'I', stream.read(4))
            if kind == 2:  # PT_DYNAMIC
                return True
        return False


def missing_host_libraries(folder):
    libraries = {path: Path('/usr/lib') / soname for path, (_, soname) in HOSTS.items()}
    missing = [(path, pkg, soname) for path, (pkg, soname) in HOSTS.items() if not libraries[path].is_file()]
    if not missing:
        return libraries

    cache = folder / 'cache'
    cache.mkdir()
    config = folder / 'pacman.conf'
    # The installed put.gd hook adds a release feed. Only the distro repositories
    # supply these optional host libraries. Keep their signature settings.
    config.write_text(re.sub(r'^\s*Include\s*=\s*/etc/pacman\.d/putgd\.conf\s*$', '',
                             Path('/etc/pacman.conf').read_text(), flags=re.M))
    packages = [pkg for _, pkg, _ in missing]
    subprocess.run(['pacman', '--config', str(config), '--cachedir', str(cache),
                    '--noconfirm', '-Syw', *packages], check=True, stdout=sys.stderr, timeout=120)
    for path, pkg, soname in missing:
        archives = [archive for archive in cache.glob('*.pkg.tar.*') if not archive.name.endswith('.sig')
                    and subprocess.check_output(['pacman', '-Qpq', str(archive)], text=True,
                                                stderr=subprocess.DEVNULL).strip() == pkg]
        archive, = archives
        members = subprocess.check_output(['bsdtar', '-tf', str(archive)], text=True).splitlines()
        member, = (m for m in members if re.fullmatch(r'usr/lib/' + re.escape(soname) + r'(\.[0-9]+)+', m))
        with (folder / soname).open('xb') as library:
            subprocess.run(['bsdtar', '-xOf', str(archive), member], stdout=library, check=True)
        (folder / soname).chmod(0o644)
        libraries[path] = folder / soname
    return libraries


def relocations():
    paths = subprocess.check_output(['pacman', '-Qql', 'putgd'], text=True).splitlines()
    with tempfile.TemporaryDirectory(prefix='arch-link-') as temp:
        folder = Path(temp)
        folder.chmod(0o755)  # Only the probe's unprivileged loader needs to read the extracted libraries.
        libraries = missing_host_libraries(folder)
        problems, count = [], 0
        for name in paths:
            path = Path(name)
            if not path.is_file() or not dynamic_elf(path):
                continue
            environment = ['env', '-i', 'PATH=/usr/bin', 'LC_ALL=C']
            if name in libraries:
                environment.append(f'LD_PRELOAD={libraries[name]}')
            result = subprocess.run(['runuser', '-u', 'lab', '--', *environment, 'ldd', '-r', name],
                                    capture_output=True, text=True, timeout=20)
            count += 1
            output = result.stdout + result.stderr
            if (result.returncode or LINK_ERROR.search(output) or 'not a dynamic executable' in output
                    or 'statically linked' in output):
                problems.append(name)
                print(f'{name}\n{output}', file=sys.stderr)
    if problems or not count:
        raise ValueError(f'Unresolved Arch runtime dependencies in {len(problems)} of {count} ELF files.')
    return count


def versions():
    return dict(line.split() for line in subprocess.check_output(['pacman', '-Q', *VERSIONS],
                                                                text=True).splitlines())


if __name__ == '__main__':
    try:
        builder_path = Path('/putgd/arch-builder.json')
        receipt = {'desktop': versions(), 'elfFiles': relocations()}
        if builder_path.is_file():
            receipt['builder'] = json.loads(builder_path.read_bytes())
        print(json.dumps(receipt))
    except (OSError, ValueError, KeyError, struct.error, subprocess.SubprocessError) as error:
        sys.exit(f'Arch compatibility could not run: {error}')
