#!/usr/bin/python3
"""Do the tools that put.gd gives to an AI helper work with this package? Runs put.gd's own tests/integration/test_mcp.py.

The tests come from the commit that the installed package was built from, so they always belong to it. They start
a put.gd of their own without a window, with new settings and a server inside this container. The last line says
how it ended, and nightly/nightly.py reads it. Without that line the tests could not be judged."""
import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

# The project's lock file names every library and its hash. uv installs exactly those.
UV = ('https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz',
      '5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9')


def unpack(url, folder, digest=None):
    with urllib.request.urlopen(url, timeout=120) as reply:
        data = reply.read()
    if digest and hashlib.sha256(data).hexdigest() != digest:
        sys.exit(f'{url} is not the expected file')
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(folder, filter='data')
    inside, = pathlib.Path(folder).iterdir()
    return inside


def main():
    build = json.loads(pathlib.Path('/usr/share/putgd/build-info.json').read_text())
    commit = build['gitCommit']
    if not re.fullmatch('[0-9a-f]{40}', commit) or build['dirty'] is not False:
        sys.exit('The installed package does not name a clean commit')
    with tempfile.TemporaryDirectory() as tools, tempfile.TemporaryDirectory() as source:
        uv = unpack(UV[0], tools, UV[1]) / 'uv'
        root = unpack(f'https://codeload.github.com/putgd/put.gd-desktop/tar.gz/{commit}', source)
        run = [str(uv), 'run', '--project', 'tools/mcp', '--locked', '--no-python-downloads', 'python']
        subprocess.run([*run, '-c', 'import mcp, share_mcp'], cwd=root, check=True, timeout=300)
        tests = subprocess.run([*run, '-m', 'unittest', 'discover', '-s', 'tests/integration', '-p', 'test_mcp.py', '-v'],
                               cwd=root, env=os.environ | {'PUTGD_APP': '/usr/bin/putgd', 'PUTGD_CLI': '/usr/bin/putgd-cli'},
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace', timeout=600)
    print(tests.stdout, flush=True)
    # unittest is content with no tests at all and with skipped ones. This check isn't.
    ran = re.findall(r'^Ran ([0-9]+) tests? in ', tests.stdout, re.M)
    passed = tests.returncode == 0 and len(ran) == 1 and int(ran[0]) > 0 and re.search(r'^OK$', tests.stdout, re.M)
    print(f"MCP tests {'passed' if passed else 'failed'} at {commit}", flush=True)
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
