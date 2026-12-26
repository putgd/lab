#!/usr/bin/python3
"""Check the installed files and running resident before the controller's appended smoke test."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess


def digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Missing or linked file: {path}')
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def observe(settings, root=Path('/')):
    installer = settings['installer']
    package = root / 'putgd' / installer['file']
    if list(package.parent.iterdir()) != [package] or digest(package) != installer['sha256']:
        raise ValueError('The delivered installer differs from the draft')
    image = root / 'home/lab/.local/bin/putgd.AppImage'
    if installer['package'] == 'appimage':
        for program in (root / 'usr/bin/putgd', root / 'usr/bin/putgd-cli'):
            if program.exists() or program.is_symlink():
                raise ValueError(f'Unexpected native program: {program}')
        if digest(image) != installer['sha256']:
            raise ValueError('Installed AppImage changed')
        cli = [str(image), '--cli']
    else:
        for name, expected in installer['programs'].items():
            if digest(root / name) != expected:
                raise ValueError(f'Installed {name} differs from the package receipt')
        cli = [str(root / 'usr/bin/putgd-cli')]
        if image.exists() or image.is_symlink() or shutil.which('putgd-cli') != cli[0]:
            raise ValueError('Unexpected CLI selection')
    response = json.loads(subprocess.check_output([*cli, 'ui.snapshot', '{}'], timeout=60))
    build = response['result']['build']
    if response['ok'] is not True or any(build.get(k) != v or type(build[k]) is not type(v)
                                         for k, v in settings['build'].items()):
        raise ValueError('Running resident differs from the stable build')
    print('Observed stable build', json.dumps(settings['build'], sort_keys=True), flush=True)
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


if __name__ == '__main__':
    candidate_settings = json.loads(Path('/lab-test/settings.json').read_text())
    if digest(Path('/lab-test/run').resolve()) != candidate_settings['testSha256']:
        raise ValueError('Unexpected smoke driver')
    candidate_proof = observe(candidate_settings)
