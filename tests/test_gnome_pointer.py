"""Exercise post-login readiness without a desktop or network connection."""
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


class Pointer(unittest.TestCase):
    def start(self, connect, clock=(0, 1)):
        script = Path(__file__).with_name('checks.py')
        modules = {'tools.lab': SimpleNamespace(rfb=SimpleNamespace(RFB=connect))}
        with patch.dict(sys.modules, modules), patch.object(sys, 'path', sys.path.copy()), \
                patch.object(sys, 'argv', [str(script), '--gnome-pointer']), \
                patch('time.monotonic', side_effect=clock), patch('time.sleep'):
            runpy.run_path(str(script), run_name='__main__')

    def test_refused_then_ready_moves_once(self):
        screen = Mock()
        connect = Mock(side_effect=[ConnectionRefusedError(), screen])
        with self.assertRaises(SystemExit) as done:
            self.start(connect)
        self.assertIsNone(done.exception.code)
        self.assertEqual(connect.call_args_list, [call(5900), call(5900)])
        self.assertEqual(screen.pointer.call_args_list, [call(900, 540), call(960, 540)])

    def test_refusal_expires(self):
        connect = Mock(side_effect=ConnectionRefusedError())
        with self.assertRaises(ConnectionRefusedError):
            self.start(connect, (0, 1, 15))
        self.assertEqual(connect.call_count, 2)

    def test_handshake_error_is_final(self):
        connect = Mock(side_effect=RuntimeError('bad handshake'))
        with self.assertRaisesRegex(RuntimeError, 'bad handshake'):
            self.start(connect)
        connect.assert_called_once_with(5900)

    def test_no_replay_after_input(self):
        screen = Mock()
        screen.pointer.side_effect = [None, ConnectionRefusedError()]
        connect = Mock(return_value=screen)
        with self.assertRaises(ConnectionRefusedError):
            self.start(connect)
        connect.assert_called_once_with(5900)
        self.assertEqual(screen.pointer.call_count, 2)
