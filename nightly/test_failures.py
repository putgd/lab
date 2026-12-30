import datetime
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import failures

NOW = datetime.datetime(2026, 12, 31, 20, 0, tzinfo=datetime.timezone.utc)
TAG = 'v26.1230.12579-nightly'


class Failures(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.work, self.root = Path(folder) / 'work', Path(folder) / 'kept'
        self.free = 10**12
        self.enterContext(patch.object(failures.shutil, 'disk_usage', self.usage))

    def usage(self, place):
        self.assertTrue(Path(place).is_dir(), 'the real one fails on a folder that does not exist yet')
        return type('Usage', (), {'free': self.free})

    def check(self, name, result, desktop='mint-ubuntu24.04-ab12', scan=None, picture=b'p' * 1000):
        run = self.work / desktop / '20261231T190000Z-mint-1234'
        folder = run / 'recipes' / name
        (folder / 'frames' / name).mkdir(parents=True)
        (folder / 'frames' / name / '00-before.png').write_bytes(picture)
        (folder / 'scroll.log').write_text('log')
        for private in ('commands.jsonl', 'environment.json', 'login.keyring'):
            (folder / private).write_text('private')
        (folder / 'receipt.json').write_text(json.dumps({'secret_scan': scan or {'passed': True, 'quarantine': [], 'findings': []}}))
        results = run / 'results.json'
        rows = json.loads(results.read_text())['results'] if results.exists() else []
        results.write_text(json.dumps({'results': rows + [{'recipe': name, 'result': result}]}))
        return folder

    def keep(self, now=NOW):
        said = failures.fill(self.work, self.root, TAG, 'nightly', now)
        return said, sorted(str(f.relative_to(self.root)).split('/', 1)[1] for f in self.root.rglob('*') if f.is_file() and f.name != 'kept.json')

    def test_only_what_did_not_pass_and_only_pictures_logs_and_result(self):
        self.check('editor.undo', 'passed')
        self.check('editor.redo', 'failed')
        self.check('editor.save', 'couldnt-run')
        said, files = self.keep()
        self.assertEqual(files, [f'mint-ubuntu24.04-ab12/{name}/{file}' for name in ('editor.redo', 'editor.save')
                                 for file in (f'frames/{name}/00-before.png', 'receipt.json', 'scroll.log')])
        self.assertIn('kept 0 MB', said)

    def test_nothing_the_search_for_logins_did_not_clear(self):
        self.check('editor.redo', 'failed', scan={'passed': False})
        self.check('editor.save', 'failed', scan={'passed': True, 'findings': ['x']})
        (self.check('editor.crop', 'failed') / 'receipt.json').unlink()
        self.assertEqual(self.keep()[1], [])

    def test_links_are_not_followed(self):
        secret = self.work.parent / 'secret.png'
        secret.write_text('private')
        (self.check('editor.redo', 'failed') / 'frames' / 'link.png').symlink_to(secret)
        self.assertFalse([f for f in self.keep()[1] if 'link' in f])

    def test_after_seven_days_only_its_own_folders_go(self):
        self.check('editor.redo', 'failed')
        self.keep(NOW - datetime.timedelta(days=8))
        self.keep(NOW - datetime.timedelta(days=6))
        foreign = self.root / '20250101-000000-nightly-v1.2.3'
        foreign.mkdir()
        outside = self.work.parent / 'outside'
        outside.mkdir()
        (outside / 'file').write_text('stays')
        first = next(self.root.glob('20261225-*'))
        (first / 'way-out').symlink_to(outside)
        self.keep()
        self.assertEqual([f.name[:8] for f in sorted(self.root.iterdir()) if f.is_dir()], ['20250101', '20261225', '20261231'])
        self.keep(NOW + datetime.timedelta(days=3))
        self.assertFalse(first.exists())
        self.assertEqual((outside / 'file').read_text(), 'stays')

    def test_a_folder_that_became_a_link_is_left_alone(self):
        self.check('editor.redo', 'failed')
        self.keep(NOW - datetime.timedelta(days=8))
        old = next(self.root.glob('20261223-*'))
        old.rename(self.work.parent / 'moved')
        old.symlink_to(self.work.parent / 'moved')
        with self.assertRaises(OSError):
            self.keep()
        self.assertTrue(any((self.work.parent / 'moved').rglob('*.png')))

    def test_the_oldest_make_room_and_the_newest_stays_below_the_limit(self):
        self.check('editor.redo', 'failed')
        for days in (3, 2, 1):
            self.keep(NOW - datetime.timedelta(days=days))
        one = failures.size(next(self.root.glob('20261230-*')))
        with patch.object(failures, 'MOST', 3 * one):
            self.assertIn('kept', self.keep()[0])
        self.assertEqual([f.name[:8] for f in sorted(self.root.iterdir()) if f.is_dir()], ['20261229', '20261230', '20261231'])
        with patch.object(failures, 'MOST', 100):
            self.assertIn('too many', self.keep(NOW + datetime.timedelta(hours=1))[0])

    def test_little_space_is_said_and_nothing_copied(self):
        self.check('editor.redo', 'failed')
        self.free = failures.FREE
        said, files = self.keep()
        self.free = 10**12
        self.assertEqual((files, 'too little space' in said), ([], True))

    def test_a_slow_read_and_a_slow_write_cost_only_their_own_desktop(self):
        self.check('editor.redo', 'failed', 'aurora-appimage-1')
        self.check('editor.redo', 'failed', 'mint-ubuntu24.04-2')
        real = {'wanted': failures.wanted, 'copy': failures.copy, 'receipt': Path.read_text}

        def slow(name):
            def wait(where, *rest):
                if 'aurora' in str(rest[0] if name == 'copy' else where) and (name != 'receipt' or where.name == 'receipt.json'):
                    time.sleep(20)
                return real[name](where, *rest)
            return wait
        for hour, name in enumerate(real):
            began = time.monotonic()
            where, what = (Path, 'read_text') if name == 'receipt' else (failures, name)
            with patch.object(where, what, slow(name)), patch.object(failures, 'SECONDS', .5):
                said = self.keep(NOW + datetime.timedelta(hours=hour))[0]
            self.assertLess(time.monotonic() - began, 10)
            self.assertIn('1 desktops incomplete', said)
            new = max(f for f in self.root.iterdir() if f.is_dir())
            self.assertEqual([f.name for f in new.iterdir()], ['mint-ubuntu24.04-2'])

    def test_the_run_goes_on_when_all_of_it_is_too_slow_or_breaks(self):
        self.check('editor.redo', 'failed')
        self.assertIn('kept 0 MB', failures.keep(self.work, self.root, TAG, 'nightly'))      # the real process
        self.assertTrue(any(self.root.rglob('*.png')))
        with patch.object(failures, 'TOGETHER', .001):
            self.assertIn('took too long', failures.keep(self.work, self.root, TAG, 'nightly'))
        self.assertIn('none kept', failures.keep(self.work, self.root, 'no version', 'nightly'))

    def test_a_run_without_failures_leaves_no_folder(self):
        self.check('editor.redo', 'passed')
        self.keep()
        self.assertFalse(self.root.exists())


if __name__ == '__main__':
    unittest.main()
