"""The SFTP server beside a desktop: only one check gets it. No registry, no cluster."""
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

from test_source import lab

EVERY = ({}, {'putgd': 'putgd:1-archlinux', 'settings': {'profile': 'omarchy-hyprland-wayland', 'recipes': 'x.y'}})


@unittest.skipUnless(shutil.which('helm'), 'needs Helm')
class Chart(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(lab, 'LOGS', Path(self.enterContext(tempfile.TemporaryDirectory()))))

    def job(self, **values):
        values = {'image': 'desktop:1', 'test': 'driver', 'settings': {'profile': 'any', 'recipes': 'x.y'}, **values}
        return lab.render('checks-trial', 'desktop', values).decode().split('kind: Job')[1]

    def test_other_jobs_have_nothing_of_it(self):
        for values in EVERY:
            self.assertNotIn('sftp', self.job(**values))

    def test_the_server_ends_with_the_desktop_and_adds_nothing_else(self):
        for values in EVERY:
            with self.subTest(values=values):
                without, job = self.job(**values), self.job(sftp='sftp:2', **values)
                self.assertEqual(job.count('initContainers:'), 1)
                server = job.split('- name: sftp\n')[1].split('      containers:')[0]
                self.assertIn('image: localhost:30500/sftp:2', server)
                self.assertIn('restartPolicy: Always', server)
                self.assertNotIn('Probe', server)
                left = [line for line in without.splitlines() if line.strip() and line not in job.splitlines()]
                self.assertEqual(left, [])

    def test_the_desktop_sees_only_what_a_person_would_get(self):
        job = self.job(sftp='sftp:2')
        desktop = job.split('      containers:')[1].split('      volumes:')[0]
        self.assertIn('{ name: sftp, mountPath: /sftp, readOnly: true }', desktop)
        self.assertNotIn('sftp-server', desktop)
        for volume in ('sftp', 'sftp-server', 'sftp-full'):
            self.assertRegex(job, r'- \{ name: %s, emptyDir: \{ medium: Memory, sizeLimit: ' % volume)


class Choice(unittest.TestCase):
    def values(self, recipes, there=True, private=False):
        class Started(Exception):
            pass

        def start(name, chart, values):
            raise Started(json.dumps(values))
        with (tempfile.TemporaryDirectory() as logs, patch.object(lab, 'LOGS', Path(logs)), patch.object(lab, 'start', start),
              patch.object(lab, 'has_image', side_effect=[there]) as asked):
            with self.assertRaises(Started) as caught:
                if private:
                    lab.checks(SimpleNamespace(commit='0' * 40), 'kubuntu', None, recipes, 'ubuntu26.04', '', 5, archive=Path('a.tar'), identity={})
                else:
                    lab.checks(None, 'kubuntu', '1-nightly', recipes, 'ubuntu26.04', '', 5)
        return json.loads(str(caught.exception)), asked.call_count

    def test_only_its_own_check_gets_the_server(self):
        self.assertEqual(self.values('text.three_ways,destination_cards.webdav')[1], 0)
        self.assertNotIn('sftp', self.values('text.three_ways,destination_cards.webdav')[0])
        self.assertEqual(self.values('text.three_ways,destination_cards.sftp')[0]['sftp'], lab.CONFIG['sftp'])

    def test_every_way_to_ask_for_it_gets_the_server_too(self):
        for recipes in ('destination_cards.*', 'text.*,*.sftp', 'destination_cards', 'destinations.*', 'destinations.sftp'):
            self.assertEqual(self.values(recipes)[0].get('sftp'), lab.CONFIG['sftp'], recipes)
        self.assertNotIn('sftp', self.values('destinations.webdav,destination_cards.web*')[0])

    def test_a_private_build_gets_it_as_well(self):
        self.assertEqual(self.values('destination_cards.sftp', private=True)[0]['sftp'], lab.CONFIG['sftp'])
        self.assertNotIn('sftp', self.values('destination_cards.webdav', private=True)[0])

    def test_no_image_or_no_answer_does_not_hold_up_the_other_checks(self):
        for there in (False, lab.Failed('500'), urllib.error.URLError('refused'), TimeoutError()):
            self.assertNotIn('sftp', self.values('destination_cards.sftp', there=there)[0])


if __name__ == '__main__':
    unittest.main()
