"""Admit GitHub Actions artifacts for one exact development commit."""

import datetime
import json
import re
import subprocess
import urllib.error
import urllib.request

REPO = 'putgd/put.gd-desktop'
REPO_ID = 1409524888
API = 'https://api.github.com/repos/' + REPO
FORMATS = {'archlinux': '.pkg.tar.zst', 'appimage': '.AppImage', 'debian13': '.deb',
           'ubuntu24.04': '.deb', 'ubuntu26.04': '.deb', 'fedora44': '.rpm', 'fedora45': '.rpm'}
LIMIT = 1024**3
DOWNLOAD = re.compile(r'https://productionresultssa[0-9]+\.blob\.core\.windows\.net/[!-~]+')


class Rejected(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def api(path):
    try:
        result = subprocess.run(['gh', 'api', 'repos/' + REPO + path], capture_output=True, timeout=25)
    except subprocess.TimeoutExpired as error:
        raise Rejected('GitHub run metadata request timed out.') from error
    if result.returncode:
        raise Rejected('GitHub could not read this package run.')
    return json.loads(result.stdout)


def signed_download(artifact_id):
    """Ask GitHub for a one-minute redirect. Keep the gh token on the controller."""
    try:
        auth = subprocess.run(['gh', 'auth', 'token', '--hostname', 'github.com'],
                              capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired as error:
        raise Rejected('Reading the GitHub login timed out.') from error
    if auth.returncode or not auth.stdout.strip():
        raise Rejected('Sign in to GitHub to read Actions artifacts.')
    request = urllib.request.Request(f'{API}/actions/artifacts/{artifact_id}/zip', headers={
        'Authorization': 'Bearer ' + auth.stdout.strip(), 'Accept': 'application/vnd.github+json'})
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=20):
            pass
    except urllib.error.HTTPError as error:
        with error:
            url = error.headers.get('Location', '')
            if error.code == 302 and DOWNLOAD.fullmatch(url):
                return url
    except OSError:
        pass
    raise Rejected('GitHub did not authorize a short-lived artifact download.')


class Artifacts:
    def __init__(self, run_id, commit, package):
        if (type(run_id) is not int or run_id <= 0 or not re.fullmatch(r'[0-9a-f]{40}', commit or '')
                or package not in FORMATS):
            raise Rejected('Supply a finished GitHub run, a full commit SHA and a supported package.')
        self.run = run_id
        self.package = package
        self.commit = commit
        self.meta = api(f'/actions/runs/{run_id}')
        if (self.meta.get('id') != run_id or self.meta.get('head_sha') != commit
                or (self.meta.get('repository') or {}).get('id') != REPO_ID
                or (self.meta.get('head_repository') or {}).get('id') != REPO_ID
                or self.meta.get('path') != '.github/workflows/ci.yml' or self.meta.get('event') != 'workflow_dispatch'
                or self.meta.get('status') != 'completed' or self.meta.get('conclusion') != 'success'):
            raise Rejected('Expected a successful manual CI run from putgd/put.gd-desktop at this exact commit.')
        self.started_at = datetime.datetime.fromisoformat(self.meta['created_at'])
        if self.started_at.tzinfo is None:
            raise Rejected('GitHub did not report the run start time.')
        self.tree = api(f'/git/commits/{commit}')['tree']['sha']
        if not re.fullmatch(r'[0-9a-f]{40}', self.tree):
            raise Rejected('GitHub did not report the build tree.')
        self.identity = dict(kind='commit', head=commit, commit=commit, tree=self.tree, dirty=False)
        package_name = 'release-appimage' if package == 'appimage' else 'release-native-' + package
        self.archives = {kind: self.artifact(name) for kind, name in [('package', package_name), ('catalog', 'ui-catalog')]}

    def artifact(self, name):
        listing = api(f'/actions/runs/{self.run}/artifacts?name={name}')
        matches = [artifact for artifact in listing['artifacts'] if artifact.get('name') == name]
        if len(matches) != 1:
            raise Rejected(f'Expected one {name} artifact from this run.')
        item, = matches
        run = item.get('workflow_run') or {}
        if (item.get('expired') is not False or type(item.get('id')) is not int or item['id'] <= 0
                or type(item.get('size_in_bytes')) is not int or not 0 < item['size_in_bytes'] <= LIMIT
                or not re.fullmatch(r'sha256:[0-9a-f]{64}', item.get('digest') or '')
                or run.get('id') != self.run or run.get('head_sha') != self.commit
                or run.get('repository_id') != REPO_ID or run.get('head_repository_id') != REPO_ID):
            raise Rejected(f'The {name} artifact is expired or its metadata does not match the requested run.')
        return dict(id=item['id'], sha256=item['digest'][7:], bytes=item['size_in_bytes'])

    def settings(self):
        return dict(run=self.run, package=self.package, commit=self.commit, tree=self.tree, archives=self.archives)

    def send(self, lab, where):
        for kind, archive in self.archives.items():
            url = signed_download(archive['id'])
            try:
                lab.run(*lab.KUBECTL, 'exec', '-i', where, '--', 'python3', '-I', '/lab-test/ci-artifact.py',
                        kind, input=url.encode(), timeout=200)
            except subprocess.TimeoutExpired as error:
                raise Rejected(f'The in-cluster {kind} artifact download timed out.') from error
