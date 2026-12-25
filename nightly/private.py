"""One private Mint desktop, for either sign-in or a scheduled check. Never a job in runs."""
import json
from pathlib import Path
import re
import ssl
import subprocess
import time
import urllib.request
import sys

ROOT = Path(__file__).resolve().parents[1]
NS = 'nightly-providers'
LANES = {'stores': ('s3', 'r2'), 'imgur': ('imgur',), 'drives': ('proton-drive', 'google-drive', 'dropbox')}


def pod(version, lane='drives', enroll=False):
    if lane not in LANES or (enroll and lane != 'drives'):
        raise ValueError('Unknown provider group')
    name = 'providers' if lane == 'drives' else lane
    if not re.fullmatch(r'\d+\.\d+\.\d+-nightly', version):
        raise ValueError('Expected a nightly version')
    config = json.loads((ROOT / 'lab.json').read_text())
    registry = 'localhost:' + config['registry'].split(':')[-1] + '/'
    image = registry + config['desktops']['mint']['image']
    volumes = [
        dict(name='sessions', persistentVolumeClaim=dict(claimName='sessions' if lane == 'drives' else lane)),
        dict(name='runner', configMap=dict(name='runner', defaultMode=0o555)),
        dict(name='shm', emptyDir=dict(medium='Memory', sizeLimit='1Gi')),
        dict(name='marks', downwardAPI=dict(items=[dict(path='off', fieldRef=dict(fieldPath='metadata.name'))])),
        dict(name='release', image=dict(reference=registry + 'putgd:' + version + '-ubuntu24.04')),
    ]
    runner = dict(name='runner', mountPath='/lab-test', readOnly=True)
    mounts = [runner, dict(name='release', mountPath='/putgd', readOnly=True), dict(name='shm', mountPath='/dev/shm'),
              dict(name='marks', mountPath='/etc/putgd/version-count-off', subPath='off')]
    for folder, path in [('config', '.config/putgd'), ('data', '.local/share/putgd'),
                         ('keyrings', '.local/share/keyrings'), ('recovery', '.recovery')]:
        mounts.append(dict(name='sessions', subPath=folder, mountPath='/home/lab/' + path))
    if lane == 'stores':
        volumes.append(dict(name='stores', secret=dict(secretName='object-stores', defaultMode=0o400)))
        mounts.append(dict(name='stores', mountPath='/stores', readOnly=True))
    init = dict(name='prepare', image=image, command=['/lab-test/prepare'],
                volumeMounts=[runner, dict(name='sessions', mountPath='/sessions')])
    desktop = dict(name='desktop', image=image, command=['/lab-test/start', 'enroll' if enroll else lane, version],
                   securityContext=dict(capabilities=dict(add=['SYS_ADMIN', 'SYS_NICE', 'IPC_OWNER'])),
                   volumeMounts=mounts, terminationMessagePath='/verdict',
                   resources=dict(requests={'cpu': '1', 'memory': '2Gi'},
                                  limits={'memory': '6Gi', 'lab.put.gd/gpu': 1, 'lab.put.gd/fuse': 1}))
    if enroll:
        desktop['ports'] = [dict(name='vnc', containerPort=5900)]
    return dict(apiVersion='v1', kind='Pod', metadata=dict(name=name, namespace=NS,
                annotations={'lab.put.gd/name': 'Nightly sign-in' if enroll else 'Nightly providers'},
                labels={'mode': 'enroll' if enroll else 'check'}),
                spec=dict(automountServiceAccountToken=False, enableServiceLinks=False, restartPolicy='Never',
                          activeDeadlineSeconds=7200 if enroll else 2400, terminationGracePeriodSeconds=45,
                          volumes=volumes, initContainers=[init], containers=[desktop]))


STATUS = {
    'passed': ('green', ''),
    'pending': ('not_run', 'Earlier cleanup needs verification'),
    'cleanup': ('red', 'Cleanup unconfirmed, further uploads paused'),
    'setup': ('not_run', 'Provider setup did not finish'),
    'credentials': ('not_run', 'Could not load the test login'),
    'enroll': ('not_run', 'Sign in to the test account'),
    'challenge': ('not_run', 'Imgur requested a person check or rate-limited this network'),
    'failed': ('red', 'Provider verification failed'),
    'unavailable': ('not_run', 'Private desktop unavailable or busy'),
    'disabled': ('not_run', 'Live checks disabled for this trial'),
}


def api(method, suffix='', body=None):
    # The controller's service account can launch pods in this namespace. Its runs kubeconfig cannot.
    root = Path('/var/run/secrets/kubernetes.io/serviceaccount')
    url = f'https://kubernetes.default.svc/api/v1/namespaces/{NS}/pods' + suffix
    request = urllib.request.Request(url, method=method, headers={
        'Authorization': 'Bearer ' + (root / 'token').read_text().strip(), 'Content-Type': 'application/json'},
        data=json.dumps(body).encode() if body else None)
    with urllib.request.urlopen(request, context=ssl.create_default_context(cafile=str(root / 'ca.crt')), timeout=25) as response:
        return json.load(response)


def run(version, lane, commit):
    """A single named pod excludes sign-in and other runs. Never replace or stop a different owner."""
    unavailable = dict.fromkeys(LANES[lane], 'unavailable')
    try:
        created = api('POST', body=pod(version, lane))
        uid = created['metadata']['uid']
        path = '/' + created['metadata']['name']
        until = time.monotonic() + 2600
        while time.monotonic() < until:
            current = api('GET', path)
            if current['metadata']['uid'] != uid:
                return unavailable
            status = current['status']
            if status['phase'] in ('Succeeded', 'Failed'):
                api('DELETE', path, dict(preconditions=dict(uid=uid)))
                if status['phase'] != 'Succeeded':
                    return unavailable
                done = status['containerStatuses'][0]['state']['terminated']
                result = json.loads(done['message'])
                if done['exitCode'] or not commit or result['build'] != commit:
                    return unavailable
                return {key: value if value in STATUS else 'unavailable' for key in LANES[lane]
                        for value in [result['checks'].get(key)]}
            time.sleep(3)
    except (KeyError, ValueError, TypeError, IndexError, OSError):
        pass
    return unavailable


if __name__ == '__main__':
    subprocess.run(['kubectl', '--context', 'lab', 'create', '-f', '-'],
                   input=json.dumps(pod(sys.argv[1], enroll=True)), text=True, check=True)
