"""Use the pinned workstation signer with a temporary Kubernetes transport instead of d69 SSH."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

REVISION = '91b348f47848e5b9c65d9f5325b2ea47798195f2'
IMAGE = 'localhost:30500/signer@sha256:6c01ff82d71a478a600c5333bb8e1a2503f49e0bcb48e9e428617173ca0e1358'
KUBE = ['kubectl', '--context', 'lab', '-n', 'package-signer']


def handoff(tag):
    if not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag):
        raise ValueError('Expected a stable tag')
    stage = 'stage/live/stable/' + tag
    # The publisher alone has access to signing inputs and the rest of the repository.
    mounts = [dict(name='state', mountPath='/stage', subPath=stage, readOnly=True),
              dict(name='state', mountPath='/out', subPath=stage + '/signatures')]
    return dict(apiVersion='v1', kind='Pod',
                metadata=dict(generateName='stable-handoff-', labels=dict(app='stable-handoff')),
                spec=dict(nodeSelector={'kubernetes.io/hostname': 'lab72'},
                          tolerations=[dict(key='node-role.kubernetes.io/control-plane', operator='Exists', effect='NoSchedule')],
                          automountServiceAccountToken=False, enableServiceLinks=False, restartPolicy='Never',
                          activeDeadlineSeconds=1800, terminationGracePeriodSeconds=1,
                          securityContext=dict(runAsNonRoot=True, runAsUser=1000, runAsGroup=1000,
                                               seccompProfile=dict(type='RuntimeDefault')),
                          volumes=[dict(name='state', persistentVolumeClaim=dict(claimName='repository-state'))],
                          containers=[dict(name='handoff', image=IMAGE, command=['sleep', '1800'],
                                           volumeMounts=mounts, securityContext=dict(allowPrivilegeEscalation=False,
                                           readOnlyRootFilesystem=True, capabilities=dict(drop=['ALL'])))]))


@contextmanager
def session(pod):
    name = subprocess.run(KUBE + ['create', '-f', '-', '-o', 'name'], input=json.dumps(pod),
                          text=True, stdout=subprocess.PIPE, check=True).stdout.strip()
    try:
        subprocess.run(KUBE + ['wait', name, '--for=condition=Ready', '--timeout=90s'], check=True)
        yield name
    finally:
        subprocess.run(KUBE + ['delete', name, '--timeout=60s'], check=True)


class Transfer:
    def __init__(self, pod, tag, fingerprint):
        self.pod, self.tag, self.fingerprint = pod, tag, fingerprint
        self.prefix = f'/stage/live/stable/{tag}/'

    def read(self, host, path):
        relative = path.removeprefix(self.prefix)
        if host != 'lab' or not path.startswith(self.prefix) or not (relative == 'manifest.json' or
                re.fullmatch(r'workspace/tree/(?:[a-zA-Z0-9][a-zA-Z0-9.+_~-]*/)*[a-zA-Z0-9][a-zA-Z0-9.+_~-]*', relative)):
            raise ValueError('Unexpected staged file')
        data = subprocess.check_output(KUBE + ['exec', self.pod, '--', 'cat', '--', '/stage/' + relative])
        if relative == 'manifest.json':
            manifest = json.loads(data)
            if (manifest.get('scope'), manifest.get('tag'), manifest.get('stableFingerprint')) != (
                    'live', self.tag, self.fingerprint):
                raise ValueError('Stage does not match the requested release and installed stable key')
        return data

    def write(self, host, path, data):
        base = self.prefix + 'signatures/'
        name = path.removeprefix(base)
        if host != 'lab' or not path.startswith(base) or not re.fullmatch(
                r'[a-zA-Z0-9][a-zA-Z0-9.+_~-]*\.(InRelease|gpg|sig|minisig|rpm)', name):
            raise ValueError('Unexpected signature name')
        # Expose only complete files. A failed transfer leaves the publisher waiting.
        writer = """import os, sys, tempfile
with tempfile.NamedTemporaryFile(dir='/out', delete=False) as f:
    data = sys.stdin.buffer.read()
    if len(data) != int(sys.argv[2]):
        raise ValueError('Incomplete transfer')
    f.write(data)
    f.flush()
    os.fsync(f.fileno())
os.replace(f.name, '/out/' + sys.argv[1])
"""
        subprocess.run(KUBE + ['exec', '-i', self.pod, '--', 'python3', '-I', '-c', writer, name, str(len(data))],
                       input=data, check=True)


def workstation(repo, folder):
    def source(path):
        return subprocess.check_output(['git', '-C', str(repo), 'show', REVISION + ':' + path])

    for module in ('sign_stable', 'release_identity', 'pacman_repo', 'update_feed'):
        (folder / (module + '.py')).write_bytes(source('tools/releases/' + module + '.py'))
    public = source('packaging/linux/repo/keys/putgd-stable.asc')
    listing = subprocess.check_output(['gpg', '--homedir', str(folder), '--batch', '--with-colons', '--show-keys'],
                                      input=public)
    fingerprint = next(line.split(':')[9] for line in listing.decode().splitlines() if line.startswith('fpr:'))
    sys.path.insert(0, str(folder))
    import sign_stable
    return sign_stable, fingerprint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--desktop-repo', type=Path, required=True)
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        signer, fingerprint = workstation(args.desktop_repo, Path(folder))
        if signer.parse_tag(args.tag).channel != 'stable':
            parser.error('Only stable releases can use the workstation key')
        with session(handoff(args.tag)) as pod:
            transport = Transfer(pod, args.tag, fingerprint)
            signer.STATE = ''
            signer.HOSTS = {'lab': None}
            signer.remote_read, signer.remote_write = transport.read, transport.write
            return signer.main(['--host', 'lab', '--scope', 'live', '--tag', args.tag])


if __name__ == '__main__':
    sys.exit(main())
