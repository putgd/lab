"""Exclusive checkout and return. Only this short-lived helper has a Secrets Manager identity."""
import base64
import json
import os
from pathlib import Path
import sys
import time
import uuid

SECRET = 'putgd-lab/nightly-drive-sessions'
FILES = ('config/config.json', 'keyrings/default', 'keyrings/login.keyring')
DRIVES = {'proton-drive', 'dropbox', 'google-drive'}


def require(ok):
    if not ok:
        raise RuntimeError('Session transfer refused')


def decode(value):
    data = json.loads(value)
    require(data['schema'] == 1 and data['state'] == 'ready' and set(data['files']) == set(FILES))
    files = {key: base64.b64decode(raw, validate=True) for key, raw in data['files'].items()}
    profiles = json.loads(files[FILES[0]])['profiles']
    require(len(profiles) == 3 and {p['provider'] for p in profiles} == DRIVES)
    require(all(p['credentials']['mode'] == 'keychain' for p in profiles))
    require(files[FILES[1]].strip() == b'login' and files[FILES[2]])
    return files


def snapshot(root):
    files = {}
    for name in FILES:
        path = root / name
        require(not path.parent.is_symlink() and not path.is_symlink() and path.is_file())
        require(path.stat().st_uid == 1000 and path.stat().st_nlink == 1 and path.stat().st_size <= 65536)
        files[name] = base64.b64encode(path.read_bytes()).decode()
    value = json.dumps(dict(schema=1, state='ready', files=files)).encode()
    require(len(value) <= 65536)
    decode(value)
    return value


def write(path, data, uid=0):
    require(not path.parent.is_symlink() and not path.exists() and not path.is_symlink())
    with path.open('xb') as stream:
        stream.write(data)
        os.fchown(stream.fileno(), uid, uid)
        stream.flush()
        os.fsync(stream.fileno())


def current(client):
    row = client.get_secret_value(SecretId=SECRET, VersionStage='AWSCURRENT')
    return row['VersionId'], row['SecretBinary']


def move(client, old, new, value):
    # Concurrent callers can stage different versions, but only one can move the same AWSCURRENT.
    client.put_secret_value(SecretId=SECRET, ClientRequestToken=new, VersionStages=['LABNEXT'], SecretBinary=value)
    client.update_secret_version_stage(SecretId=SECRET, VersionStage='AWSCURRENT',
                                       MoveToVersionId=new, RemoveFromVersionId=old)
    confirm(client, new, value)


def confirm(client, version, value):
    for _ in range(12):
        if current(client) == (version, value):
            return
        time.sleep(2)
    raise RuntimeError('Could not verify current version')


def transfer(client, root, action):
    owner = root / '.checkout'
    new = uuid.uuid4().hex
    if action == 'checkout':
        require(not owner.exists() and all(not (root / name).exists() for name in FILES))
        old, saved = current(client)
        files = decode(saved)  # an outstanding loan has no files
        busy = json.dumps(dict(schema=1, state='checked-out', source=old)).encode()
        write(owner, new.encode())
        move(client, old, new, busy)
        for name, data in files.items():
            write(root / name, data, 1000)
        require(snapshot(root) == saved)
        return
    saved = snapshot(root)
    if action == 'initialize':
        require(not owner.exists())
        versions = client.describe_secret(SecretId=SECRET).get('VersionIdsToStages', {})
        if versions:
            # The initial write already became current but read-back or local cleanup was interrupted.
            require(len(versions) == 1 and 'AWSCURRENT' in next(iter(versions.values())))
            new = next(iter(versions))
        else:
            # Secrets Manager makes the first version current even with an explicit staging label.
            client.put_secret_value(SecretId=SECRET, ClientRequestToken=new, VersionStages=['LABNEXT'], SecretBinary=saved)
        confirm(client, new, saved)
    else:
        require(action == 'return' and owner.is_file() and not owner.is_symlink())
        old, held = current(client)
        require(old == owner.read_text() and json.loads(held)['state'] == 'checked-out')
        move(client, old, new, saved)
    # The disk is a recovery copy until read-back succeeds. Never remove a changed file.
    require(snapshot(root) == saved)
    for name in FILES:
        (root / name).unlink()
    if action == 'return':
        owner.unlink()


if __name__ == '__main__':
    import boto3
    os.umask(0o077)
    try:
        client = boto3.client('secretsmanager', region_name='us-east-2',
                              aws_access_key_id=Path('/access/id').read_text(),
                              aws_secret_access_key=Path('/access/secret').read_text())
        transfer(client, Path('/sessions'), sys.argv[1])
    except Exception as error:
        code = getattr(error, 'response', {}).get('Error', {}).get('Code')
        print('Session transfer stopped:', code if code in ('AccessDeniedException', 'InvalidParameterException',
              'InvalidRequestException', 'ResourceNotFoundException') else type(error).__name__)
        raise SystemExit(1) from None
