"""Exercise the retry queue without GitHub or cluster credentials."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import map_publish
import test_map_export


class Publish(unittest.TestCase):
    def setUp(self):
        self.fixture = test_map_export.MapExportTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.queue = self.root / 'pending-map'
        self.enterContext(patch.dict(os.environ, NIGHTLY=str(self.root)))
        self.remote = self.enterContext(patch.object(map_publish.evidence, 'publish_record', return_value='verified'))

    def test_retry_keeps_only_validated_rows(self):
        run = self.fixture.run_folder()
        self.remote.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            map_publish.publish(run.parent)
        record, = self.queue.iterdir()
        self.assertEqual(sorted(p.suffix for p in record.iterdir()), ['.json', '.md'])
        self.remote.side_effect = None
        map_publish.flush(self.queue)
        self.assertEqual(self.remote.call_args_list[0], self.remote.call_args_list[1])
        self.assertFalse(list(self.queue.iterdir()))

    def test_refuse_modified_record(self):
        record = map_publish.export([self.fixture.run_folder()], self.queue)
        (record / 'README.md').write_text('arbitrary text')
        with self.assertRaises(ValueError):
            map_publish.flush(self.queue)
        self.remote.assert_not_called()

    def test_no_credit_for_a_deliberate_failure(self):
        with self.assertRaisesRegex(ValueError, 'No eligible'):
            map_publish.publish(self.fixture.run_folder(red=True).parent)
        self.remote.assert_not_called()
