"""A single release summary. Only known headings, verdicts and counts go to GitHub."""
import json
import os
import re
import urllib.request

ISSUE = 'https://api.github.com/repos/putgd/put.gd-desktop/issues/1003'
MARK = {'green': '🟢', 'red': '🔴', 'not_run': '⚪', 'unsupported': '➖'}
NAMES = {'s3': 'S3', 'r2': 'R2', 'proton-drive': 'Proton Drive', 'google-drive': 'Google Drive',
         'dropbox': 'Dropbox', 'imgur': 'Imgur (anonymous)'}


def summary(result, local, labels):
    release = result['release']
    if not re.fullmatch(r'v\d+\.\d+\.\d+-nightly', release):
        raise ValueError('Invalid release')
    lines = ['> [!NOTE]', '> 🤖 **GPT-6.3 Astra responding on behalf of Patrick Hudson**', '',
             f'### Container nightly · {release}', '', '| Desktop | ' + ' | '.join(labels[name] for name in local) + ' |',
             '| --- |' + ' --- |' * len(local)]
    for row in result['desktops']:
        if 'long_recording' in row['cells']:
            continue
        name = row['desktop']
        if not re.fullmatch(r'[a-z0-9.-]+ \([a-z0-9.-]+\)', name):
            raise ValueError('Invalid row')
        lines.append('| ' + name + ' | ' + ' | '.join(MARK[row['cells'][f]['status']] for f in local) + ' |')
    lines += ['', '#### Two-minute monitor recording under load', '']
    for row in result['desktops']:
        if 'long_recording' in row['cells']:
            if row['desktop'] not in ('kubuntu (appimage)', 'aurora (appimage)'):
                raise ValueError('Invalid recording row')
            lines.append(f"- {MARK[row['cells']['long_recording']['status']]} {row['desktop']}")
    lines += ['', '#### Live destination tests on Mint', '']
    for provider, label in NAMES.items():
        lines.append(f"- {MARK[result['providers'][provider]['status']]} {label}")
    lines += ['', '🟢 Passed · 🔴 Failed · ⚪ Not verified · ➖ Unsupported', '',
              'The recording checks use virtual displays. Provider checks use synthetic files.']
    return '\n'.join(lines) + '\n'


def api(url, body=None):
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
                                                   'Content-Type': 'application/json'},
                                     data=json.dumps({'body': body}).encode() if body else None)
    with urllib.request.urlopen(request, timeout=60) as reply:
        return json.load(reply)


def publish(folder, result, local, labels):
    body = summary(result, local, labels)
    (folder / 'report.md').write_text(body)
    if os.environ.get('NIGHTLY_PUBLISH') != 'yes' or (folder / 'published').exists():
        return
    # Never publish a manual trial or a report for an older release after a restart.
    if os.environ['NIGHTLY'] != '/results' or not result.get('scheduled'):
        raise ValueError('Only scheduled results can be published')
    if api(ISSUE)['title'] != 'Nightly desktop results':
        raise ValueError('Unexpected reporting issue')
    marker = '<!-- putgd-container-nightly-' + result['release'] + ' -->'
    page = 1
    while True:
        comments = api(f"{ISSUE}/comments?since={result['date']}&per_page=100&page={page}")
        if any(c.get('body', '').endswith(marker) for c in comments):
            break
        if len(comments) < 100:
            api(ISSUE + '/comments', body + '\n' + marker)
            break
        page += 1
    (folder / 'published').touch()
