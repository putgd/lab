"""A desktop of the idle queue gives way to everything else. Any other desktop is what it was."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

CHART = Path(__file__).resolve().parents[1] / 'charts/desktop'
ONLY = ('priorityClassName: idle', 'lab.put.gd/queue', 'podFailurePolicy', 'podAntiAffinity', 'DisruptionTarget')


def render(**changes):
    values = dict(image='mint:fixture', test='driver', putgd='putgd:26.1231.12657-nightly-ubuntu24.04', minutes=60,
                  catalog='putgd:26.1231.12657-nightly-catalog', settings=dict(profile='mint-cinnamon-x11', recipes='editor.undo', red=False))
    return subprocess.run(['helm', 'template', 'checks-example', CHART, '-f', '-'], text=True, input=json.dumps(values | changes),
                          stdout=subprocess.PIPE, check=True).stdout


@unittest.skipUnless(shutil.which('helm'), 'needs Helm')
class IdleDesktop(unittest.TestCase):
    def test_gives_way(self):
        job = render(idle=1800)
        for text in ONLY:
            self.assertIn(text, job)
        self.assertEqual(job.count('"lab.put.gd/queue":"idle"'), 2)
        self.assertIn('\n  activeDeadlineSeconds: 1800 #', job)
        self.assertIn('\n      activeDeadlineSeconds: 3600 #', job)
        self.assertIn('terminationGracePeriodSeconds: 1 ', job)
        self.assertIn('matchLabels: { lab.put.gd/run: build }', job)

    def test_other_desktops_stay_as_they_are(self):
        for job in (render(), render(idle=0), render(gpuNodes=['lab66'])):
            for text in ONLY:
                self.assertNotIn(text, job)
            self.assertIn('terminationGracePeriodSeconds: 15\n', job)
            self.assertEqual(job.count('activeDeadlineSeconds'), 1)


if __name__ == '__main__':
    unittest.main()
