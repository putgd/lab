"""Prepare a development compiler cache from the public nightly tip only."""
import argparse
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import signal

from compare import lab


def prepare(root):
    package = 'ubuntu26.04'
    repo = 'https://github.com/putgd/put.gd-desktop.git'
    ref = 'refs/heads/nightly'
    tip = lab.git('ls-remote', '--exit-code', repo, ref).split()[0]
    with tempfile.TemporaryDirectory() as tmp:
        source = lab.Source(Path(tmp), root, tip)
        if source.base != tip or source.commit != tip:
            raise lab.Failed('Fetch origin/nightly before preparing a compiler seed.')
        image = lab.build_image(source, package, pin=True)
        count, pack = source.private_input
    name = 'prepare-' + secrets.token_hex(12)
    session = lab.SessionJobs()
    lab.LOGS.mkdir(mode=0o700, parents=True)
    log = lab.LOGS / 'prepare.log'
    lab.say(package, f'preparing {tip} in {name}, log {log}')
    try:
        session.start(name, 'build', dict(lab.CONFIG['packages'][package], package=package, image=image,
                                          private=True, compilerSession=True, sourceKind='worktree', prepareSeed=True))
        pod, uid = lab.session_container(name, 'seed', None)
        with log.open('xb') as stream:
            subprocess.run([*lab.KUBECTL, 'exec', '-i', pod, '-c', 'seed', '--', 'env',
                            'COMPILER_SESSION=worktree', 'PREPARE_SEED=true', f'COMMIT={tip}',
                            f'COMMIT_COUNT={count}', f'SOURCE_TREE={source.tree}', 'bash', '/lab/build.sh'],
                           input=pack, stdout=stream, stderr=subprocess.STDOUT, timeout=3400, check=True)
        digest = log.read_text().splitlines()[-1].split()[0]
        if not re.fullmatch('[a-f0-9]{64}', digest):
            raise lab.Failed('Invalid compiler seed hash.')
        lab.session_container(name, 'seed', (pod, uid))
        lab.run(*lab.KUBECTL, 'exec', pod, '-c', 'seed', '--', 'touch', '/work/collected')
        lab.run(*lab.KUBECTL, 'wait', '--for=condition=complete', 'job/' + name, '--timeout=120s', timeout=130)
        output = lab.run(*lab.KUBECTL, 'logs', pod, '-c', 'install').decode()
        if output.split()[0] != digest:
            raise lab.Failed('Installed compiler seed differs from the requested build.')
        lab.say(package, f'public nightly {tip}, use --compiler-seed {digest}')
    finally:
        session.remove()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    for stop in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(stop, lab.stop_session)
    prepare(parser.parse_args().source)
