"""Unit tests for images/common/files/usr/local/bin/lab-wall-screens."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'images/common/files/usr/local/bin/lab-wall-screens'


def load_module():
    loader = importlib.machinery.SourceFileLoader('lab_wall_screens', str(SCRIPT))
    spec = importlib.util.spec_from_loader('lab_wall_screens', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


MOD = load_module()


def wl_msg(obj_id, opcode, payload=b''):
    return struct.pack('<II', obj_id, ((8 + len(payload)) << 16) | opcode) + payload


def wl_global(name, iface, version):
    raw = iface.encode('utf-8') + b'\x00'
    pad = (4 - (len(raw) % 4)) % 4
    return wl_msg(2, 0, struct.pack('<II', name, len(raw)) + raw + (b'\x00' * pad) + struct.pack('<I', version))


class WallScreensTest(unittest.TestCase):
    def test_wlr_randr_text_and_json_parsing(self):
        sample_text = """
HEADLESS-1 "headless"
  Enabled: yes
  Modes:
    1920x1080 px, 60.000000 Hz (current)
  Position: 0,0
  Transform: normal
  Scale: 1.000000
HEADLESS-2 "headless"
  Enabled: yes
  Modes:
    1920x1080 px, 60.000000 Hz (current)
  Position: -864,-120
  Transform: 90
  Scale: 1.250000
HEADLESS-3 "headless"
  Enabled: no
  Modes:
    1280x720 px, 60.000000 Hz (current)
"""
        parsed = MOD.parse_wlr_randr_text(sample_text)
        self.assertEqual(len(parsed), 2)
        self.assertEqual((parsed[0]['name'], parsed[0]['width'], parsed[0]['height'], parsed[0]['rotation']), ('HEADLESS-1', 1920, 1080, 0))
        self.assertEqual((parsed[1]['name'], parsed[1]['x'], parsed[1]['y'], parsed[1]['width'], parsed[1]['height'], parsed[1]['rotation'], parsed[1]['scale']),
                         ('HEADLESS-2', -864, -120, 864, 1536, 90, 1.25))

        sample_json = json.dumps([
            {'name': 'HEADLESS-1', 'enabled': True, 'position': {'x': 0, 'y': 0}, 'scale': 1.0, 'transform': 'normal',
             'modes': [{'width': 1920, 'height': 1080, 'current': True}]},
            {'name': 'HEADLESS-2', 'enabled': True, 'position': {'x': 2100, 'y': 0}, 'scale': 1.5, 'transform': 'flipped-270',
             'modes': [{'width': 1920, 'height': 1080, 'current': True}]},
            {'name': 'HEADLESS-3', 'enabled': False, 'modes': [{'width': 800, 'height': 600, 'current': True}]},
        ])
        parsed_json = MOD.parse_wlr_randr_json(sample_json)
        self.assertEqual(len(parsed_json), 2)
        self.assertEqual((parsed_json[1]['width'], parsed_json[1]['height'], parsed_json[1]['rotation'], parsed_json[1]['flipped']),
                         (720, 1280, 270, True))

    def test_is_disabled_env_and_exit_code(self):
        for val, expected in [('0', True), ('false', True), ('OFF', True), ('no', True), ('1', False), ('', False)]:
            with mock.patch.dict(os.environ, {'LAB_WALL_SCREENS': val}, clear=False):
                self.assertEqual(MOD.is_disabled(), expected)
        proc = subprocess.run([sys.executable, str(SCRIPT)], env={**os.environ, 'LAB_WALL_SCREENS': '0'}, timeout=5)
        self.assertEqual(proc.returncode, MOD.DISABLED_EXIT_CODE)

    def test_wayland_watcher_framing_bind_error_stop_pipe_and_eof(self):
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        stop_r, stop_w = os.pipe()
        os.set_blocking(stop_r, False)
        os.set_blocking(stop_w, False)
        watcher = MOD.WaylandWatcher()
        watcher.sock = client
        watcher.had_connection = True
        try:
            # Send wl_output global + sync done in split chunks so partial framing is exercised.
            # Notice zwlr_output_manager_v1 is ignored; only wl_output is bound (to id 4).
            burst = wl_global(1, 'zwlr_output_manager_v1', 4) + wl_global(2, 'wl_output', 4) + wl_msg(3, 0, struct.pack('<I', 1))
            server.sendall(burst[:15])
            server.sendall(burst[15:])
            # Trigger an output geometry change on bound wl_output (id 4).
            server.sendall(wl_msg(4, 0, struct.pack('<II', 0, 0)))
            self.assertEqual(watcher.wait_change(timeout=1.0, stop_fd=stop_r), 'changed')

            # Verify stop_fd wakes wait_change(timeout=None) promptly (no PEP 475 hang).
            def trigger_stop():
                time.sleep(0.05)
                os.write(stop_w, b'\x01')

            t = threading.Thread(target=trigger_stop)
            t.start()
            t0 = time.monotonic()
            self.assertEqual(watcher.wait_change(timeout=None, stop_fd=stop_r), 'stop')
            self.assertLess(time.monotonic() - t0, 1.0)
            t.join()
            os.read(stop_r, 16)

            # Verify OSError from _bind() during handshake returns 'eof' instead of raising.
            with mock.patch.object(watcher, '_bind', side_effect=BrokenPipeError):
                server.sendall(wl_global(3, 'wl_output', 4))
                self.assertEqual(watcher.wait_change(timeout=1.0, stop_fd=stop_r), 'eof')
        finally:
            watcher.close()
            server.close()
            os.close(stop_r)
            os.close(stop_w)

    def test_reconcile_occupied_port_slow_start_and_no_starvation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_wayvnc = Path(tmp) / 'fake-wayvnc'
            fake_wayvnc.write_text(
                f'#!{sys.executable}\n'
                'import signal, socket, sys, time\n'
                'out = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--output=")), "")\n'
                'port = int(sys.argv[-1])\n'
                'if out == "BAD":\n'
                '    sys.exit(1)\n'
                'if out == "SLOW":\n'
                '    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))\n'
                '    while True: time.sleep(1)\n'
                's = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n'
                's.bind(("127.0.0.1", port)); s.listen(5)\n'
                'signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))\n'
                'while True: time.sleep(1)\n'
            )
            fake_wayvnc.chmod(0o755)
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                meta_port = probe.getsockname()[1]

            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': tmp}, clear=False):
                mgr = MOD.ScreenManager(primary_override='LAB', meta_port=meta_port, wayvnc_bin=str(fake_wayvnc))
                try:
                    two = [
                        MOD.screen_record('LAB', 0, 0, 1920, 1080, 1.0, 0, False),
                        MOD.screen_record('LEFT', -1080, 0, 1920, 1080, 1.0, 90, False),
                    ]
                    self.assertEqual(mgr.reconcile(two), 'active')
                    data = json.loads(urllib.request.urlopen(f'http://127.0.0.1:{meta_port}/screens.json', timeout=2).read())
                    self.assertEqual([s['name'] for s in data['screens']], ['LAB', 'LEFT'])
                    self.assertEqual(data['screens'][1]['port'], 5901)

                    # Transient query failure (outputs=None) keeps workers alive and requests retry.
                    self.assertEqual(mgr.reconcile(None), 'retry')
                    self.assertIn('LEFT', mgr.workers)

                    # Dropping back to 1 screen stops worker and closes HTTP server.
                    self.assertEqual(mgr.reconcile([two[0]]), 'idle')
                    self.assertEqual(mgr.workers, {})
                    self.assertIsNone(mgr.httpd)

                    # Occupied port 5901 is detected BEFORE spawning and skipped cleanly to 5902.
                    squatter = socket.socket()
                    squatter.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    try:
                        squatter.bind(('0.0.0.0', 5901))
                        squatter.listen(5)
                    except OSError:
                        squatter.close()
                        squatter = None
                    if squatter is not None:
                        try:
                            self.assertEqual(mgr.reconcile(two), 'active')
                            self.assertEqual(mgr.workers['LEFT']['port'], 5902)
                            self.assertEqual(mgr.reconcile([two[0]]), 'idle')
                        finally:
                            squatter.close()

                    # A failing output ('BAD') does not starve a healthy later output ('LEFT'),
                    # and a slow-starting output ('SLOW') stays alive instead of being killed.
                    mixed = [
                        MOD.screen_record('LAB', 0, 0, 1920, 1080, 1.0, 0, False),
                        MOD.screen_record('BAD', 1920, 0, 1920, 1080, 1.0, 0, False),
                        MOD.screen_record('LEFT', -1080, 0, 1920, 1080, 1.0, 90, False),
                        MOD.screen_record('SLOW', 3840, 0, 1920, 1080, 1.0, 0, False),
                    ]
                    real_wait = MOD.wait_port_ready
                    with mock.patch.object(MOD, 'wait_port_ready', side_effect=lambda p, pr, timeout=1.5: real_wait(p, pr, timeout=0.2)):
                        self.assertEqual(mgr.reconcile(mixed), 'retry')
                    self.assertNotIn('BAD', mgr.workers)
                    self.assertIn('LEFT', mgr.workers)
                    self.assertTrue(mgr.workers['LEFT']['ready'])
                    self.assertIn('SLOW', mgr.workers)
                    self.assertFalse(mgr.workers['SLOW']['ready'])
                    self.assertIsNone(mgr.workers['SLOW']['proc'].poll())  # slow worker kept alive
                    data = json.loads(urllib.request.urlopen(f'http://127.0.0.1:{meta_port}/screens.json', timeout=2).read())
                    self.assertEqual([s['name'] for s in data['screens']], ['LAB', 'LEFT'])  # SLOW not advertised yet
                finally:
                    mgr.stop_all()

    def test_main_exits_promptly_on_sigterm_while_idle(self):
        # Verify real SIGTERM through main() wakes the indefinite select(timeout=None) promptly.
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, 'wayland-test')
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(1)
            accepted = []

            def accept_and_sync():
                conn, _ = srv.accept()
                accepted.append(conn)
                conn.recv(4096)  # get_registry + sync
                conn.sendall(wl_msg(3, 0, struct.pack('<I', 1)))  # wl_callback.done
                time.sleep(5)

            t = threading.Thread(target=accept_and_sync, daemon=True)
            t.start()
            env = {**os.environ, 'XDG_RUNTIME_DIR': tmp, 'WAYLAND_DISPLAY': 'wayland-test', 'PATH': '/nonexistent'}
            env.pop('LAB_WALL_SCREENS', None)
            env.pop('HYPRLAND_INSTANCE_SIGNATURE', None)
            proc = subprocess.Popen([sys.executable, str(SCRIPT)], env=env)
            try:
                deadline = time.monotonic() + 3.0
                while not accepted and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(accepted)
                time.sleep(0.3)  # watcher.connect() already ran before first reconcile, so main() is in select(timeout=None)
                t0 = time.monotonic()
                proc.send_signal(signal.SIGTERM)
                rc = proc.wait(timeout=2.0)
                self.assertEqual(rc, 0)
                self.assertLess(time.monotonic() - t0, 1.0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                for c in accepted:
                    c.close()
                srv.close()


if __name__ == '__main__':
    unittest.main()
