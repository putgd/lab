"""Dispatch the existing Nightly workflow once. Desktops independently wait for its public packages."""
import gzip
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request

REPO = 'putgd/put.gd-desktop'
API = 'https://api.github.com/repos/' + REPO
DISPATCH = '/actions/workflows/nightly.yml/dispatches'
TAG = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+-nightly')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class TemporaryFailure(Exception):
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


def check_head(sha, token):
    if commit('heads/nightly', token) != sha:
        raise RuntimeError('The nightly branch changed')


def require_green(sha, token):
    runs = api('/actions/workflows/ci.yml/runs?event=push&branch=nightly&head_sha=' + sha, token)['workflow_runs']
    if not runs:
        raise RuntimeError('Missing nightly push CI')
    run = max(runs, key=lambda item: item['run_number'])
    if (run['path'] != '.github/workflows/ci.yml' or run['head_sha'] != sha
            or run['event'] != 'push' or run['head_branch'] != 'nightly'
            or run['repository']['full_name'] != REPO or run['head_repository']['full_name'] != REPO
            or run['status'] != 'completed' or run['conclusion'] != 'success'):
        raise RuntimeError('Nightly push CI has not passed')
    path = f"/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100"
    listing = api(path, token)
    jobs = [item for item in listing['jobs'] if item['name'] == 'CI']
    if (listing['total_count'] != len(listing['jobs']) or len(jobs) != 1 or jobs[0]['head_sha'] != sha
            or jobs[0]['status'] != 'completed' or jobs[0]['conclusion'] != 'success'):
        raise RuntimeError('Missing successful CI job for this attempt')


def packages(version):
    base = 'putgd-' + version + '-'
    return {'SHA256SUMS', 'release-builds.json', base + 'x86_64.AppImage', base + 'archlinux-x86_64.pkg.tar.zst',
            *(base + name + '-x86_64.deb' for name in ('ubuntu24.04', 'ubuntu26.04', 'debian13')),
            *(base + name + '-x86_64.rpm' for name in ('fedora44', 'fedora45'))}


def public_version(sha, token):
    # Drafts and separate source releases can fill a page ahead of the nightly.
    # Keep the common case small while waiting for publication.
    for page in range(1, 11):
        releases = api(f'/releases?per_page=10&page={page}', token)
        recent = [r for r in releases if TAG.fullmatch(r.get('tag_name') or '') and r['published_at']
                  and r['draft'] is False and r['prerelease'] is True]
        if recent:
            break
        if len(releases) < 10:
            return None
    else:
        raise RuntimeError('Could not identify the latest nightly in 100 releases')
    release = max(recent, key=lambda r: r['published_at'])
    tag = release['tag_name']
    if commit('tags/' + tag, token) != sha:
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
    return tag[1:]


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


def wait_public(sha, token, seconds):
    def ready():
        version = public_version(sha, token)
        if version:
            check_head(sha, token)
        return version

    return wait_until(ready, seconds, 'No complete public nightly for ' + sha)


def wait_catalog(sha):
    """Nightly renders the catalog in parallel with publication. Only wait on a cache miss."""
    token = os.environ.get('GH_TOKEN')

    def ready():
        listing = api('/actions/artifacts?name=ui-catalog&per_page=100', token)
        return any(a['name'] == 'ui-catalog' and a['expired'] is False and a['size_in_bytes'] > 0
                   and (a.get('workflow_run') or {}).get('head_sha') == sha for a in listing['artifacts'])

    wait_until(ready, 15 * 60, 'No UI catalog for ' + sha)
    check_head(sha, token)


def desktop_release():
    token = os.environ.get('GH_TOKEN')
    sha = commit('heads/nightly', token)
    return wait_public(sha, token, 20 * 60), sha


def main():
    token = os.environ.get('DISPATCH_TOKEN', '').strip()
    if not token:
        print('Daily cut disabled without its dedicated secret')
        return
    sha = commit('heads/nightly', token)
    version = public_version(sha, token)
    if version:
        check_head(sha, token)
    else:
        runs = api('/actions/workflows/nightly.yml/runs?branch=nightly&head_sha=' + sha, token)['workflow_runs']
        if not any(run['status'] != 'completed' for run in runs):
            require_green(sha, token)
            check_head(sha, token)
            # A lost POST response may mean the workflow started. Never resend.
            try:
                api(DISPATCH, token)
            except TemporaryFailure:
                print('Dispatch response uncertain, waiting for publication without retrying')
        version = wait_public(sha, token, 50 * 60)
    print(f'Public nightly v{version} at {sha}')


if __name__ == '__main__':
    main()
