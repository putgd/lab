#!/usr/bin/python3
"""Does this put.gd work on this desktop at all? Captures by shortcut, a dragged region, and a screen recording.

Runs inside a desktop container (see README.md here) and talks to put.gd only the way a user or a script can."""
import ctypes
import json
import os
import pathlib
import select
import struct
import subprocess
import sys
import time

from gi.repository import Gio, GLib

HOME = pathlib.Path.home()
APPIMAGE = HOME / '.local/bin/putgd.AppImage'
CLI = [str(APPIMAGE), '--cli'] if APPIMAGE.exists() else ['putgd-cli']
CTRL, SHIFT, ALT, D, R, LEFT = 29, 42, 56, 32, 19, 0x110  # Linux key and button codes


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


class GnomeInput:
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


class KdeInput:
    """Keyboard and mouse through KWin's Emulated Input Server (libei)."""
    SEAT_ADDED, DEVICE_ADDED, DEVICE_RESUMED = 3, 5, 8
    CAP_POINTER, CAP_KEYBOARD, CAP_BUTTON = 1, 4, 32

    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        reply, fds = self.bus.call_with_unix_fd_list_sync(
            'org.kde.KWin', '/org/kde/KWin/EIS/RemoteDesktop', 'org.kde.KWin.EIS.RemoteDesktop', 'connectToEIS',
            GLib.Variant('(i)', (7,)), GLib.VariantType('(hi)'), 0, -1, None, None)
        fd = os.dup(fds.get(reply.unpack()[0]))
        self.lib = lib = ctypes.CDLL('libei.so.1')
        for name, restype, argtypes in [
            ('ei_new_sender', ctypes.c_void_p, [ctypes.c_void_p]),
            ('ei_configure_name', None, [ctypes.c_void_p, ctypes.c_char_p]),
            ('ei_setup_backend_fd', ctypes.c_int, [ctypes.c_void_p, ctypes.c_int]),
            ('ei_get_fd', ctypes.c_int, [ctypes.c_void_p]),
            ('ei_dispatch', None, [ctypes.c_void_p]),
            ('ei_get_event', ctypes.c_void_p, [ctypes.c_void_p]),
            ('ei_event_get_type', ctypes.c_int, [ctypes.c_void_p]),
            ('ei_event_get_seat', ctypes.c_void_p, [ctypes.c_void_p]),
            ('ei_event_get_device', ctypes.c_void_p, [ctypes.c_void_p]),
            ('ei_event_unref', None, [ctypes.c_void_p]),
            ('ei_seat_bind_capabilities', None,
             [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]),
            ('ei_device_ref', ctypes.c_void_p, [ctypes.c_void_p]),
            ('ei_device_has_capability', ctypes.c_bool, [ctypes.c_void_p, ctypes.c_int]),
            ('ei_device_start_emulating', None, [ctypes.c_void_p, ctypes.c_uint32]),
            ('ei_device_keyboard_key', None, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_bool]),
            ('ei_device_pointer_motion', None, [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]),
            ('ei_device_button_button', None, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_bool]),
            ('ei_device_frame', None, [ctypes.c_void_p, ctypes.c_uint64]),
            ('ei_now', ctypes.c_uint64, [ctypes.c_void_p]),
        ]:
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = restype, argtypes
        self.ei = lib.ei_new_sender(None)
        lib.ei_configure_name(self.ei, b'putgd-lab-smoke')
        if lib.ei_setup_backend_fd(self.ei, fd) != 0:
            sys.exit('FAIL could not connect to KWin EIS')
        self.kbd = self.ptr = None
        eifd, ready, seq, end = lib.ei_get_fd(self.ei), set(), 0, time.monotonic() + 10
        while time.monotonic() < end and not (self.kbd in ready and self.ptr in ready):
            if select.select([eifd], [], [], 0.1)[0]:
                lib.ei_dispatch(self.ei)
            while ev := lib.ei_get_event(self.ei):
                kind = lib.ei_event_get_type(ev)
                if kind == self.SEAT_ADDED:
                    lib.ei_seat_bind_capabilities(
                        lib.ei_event_get_seat(ev), self.CAP_POINTER, self.CAP_KEYBOARD, self.CAP_BUTTON, 0)
                elif kind == self.DEVICE_ADDED:
                    dev = lib.ei_event_get_device(ev)
                    if lib.ei_device_has_capability(dev, self.CAP_KEYBOARD):
                        self.kbd = lib.ei_device_ref(dev)
                    if lib.ei_device_has_capability(dev, self.CAP_POINTER):
                        self.ptr = lib.ei_device_ref(dev)
                elif kind == self.DEVICE_RESUMED:
                    dev = lib.ei_event_get_device(ev)
                    seq += 1
                    lib.ei_device_start_emulating(dev, seq)
                    ready.add(dev)
                lib.ei_event_unref(ev)
        if not (self.kbd in ready and self.ptr in ready):
            sys.exit('FAIL KWin EIS did not provide keyboard and pointer devices')

    def frame(self, dev):
        self.lib.ei_device_frame(dev, self.lib.ei_now(self.ei))
        time.sleep(0.04)

    def chord(self, *keys):
        for key in keys:
            self.lib.ei_device_keyboard_key(self.kbd, key, True)
            self.frame(self.kbd)
        for key in reversed(keys):
            self.lib.ei_device_keyboard_key(self.kbd, key, False)
            self.frame(self.kbd)

    def move(self, x, y):
        self.lib.ei_device_pointer_motion(self.ptr, float(x), float(y))
        self.frame(self.ptr)

    def button(self, down):
        self.lib.ei_device_button_button(self.ptr, LEFT, down)
        self.frame(self.ptr)


class X11Input:
    """Keyboard and mouse through XTEST, so Cinnamon's shortcuts and put.gd's grabs fire normally."""

    def __init__(self):
        self.x11 = ctypes.CDLL('libX11.so.6')
        self.xtst = ctypes.CDLL('libXtst.so.6')
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XSync.restype = ctypes.c_int
        self.x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.xtst.XTestQueryExtension.restype = ctypes.c_int
        self.xtst.XTestQueryExtension.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ]
        self.xtst.XTestFakeKeyEvent.restype = ctypes.c_int
        self.xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeRelativeMotionEvent.restype = ctypes.c_int
        self.xtst.XTestFakeRelativeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeButtonEvent.restype = ctypes.c_int
        self.xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.dpy = self.x11.XOpenDisplay(None)
        if not self.dpy:
            sys.exit('FAIL could not open X11 display')
        ev, err, major, minor = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        if not self.xtst.XTestQueryExtension(
                self.dpy, ctypes.byref(ev), ctypes.byref(err), ctypes.byref(major), ctypes.byref(minor)):
            sys.exit('FAIL XTEST extension unavailable')

    def sync(self):
        self.x11.XSync(self.dpy, 0)
        time.sleep(0.04)

    def chord(self, *keys):
        for key in keys:
            self.xtst.XTestFakeKeyEvent(self.dpy, key + 8, 1, 0)
            self.sync()
        for key in reversed(keys):
            self.xtst.XTestFakeKeyEvent(self.dpy, key + 8, 0, 0)
            self.sync()

    def move(self, x, y):
        self.xtst.XTestFakeRelativeMotionEvent(self.dpy, int(x), int(y), 0)
        self.sync()

    def button(self, down):
        self.xtst.XTestFakeButtonEvent(self.dpy, 1, int(bool(down)), 0)
        self.sync()


def desktop_input():
    if os.environ.get('XDG_SESSION_TYPE') == 'x11':
        return X11Input()
    if 'KDE' in os.environ.get('XDG_CURRENT_DESKTOP', '').split(':'):
        return KdeInput()
    return GnomeInput()


def captured(action):
    """The size of the picture that the newest finished capture of this kind saved."""
    for operation in cli('operation.recent')['operations']:
        if operation['action'] == action and operation.get('state') == 'completed':
            return struct.unpack('>II', pathlib.Path(operation['items'][0]['local']['path']).read_bytes()[16:24])


print('put.gd', subprocess.run([*CLI, '--version'], capture_output=True, text=True).stdout.strip(), flush=True)
revision = cli('settings.get')['metadata']['observedRevision']
cli('settings.patch', expectedRevision=revision, patch={'actions': {
    'desktop': {'shortcut': 'Ctrl+Alt+Shift+D'}, 'region': {'shortcut': 'Ctrl+Alt+R'}}})
user = desktop_input()
time.sleep(1.5)  # desktop takes over the new shortcuts

user.chord(CTRL, SHIFT, ALT, D)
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
