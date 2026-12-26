"""Only generated pixels and fabricated runs. No export, cluster or repository access."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from tools.lab.surface_driver.collect import mark_terminal

import map_publish
import matrix
import matrix_samples as samples
import test_matrix


class Samples(unittest.TestCase):
    def setUp(self):
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, NIGHTLY='/results/matrix', E2E_TIER='nightly',
                                     NIGHTLY_LIVE='no', NIGHTLY_PUBLISH='no'))
        self.args = SimpleNamespace(scheduled=True, tier='nightly', tag='v26.1225.123-nightly',
                                    seed='123', desktop=None, recipe=[])
        self.driver, self.build = 'b' * 40, 'a' * 40
        self.url = ('https://github.com/putgd/put.gd-evidence/blob/' + 'c' * 40 +
                    '/records/2026-12-26-map-results-1234567890/README.md')
        self.public = []
        self.remote = self.enterContext(patch.object(samples.evidence, 'publish_record', return_value='verified'))
        self.recipe = 'outcomes.edit_upload'
        self.rows = [('mint', 'ubuntu24.04', [self.recipe])]
        self.results = [dict(failed=[], unverified=[])]
        self.cell = self.fixture(self.work)

    def fixture(self, work):
        run = work / 'mint-ubuntu24.04-1234/session'
        self.out = run / 'recipes' / self.recipe
        frame = 'frames/outcomes.edit_upload/01-four-marks-before-upload.png'
        self.png = self.out / frame
        self.png.parent.mkdir(parents=True)
        image = Image.new('RGB', (1920, 1080), 'magenta')
        draw = ImageDraw.Draw(image)
        draw.rectangle((500, 200, 1399, 819), fill=(246, 246, 247))
        for i, color in enumerate([(220, 30, 40), (20, 180, 70), (35, 70, 220), (235, 190, 20), (0, 0, 0)]):
            x = 600 + i * 130
            draw.rectangle((x, 300, x + 125, 550), fill=color)
        draw.rectangle((600, 730, 1200, 770), fill='magenta')  # excluded destination bar
        image.save(self.png)
        info = dict(size=[1920, 1080], visible_pixels=True, sha256=hashlib.sha256(self.png.read_bytes()).hexdigest())
        (self.out / 'frame-masks.json').write_text(json.dumps(dict(frames={frame: info})))
        profile = 'mint-cinnamon-x11'
        self.plan = dict(mode='container', host='container', tag=self.args.tag, commit=self.build,
                         desktop=profile, package='deb', red=False)
        at = '2026-12-26T00:30:00Z'
        source = dict(commit=self.driver, files='d' * 64, changed=[])
        self.done = dict(recipe=self.recipe, evidence=self.recipe, result='passed', source=source,
                         code=samples.recipe_version(self.recipe), at=at)
        self.public[:] = [dict(recipe=self.recipe, desktop=profile, package='deb', placement='container',
                              build=self.args.tag, commit=self.build, result='passed', at=at, code=self.done['code'],
                              source=dict(source, changed=False), sentence='private-output')]
        where = dict(desktop=profile, package='deb', host='container', placement='native',
                     destination='local', build=self.build)
        self.env = dict(where, observed_build=dict(gitCommit=self.build, dirty=False),
                        coverage_export=dict(published=True, scanned_before_copy=True, copy_scan_passed=True))
        self.frame = dict(path=frame, label='four-marks-before-upload')
        self.entry = dict(where, recipe=self.recipe, functional='passed', frames=[self.frame], note='private-output')
        return self.seal()

    def seal(self):
        run = self.out.parent.parent
        (run / 'run.json').write_text(json.dumps(self.plan))
        (run / 'results.json').write_text(json.dumps(dict(results=[self.done])))
        receipt = dict(environment=self.env, interactions=[self.entry], secret_scan=dict(passed=True))
        (self.out / 'receipt.json').write_text(json.dumps(receipt))
        (self.out / 'coverage.json').write_text(json.dumps(dict(entries=[self.entry])))
        mark_terminal(self.out, 0)
        cells = {}
        samples.remember(run.parents[1], cells, self.recipe, samples.putgd.verdict(self.out, self.recipe))
        return cells[self.recipe]

    def publish(self):
        samples.publish(self.work, self.args, self.driver, self.rows, self.results, [{self.recipe: self.cell}],
                        (self.url, {'part.json': self.public}))

    def test_companion_contains_only_cropped_webp_and_fixed_labels(self):
        self.publish()
        path, text, files = self.remote.call_args.args
        self.assertEqual(path, 'records/2026-12-26-matrix-screenshots-1234567890/README.md')
        self.assertIn(self.url, text)
        self.assertNotIn('private-output', text)
        self.assertEqual(list(files), ['mint-edit_upload.webp'])
        data, = files.values()
        self.assertLessEqual(len(data) + len(text.encode()), samples.BUDGET)
        with Image.open(io.BytesIO(data), formats=['WEBP']) as pic:
            self.assertEqual(pic.size, (900, 528))
            self.assertFalse(any(r > 220 and b > 220 and g < 25 for r, g, b in pic.getdata()))
        self.remote.reset_mock()
        with patch.object(samples, 'BUDGET', len(data)):
            self.publish()
        self.remote.assert_not_called()

    def test_require_admitted_attempt_and_scheduled_local_pass(self):
        for field, changes in [(self.public[0], dict(at='another-time')), (self.public[0], dict(commit='0' * 40)),
                               (self.public[0], dict(result='failed')), (self.public[0], dict(red=True)),
                               (self.results[0], dict(batch_error='audit.io')),
                               (self.results[0], dict(unverified=[self.recipe])),
                               (self.cell, dict(receiptSha256='0' * 64)), (self.cell, dict(green=False)),
                               (os.environ, dict(NIGHTLY_LIVE='yes')), (os.environ, dict(NIGHTLY='/private')),
                               (vars(self.args), dict(scheduled=False))]:
            with patch.dict(field, changes):
                self.publish()
                self.remote.assert_not_called()
        self.public[0]['recipe'] = 'dialogs.login'
        self.rows[0][2][:] = ['dialogs.login']
        self.publish()
        self.remote.assert_not_called()

    def test_reject_even_with_fresh_terminal_proof(self):
        for field, changes in [(self.plan, dict(privateSource={})), (self.plan, dict(red=True)),
                               (self.plan, dict(tag='private-' + self.build)), (self.done, dict(older=True)),
                               (self.done, dict(red=True)), (self.done, dict(result='failed')),
                               (self.env, dict(destination='live')), (self.entry, dict(destination='live')),
                               (self.env, dict(red_run=True)), (self.env, dict(unresolved_live_cleanup=True)),
                               (self.frame, dict(label='before')), (self.frame, dict(window='login')),
                               (self.frame, dict(path='../somewhere.png'))]:
            with patch.dict(field, changes):
                self.cell = self.seal()
                self.publish()
                self.remote.assert_not_called()

    def test_no_links_or_changed_bytes(self):
        for path in [self.png, self.out / 'receipt.json', self.out / 'frame-masks.json', self.out / 'coverage.json']:
            original = path.rename(self.work / 'original')
            path.symlink_to(original)
            self.publish()
            path.unlink()
            original.rename(path)
            original_data = path.read_bytes()
            path.write_bytes(b'{}' if path.suffix == '.json' else b'changed')
            self.publish()
            path.write_bytes(original_data)
        self.remote.assert_not_called()

    def test_replacing_both_png_and_index_after_audit_cannot_change_the_crop(self):
        with Image.open(self.png) as original:
            changed = original.copy()
        changed.putpixel((610, 310), (1, 2, 3))
        changed.save(self.png)
        index = self.out / 'frame-masks.json'
        manifest = json.loads(index.read_bytes())
        manifest['frames'][self.frame['path']]['sha256'] = hashlib.sha256(self.png.read_bytes()).hexdigest()
        index.write_text(json.dumps(manifest))
        self.publish()
        self.remote.assert_not_called()

    def test_controller_samples_after_verified_map_without_changing_summary(self):
        runner = test_matrix.Matrix()
        runner.setUp()
        self.addCleanup(runner.doCleanups)
        args = runner.scheduled('nightly')
        args.tag = self.args.tag
        runner.lab.CONFIG['desktops'] = {'mint': dict(checks='mint-cinnamon-x11', package='ubuntu24.04')}
        runner.lab.Harness.return_value.commit = self.driver
        runner.plan.return_value = [self.recipe]
        os.environ.update(NIGHTLY='/results/matrix', NIGHTLY_LIVE='no', NIGHTLY_PUBLISH='no')

        def worker(*_, delivery):
            cell = self.fixture(runner.lab.LOGS)
            delivery.run = Path(cell['receipt']).parents[2]
            return [dict(recipe=self.recipe, result='passed', folder=str(Path(cell['receipt']).parents[3]))]

        runner.lab.checks.side_effect = worker
        runner.publish.return_value = self.url, {'part.json': self.public}
        self.remote.side_effect = RuntimeError('private-output')
        self.assertTrue(matrix.run(runner.lab, samples.putgd, args, matrix.STATE, time.monotonic() + 5400))
        runner.publish.assert_called_once()
        self.remote.assert_called_once()
        summary = (matrix.STATE / 'nightly.json').read_text()
        self.assertEqual(json.loads(summary)['stage'], 'passed')
        for word in ('private-output', 'receipt', 'webp'):
            self.assertNotIn(word, summary + runner.output.getvalue() + runner.errors.getvalue())

    def test_rotation_is_stable_and_bounded_across_desktops(self):
        self.publish()
        webp, = self.remote.call_args.args[2].values()
        names = sorted(samples.RECIPES)
        self.rows = [(d, 'appimage', names) for d in ('mint', 'kubuntu', 'aurora', 'ubuntu')]
        self.results *= len(self.rows)
        proofs = [dict.fromkeys(names, self.cell) for _ in self.rows]
        picks = set()
        with patch.object(samples, 'eligible'), patch.object(samples.screenshots, 'preview', return_value=webp):
            for seed in range(6):
                self.args.seed = str(seed)
                for _ in range(2):
                    samples.publish(self.work, self.args, self.driver, self.rows, self.results, proofs,
                                    (self.url, {'part.json': self.public}))
                first, second = self.remote.call_args_list[-2:]
                self.assertEqual(first, second)
                files = first.args[2]
                self.assertEqual(len(files), 3)
                self.assertEqual(len({name.partition('-')[0] for name in files}), 3)
                picks.add(tuple(files))
            self.assertGreater(len(picks), 1)
            with patch.object(samples, 'BUDGET', 2 * len(webp)):
                samples.publish(self.work, self.args, self.driver, self.rows, self.results, proofs,
                                (self.url, {'part.json': self.public}))
                self.assertEqual(len(self.remote.call_args.args[2]), 1)

    def test_only_current_verified_record_returns_rows(self):
        queue = self.work / 'queue'
        current = queue / '2026-12-26-map-results-1234567890'
        retry = queue / '2026-12-27-map-results-0987654321'
        current.mkdir(parents=True)
        retry.mkdir()
        verified = self.url, {'part.json': self.public}
        with patch.object(map_publish, 'send', side_effect=[('other', {}), verified]) as send:
            self.assertEqual(map_publish.flush(queue, current), verified)
            self.assertEqual([call.args[0] for call in send.call_args_list], [retry, current])
        self.assertFalse(list(queue.iterdir()))
