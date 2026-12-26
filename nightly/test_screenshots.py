"""Contracts for the screenshot selection, private queue and public record."""
import base64
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

import evidence
import screenshots


class Screenshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.folder = self.work / 'mint-package-1234/session/recipes/outcomes.copy_text'
        self.name = 'frames/outcomes.copy_text/01-text-pattern.png'
        self.frame = self.folder / self.name
        self.frame.parent.mkdir(parents=True)
        image = Image.new('RGB', (1920, 1080), 'magenta')
        draw = ImageDraw.Draw(image)
        draw.rectangle((640, 380, 1279, 699), fill='white')
        draw.rectangle((710, 450, 1120, 459), fill='black')
        self.write_frame(image)
        build = 'a' * 40
        self.receipt = dict(environment=dict(build=build, desktop='mint-cinnamon-x11', destination='local',
                                             observed_build=dict(gitCommit=build, dirty=False)),
                            secret_scan=dict(passed=True),
                            interactions=[dict(recipe='outcomes.copy_text', functional='passed',
                                               frames=[dict(path=self.name, label='text-pattern')])])
        self.cell = dict(status='green', observedBuild=build, receipt=str(self.folder / 'receipt.json'))
        self.seal()
        row = dict(desktop='mint (ubuntu24.04)', cells=dict(copy_text=self.cell))
        self.result = dict(release='v26.1225.11794-nightly', build=build, desktops=[row])
        self.labels = {'copy_text': 'Copy text'}

    def write_frame(self, image):
        image.save(self.frame)
        info = dict(sha256=hashlib.sha256(self.frame.read_bytes()).hexdigest(), size=list(image.size), visible_pixels=True)
        (self.folder / 'frame-masks.json').write_text(json.dumps(dict(frames={self.name: info})))

    def seal(self):
        data = json.dumps(self.receipt).encode()
        Path(self.cell['receipt']).write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        self.cell.update(receiptSha256=sha, terminal=dict(exit_code=0, secret_scan=True, coverage_export=True,
                                                        files={'receipt.json': sha}))

    def test_only_named_fixture_pixels(self):
        shots = screenshots.sample(self.work, self.result)
        text, files = screenshots.gallery(self.result, shots, self.labels)
        self.assertIn('mint-cinnamon-x11', text)
        self.assertIn('(mint-copy_text.webp)', text)
        self.assertLess(len(files['mint-copy_text.webp']), screenshots.LIMIT)
        with Image.open(io.BytesIO(files['mint-copy_text.webp'])) as image:
            self.assertEqual(image.size, (640, 320))
            self.assertEqual(image.getpixel((1, 1)), (255, 255, 255))

    def test_reject_wrong_source_or_frame(self):
        for key, value in [('status', 'red'), ('observedBuild', 'b' * 40), ('receiptSha256', '0' * 64)]:
            with patch.dict(self.cell, {key: value}):
                self.assertFalse(screenshots.sample(self.work, self.result))
        for field, changes in [(self.receipt['environment'], dict(destination='live')),
                               (self.receipt['secret_scan'], dict(passed=False)),
                               (self.receipt['interactions'][0]['frames'][0], dict(label='publication-result'))]:
            with patch.dict(field, changes):
                self.seal()
                self.assertFalse(screenshots.sample(self.work, self.result))
        self.seal()
        self.frame.write_bytes(b'changed')
        self.assertFalse(screenshots.sample(self.work, self.result))
        self.write_frame(Image.new('RGB', (1920, 1080), 'white'))
        self.assertFalse(screenshots.sample(self.work, self.result))

    def test_no_symlink_or_path_escape(self):
        outside = self.work / 'other.png'
        self.frame.rename(outside)
        self.frame.symlink_to(outside)
        self.assertFalse(screenshots.sample(self.work, self.result))
        self.assertFalse(screenshots.sample(self.work / 'elsewhere', self.result))

    def test_stable_per_release_and_varied_across_releases(self):
        rows = [dict(desktop=d + ' (appimage)', cells=dict.fromkeys(screenshots.SCENES, self.cell))
                for d in ('mint', 'ubuntu', 'kubuntu', 'aurora')]
        picks = set()
        with patch.object(screenshots, 'preview', return_value=b'preview'):
            for i in range(12):
                result = dict(self.result, desktops=rows, release=f'v26.1225.{i}-nightly')
                shots = screenshots.sample(self.work, result)
                self.assertEqual(shots, screenshots.sample(self.work, result))
                self.assertEqual(len({s['desktop'] for s in shots}), 3)
                self.assertEqual(len({s['flow'] for s in shots}), 3)
                picks.add(tuple((s['desktop'], s['flow']) for s in shots))
        self.assertGreater(len(picks), 1)

    def test_pending_tampering_and_bounds(self):
        shot, = screenshots.sample(self.work, self.result)
        extra = base64.b64decode(shot['data']) + b'private'
        for shots in [[shot] * 4, [dict(shot, data='bad')], [dict(shot, flow='private')],
                      [dict(shot, data=base64.b64encode(extra), sha256=hashlib.sha256(extra).hexdigest())]]:
            with self.assertRaises(ValueError):
                screenshots.gallery(self.result, shots, self.labels)

    def test_verify_images_at_the_same_commit(self):
        sha = 'a' * 40
        path = evidence.record('26.1225.11794-nightly')
        files = {'mint-copy_text.webp': b'abc'}
        with patch.object(evidence, 'read', return_value='record'), patch.object(evidence, 'push') as push:
            for blob in ('0'*40, 'f2ba8f84ab5c1bce84a7b441cb1959cfc7093b7f'):
                with patch.object(evidence, 'api', side_effect=[[dict(sha=sha)], [dict(type='file', name=next(iter(files)), sha=blob)]]) as api:
                    if blob.startswith('0'):
                        with self.assertRaises(ValueError):
                            evidence.add(path, 'record', files)
                    else:
                        self.assertIn(sha, evidence.add(path, 'record', files))
                    self.assertTrue(api.call_args.args[0].endswith('?ref=' + sha))
            push.assert_not_called()
