"""Read desktop references without changing a checkout or contacting the registry."""
import json
import re
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[2]


def git(*args):
    return subprocess.check_output(['git', *args], cwd=root, text=True)


def pins():
    # Protect the published list even when applying a change in a different checkout.
    refs = git('for-each-ref', '--format=%(refname)', '--no-merged', 'origin/main',
               'refs/heads', 'refs/remotes').splitlines()
    for ref in ['origin/main', *refs]:
        if git('ls-tree', '--name-only', ref, 'lab.json'):
            yield git('show', f'{ref}:lab.json')
    for entry in git('worktree', 'list', '--porcelain', '-z').split('\0'):
        if entry.startswith('worktree '):
            tree = Path(entry.removeprefix('worktree '))
            for name in ('lab.json', 'charts/desktop/values.yaml', 'terraform/cluster/cluster.auto.tfvars'):
                file = tree / name
                if file.is_file():
                    yield file.read_text()


# Only the names of desktop repositories in lab.json can get a retention policy.
desktops = json.loads((root / 'lab.json').read_text())['desktops']
images = {d['image'] for d in desktops.values()}
for text in pins():
    images.update(re.findall(r'\b[a-z0-9-]+:[a-f0-9]{12}\b', text))
print(json.dumps({'images': json.dumps(sorted(images))}))
