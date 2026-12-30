"""Offline tests of the wait for a NixOS desktop. No cluster is used."""
from importlib.machinery import SourceFileLoader
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / 'lab'
loader = SourceFileLoader('lab_commands_ready', str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
lab = importlib.util.module_from_spec(spec)
loader.exec_module(lab)

BOOTING = lab.Failed('kubectl ...: unable to start container process: exec: "runuser": '
                     'executable file not found in $PATH')


class CommandsReady(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.said = []
        self.enterContext(patch.object(lab.time, 'monotonic', lambda: self.now))
        self.enterContext(patch.object(lab.time, 'sleep', self.sleep))
        self.enterContext(patch.object(lab, 'say', lambda *words: self.said.append(words)))

    def sleep(self, seconds):
        self.now += seconds

    def test_a_ready_desktop_is_used_at_once(self):
        with patch.object(lab, 'run', return_value=b'') as run:
            lab.commands_ready('pod-1', 'nixos-plasma')
        self.assertEqual((run.call_count, self.now, self.said), (1, 0, []))
        self.assertEqual(run.call_args.args[-6:], ('--', 'runuser', '-u', 'lab', '--', 'true'))

    def test_a_booting_desktop_is_asked_again(self):
        with patch.object(lab, 'run', side_effect=[BOOTING, BOOTING, BOOTING, b'']) as run:
            lab.commands_ready('pod-1', 'nixos-plasma')
        # Every try may only take what is left of the 120 seconds.
        self.assertEqual([call.kwargs['timeout'] for call in run.call_args_list], [120, 119, 118, 117])
        self.assertEqual(self.said, [('nixos-plasma', 'waited 3 s for NixOS to set up its programs')])

    def test_the_wait_ends_with_a_clear_reason(self):
        def slow(*command, timeout):
            self.assertGreater(timeout, 0)
            self.now += min(timeout, 7)
            raise BOOTING
        with patch.object(lab, 'run', slow):
            with self.assertRaisesRegex(lab.Failed, '^nixos-plasma started, but NixOS did not set up its programs '
                                                    'within 120 seconds.$'):
                lab.commands_ready('pod-1', 'nixos-plasma')
        self.assertLessEqual(self.now, 120)

    def test_a_stalled_connection_does_not_blame_nixos(self):
        with patch.object(lab, 'run', side_effect=[BOOTING, subprocess.TimeoutExpired('kubectl', 119)]) as run:
            with self.assertRaisesRegex(lab.Failed, '^nixos-plasma started, but did not answer a command '
                                                    'within 120 seconds.$'):
                lab.commands_ready('pod-1', 'nixos-plasma')
        self.assertEqual(run.call_count, 2)

    def test_another_failure_is_not_waited_for(self):
        gone = lab.Failed('kubectl ...: pods "pod-1" not found')
        with patch.object(lab, 'run', side_effect=gone) as run, self.assertRaisesRegex(lab.Failed, 'not found$'):
            lab.commands_ready('pod-1', 'nixos-plasma')
        self.assertEqual((run.call_count, self.now), (1, 0))


if __name__ == '__main__':
    unittest.main()
