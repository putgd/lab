"""Dispatch the existing Nightly workflow once. Desktops independently wait for its public packages."""
from pathlib import Path
from typing import NamedTuple
import base64
import gzip
import http.client
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request

REPO = 'putgd/put.gd-desktop'
API = 'https://api.github.com/repos/' + REPO
DISPATCH = '/actions/workflows/nightly.yml/dispatches'
TAG = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+-nightly')


class Release(NamedTuple):
    version: str
    sha: str
    published_at: str


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class TemporaryFailure(Exception):
    pass


class FailedCI(RuntimeError):
    pass


def api(path, token):
    headers = {'Accept-Encoding': 'gzip', 'Accept': 'application/vnd.github+json'}
    if token:
        if not re.fullmatch(r'[!-~]+', token):
            raise ValueError('Malformed GitHub credential')
        headers['Authorization'] = 'Bearer ' + token
    body = None
    if path == DISPATCH:
        headers['Content-Type'] = 'application/json'
        body = b'{"ref":"nightly"}'
    request = urllib.request.Request(API + path, data=body, headers=headers)
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
            if body is not None:
                if response.status not in (200, 204):
                    raise RuntimeError('Unexpected workflow dispatch status')
                return
            stream = gzip.GzipFile(fileobj=response) if response.headers.get('Content-Encoding') == 'gzip' else response
            return json.loads(stream.read(8 * 1024 * 1024))
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404 and path.startswith(('/releases/tags/', '/git/ref/tags/')):
            return None
        limited = error.code == 403 and (error.headers.get('X-RateLimit-Remaining') == '0'
                                         or error.headers.get('Retry-After') is not None)
        if error.code < 500 and error.code != 429 and not limited:
            raise RuntimeError(f'GitHub request refused ({error.code})') from None
    except (OSError, http.client.HTTPException, EOFError):
        pass
    raise TemporaryFailure('Could not confirm the GitHub response')


def commit(ref, token):
    data = api('/git/ref/' + ref, token)
    if data is None and ref.startswith('tags/'):
        return None
    obj = data['object']
    if data['ref'] != 'refs/' + ref or obj['type'] != 'commit' or not re.fullmatch('[0-9a-f]{40}', obj['sha']):
        raise ValueError('Invalid nightly reference')
    return obj['sha']


def remind_harness_pin(reviewed):
    """Compare with the app's nightly branch without running any code from it."""
    try:
        data = api('/contents/tools/maintenance/harness.py?ref=nightly', os.environ.get('GH_TOKEN'))
        if data['encoding'] != 'base64':
            raise ValueError('Unknown file encoding')
        source = base64.b64decode(data['content'].replace('\n', ''), validate=True).decode('utf-8')
        nightly_pin, = re.findall(r"^PIN = '([0-9a-f]{40})'$", source, re.MULTILINE)
    except (TemporaryFailure, RuntimeError, OSError, KeyError, TypeError, AttributeError, ValueError):
        print('Could not compare the reviewed harness pin with put.gd nightly', flush=True)
        return
    if reviewed != nightly_pin:
        print(f'Harness pin differs from put.gd nightly (lab {reviewed}, app {nightly_pin}). '
              'Review the difference before updating nightly/harness.rev.', flush=True)


def require_green(sha, token):
    runs = api('/actions/workflows/ci.yml/runs?event=push&branch=nightly&head_sha=' + sha, token)['workflow_runs']
    if not runs:
        raise TemporaryFailure('Missing nightly push CI')
    run = max(runs, key=lambda item: item['run_number'])
    if (run['path'] != '.github/workflows/ci.yml' or run['head_sha'] != sha
            or run['event'] != 'push' or run['head_branch'] != 'nightly'
            or run['repository']['full_name'] != REPO or run['head_repository']['full_name'] != REPO):
        raise RuntimeError('Unexpected nightly push CI run')
    if run['status'] in ('requested', 'waiting', 'pending', 'queued', 'in_progress') and run['conclusion'] is None:
        raise TemporaryFailure('Nightly push CI is pending')
    if run['status'] != 'completed' or run['conclusion'] != 'success':
        raise FailedCI('Nightly push CI has not passed')
    path = f"/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100"
    listing = api(path, token)
    jobs = [item for item in listing['jobs'] if item['name'] == 'CI']
    if (listing['total_count'] != len(listing['jobs']) or len(jobs) != 1 or jobs[0]['head_sha'] != sha
            or jobs[0]['status'] != 'completed' or jobs[0]['conclusion'] != 'success'):
        raise FailedCI('Missing successful CI job for this attempt')


def nightly_status(sha, token):
    """Return the public version and whether a dispatch is needed."""
    version = public_version(sha, token)
    if version:
        return version, False
    runs = api('/actions/workflows/nightly.yml/runs?branch=nightly&head_sha=' + sha, token)['workflow_runs']
    return None, all(run['status'] == 'completed' for run in runs)


def packages(version):
    base = 'putgd-' + version + '-'
    return {'SHA256SUMS', 'release-builds.json', base + 'x86_64.AppImage', base + 'archlinux-x86_64.pkg.tar.zst',
            *(base + name + '-x86_64.deb' for name in ('ubuntu24.04', 'ubuntu26.04', 'debian13')),
            *(base + name + '-x86_64.rpm' for name in ('fedora44', 'fedora45'))}


def latest_public(token, required_sha=None):
    # Drafts and separate source releases can fill a page ahead of the nightly.
    # Keep the common case small while waiting for publication.
    for page in range(1, 11):
        releases = api(f'/releases?per_page=10&page={page}', token)
        recent = [r for r in releases if TAG.fullmatch(r.get('tag_name') or '') and r['published_at']
                  and r['draft'] is False and r['prerelease'] is True]
        for release in sorted(recent, key=lambda r: r['published_at'], reverse=True):
            found = published_release(release, token, required_sha)
            # The cut must verify its own publication. Desktops can use the
            # previous complete release during an incomplete upload.
            if found or required_sha:
                return found
        if len(releases) < 10:
            return None
    raise RuntimeError('Could not identify the latest nightly in 100 releases')


def published_release(release, token, required_sha):
    tag = release['tag_name']
    sha = commit('tags/' + tag, token)
    if not sha or (required_sha and sha != required_sha):
        return None
    # An authenticated reader can see a draft. Check anonymous visibility and
    # the assets the lab needs. images/putgd.sh checks the downloaded bytes.
    public = api('/releases/tags/' + tag, None)
    if (not public or public['id'] != release['id'] or public['tag_name'] != tag or not public['published_at']
            or public['draft'] is not False or public['prerelease'] is not True):
        return None
    assets = public['assets']
    names = {a['name'] for a in assets if a['state'] == 'uploaded' and a['size'] > 0}
    if len(names) != len(assets) or not packages(tag[1:]) <= names:
        return None
    return Release(tag[1:], sha, public['published_at'])


def public_version(sha, token):
    release = latest_public(token, sha)
    return release.version if release else None


def wait_until(ready, seconds, failure):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = ready()
            if result:
                return result
        except TemporaryFailure:
            pass
        time.sleep(min(60, max(0, deadline - time.monotonic())))
    raise TimeoutError(failure)


def wait_catalog(sha):
    """Nightly renders the catalog in parallel with publication. Only wait on a cache miss."""
    token = os.environ.get('GH_TOKEN')

    def ready():
        listing = api('/actions/artifacts?name=ui-catalog&per_page=100', token)
        return any(a['name'] == 'ui-catalog' and a['expired'] is False and a['size_in_bytes'] > 0
                   and (a.get('workflow_run') or {}).get('head_sha') == sha for a in listing['artifacts'])

    wait_until(ready, 15 * 60, 'No UI catalog for ' + sha)


def cut_active():
    # The build agent's kubeconfig cannot read this CronJob. Use the desktop
    # controller's projected identity and never forward it to another host.
    root = Path('/var/run/secrets/kubernetes.io/serviceaccount')
    url = 'https://kubernetes.default.svc/apis/batch/v1/namespaces/nightly/cronjobs/daily-cut'
    context = ssl.create_default_context(cafile=str(root / 'ca.crt'))
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + (root / 'token').read_text().strip()})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=10) as response:
            return bool(json.load(response).get('status', {}).get('active'))
    except urllib.error.HTTPError as error:
        error.close()
        if error.code < 500 and error.code != 429:
            raise
    except (OSError, http.client.HTTPException):
        pass
    raise TemporaryFailure('Could not confirm the daily cut status')


def publishing(token):
    try:
        if cut_active():
            return True
    except (OSError, ValueError):
        print('Unable to read the daily cut status, checking GitHub')
    try:
        runs = api('/actions/workflows/nightly.yml/runs?branch=nightly&per_page=30', token)['workflow_runs']
        return any(run['status'] != 'completed' for run in runs)
    except RuntimeError:
        print('Unable to read workflow status, using the latest publication')
        return False


def desktop_release():
    """Allow an active cut to finish. A later merge cannot invalidate a release."""
    token = os.environ.get('GH_TOKEN')
    deadline = time.monotonic() + 20 * 60
    while time.monotonic() < deadline:
        try:
            if not publishing(token):
                break
        except TemporaryFailure:
            print('Publication status temporarily unavailable, waiting')
        time.sleep(min(60, max(0, deadline - time.monotonic())))

    def select():
        release = latest_public(token)
        if not release:
            raise RuntimeError('No complete public nightly available')
        return release

    # A slow cut may have consumed the entire status window.
    return wait_until(select, 3 * 60, 'Timed out reading the public nightly')


def main():
    token = os.environ.get('DISPATCH_TOKEN', '').strip()
    if not token:
        print('Daily cut disabled without its dedicated secret')
        return

    deadline = time.monotonic() + 60 * 60

    def ready():
        sha = commit('heads/nightly', token)
        version, dispatch = nightly_status(sha, token)
        if dispatch:
            try:
                require_green(sha, token)
            except FailedCI:
                # A newer push can cancel the run while we are reading it.
                if commit('heads/nightly', token) != sha:
                    return None
                raise
            version, dispatch = nightly_status(sha, token)
        if commit('heads/nightly', token) == sha and time.monotonic() < deadline:
            return sha, version, dispatch

    sha, version, dispatch = wait_until(ready, deadline - time.monotonic(), 'Timed out waiting for nightly push CI')
    if dispatch:
        # A lost POST response may mean the workflow started. Never resend.
        try:
            api(DISPATCH, token)
        except TemporaryFailure:
            print('Dispatch response uncertain, waiting for publication without retrying')
    if not version:
        version = wait_until(lambda: public_version(sha, token), 50 * 60, 'No complete public nightly for ' + sha)
    print(f'Public nightly v{version} at {sha}')


if __name__ == '__main__':
    main()
