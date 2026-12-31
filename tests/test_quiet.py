"""lab checks --quiet: the holder of a quiet mark can still use the machine it keeps quiet."""
from importlib.machinery import SourceFileLoader
import importlib.util
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
loader = SourceFileLoader('lab', str(ROOT / 'lab'))
lab = importlib.util.module_from_spec(importlib.util.spec_from_loader('lab', loader))
loader.exec_module(lab)


class Quiet(unittest.TestCase):
    def values(self, *options):
        """What the desktop's chart gets from the command."""
        start, self.code = Mock(side_effect=lab.Failed('far enough')), None
        with tempfile.TemporaryDirectory() as root, patch.object(lab, 'LOGS', Path(root) / 'logs'), patch.object(lab, 'QUIET', ''), \
                patch.object(sys, 'argv', ['lab', 'checks', '26.1225.1', 'editor.undo', '--desktop', 'mint', *options]), \
                patch.object(sys, 'stderr', io.StringIO()) as self.error, patch.object(sys, 'stdout', io.StringIO()), \
                patch.object(lab.signal, 'signal'), patch.object(lab, 'Harness'), patch.object(lab, 'has_image', return_value=True), \
                patch.object(lab, 'start', start):
            try:
                lab.main()
            except (lab.Failed, SystemExit) as error:
                self.code = getattr(error, 'code', None)
        return start.call_args.args[2] if start.called else None

    def test_only_with_the_option(self):
        self.assertNotIn('quiet', self.values('--node', 'lab71'))
        values = self.values('--node', 'lab71', '--quiet', 'timing-137')
        self.assertEqual((values['node'], values['quiet']), ('lab71', 'timing-137'))

    def test_needs_the_machine_and_a_real_name(self):
        for options in (['--quiet', 'timing'], ['--node', 'lab71', '--quiet', ''], ['--node', 'lab71', '--quiet', 'a: b']):
            self.assertIsNone(self.values(*options))
            self.assertEqual(self.code, 2)
            self.assertIn('--quiet needs', self.error.getvalue())

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_tolerates_exactly_that_mark(self):
        def render(*options):
            return subprocess.check_output(['helm', 'template', 'checks-example', ROOT / 'charts/desktop',
                                            '--set', 'image=fixture,test=driver,node=lab71', *options], text=True)
        self.assertNotIn('tolerations', render())
        self.assertIn('tolerations: [{ key: lab.put.gd/quiet, operator: Equal, value: "timing-137", effect: NoSchedule }]',
                      render('--set-string', 'quiet=timing-137'))


if __name__ == '__main__':
    unittest.main()
