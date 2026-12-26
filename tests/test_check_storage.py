"""The checks chart gives one named storage check a separate bounded filesystem."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

CHART = Path(__file__).resolve().parents[1] / 'charts/desktop'
IMPORT = 'events.disk_full_import'
RECORD = 'events.disk_full_record'
ESTIMATE = 'upload_estimate.upload_estimate'


def render(recipe, release='checks-example', **changes):
    settings = dict(profile='kubuntu-kde-wayland', recipes=recipe, red=False)
    settings.update(changes.pop('settings', {}))
    values = dict(image='kubuntu:fixture', test='driver', putgd='putgd:26.1225.11794-nightly-ubuntu26.04',
                  catalog='putgd:26.1225.11794-nightly-catalog', settings=settings)
    values.update(changes)
    return subprocess.run(['helm', 'template', release, CHART, '-f', '-'], text=True,
                          input=json.dumps(values), stdout=subprocess.PIPE, check=True).stdout


@unittest.skipUnless(shutil.which('helm'), 'needs Helm')
class CheckStorage(unittest.TestCase):
    def test_single_recipe_and_deliberate_miss_have_identical_bounds(self):
        for recipe, volume, size in ((IMPORT, 'quota', 16), (RECORD, 'quota', 16), (ESTIMATE, 'media', 1792)):
            for red in (True, False):
                with self.subTest(recipe=recipe, red=red):
                    job = render(recipe, settings=dict(red=red))
                    self.assertIn('name: %s, mountPath: /putgd-%s }' % (volume, volume), job)
                    self.assertIn('name: %s, emptyDir: { medium: Memory, sizeLimit: %sMi }' % (volume, size), job)
                    self.assertEqual(job.count('mountPath: /putgd-'), 1)
                    self.assertEqual(job.count('emptyDir: { medium: Memory'), 2)
                    self.assertIn('memory: %sMi,' % (2048 + size), job)
                    self.assertIn('limits: { memory: 6Gi,', job)
                    self.assertIn('automountServiceAccountToken: false', job)

    def test_other_desktops_and_ordinary_runs_keep_the_original_volumes(self):
        for recipe, extra in (
            (IMPORT + ',' + RECORD, {}), ('events.disk_full_import_extra', {}), ('history.categories', {}),
            (IMPORT, dict(release='nightly')), (ESTIMATE, dict(private=True)),
            (RECORD, dict(settings=dict(privateSource={'build': 'fixture'}))),
            (IMPORT, dict(settings=dict(profile='debian-kde-wayland'))),
            (RECORD, dict(settings=dict(gpu='intel'))), (ESTIMATE, dict(putgd='putgd:fixture-appimage')),
        ):
            with self.subTest(recipe=recipe, extra=extra):
                job = render(recipe, **extra)
                self.assertNotIn('mountPath: /putgd-', job)
                self.assertEqual(job.count('emptyDir: { medium: Memory'), 1)
                self.assertIn('requests: { cpu: "1", memory: 2Gi,', job)
