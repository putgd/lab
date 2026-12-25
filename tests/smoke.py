#!/usr/bin/python3
"""Does this put.gd work on this desktop at all? Captures by shortcut, a dragged region, and a screen recording.

Runs inside a desktop container (see run.sh) and talks to put.gd only the way a user or a script can."""
import json
import pathlib
import struct
import subprocess
import sys
import time

from gi.repository import Gio, GLib

HOME = pathlib.Path.home()
APPIMAGE = HOME / '.local/bin/putgd.AppImage'
CLI = [str(APPIMAGE), '--cli'] if APPIMAGE.exists() else ['putgd-cli']
CTRL, ALT, D, R, LEFT = 29, 56, 32, 19, 0x110  # Linux key and button codes


def cli(method, **params):
    reply = json.loads(subprocess.run([*CLI, method, json.dumps(params)], capture_output=True, text=True, timeout=60).stdout)
    if not reply['ok']:
        sys.exit(f"FAIL {method}: {reply['error']}")
    return reply['result']


def until(what, check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := check():
            print('ok  ', what, '' if value is True else value, flush=True)
            return value
        time.sleep(0.2)
    sys.exit(f'FAIL {what}: not within {seconds} s')


class Input:
    """Keyboard and mouse through GNOME's own remote control."""
    NAME = 'org.gnome.Mutter.RemoteDesktop'

    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.path = self.bus.call_sync(self.NAME, '/org/gnome/Mutter/RemoteDesktop', self.NAME, 'CreateSession',
                                       None, None, 0, -1).unpack()[0]
        self.send('Start')

    def send(self, method, signature=None, *values):
        self.bus.call_sync(self.NAME, self.path, self.NAME + '.Session', method,
                           GLib.Variant(signature, values) if signature else None, None, 0, -1)
        time.sleep(0.04)

    def chord(self, *keys):
        for key in keys:
            self.send('NotifyKeyboardKeycode', '(ub)', key, True)
        for key in reversed(keys):
            self.send('NotifyKeyboardKeycode', '(ub)', key, False)

    def move(self, x, y):
        self.send('NotifyPointerMotionRelative', '(dd)', float(x), float(y))

    def button(self, down):
        self.send('NotifyPointerButton', '(ib)', LEFT, down)


def captured(action):
    """The size of the picture that the newest finished capture of this kind saved."""
    for operation in cli('operation.recent')['operations']:
        if operation['action'] == action and operation.get('state') == 'completed':
            name = operation['items'][0]['artifact']['name']
            for picture in (HOME / 'Documents/put.gd').rglob(name):
                return struct.unpack('>II', picture.read_bytes()[16:24])


print('put.gd', subprocess.run([*CLI, '--version'], capture_output=True, text=True).stdout.strip(), flush=True)
revision = cli('settings.get')['metadata']['observedRevision']
cli('settings.patch', expectedRevision=revision, patch={'actions': {
    'desktop': {'shortcut': 'Ctrl+Alt+D'}, 'region': {'shortcut': 'Ctrl+Alt+R'}}})
user = Input()
time.sleep(1.5)  # GNOME takes over the new shortcuts

user.chord(CTRL, ALT, D)
size = until('whole screen by shortcut', lambda: captured('desktop'))
if size != (1920, 1080):
    sys.exit(f'FAIL the screen is 1920x1080, the picture is {size}')

user.move(-4000, 4000)
user.move(300, -700)
user.chord(CTRL, ALT, R)
time.sleep(1.5)  # the selection opens
user.button(True)
for _ in range(20):
    user.move(20, 10)
user.button(False)
size = until('dragged region by shortcut', lambda: captured('region'))
if size != (400, 200):
    sys.exit(f'FAIL dragged 400x200, the picture is {size}')

recording = cli('recording.prepare', target={'kind': 'desktop'}, format='mp4', fps=30, audio={'system': False})['recordingId']


def state():
    reply = cli('recording.inspect', id=recording)
    return reply.get('state') or reply.get('recording', {}).get('state')


until('recording can start', lambda: state() == 'ready')
cli('recording.start', id=recording)
time.sleep(4)
cli('recording.stop', id=recording)
until('recording stopped', lambda: state() == 'reviewing')
video = HOME / 'smoke.mp4'
cli('recording.saveCopy', id=recording, path=str(video), overwrite=True)
until('recording saved, bytes', lambda: video.exists() and b'moov' in video.read_bytes() and video.stat().st_size)
print('PASS')
