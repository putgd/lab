"""Add-only, bounded public evidence. Never upload the working directory or raw receipts."""
import base64
import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import urllib.error
import urllib.request

import private
import report
import screenshots

REPO = 'https://api.github.com/repos/putgd/put.gd-evidence'
SHA = r'[a-f0-9]{40}'


def record(version):
    match = re.fullmatch(r'([0-9]{2})\.([0-9]{3,4})\.[0-9]+-nightly', version)
    if not match:
        raise ValueError('Invalid release')
    month, day = divmod(int(match[2]), 100)
    date = datetime.date(2000 + int(match[1]), month, day)
    return f'records/{date}-nightly-{version.removesuffix("-nightly")}/README.md'


def api(path):
    request = urllib.request.Request(REPO + path, headers={'Authorization': 'Bearer ' + os.environ['GH_TOKEN']})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def read(path, ref='main'):
    try:
        reply = api('/contents/' + path + '?ref=' + ref)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        # A token that has lost repository access can also get a 404.
        api('/contents/README.md?ref=main')
        return None
    if reply['type'] != 'file' or reply['encoding'] != 'base64' or reply['size'] > 32768:
        raise ValueError('Unexpected evidence file')
    return base64.b64decode(reply['content']).decode()


def _append_race(error, commit, base):
    # Git can reject before sending objects, or lose the ref lock after sending them.
    if error.returncode != 1:
        return False
    for line in (error.stdout or b'').decode(errors='replace').splitlines():
        if not line.startswith(f'!\t{commit}:refs/heads/main\t'):
            continue
        status = line.split('\t', 2)[2]
        if status in ('[rejected] (fetch first)', '[rejected] (non-fast-forward)',
                      '[remote rejected] (incorrect old value provided)'):
            return True
        if status.startswith('[remote rejected] '):
            mismatch = rf"cannot lock ref 'refs/heads/main': is at {SHA} but expected {base}\b"
            return bool(re.search(mismatch, status + '\n' + (error.stderr or b'').decode(errors='replace')))
    return False


def _push_failure(error, race):
    # Keep diagnostics useful without logging arbitrary server output.
    if race:
        return 'another writer advanced main twice'
    details = (error.stderr or b'') + (error.stdout or b'')
    for needle, reason in ((b'Host key verification failed', 'SSH host verification failed'),
                           (b'Permission denied', 'permission denied'),
                           (b'[remote rejected]', 'remote rejected the update'),
                           (b'Connection reset', 'connection reset'),
                           (b'Could not resolve hostname', 'hostname lookup failed'),
                           (b'timed out', 'connection timed out')):
        if needle in details:
            return reason
    return 'unrecognized Git or SSH error'


def push(path, text, images):
    # Fetch the tip and the two directory listings. A checkout would download old recordings.
    folder = path.split('/')[1]
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9.-]+', folder) or path != f'records/{folder}/README.md':
        raise ValueError('Invalid record path')
    ssh = ('ssh -oBatchMode=yes -oIdentitiesOnly=yes -oStrictHostKeyChecking=yes '
           '-i /publisher/key -oUserKnownHostsFile=' + shlex.quote(str(Path(__file__).with_name('github_known_hosts').resolve())))
    with tempfile.TemporaryDirectory() as tmp:
        def git(*args, data=None, stderr=None):
            return subprocess.run(['git', *args], input=data, cwd=tmp, check=True, stdout=subprocess.PIPE, stderr=stderr,
                                  env={'PATH': os.environ['PATH'], 'HOME': tmp, 'GIT_SSH_COMMAND': ssh}).stdout

        def tree(entries):
            return git('mktree', '-z', '--missing', data=b''.join(entries)).strip()

        def entry(name, oid, kind=b'040000 tree'):
            return kind + b' ' + oid + b'\t' + name.encode() + b'\0'

        git('init', '-q')
        git('remote', 'add', 'origin', 'git@github.com:putgd/put.gd-evidence.git')
        git('config', 'remote.origin.promisor', 'true')
        git('config', 'remote.origin.partialclonefilter', 'tree:0')
        files = {'README.md': text.encode(), **images}
        record_tree = tree([entry(name, git('hash-object', '-w', '--stdin', data=data).strip(), b'100644 blob')
                            for name, data in files.items()])

        # A single retry may look back a few commits to prove main advanced.
        previous = None
        for depth in (1, 8):
            git('fetch', '-q', f'--depth={depth}', '--filter=tree:0', '--no-tags', 'origin', 'main')
            base = git('rev-parse', 'FETCH_HEAD').strip().decode()
            top = git('ls-tree', '-z', base).split(b'\0')[:-1]
            records = git('ls-tree', '-z', base + ':records').split(b'\0')[:-1]
            if any(e.partition(b'\t')[2] == folder.encode() for e in records):
                raise ValueError('Existing record directory')
            if previous is not None:
                old_base, old_records = previous
                if base == old_base or not old_records.issubset(records):
                    raise ValueError('Expected an append to evidence history')
                try:
                    git('merge-base', '--is-ancestor', old_base, base)
                except subprocess.CalledProcessError as error:
                    if error.returncode != 1:
                        raise
                    raise ValueError('Expected an append to evidence history') from error
            listing = tree([e + b'\0' for e in records] + [entry(folder, record_tree)])
            siblings = [e + b'\0' for e in top if e.partition(b'\t')[2] != b'records']
            root = tree(siblings + [entry('records', listing)])
            commit = git('-c', 'user.name=put.gd lab', '-c', 'user.email=lab@users.noreply.github.com',
                         'commit-tree', root, '-p', base, '-m', 'Record ' + folder).strip().decode()
            try:
                git('push', '--porcelain', 'origin', commit + ':refs/heads/main', stderr=subprocess.PIPE)
                return commit
            except subprocess.CalledProcessError as error:
                race = _append_race(error, commit, base)
                if previous is not None or not race:
                    print('Evidence push failed on attempt', 1 if previous is None else 2,
                          '-', _push_failure(error, race), file=sys.stderr)
                    raise
                previous = base, set(records)


def add(path, text, images=None):
    images = images or {}
    if len(images) > screenshots.COUNT or any(not re.fullmatch(r'[a-z0-9-]+-[a-z_]+\.webp', name)
                                             or len(data) > screenshots.LIMIT for name, data in images.items()):
        raise ValueError('Invalid screenshot set')
    return publish_record(path, text, images)


def publish_record(path, text, attachments):
    # Read back every validated attachment by its blob ID at the published commit.
    if len(text.encode()) > 32768:
        raise ValueError('Evidence exceeds the size limit')
    old = read(path)
    if old is None:
        commit = push(path, text, attachments)
    else:
        if old != text:
            raise ValueError('Conflicting evidence already exists')
        commit = api('/commits?per_page=1&path=' + path)[0]['sha']
    if not re.fullmatch(SHA, commit) or read(path, commit) != text:
        raise ValueError('Evidence read-back failed')
    if attachments:
        # Verify the Git blob IDs at this commit in one listing, without downloading the pictures again.
        entries = api('/contents/' + path.rsplit('/', 1)[0] + '?ref=' + commit)
        remote = {item['name']: item['sha'] for item in entries if item['type'] == 'file'}
        for name, data in attachments.items():
            blob = b'blob ' + str(len(data)).encode() + b'\0' + data
            if remote.get(name) != hashlib.sha1(blob).hexdigest():
                raise ValueError('Attachment read-back failed')
    return f'https://github.com/putgd/put.gd-evidence/blob/{commit}/{path}'


def compact(result, rows, local):
    """Rebuild from allowlists, including when recovering a pending publication."""
    if result.get('scheduled') is not True:
        raise ValueError('A trial cannot be published')
    if not result['release'].startswith('v') or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', result['date']):
        raise ValueError('Bad release or date')
    record(result['release'][1:])
    if not all(re.fullmatch(SHA, result[key] or '') for key in ('build', 'driver')):
        raise ValueError('Missing source identity')
    clean = {k: result[k] for k in ('release', 'date', 'build', 'driver', 'scheduled')}
    if 'published_at' in result:
        clean['published_at'] = report.publication_time(result['published_at'])
    clean.update(desktops=[], providers={})
    expected = [(f'{desktop} ({package})', local) for desktop, package in rows]
    expected.extend((d + ' (appimage)', ['long_recording']) for d in ('kubuntu', 'aurora'))
    for (name, flows), row in zip(expected, result['desktops'], strict=True):
        if row['desktop'] != name or set(row['cells']) != set(flows):
            raise ValueError('Unexpected desktop or checks')
        cells = {}
        for flow in flows:
            cell = row['cells'][flow]
            if cell['status'] not in report.MARK:
                raise ValueError('Unknown verdict')
            cells[flow] = dict(status=cell['status'])
            if cell.get('attempts'):
                first, final = cell['attempts']
                if first['status'] not in report.MARK or final['status'] != cell['status']:
                    raise ValueError('Invalid retry')
                cells[flow]['attempts'] = [dict(status=c['status']) for c in (first, final)]
        clean['desktops'].append(dict(desktop=name, cells=cells))
    if 'mcp' in result:
        if result['mcp']['status'] not in report.MARK:
            raise ValueError('Unknown verdict')
        clean['mcp'] = dict(status=result['mcp']['status'])
    for name in report.provider_names(result['providers']):
        cell = result['providers'][name]
        reason = cell['reasonCode']
        if private.STATUS[reason][0] != cell['status']:
            raise ValueError('Provider verdict mismatch')
        clean['providers'][name] = dict(status=cell['status'], reasonCode=reason)
    return clean


def render(clean, local, labels):
    lines = ['# Nightly checks for ' + clean['release'], '', 'Build ' + clean['build'],
             'Driver ' + clean['driver'], '', 'The lab ran these checks in Kubernetes desktop containers.', '',
             report.summary(clean, local, labels)]
    for row in clean['desktops']:
        for flow, cell in row['cells'].items():
            if cell.get('attempts'):
                marks = ' → '.join(report.MARK[c['status']] for c in cell['attempts'])
                lines.append(f"- {row['desktop']} · {labels[flow]} · {marks}")
    for name, cell in clean['providers'].items():
        if cell['reasonCode'] != 'passed':
            lines.append(f"- {report.NAMES[name]} · {private.STATUS[cell['reasonCode']][1]}")
    return '\n'.join(lines) + '\n'


def save(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, separators=(',', ':')))
    temp.replace(path)


def canary(root, version, previous, today, expected=None):
    """Keep Imgur daily and the drive checkout weekly between releases. No new pass history."""
    header = re.match(r'# Nightly checks for v([0-9.]+-nightly)\n\nBuild (' + SHA + r')\n', previous)
    if not header or header[1] != version or (expected is not None and header[2] != expected):
        raise ValueError('Cannot identify the previously tested build')
    print(f'no new nightly, last tested v{version}')
    day = today.isoformat()
    state = root / 'canary.json'
    if f'**v{version}** · {day}T' in previous:
        return
    latest = json.loads(state.read_text()) if state.exists() else {}
    if latest.get('day') != day:
        # Reserve the day before contacting a provider, even if the pod is interrupted.
        save(state, dict(day=day, checks={'imgur': 'unavailable'}))
        codes = private.run(version, 'imgur', header[2])
        if today.weekday() == 2:
            codes.update(private.run(version, 'drives', header[2]))
        latest = dict(day=day, checks=codes)
        save(state, latest)
    failed = [f'- {report.NAMES[k]} · {private.STATUS[v][1]}' for k, v in latest['checks'].items() if v != 'passed']
    if failed:
        body = [f'# Destination checks on {day}', '', f'Mint in Kubernetes tested v{version} at build {header[2]}.',
                'These checks ran between desktop releases.', '', *failed]
        print(add(f'records/{day}-destination-checks/README.md', '\n'.join(body) + '\n'))
        raise RuntimeError('Destination checks need attention')
    print('Destination checks passed for ' + day)


def keep_failures(root, work, version, result):
    # Keep the original failed assertion and its supporting files privately, even after a successful retry.
    for row in result['desktops']:
        for cell in row['cells'].values():
            for attempt in cell.get('attempts', [cell]):
                if attempt['status'] == 'green' or not attempt.get('receipt'):
                    continue
                folder = Path(attempt['receipt']).parent
                relative = folder.resolve().relative_to(work.resolve())
                if len(relative.parts) != 4 or relative.parts[2] != 'recipes':
                    raise ValueError('Unexpected recipe path')
                target = root / 'failures' / version / relative
                shutil.copytree(folder, target, symlinks=True)
    tools = result.get('mcp', {})
    if tools.get('status', 'green') != 'green' and tools.get('log'):
        target = root / 'failures' / version
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy(tools['log'], target)


def scheduled(root, version, rows, local, labels, run, *, expected=None):
    """Finish a pending record before starting a new release. Only the sanitized fields enter the queue."""
    root.mkdir(parents=True, exist_ok=True)
    pending = root / 'pending.json'

    def flush():
        queued = json.loads(pending.read_text())
        clean = compact(queued, rows, local)
        gallery, images = screenshots.gallery(clean, queued.get('screenshots', []), labels)
        path = record(clean['release'][1:])
        url = add(path, render(clean, local, labels) + gallery, images)
        print(url)
        with tempfile.TemporaryDirectory() as work:
            report.publish(Path(work), clean, local, labels, url)
        pending.unlink()

    if pending.exists():
        flush()
    previous = read(record(version))
    if previous is not None:
        canary(root, version, previous, datetime.datetime.now(datetime.timezone.utc).date(), expected)
        return
    with tempfile.TemporaryDirectory() as work:
        result = run(version, Path(work))
        keep_failures(root, Path(work), version, result)
        clean = compact(result, rows, local)
        if clean['release'] != 'v' + version:
            raise ValueError('Release mismatch')
        clean['screenshots'] = screenshots.sample(Path(work), result)
        print(f"Selected {len(clean['screenshots'])} screenshots for {version}")
        save(pending, clean)
    flush()
