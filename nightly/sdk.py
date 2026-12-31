"""Keeps put.gd's finished AWS SDK in the lab's registry, so that `lab verify unit` doesn't build it every time.

The idle queue calls this before a round. Nobody has to look after it: when nightly has a new pin or CI a new test
image, the registry has no SDK for them. Checks then build their own, and this builds the missing one from the public
nightly branch, with put.gd's own scripts. The job that builds has no login. Only the controller pushes, and only its
login may write there: that of the package builds, which run any branch, can't. No check can reach the job either. Who
may start jobs in the lab could change the SDK while it is built, and all checks would use that one until the next pin or
image. Nothing that is released is built from it.
"""
import contextlib
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request

REPOSITORY = 'putgd/put.gd-desktop'
AGAIN = 12 * 3600   # after a failure. A broken pin would otherwise cost every round its first minutes.


class Nightly:
    """The files of the public nightly branch, as lab.build_image and lab.sdk_image read them."""
    def __init__(self, lab):
        reply = lab.run('git', 'ls-remote', '--exit-code', f'https://github.com/{REPOSITORY}.git', 'refs/heads/nightly',
                        timeout=30).decode()
        self.commit = re.fullmatch(r'([0-9a-f]{40})\trefs/heads/nightly\n', reply)[1]

    def blob(self, path):
        with urllib.request.urlopen(f'https://raw.githubusercontent.com/{REPOSITORY}/{self.commit}/{path}', timeout=30) as reply:
            return reply.read()


def build(lab, remove, source, image, archive):
    name, digest = f'verify-{lab.RUN}-sdk', []      # lab.pod waits fifteen minutes for a place

    def ready(line):
        digest.extend(re.findall('^== Ready ([0-9a-f]{64})$', line))
        return bool(digest)
    try:
        lab.start(name, 'sdk', dict(image=image, commit=source.commit))
        where = lab.pod(name, 'sdk')
        lab.follow(name, lab.LOGS / 'sdk.log', ready)
        if not digest:
            raise lab.Failed('The AWS SDK did not build:\n' + (lab.LOGS / 'sdk.log').read_text(errors='replace')[-4000:])
        with archive.open('wb') as out:
            subprocess.run([*lab.KUBECTL, 'exec', where, '--', 'cat', '/work/sdk.tar.gz'], stdout=out, stderr=subprocess.PIPE,
                           check=True, timeout=300)
    finally:
        remove(lab, [name])
    if hashlib.sha256(archive.read_bytes()).hexdigest() != digest[0]:
        raise lab.Failed('The AWS SDK arrived damaged')


def refresh(lab, remove, state):
    """One line about what it did, or None when the registry has the SDK already. REMOVE deletes jobs, as idle.remove."""
    source = Nightly(lab)
    image = lab.build_image(source, 'linux-26.04', pin=True)
    tag, failed = lab.sdk_image(source, image), state / 'sdk-failed'
    if not tag or lab.has_sdk(tag):
        return None
    with contextlib.suppress(FileNotFoundError):
        if failed.read_text() == tag and time.time() - failed.stat().st_mtime < AGAIN:
            return None
    failed.write_text(tag)
    began, logs = time.monotonic(), lab.LOGS
    with tempfile.TemporaryDirectory(prefix='sdk-') as tmp, open(os.devnull, 'w') as quiet:
        archive = Path(tmp) / 'sdk.tar.gz'
        try:
            lab.LOGS = Path(tmp)
            with contextlib.redirect_stdout(quiet), contextlib.redirect_stderr(quiet):      # it may name a machine
                build(lab, remove, source, image, archive)
        finally:
            lab.LOGS = logs
        subprocess.run(['crane', 'append', '--oci-empty-base', '--insecure', '-f', archive, '-t',
                        f"{lab.CONFIG['registry']}/{tag}"], check=True, timeout=300, capture_output=True)
    if not lab.has_sdk(tag):
        raise lab.Failed('The registry did not keep the AWS SDK')
    failed.unlink()
    return f'New AWS SDK for the unit checks: {tag}, {time.monotonic() - began:.0f} s'
