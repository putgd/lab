#!/usr/bin/python3
"""Does this put.gd work on this desktop at all? Captures by shortcut, a dragged region, and a screen recording.

Runs inside a desktop container (see README.md here) and talks to put.gd only the way a user or a script can."""
import ctypes
import json
import os
import pathlib
import select
import socket
import struct
import subprocess
import sys
import time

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
        from gi.repository import Gio, GLib
        self._variant = GLib.Variant
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.path = self.bus.call_sync(self.NAME, '/org/gnome/Mutter/RemoteDesktop', self.NAME, 'CreateSession',
                                       None, None, 0, -1).unpack()[0]
        self.send('Start')

    def send(self, method, signature=None, *values):
        self.bus.call_sync(self.NAME, self.path, self.NAME + '.Session', method,
                           self._variant(signature, values) if signature else None, None, 0, -1)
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
        from gi.repository import Gio, GLib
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


class WlrootsInput:
    """Keyboard and mouse through Wayland's virtual keyboard and pointer protocols (labwc, Hyprland)."""

    def __init__(self):
        path = os.environ.get('WAYLAND_DISPLAY', 'wayland-0')
        if not os.path.isabs(path):
            path = os.path.join(os.environ['XDG_RUNTIME_DIR'], path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(path)
        self.buf, self.next_id, self.globals, self.done = b'', 2, {}, set()
        self.registry = self._id()
        self._send(1, 1, struct.pack('<I', self.registry))  # wl_display.get_registry
        self._sync()
        for iface in ('wl_seat', 'zwp_virtual_keyboard_manager_v1', 'zwlr_virtual_pointer_manager_v1'):
            if iface not in self.globals:
                sys.exit(f'FAIL compositor offers no {iface}')
        seat = self._bind('wl_seat', 1)
        kbd_mgr = self._bind('zwp_virtual_keyboard_manager_v1', 1)
        ptr_mgr = self._bind('zwlr_virtual_pointer_manager_v1', 1)
        self.kbd, self.ptr = self._id(), self._id()
        self._send(kbd_mgr, 0, struct.pack('<II', seat, self.kbd))  # create_virtual_keyboard
        self._send(ptr_mgr, 0, struct.pack('<II', seat, self.ptr))  # create_virtual_pointer

        xkb = ctypes.CDLL('libxkbcommon.so.0')
        for name, restype, argtypes in [
            ('xkb_context_new', ctypes.c_void_p, [ctypes.c_int]),
            ('xkb_keymap_new_from_names', ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]),
            ('xkb_keymap_get_as_string', ctypes.c_char_p, [ctypes.c_void_p, ctypes.c_int]),
            ('xkb_state_new', ctypes.c_void_p, [ctypes.c_void_p]),
            ('xkb_state_update_key', ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int]),
            ('xkb_state_serialize_mods', ctypes.c_uint32, [ctypes.c_void_p, ctypes.c_int]),
            ('xkb_state_serialize_layout', ctypes.c_uint32, [ctypes.c_void_p, ctypes.c_int]),
        ]:
            fn = getattr(xkb, name)
            fn.restype, fn.argtypes = restype, argtypes
        keymap = xkb.xkb_keymap_new_from_names(xkb.xkb_context_new(0), None, 0)
        if not keymap:
            sys.exit('FAIL libxkbcommon could not load default keymap')
        raw = xkb.xkb_keymap_get_as_string(keymap, 1) + b'\0'
        self.xkb, self.state = xkb, xkb.xkb_state_new(keymap)
        with os.fdopen(os.memfd_create('keymap'), 'wb+') as f:
            f.write(raw)
            f.flush()
            os.lseek(f.fileno(), 0, os.SEEK_SET)
            msg = self._msg(self.kbd, 0, struct.pack('<II', 1, len(raw)))  # keymap(XKB_V1, fd, size)
            self.sock.sendmsg([msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack('i', f.fileno()))])
        self._sync()

    def _id(self):
        obj = self.next_id
        self.next_id += 1
        return obj

    @staticmethod
    def _msg(obj, op, payload=b''):
        return struct.pack('<II', obj, ((8 + len(payload)) << 16) | op) + payload

    def _send(self, obj, op, payload=b''):
        self.sock.sendall(self._msg(obj, op, payload))

    def _bind(self, iface, version):
        name, avail = self.globals[iface]
        raw = iface.encode() + b'\0'
        padded = struct.pack('<I', len(raw)) + raw + b'\0' * (-len(raw) & 3)
        obj = self._id()
        self._send(self.registry, 0, struct.pack('<I', name) + padded + struct.pack('<II', min(version, avail), obj))
        return obj

    def _sync(self):
        cb = self._id()
        self._send(1, 0, struct.pack('<I', cb))  # wl_display.sync
        while cb not in self.done:
            chunk = self.sock.recv(65536)
            if not chunk:
                sys.exit('FAIL Wayland compositor closed the connection')
            self.buf += chunk
            while len(self.buf) >= 8:
                obj, word = struct.unpack_from('<II', self.buf)
                size, op = word >> 16, word & 0xffff
                if len(self.buf) < size:
                    break
                payload, self.buf = self.buf[8:size], self.buf[size:]
                if obj == 1 and op == 0:  # wl_display.error
                    _, code, slen = struct.unpack_from('<III', payload)
                    err = payload[12:12 + slen - 1].decode('utf-8', 'replace')
                    sys.exit(f'FAIL Wayland protocol error {code}: {err}')
                elif obj == self.registry and op == 0:  # wl_registry.global
                    name, slen = struct.unpack_from('<II', payload)
                    iface = payload[8:8 + slen - 1].decode('utf-8', 'replace')
                    ver = struct.unpack_from('<I', payload, 8 + ((slen + 3) & ~3))[0]
                    self.globals[iface] = (name, ver)
                elif obj == cb and op == 0:  # wl_callback.done
                    self.done.add(cb)

    @staticmethod
    def _stamp():
        return int(time.monotonic() * 1000) & 0xffffffff

    def _key(self, code, down):
        self._send(self.kbd, 1, struct.pack('<III', self._stamp(), code, int(down)))
        if self.xkb.xkb_state_update_key(self.state, code + 8, int(down)):
            self._send(self.kbd, 2, struct.pack(
                '<IIII',
                self.xkb.xkb_state_serialize_mods(self.state, 1),
                self.xkb.xkb_state_serialize_mods(self.state, 2),
                self.xkb.xkb_state_serialize_mods(self.state, 4),
                self.xkb.xkb_state_serialize_layout(self.state, 128),
            ))
        self._sync()
        time.sleep(0.04)

    def chord(self, *keys):
        for key in keys:
            self._key(key, True)
        for key in reversed(keys):
            self._key(key, False)

    def move(self, x, y):
        self._send(self.ptr, 0, struct.pack('<Iii', self._stamp(), int(round(x * 256)), int(round(y * 256))))
        self._send(self.ptr, 4)  # frame
        self._sync()
        time.sleep(0.04)

    def button(self, down):
        self._send(self.ptr, 2, struct.pack('<III', self._stamp(), LEFT, int(bool(down))))
        self._send(self.ptr, 4)  # frame
        self._sync()
        time.sleep(0.04)


def desktop_input():
    if os.environ.get('XDG_SESSION_TYPE') == 'x11':
        return X11Input()
    desktops = os.environ.get('XDG_CURRENT_DESKTOP', '').split(':')
    if 'KDE' in desktops:
        return KdeInput()
    if 'GNOME' in desktops and 'Budgie' not in desktops:
        return GnomeInput()
    return WlrootsInput()


def captured(action):
    """The size of the picture that the newest finished capture of this kind saved."""
    for operation in cli('operation.recent')['operations']:
        if operation['action'] == action and operation.get('state') == 'completed':
            return struct.unpack('>II', pathlib.Path(operation['items'][0]['local']['path']).read_bytes()[16:24])


def verify_retained_libraries():
    libraries = pathlib.Path('/var/tmp/lab-fresh-ubuntu/retained-libraries').read_text().splitlines()
    names = {pathlib.Path(path).name for path in libraries}
    names.update(pathlib.Path(path).resolve().name for path in libraries)
    observed = set()
    for process in pathlib.Path('/proc').iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            executable = (process / 'exe').readlink().name
            if executable not in ('putgd', 'putgd-ui'):
                continue
            maps = (process / 'maps').read_text().splitlines()
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        observed.add(executable)
        for line in maps:
            fields = line.split(maxsplit=5)
            if len(fields) == 6 and fields[5].startswith(('/usr/lib/', '/lib/')):
                name = pathlib.Path(fields[5]).name
                if name in names:
                    sys.exit(f'FAIL {executable} loaded retained host library {name}')
    if observed != {'putgd', 'putgd-ui'}:
        sys.exit('FAIL the resident and Settings helper must both be observable')
    print('ok   neither process loaded libraries from the retained extra packages')


def fresh_start(settings):
    build = json.loads(subprocess.check_output([*CLI, '--version-json'], text=True, timeout=30))
    if build.get('version') != settings['version']:
        sys.exit('FAIL the running version differs from the requested release')
    print('put.gd', build['version'], build['gitCommit'], flush=True)
    if cli('desktop.setup').get('state') != 'ready':
        sys.exit('FAIL GNOME setup did not finish')
    if not cli('ui.show', view='settings').get('shown'):
        sys.exit('FAIL the Settings window did not open')
    cli('ui.settingsPage', action='inspect', page='General')
    verify_retained_libraries()
    revision = cli('settings.get')['metadata']['observedRevision']
    cli('settings.patch', expectedRevision=revision,
        patch={'archive': {'keepUploads': True}, 'actions': {'region': {'destination': 'local', 'profileId': None}}})

    user = GnomeInput()
    try:
        user.move(-4000, 4000)
        user.move(300, -700)
        cli('action.invoke', action='region')
        time.sleep(1.5)
        user.button(True)
        try:
            for _ in range(20):
                user.move(20, 10)
        finally:
            user.button(False)
        size = until('region screenshot saved', lambda: captured('region'))
        if size != (400, 200):
            sys.exit(f'FAIL dragged 400x200, the picture is {size}')
    finally:
        user.send('Stop')
    verify_retained_libraries()


settings_path = pathlib.Path('/lab-test/settings.json')
if settings_path.is_file() and (fresh := json.loads(settings_path.read_text()).get('freshUbuntu')):
    fresh_start(fresh)
    sys.exit(0)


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
