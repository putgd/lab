"""Prepare a development compiler cache from the public nightly tip only."""
import argparse
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import tempfile

from compare import lab


def public_tip():
    repo = 'https://github.com/putgd/put.gd-desktop.git'
    ref = 'refs/heads/nightly'
    # lab.git strips whitespace, including extra lines in a malformed reply.
    try:
        reply = lab.run('git', '-c', 'credential.helper=', 'ls-remote', '--heads', '--exit-code', repo, ref,
                        env=dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false'), timeout=30)
    except (lab.Failed, subprocess.TimeoutExpired) as error:
        raise lab.Failed('Could not read the public nightly branch.') from error
    match = re.fullmatch(rb'([a-f0-9]{40})\trefs/heads/nightly\n', reply)
    if not match:
        raise lab.Failed('Expected one public nightly branch and its full commit SHA.')
    return match[1].decode('ascii')


def build_digest(log):
    # Only the last sha256sum line matters. The preceding compiler output can be binary and large.
    with log.open('rb') as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - 256))
        match = re.search(rb'(?:^|\n)([a-f0-9]{64})  /work/seed\.tar\n\Z', stream.read(256))
    if not match:
        raise lab.Failed(f'Missing or invalid compiler seed hash. See {log}.')
    return match[1].decode('ascii')


def prepare(root):
    package = 'ubuntu26.04'
    tip = public_tip()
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
        digest = build_digest(log)
        lab.session_container(name, 'seed', (pod, uid))
        lab.run(*lab.KUBECTL, 'exec', pod, '-c', 'seed', '--', 'touch', '/work/collected', timeout=30)
        lab.run(*lab.KUBECTL, 'wait', '--for=condition=complete', 'job/' + name, '--timeout=120s', timeout=130)
        output = lab.run(*lab.KUBECTL, 'logs', pod, '-c', 'install', timeout=30)
        if output != f'{digest}  .ubuntu26.04.tar.tmp\n'.encode('ascii'):
            raise lab.Failed('Installed compiler seed differs from the requested build.')
    except subprocess.CalledProcessError as error:
        raise lab.Failed(f'Compiler seed build failed. See {log}.') from error
    except subprocess.TimeoutExpired as error:
        raise lab.Failed(f'Compiler seed preparation timed out. See {log}.') from error
    finally:
        unwinding = sys.exc_info()[0] is not None
        try:
            with lab.defer_session_stop():
                session.remove()
        except (lab.Failed, OSError, subprocess.SubprocessError, SystemExit) as error:
            # Restoring the signal mask can deliver a second stop.
            if not unwinding:
                raise
            print(f'Compiler seed cleanup: {error}', file=sys.stderr)
    lab.say(package, f'public nightly {tip}, use --compiler-seed {digest}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    os.umask(0o077)
    for stop in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(stop, lab.stop_session)
    try:
        prepare(parser.parse_args().source)
    except (lab.Failed, OSError, ValueError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
