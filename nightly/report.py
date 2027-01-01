"""A single release summary. Only known headings, verdicts and counts go to GitHub."""
import datetime
import json
import os
import re
import urllib.request

ISSUE = 'https://api.github.com/repos/putgd/put.gd-desktop/issues/1003'
MARK = {'green': '🟢', 'red': '🔴', 'not_run': '⚪', 'unsupported': '➖'}
NAMES = {'s3': 'S3', 'r2': 'R2', 'proton-drive': 'Proton Drive', 'google-drive': 'Google Drive',
         'google-drive-batch': 'Google Drive (5 files)', 'dropbox': 'Dropbox',
         'imgur': 'Imgur (anonymous)', 'b2': 'Backblaze B2', 'gcs': 'Google Cloud Storage'}


def provider_names(providers):
    # Pending reports from before newer checks omit those rows.
    skip = ({'b2', 'gcs'} if {'b2', 'gcs'}.isdisjoint(providers) else set()) | ({'google-drive-batch'} - set(providers))
    return [name for name in NAMES if name not in skip]


def publication_time(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', value):
        raise ValueError('Invalid publication time')
    datetime.datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')
    return value


def summary(result, local, labels):
    release = result['release']
    if not re.fullmatch(r'v\d+\.\d+\.\d+-nightly', release):
        raise ValueError('Invalid release')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', result['date']):
        raise ValueError('Invalid date')
    lines = [f'Release: **{release}** · {result["date"]}', '']
    # Pending records without publication metadata must render byte-for-byte as before.
    if 'published_at' in result:
        build = result.get('build')
        if not isinstance(build, str) or not re.fullmatch(r'[0-9a-f]{40}', build):
            raise ValueError('Invalid build')
        lines += [f'Published {publication_time(result["published_at"])} · Tested commit `{build}`', '']
    lines += ['### Kubernetes desktop checks', '', '| Desktop | ' + ' | '.join(labels[name] for name in local) + ' |',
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
    # Pending records from before these tests must render as before, too.
    if 'mcp' in result:
        lines += ['', '#### Tools for AI helpers (MCP)', '', f"- {MARK[result['mcp']['status']]} put.gd's own tests, on Kubuntu"]
    lines += ['', '#### Live destination tests on Mint', '']
    for provider in provider_names(result['providers']):
        lines.append(f"- {MARK[result['providers'][provider]['status']]} {NAMES[provider]}")
    lines += ['', '🟢 Passed · 🔴 Failed · ⚪ Not verified · ➖ Unsupported', '',
              'The recording checks use virtual displays. Provider checks use synthetic files.']
    repeats = [row['desktop'] for row in result['desktops'] if any(c.get('attempts') for c in row['cells'].values())]
    if repeats:
        lines += ['', 'Retried on a fresh desktop: ' + ', '.join(repeats) + '.']
    return '\n'.join(lines) + '\n'


def api(url, body=None):
    request = urllib.request.Request(url, method='PATCH' if body else 'GET', headers={'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
                                                   'Content-Type': 'application/json'},
                                     data=json.dumps({'body': body}).encode() if body else None)
    with urllib.request.urlopen(request, timeout=60) as reply:
        return json.load(reply)


def publish(folder, result, local, labels, evidence_url=None):
    body = summary(result, local, labels)
    if evidence_url:
        body += f'\n[Build, driver, retries and screenshots]({evidence_url})\n'
    (folder / 'report.md').write_text(body)
    if os.environ.get('NIGHTLY_PUBLISH') != 'yes' or (folder / 'published').exists():
        return
    if os.environ.get('NIGHTLY') != '/results/cluster' or not result.get('scheduled'):
        raise ValueError('Only scheduled results can be published')
    issue = api(ISSUE)
    if issue['title'] != 'Nightly desktop results' or issue['state'] != 'open':
        raise ValueError('Unexpected reporting issue')
    previous = re.search(r'Release: \*\*(v[0-9.]+-nightly)\*\*', issue['body'])

    def number(tag):
        return tuple(map(int, tag[1:].split('-')[0].split('.')))

    if not previous or number(previous[1]) > number(result['release']):
        raise ValueError('Refusing to overwrite a newer or unknown report')
    if issue['body'].strip() != body.strip():
        api(ISSUE, body)
    if api(ISSUE)['body'].strip() != body.strip():
        raise ValueError('Could not verify the public report')
    (folder / 'published').touch()
