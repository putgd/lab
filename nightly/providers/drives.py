"""Live checks in the only desktop holding the signed-in drive profiles."""
import hashlib
import html
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import struct
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

RECOVERY = Path.home() / '.recovery'
TERMINAL = ('completed', 'partial', 'failed', 'cancelled', 'interrupted')
CONFIRMED_DELETE = {'removed', 'already_missing'}


def destination(provider, call, setup, begin, wait):
    if provider == 'google-drive-batch':
        return google_drive_batch(call, setup, wait)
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


def _png(seed):
    raw = b''.join(b'\x00' + seed[i:i + 48] for i in range(0, 16 * 48, 48))
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 16, 16, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def _gdrive_host(url, content=False):
    try:
        p = urllib.parse.urlsplit(url)
        host = (p.hostname or '').lower()
        return (p.scheme == 'https' and p.username is None and p.port in (None, 443)
                and (host in ('drive.google.com', 'docs.google.com')
                     or (content and (host == 'drive.usercontent.google.com' or host.endswith('.googleusercontent.com')))))
    except ValueError:
        return False


class _PublicRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        return urllib.request.Request(target, headers={'Cache-Control': 'no-cache'}, method='GET') if _gdrive_host(target, True) else None


def _public_reachable(link, name, budget=30, delay=2):
    if not _gdrive_host(link) or not isinstance(name, str) or not name:
        return 'no'
    deadline = time.monotonic() + budget
    opener = urllib.request.build_opener(_PublicRedirect())
    while True:
        rem = deadline - time.monotonic()
        try:
            with opener.open(
                    urllib.request.Request(link, headers={'Cache-Control': 'no-cache'}, method='GET'),
                    timeout=max(0.1, min(25.0, rem))) as r:
                body = r.read(1024 * 1024)
                if (r.status == 200 and _gdrive_host(r.geturl(), True)
                        and name in html.unescape(body.decode('utf-8', 'replace'))):
                    return 'yes'
        except urllib.error.HTTPError as err:
            err.close()
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
            pass
        rem = deadline - time.monotonic()
        if rem <= 0:
            return 'no'
        time.sleep(min(delay, rem))


def _write_ids(path, ids):
    tmp = path.with_name(path.name + '.tmp')
    with tmp.open('w') as s:
        s.write(json.dumps({'ids': ids}, separators=(',', ':')) + '\n')
        s.flush()
        os.fsync(s.fileno())
    os.replace(tmp, path)


def _delete_exact(ids, profile, call, wait, marker):
    remaining = list(ids)
    id_set = set(ids)
    try:
        prepared = call('delete.prepare', ids=ids)
        targets = prepared.get('targets') or []
        if (not isinstance(targets, list) or len(targets) != len(ids)
                or {t.get('historyId') for t in targets if isinstance(t, dict)} != id_set):
            raise ValueError('unexpected delete targets')
        for t in targets:
            dest = (t.get('receipt') or {}).get('destination') or {}
            if dest.get('providerId') != 'google-drive' or dest.get('profileId') != profile['id']:
                raise ValueError('unexpected delete target')
        deleted = call('delete.confirm', ids=ids, acknowledgement=prepared['acknowledgement'])['deleteOperationId']
        stopped = wait(lambda: (r := call('delete.inspect', id=deleted)).get('state') in TERMINAL and r)
        status = {i['historyId']: i.get('status') for i in stopped.get('items') or []
                  if isinstance(i, dict) and isinstance(i.get('historyId'), str)}
        remaining = [hid for hid in ids if status.get(hid) not in CONFIRMED_DELETE]
        if not remaining and stopped.get('state') != 'completed':
            remaining = list(ids)
    except Exception:
        pass
    _write_ids(marker, remaining) if remaining else marker.unlink(missing_ok=True)
    return remaining


def google_drive_batch(call, setup, wait):
    profiles = [p for p in call('settings.get')['document']['profiles'] if p['provider'] == 'google-drive']
    if len(profiles) != 1:
        return 'enroll'
    profile = profiles[0]
    s = profile['settings']
    if not (profile['credentials']['mode'] == 'keychain' and s.get('shareByDefault') is True and s.get('folderId')
            and s['folderId'] != 'root' and re.fullmatch(r'/?(put[.]?gd[ _.-]*)?nightly([ _.-]*(test(s|ing)?|lab))?', s.get('folderName', ''), re.I)):
        return 'enroll'
    if not s.get('accountId') or setup(profile['id'], 'inspectAccount')['state'] != 'completed':
        return 'credentials'
    marker = RECOVERY / 'google-drive-batch'
    if marker.exists():
        try:
            data = json.loads(marker.read_text())
            ids = data.get('ids') if isinstance(data, dict) else None
        except (OSError, ValueError):
            ids = None
        valid = isinstance(ids, list) and bool(ids) and all(isinstance(i, str) and i for i in ids)
        if not valid:
            return 'cleanup'
        return 'cleanup' if _delete_exact(list(dict.fromkeys(ids)), profile, call, wait, marker) else 'pending'
    tag, paths, digests = secrets.token_hex(6), [], []
    tmp_dir = '/dev/shm' if Path('/dev/shm').is_dir() else None
    with tempfile.TemporaryDirectory(dir=tmp_dir) as folder:
        for idx in range(5):
            img = Path(folder) / f'Nightly-batch-{idx}-{tag}.png'
            raw = _png(secrets.token_bytes(16 * 48))
            img.write_bytes(raw)
            paths.append(str(img))
            digests.append(hashlib.sha256(raw).hexdigest())
        sent = call('upload.files', paths=paths, profileId=profile['id'])
        op = sent.get('operationId') or sent['operations'][0]['operationId']
        done = wait(lambda: (r := call('operation.inspect', id=op)).get('state') in TERMINAL and not r.get('settling') and r)
    items = done.get('items') or []
    item_ids = [a['id'] for i in items if isinstance(i, dict) and isinstance(a := i.get('artifact'), dict) and isinstance(a.get('id'), str) and a['id']]
    extra = []
    if len(item_ids) < 5 or done.get('state') != 'completed':
        extra = [r['id'] for r in (call('history.list', limit=100).get('records') or [])
                 if isinstance(r, dict) and r.get('operationId') == op and isinstance(r.get('id'), str) and r['id']]
    ids = list(dict.fromkeys(item_ids + extra))
    if not ids:
        return 'failed'
    _write_ids(marker, ids)
    ok = False
    try:
        raw_ids = item_ids or extra
        if done.get('state') == 'completed' and len(items) == len(raw_ids) == len(ids) == 5:
            pairs = []
            for item, hid, digest in zip(items, ids, digests):
                d = call('history.detail', id=hid)
                rc = d.get('receipt') or {}
                dest = rc.get('destination') or {}
                ref = rc.get('objectReference') or {}
                link = d.get('link') or rc.get('directUrl') or ''
                name = ref.get('name') or ''
                sha = d.get('sha256') or ref.get('sha256')
                if (item.get('uploadStatus') != 'uploaded' or d.get('operationId') != op
                        or dest.get('profileId') != profile['id'] or dest.get('providerId') != 'google-drive'
                        or d.get('shareStatus') not in (None, 'shared') or sha != digest
                        or not isinstance(name, str) or not name or not _gdrive_host(link)):
                    break
                pairs.append((link, name))
            links = [link for link, _ in pairs]
            names = [name for _, name in pairs]
            clip = done.get('clipboardText')
            if len(pairs) == len(set(links)) == len(set(names)) == 5 and (clip is None or clip.splitlines() == links):
                ok = all(_public_reachable(link, name) == 'yes' for link, name in pairs)
    except Exception:
        ok = False
    finally:
        remaining = _delete_exact(ids, profile, call, wait, marker)
    return 'cleanup' if remaining else ('passed' if ok else 'failed')
