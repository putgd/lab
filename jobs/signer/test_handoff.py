"""Smoke test the workstation transport against a disposable offline pod. Never mount publisher state."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stable

tag = 'v26.1225.1'
with tempfile.TemporaryDirectory() as folder:
    signer, fingerprint = stable.workstation(Path(sys.argv[1]), Path(folder))
    assert signer.parse_tag(tag).channel == 'stable'
    pod = stable.handoff(tag)
    subprocess.run(stable.KUBE + ['create', '--dry-run=server', '-f', '-', '-o', 'name'],
                   input=json.dumps(pod), text=True, check=True)
    spec = pod['spec']
    del spec['nodeSelector'], spec['tolerations']
    spec['securityContext']['fsGroup'] = 1000
    spec['volumes'] = [dict(name=name, emptyDir=dict(medium='Memory')) for name in ('stage', 'out')]
    spec['containers'][0]['volumeMounts'] = [dict(name=name, mountPath='/' + name) for name in ('stage', 'out')]
    stable.KUBE[-1] = 'signer-rehearsal'
    with stable.session(pod) as name:
        command = stable.KUBE + ['exec', '-i', name, '--']
        transfer = stable.Transfer(name, tag, fingerprint)
        stage = transfer.prefix
        fixture = dict(scope='live', tag=tag, stableFingerprint=fingerprint)
        subprocess.run(command + ['sh', '-ec', 'cat >/stage/manifest.json; mkdir -p /stage/workspace/tree/apt; '
                                  'echo sample >/stage/workspace/tree/apt/Release'],
                       input=json.dumps(fixture).encode(), check=True)
        assert json.loads(transfer.read('lab', stage + 'manifest.json')) == fixture
        assert transfer.read('lab', stage + 'workspace/tree/apt/Release') == b'sample\n'
        other = stable.Transfer(name, 'v26.1225.2', fingerprint)
        for request in (lambda: other.read('lab', other.prefix + 'manifest.json'),
                        lambda: transfer.read('lab', stage + 'workspace/tree/../manifest.json'),
                        lambda: transfer.write('lab', stage + 'signatures/../test.sig', b'bad')):
            try:
                request()
            except ValueError:
                continue
            raise AssertionError('Invalid request accepted')
        original = subprocess.run
        def truncate(args, *, input, check):
            return original(args, input=input[:-1], check=check, stderr=subprocess.PIPE)
        target = stage + 'signatures/apt__Release.gpg'
        data = bytes(range(256)) * 1024
        transfer.write('lab', target, data)
        try:
            subprocess.run = truncate
            transfer.write('lab', target, b'incomplete')
        except subprocess.CalledProcessError as error:
            assert b'Incomplete transfer' in error.stderr
        else:
            raise AssertionError('Partial write accepted')
        finally:
            subprocess.run = original
        assert subprocess.check_output(command + ['cat', '/out/apt__Release.gpg']) == data
        print('Pinned workstation code loaded, transport and rejection checks passed')
