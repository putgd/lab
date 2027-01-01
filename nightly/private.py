"""One private Mint desktop, for either sign-in or a scheduled check. Never a job in runs."""
import json
from pathlib import Path
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request
import sys

ROOT = Path(__file__).resolve().parents[1]
NS = 'nightly-providers'
LANES = {
    'stores': ('s3', 'r2'),
    'imgur': ('imgur',),
    'drives': ('proton-drive', 'google-drive', 'google-drive-batch', 'dropbox'),
    'b2': ('b2',),
    'gcs': ('gcs',),
}
# Leave time for desktop checks and publication if a new provider is unavailable.
LANE_DEADLINES = {'b2': 900, 'gcs': 1500}


def transfer(action):
    if action not in ('initialize', 'checkout', 'return'):
        raise ValueError('Unknown transfer')
    mounts = [dict(name='sessions', mountPath='/sessions'),
              dict(name='transfer', mountPath='/runner', readOnly=True),
              dict(name='access', mountPath='/access', readOnly=True)]
    helper = dict(name='transfer', image='localhost:30500/session-store:54c6874a2124', args=[action],
                  volumeMounts=mounts, securityContext=dict(allowPrivilegeEscalation=False,
                  capabilities=dict(drop=['ALL'], add=['CHOWN', 'DAC_OVERRIDE'])))
    volumes = [dict(name='sessions', persistentVolumeClaim=dict(claimName='sessions')),
               dict(name='transfer', configMap=dict(name='transfer')),
               dict(name='access', secret=dict(secretName='drive-access', defaultMode=0o400))]
    return dict(apiVersion='v1', kind='Pod', metadata=dict(name='providers', namespace=NS, labels={'mode': action}),
                spec=dict(automountServiceAccountToken=False, enableServiceLinks=False, restartPolicy='Never',
                          activeDeadlineSeconds=180, volumes=volumes, containers=[helper]))


def pod(version, lane='drives', enroll=False, commit=None):
    if lane not in LANES or (enroll and lane != 'drives'):
        raise ValueError('Unknown provider group')
    if not enroll and not re.fullmatch('[a-f0-9]{40}', commit or ''):
        raise ValueError('Expected a verified build')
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
    if lane in ('b2', 'gcs'):
        volumes.append(dict(name='login', secret=dict(secretName=lane + '-login', defaultMode=0o400)))
        mounts.append(dict(name='login', mountPath='/provider-login', readOnly=True))
    init = dict(name='prepare', image=image, command=['/lab-test/prepare'],
                volumeMounts=[runner, dict(name='sessions', mountPath='/sessions')])
    desktop = dict(name='desktop', image=image, command=['/lab-test/start', 'enroll' if enroll else lane, version, commit or 'enroll'],
                   securityContext=dict(capabilities=dict(add=['SYS_ADMIN', 'SYS_NICE', 'IPC_OWNER'])),
                   volumeMounts=mounts, terminationMessagePath='/verdict',
                   resources=dict(requests={'cpu': '1', 'memory': '2Gi'},
                                  limits={'memory': '6Gi', 'lab.put.gd/gpu': 1, 'lab.put.gd/fuse': 1}))
    init_containers = [init]
    if lane == 'drives':
        checkout = transfer('checkout')['spec']
        volumes.extend(checkout['volumes'][1:])
        init_containers.insert(0, checkout['containers'][0])
    if enroll:
        desktop['ports'] = [dict(name='vnc', containerPort=5900)]
    return dict(apiVersion='v1', kind='Pod', metadata=dict(name=name, namespace=NS,
                annotations={'lab.put.gd/name': 'Nightly sign-in' if enroll else 'Nightly providers'},
                labels={'mode': 'enroll' if enroll else 'check'}),
                spec=dict(automountServiceAccountToken=False, enableServiceLinks=False, restartPolicy='Never',
                          activeDeadlineSeconds=7200 if enroll else LANE_DEADLINES.get(lane, 2400),
                          terminationGracePeriodSeconds=45,
                          volumes=volumes, initContainers=init_containers, containers=[desktop]))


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


def execute(manifest):
    """Return only a successfully finished container. Leave failed checkouts for recovery."""
    created = api('POST', body=manifest)
    uid = created['metadata']['uid']
    path = '/' + created['metadata']['name']
    until = time.monotonic() + manifest['spec']['activeDeadlineSeconds'] + 180
    while time.monotonic() < until:
        current = api('GET', path)
        if current['metadata']['uid'] != uid:
            raise ValueError('Owner changed')
        status = current.get('status', {})
        if status.get('phase') == 'Failed':
            raise ValueError('Private pod failed')
        if status.get('phase') == 'Succeeded':
            done = status['containerStatuses'][0]['state']['terminated']
            if done['exitCode']:
                raise ValueError('Private container failed')
            api('DELETE', path, dict(preconditions=dict(uid=uid)))
            for _ in range(60):
                try:
                    api('GET', path)
                except urllib.error.HTTPError as error:
                    if error.code == 404:
                        return done
                    raise
                time.sleep(1)
            raise ValueError('Private pod did not retire')
        time.sleep(3)
    raise TimeoutError()


def run(version, lane, commit):
    """Only the matching desktop can release the loan. Write back before accepting any pass."""
    unavailable = dict.fromkeys(LANES[lane], 'unavailable')
    if not commit:
        return unavailable
    try:
        done = execute(pod(version, lane, commit=commit))
        if lane == 'drives':
            execute(transfer('return'))
        result = json.loads(done['message'])
        if result['build'] != commit or set(result['checks']) != set(LANES[lane]):
            return unavailable
        if any(code not in STATUS for code in result['checks'].values()):
            return unavailable
        return result['checks']
    except (KeyError, ValueError, TypeError, IndexError, OSError):
        return unavailable


if __name__ == '__main__':
    manifest = transfer('return') if sys.argv[1] == 'return' else pod(sys.argv[1], enroll=True)
    subprocess.run(['kubectl', '--context', 'lab', 'create', '-f', '-'],
                   input=json.dumps(manifest), text=True, check=True)
