"""images/lib.sh and images/clean.sh keep the builder's image store small. With a fake Podman that has a list of images."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

LAB = Path(__file__).resolve().parents[1]
PODMAN = r'''#!/bin/bash
# $STORE has one image per line, newest first: AGE_IN_HOURS NAME
echo "$*" >> "$STORE.calls"
case $1 in
  info) echo / ;;
  images)
    [ -z "$BROKEN" ] || exit 125
    least=0; [[ $* != *until=48h* ]] || least=48
    while read -r age name; do (( age < least )) || echo "$name"; done < "$STORE" ;;
  rmi)
    [[ $# == 2 && $2 != "$IN_USE" ]] || { echo "in use" >&2; exit 2; }
    grep -vF " $2" "$STORE" > "$STORE.new"; mv "$STORE.new" "$STORE" ;;
  push) exit "${PUSH:-0}" ;;
esac
'''
SCRIPT = '''
git() { echo /unused/.git; }
ssh() { [[ -z $LOST || ${!#} != *"sh -s"* ]] || return 255; bash -c "${!#}"; }
kubectl() { :; }
. images/lib.sh
build_and_push "$1"
'''
OWN = 'localhost:30500/'
CONFIG = json.loads((LAB / 'lab.json').read_text())
PINNED, SFTP = CONFIG['desktops']['kubuntu']['image'], CONFIG['sftp']


class BuilderStore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        for name, body in (('podman', PODMAN), ('uname', '#!/bin/sh\necho lab71\n'), ('tar', '#!/bin/sh\ncat\n')):
            (self.home / name).write_text(body)
            (self.home / name).chmod(0o700)
        self.store = self.home / 'store'

    def build(self, *images, name='wall:new', **env):
        self.store.write_text(''.join(f'{age} {image}\n' for age, image in images))
        return subprocess.run(['bash', '-c', SCRIPT, 'build', name], cwd=LAB, input='', text=True, capture_output=True,
                              env=dict(PATH=f"{self.home}:{os.environ['PATH']}", HOME=str(self.home), STORE=str(self.store),
                                       WORKER='alias', LAB_WORKER_KEY='/keys/id', **env))

    def left(self):
        return [line.split()[1] for line in self.store.read_text().splitlines()]

    def test_only_our_own_old_images_go(self):
        kubuntu = OWN + PINNED.split(':')[0]
        stay = [(1, OWN + 'gnome:justbuilt'), (20, kubuntu + ':newest'), (21, OWN + 'sftp:newest'), (90, OWN + 'wall:newest'),
                (100, OWN + 'putgd:26.1231.10-nightly-fedora45'), (110, OWN + 'putgd:26.1231.10-nightly-appimage'),
                (111, OWN + 'putgd:26.1231.9-nightly-fedora45'), (890, OWN + PINNED), (891, OWN + SFTP),
                (901, 'registry.fedoraproject.org/fedora:45'), (902, 'docker.io/library/kubuntu:old'), (903, '<none>:<none>'),
                (904, OWN + 'gnome:<none>')]
        go = [(120, OWN + 'putgd:26.1230.11-nightly-fedora45'), (121, OWN + 'putgd:' + 40 * '7' + '-fedora45'),
              (130, OWN + 'gnome:aaaaaaaaaaaa'), (140, OWN + 'wall:older'), (800, kubuntu + ':older')]
        result = self.build(*sorted(stay + go))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.left(), [image for _, image in sorted(stay)])
        self.assertIn('Removed 5 old images', result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertNotRegex((self.home / 'store.calls').read_text(), 'force|prune|rmi -')

    def test_an_image_in_use_stays_and_the_others_still_go(self):
        images = [(1, OWN + 'wall:c'), (90, OWN + 'wall:b'), (91, OWN + 'wall:a')]
        result = self.build(*images, IN_USE=OWN + 'wall:b')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.left(), [OWN + 'wall:c', OWN + 'wall:b'])

    def test_an_old_image_that_was_built_again_stays_for_two_days(self):
        images = [(1, OWN + 'wall:c'), (90, OWN + 'wall:b')]
        self.build(*images, name='wall:b')
        self.assertEqual(self.left(), [OWN + 'wall:c', OWN + 'wall:b'])
        os.utime(self.home / '.lab-images/wall:b', (time.time() - 3 * 86400,) * 2)
        self.build(*images, name='wall:c')
        self.assertEqual(self.left(), [OWN + 'wall:c'])
        self.assertFalse((self.home / '.lab-images/wall:b').exists())

    def test_nothing_goes_while_another_build_runs(self):
        images = [(1, OWN + 'wall:b'), (90, OWN + 'wall:a')]
        (self.home / '.lab-images').mkdir()
        with subprocess.Popen(['flock', '-s', self.home / '.lab-images/lock', 'sh', '-c', 'echo; cat'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as other:
            other.stdout.readline()
            result = self.build(*images)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.left()), 2)

    def test_a_failed_clean_up_does_not_fail_the_build(self):
        for fault in ('BROKEN', 'LOST'):
            with self.subTest(fault=fault):
                result = self.build((90, OWN + 'wall:a'), (91, OWN + 'wall:b'), **{fault: '1'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(self.left()), 2)
                self.assertIn('Could not remove old images from the builder. wall:new is pushed.', result.stderr)

    def test_a_failed_push_still_fails_and_removes_nothing(self):
        result = self.build((1, OWN + 'wall:b'), (90, OWN + 'wall:a'), PUSH='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.left()), 2)


if __name__ == '__main__':
    unittest.main()
