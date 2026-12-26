"""Bind a private desktop to the current compiler's validated sidecars."""
import hashlib
import io
import json
import tarfile

from baseline import encode, unique


def harness_digest(harness):
    with tarfile.open(fileobj=io.BytesIO(harness.bundle), mode='r:gz') as tar:
        note = json.load(tar.extractfile('tools/lab/map_suite/source.json'), object_pairs_hook=unique)
    if note['commit'] != harness.commit:
        raise ValueError('Bundle revision changed')
    data = ''.join('%s %s\n' % pair for pair in sorted(note['files'].items()))
    return hashlib.sha256(data.encode()).hexdigest()


def admission(lab, harness, settings, artifact):
    source = settings['privateSource']
    build = artifact['build']
    native = {'DEB': 'deb', 'RPM': 'rpm'}[lab.CONFIG['packages'][source['package']]['format']]
    if (source['kind'] != 'worktree' or source['comparisonTheme'] != 'dark'
            or source['commit'] != build['gitCommit'] or source['tree'] != build['gitTree']
            or source['harness'] != harness.commit or settings['red'] is not False
            or ',' in settings['recipes'] or 'publishedNightly' in settings):
        raise lab.Failed('Expected one trusted private candidate.')
    request = dict(mode='private-inventory-v1', side='after', destination='local', host='container',
                   desktop=settings['profile'], recipe=settings['recipes'], tag='private-' + source['commit'],
                   privateSource=source, package=native, asset=f"{source['package']}-x86_64.{native}",
                   sha256=artifact['packageSha256'], synthetic=True, red=False, publish=False, release=False)
    proof = dict(request=request, inventoryTreeSha256=artifact['inventoryTreeSha256'], build=build,
                 harnessFiles=harness_digest(harness), files=artifact['files'])
    return dict(proof=proof, sha256=hashlib.sha256(encode(proof)).hexdigest())


def verify(lab, harness, settings, artifact, plan, done, receipt, terminal):
    expected = admission(lab, harness, settings, artifact)
    if (encode(settings.get('inventory')) != encode(expected)
            or any(record.get('inventorySha256') != expected['sha256']
                   for record in (plan, done, receipt['environment'], terminal))):
        raise lab.Failed('The desktop did not attest the selected private inventory.')
