"""Live checks in the only desktop holding the signed-in drive profiles."""
import json
from pathlib import Path
import re
import secrets
import tempfile
import time
import urllib.error
import urllib.request


def destination(provider, call, setup, begin, wait):
    profiles = call('settings.get')['document']['profiles']
    profile, = [p for p in profiles if p['provider'] == provider]
    settings = profile['settings']
    if not (profile['credentials']['mode'] == 'keychain' and settings.get('shareByDefault') is True
            and re.fullmatch(r'/?(put[.]?gd[ _.-]*)?nightly([ _.-]*(test(s|ing)?|lab))?',
                             settings.get('folderName', ''), re.I)):
        return 'enroll'
    identity = profile['id']
    if provider == 'proton-drive':
        if (not settings.get('folderUid') or settings['folderUid'] == settings.get('accountRootUid')
                or settings.get('sharePasswordReference')):
            return 'enroll'
        if setup(identity, 'inspectAccount')['state'] != 'completed':
            return 'credentials'
        return proton(profile, call, begin, wait)
    if provider == 'google-drive':
        if not settings.get('folderId') or settings['folderId'] == 'root':
            return 'enroll'
    elif settings.get('folderPath', '').casefold() != '/' + settings['folderName'].casefold():
        return 'enroll'
    if not settings.get('accountId') or setup(identity, 'inspectAccount')['state'] != 'completed':
        return 'credentials'
    marker = begin(provider, 'testDestination')
    done = setup(identity, 'testDestination')
    answer = done.get('result') or {}
    encryption = answer.get('encrypt') or {}
    if (answer.get('cleanupStatus') not in ('removed', 'missing') or answer.get('shareCleanupStatus') == 'unconfirmed'
            or encryption.get('cleanup') in ('left', 'failed', 'unknown')):
        return 'cleanup'
    if provider == 'google-drive':
        resumable = answer.get('resumable') or {}
        if resumable.get('start') != 'ok' or resumable.get('cancel') != 'ok':
            return 'cleanup'
    marker.unlink()
    if done['state'] != 'completed' or not all(answer.get(key) is True for key in ('shareTested', 'shareVerified', 'publicReachable')):
        return 'failed'
    return 'passed'


def revoked(link):
    # Only the public token goes to the provider. The fragment key stays in the browser.
    token = link.split('#')[0].rpartition('/')[2]
    request = urllib.request.Request('https://drive.proton.me/api/drive/urls/' + token + '/info',
                                     headers={'x-pm-appversion': 'web-drive@5.2.0', 'Accept': 'application/vnd.protonmail.v1+json'})
    for _ in range(5):
        try:
            with urllib.request.urlopen(request, timeout=15):
                pass
        except urllib.error.HTTPError as error:
            if json.load(error).get('Code') == 2501:
                return True
        time.sleep(2)
    return False


def proton(profile, call, begin, wait):
    from PIL import Image
    from recipient import download

    name = 'Nightly-' + secrets.token_hex(12) + '.png'
    with tempfile.TemporaryDirectory(dir='/dev/shm') as folder:
        image = Path(folder) / name
        Image.frombytes('RGB', (48, 48), secrets.token_bytes(48 * 48 * 3)).save(image)
        original = image.read_bytes()
        marker = begin('proton-drive', name)
        sent = call('upload.files', paths=[str(image)], profileId=profile['id'])
        operation = sent.get('operationId') or sent['operations'][0]['operationId']
        ended = wait(lambda: (s := call('operation.inspect', id=operation))['state'] in
                     ('completed', 'failed', 'cancelled', 'partial', 'interrupted') and s)
    record, = [r for r in call('history.list', limit=100)['records'] if r.get('operationId') == operation]
    detail = call('history.detail', id=record['id'])
    receipt = detail['receipt']
    dest = receipt['destination']
    if (detail['operationId'] != operation or dest['profileId'] != profile['id'] or dest['providerId'] != 'proton-drive'
            or receipt['objectReference']['folderUid'] != profile['settings']['folderUid']):
        return 'cleanup'
    link = receipt.get('directUrl') or ''
    if detail.get('shareStatus') != 'shared':
        return 'cleanup'
    valid = re.fullmatch(r'https://drive\.proton\.me/urls/[A-Za-z0-9_-]+#[^\s]+', link)
    matched = False
    try:
        if valid:
            matched = download(link, original)
    finally:
        job = call('history.revokeLink', id=record['id'])['shareOperationId']
        wait(lambda: (s := call('share.inspect', id=job)).get('status', s.get('state')) not in ('pending', 'running') and s)
        last = call('history.detail', id=record['id'])
        if last.get('shareStatus') == 'revoked' and not last.get('linkAvailable') and valid and revoked(link):
            marker.unlink()
    # Proton only supports revoking links. The small private file remains in its dedicated folder.
    if marker.exists():
        return 'cleanup'
    return 'passed' if matched and ended['state'] == 'completed' else 'failed'
