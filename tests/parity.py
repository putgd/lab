#!/usr/bin/python3
"""Verify that a lab desktop image has everything put.gd's real test suites need.

Runs inside a desktop container via `./lab test tests/parity.py --desktop NAME --putgd TAG`.
Runs all ten checks before exiting, prints one `ok` or `FAIL` line per point, and exits 1 if any failed.
"""
import array
import http.server
import json
import math
import os
import pathlib
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

import gi
from gi.repository import Gio, GLib

HOME = pathlib.Path.home()
APPIMAGE = HOME / '.local/bin/putgd.AppImage'
CLI = [str(APPIMAGE), '--cli'] if APPIMAGE.exists() else ['putgd-cli']
SESSION_TYPE = os.environ.get('XDG_SESSION_TYPE', '')
DESKTOPS = set(os.environ.get('XDG_CURRENT_DESKTOP', '').split(':'))
IS_X11 = SESSION_TYPE == 'x11'
IS_KDE = 'KDE' in DESKTOPS
IS_GNOME = 'GNOME' in DESKTOPS
IS_CINNAMON = 'X-Cinnamon' in DESKTOPS or 'Cinnamon' in DESKTOPS
IS_HYPRLAND = 'Hyprland' in DESKTOPS

HW_ENCODERS = {'vah264lpenc', 'vah264enc', 'vaapih264enc'}
# Distributions whose stock VA-API driver omits H.264 encoding for a GPU family:
# (os-release ID, excluded VARIANT_ID or None, substring in vainfo Driver version, plain reason).
NO_GPU_H264 = [
    ('fedora', 'aurora', 'radeonsi', 'Fedora stock mesa-va-drivers omits H.264/HEVC encoding on AMD'),
    ('fedora', 'aurora', 'intel ihd', 'Fedora stock libva-intel-media-driver omits H.264/HEVC encoding on Intel'),
]

results = []


def record(num, name, ok, detail=''):
    results.append((num, name, ok, detail))
    tag = 'ok  ' if ok else 'FAIL'
    suffix = f' ({detail})' if detail else ''
    print(f'{tag} {num:2d}. {name}{suffix}', flush=True)


def cli(method, timeout=60, **params):
    proc = subprocess.run([*CLI, method, json.dumps(params)], capture_output=True, text=True, timeout=timeout)
    if not proc.stdout.strip():
        raise RuntimeError(f'{method} returned no output (rc={proc.returncode}): {proc.stderr.strip()}')
    reply = json.loads(proc.stdout)
    if not reply.get('ok'):
        raise RuntimeError(f"{method} failed: {reply.get('error')}")
    return reply['result']


def wait_for(check, seconds=25, step=0.25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(step)
    return None


def os_release():
    info = {}
    for line in pathlib.Path('/etc/os-release').read_text().splitlines():
        if '=' in line:
            k, v = line.split('=', 1)
            info[k.lower()] = v.strip().strip('"').lower()
    return info


def known_no_gpu_h264(driver):
    info = os_release()
    os_id = info.get('id', '')
    variant = info.get('variant_id', '')
    for dist, excl_variant, drv_sub, reason in NO_GPU_H264:
        if os_id == dist and (not excl_variant or variant != excl_variant) and drv_sub in driver.lower():
            return reason
    return None


def rec_state(rec_id):
    reply = cli('recording.inspect', id=rec_id)
    return reply.get('state') or reply.get('recording', {}).get('state')


def run_recording(audio, seconds=3, play_cmd=None, save_path=None):
    """Run one desktop recording, optionally playing a command during it and saving an MP4 copy."""
    rec_id = cli('recording.prepare', target={'kind': 'desktop'}, format='mp4', fps=30, audio=audio)['recordingId']
    player = None
    try:
        if not wait_for(lambda: rec_state(rec_id) == 'ready', 25):
            raise RuntimeError(f'recording never became ready (state={rec_state(rec_id)})')
        cli('recording.start', id=rec_id)
        if play_cmd:
            player = subprocess.Popen(play_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(seconds)
        if player and player.poll() is None:
            player.terminate()
            player.wait(timeout=5)
            player = None
        cli('recording.stop', id=rec_id)
        if not wait_for(lambda: rec_state(rec_id) == 'reviewing', 25):
            raise RuntimeError(f'recording never reached reviewing (state={rec_state(rec_id)})')
        info = cli('recording.inspect', id=rec_id)
        if save_path:
            cli('recording.saveCopy', id=rec_id, path=str(save_path), overwrite=True)
            if not wait_for(lambda: save_path.exists() and save_path.stat().st_size > 1000 and b'moov' in save_path.read_bytes(), 30):
                raise RuntimeError(f'saved recording missing or invalid: {save_path}')
        return info
    finally:
        if player and player.poll() is None:
            player.terminate()
            try:
                player.wait(timeout=3)
            except subprocess.TimeoutExpired:
                player.kill()
        try:
            cli('recording.cancel', id=rec_id)
        except Exception:
            pass


def audio_level(mp4_path):
    """Decode audio stream to 48 kHz mono s16le via ffmpeg and return (peak, rms)."""
    proc = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(mp4_path), '-vn', '-ac', '1', '-ar', '48000', '-f', 's16le', 'pipe:1'],
        capture_output=True, timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f'ffmpeg extracted no audio from {mp4_path}: {proc.stderr.decode(errors="replace").strip()}')
    samples = array.array('h')
    samples.frombytes(proc.stdout[: len(proc.stdout) - (len(proc.stdout) % 2)])
    if not samples:
        return 0, 0.0
    peak = max(abs(s) for s in samples)
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return peak, rms


def check_gpu_encoder():
    va = subprocess.run(['vainfo', '--display', 'drm', '--device', '/dev/dri/renderD128'],
                        capture_output=True, text=True, timeout=15)
    va_out = va.stdout + '\n' + va.stderr
    driver = next((line.split('Driver version:', 1)[1].strip() for line in va_out.splitlines() if 'Driver version:' in line), '')
    enc_lines = [line.strip() for line in va_out.splitlines() if 'VAEntrypointEnc' in line]
    has_h264_va = bool(re.search(r'VAProfileH264\w*\s*:\s*VAEntrypointEncSlice', va_out))
    caps = cli('recording.capabilities')
    usable = caps.get('gstreamer', {}).get('usableH264Encoders', [])
    info = run_recording({'system': False, 'microphone': False}, seconds=2)
    prog = info.get('progress') or info.get('recording', {}).get('progress') or {}
    used = prog.get('encoder', '')
    if has_h264_va and used in HW_ENCODERS:
        return True, f'encoder={used}, driver={driver}'
    reason = known_no_gpu_h264(driver)
    if reason and enc_lines and used:
        return True, f'software fallback {used} (va_enc={len(enc_lines)}); known: {reason}'
    return False, f'used={used!r}, usable={usable}, va_enc={len(enc_lines)}, driver={driver!r}'


def check_sound():
    sink = subprocess.run(['pactl', 'get-default-sink'], capture_output=True, text=True, timeout=10).stdout.strip()
    if not sink or sink == '@DEFAULT_SINK@':
        return False, f'no default PulseAudio sink ({sink!r})'
    sys_mp4 = HOME / 'parity-sys.mp4'
    sys_mp4.unlink(missing_ok=True)
    run_recording(
        {'system': True, 'microphone': False}, seconds=3,
        play_cmd=['gst-launch-1.0', '-q', 'audiotestsrc', 'freq=440', 'volume=0.3', '!', 'audioconvert', '!', 'pulsesink'],
        save_path=sys_mp4,
    )
    sys_peak, sys_rms = audio_level(sys_mp4)
    if sys_peak < 1000 or sys_rms < 200:
        return False, f'system audio too quiet: peak={sys_peak}, rms={sys_rms:.0f}'

    prev_source = subprocess.run(['pactl', 'get-default-source'], capture_output=True, text=True, timeout=10).stdout.strip()
    mods = []
    try:
        def load(*args):
            out = subprocess.check_output(['pactl', 'load-module', *args], text=True, timeout=10).strip()
            mods.append(out)
            return out

        load('module-null-sink', 'sink_name=parity_mic_sink', 'sink_properties=device.description=ParityMicSink')
        load('module-remap-source', 'master=parity_mic_sink.monitor', 'source_name=parity_mic',
             'source_properties=device.description=ParityMic')
        load('module-null-sink', 'sink_name=parity_drain', 'sink_properties=device.description=ParityDrain')
        load('module-loopback', 'source=parity_mic', 'sink=parity_drain')
        subprocess.run(['pactl', 'set-default-source', 'parity_mic'], check=True, timeout=10)
        mic_ready = wait_for(
            lambda: any(m.get('id') == 'parity_mic' or m.get('name') == 'parity_mic'
                        for m in cli('recording.microphones').get('microphones', []))
            or cli('recording.microphones').get('available'),
            seconds=10,
        )
        if not mic_ready:
            return False, f"virtual mic not seen by recording.microphones: {cli('recording.microphones')}"
        mic_mp4 = HOME / 'parity-mic.mp4'
        mic_mp4.unlink(missing_ok=True)
        run_recording(
            {'system': False, 'microphone': True, 'microphoneDevice': 'parity_mic'}, seconds=3,
            play_cmd=['gst-launch-1.0', '-q', 'audiotestsrc', 'freq=880', 'volume=0.3', '!', 'audioconvert', '!',
                      'pulsesink', 'device=parity_mic_sink'],
            save_path=mic_mp4,
        )
        mic_peak, mic_rms = audio_level(mic_mp4)
        if mic_peak < 1000 or mic_rms < 200:
            return False, f'virtual mic audio too quiet: peak={mic_peak}, rms={mic_rms:.0f}'
        return True, f'sink={sink}, sys peak={sys_peak}/rms={sys_rms:.0f}, mic peak={mic_peak}/rms={mic_rms:.0f}'
    finally:
        if prev_source and prev_source != '@DEFAULT_SOURCE@':
            subprocess.run(['pactl', 'set-default-source', prev_source], capture_output=True, timeout=10)
        for mod in reversed(mods):
            subprocess.run(['pactl', 'unload-module', mod], capture_output=True, timeout=10)


def check_tray():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)

    def prop(dest, path, iface, name):
        return bus.call_sync(dest, path, 'org.freedesktop.DBus.Properties', 'Get',
                             GLib.Variant('(ss)', (iface, name)), GLib.VariantType('(v)'), 0, 5000).unpack()[0]

    hosted = prop('org.kde.StatusNotifierWatcher', '/StatusNotifierWatcher',
                  'org.kde.StatusNotifierWatcher', 'IsStatusNotifierHostRegistered')
    if not hosted:
        return False, 'IsStatusNotifierHostRegistered is False'
    items = prop('org.kde.StatusNotifierWatcher', '/StatusNotifierWatcher',
                 'org.kde.StatusNotifierWatcher', 'RegisteredStatusNotifierItems')
    for item in items:
        dest, path = (item.split('/', 1)[0], '/' + item.split('/', 1)[1]) if '/' in item else (item, '/StatusNotifierItem')
        try:
            sni_id = str(prop(dest, path, 'org.kde.StatusNotifierItem', 'Id'))
            title = str(prop(dest, path, 'org.kde.StatusNotifierItem', 'Title'))
        except Exception:
            continue
        if 'put' not in (sni_id + title).lower():
            continue
        menu_path = prop(dest, path, 'org.kde.StatusNotifierItem', 'Menu')
        layout = bus.call_sync(dest, menu_path, 'com.canonical.dbusmenu', 'GetLayout',
                               GLib.Variant('(iias)', (0, -1, [])), None, 0, 5000).unpack()
        rows = layout[1][2]  # (revision, (id, props, children))
        if len(rows) >= 3:
            return True, f'item={sni_id}, menu_rows={len(rows)}'
        return False, f'put.gd tray menu has only {len(rows)} rows'
    return False, f'put.gd not in RegisteredStatusNotifierItems: {items}'


def check_notifications_and_keyring():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    srv = bus.call_sync('org.freedesktop.Notifications', '/org/freedesktop/Notifications',
                        'org.freedesktop.Notifications', 'GetServerInformation', None, None, 0, 5000).unpack()
    nid = bus.call_sync('org.freedesktop.Notifications', '/org/freedesktop/Notifications',
                        'org.freedesktop.Notifications', 'Notify',
                        GLib.Variant('(susssasa{sv}i)', ('putgd-parity', 0, '', 'Parity', 'check', [], {}, 1000)),
                        GLib.VariantType('(u)'), 0, 5000).unpack()[0]
    bus.call_sync('org.freedesktop.Notifications', '/org/freedesktop/Notifications',
                  'org.freedesktop.Notifications', 'CloseNotification', GLib.Variant('(u)', (nid,)), None, 0, 5000)

    secret = 'parity-secret-value-99'
    store = subprocess.run(['secret-tool', 'store', '--label=putgd-parity', 'parity_suite', 'check'],
                           input=secret, text=True, capture_output=True, timeout=10)
    if store.returncode != 0:
        return False, f'secret-tool store failed: {store.stderr.strip()}'
    got = subprocess.run(['secret-tool', 'lookup', 'parity_suite', 'check'],
                         text=True, capture_output=True, timeout=10)
    subprocess.run(['secret-tool', 'clear', 'parity_suite', 'check'], capture_output=True, timeout=10)
    if got.returncode != 0 or got.stdout != secret:
        return False, f'secret-tool lookup mismatch: rc={got.returncode}, out={got.stdout!r}'
    return True, f'notify={srv[0]}, keyring store/lookup ok'


def check_file_manager():
    if IS_GNOME:
        fm = 'nautilus'
        entries = [pathlib.Path('/usr/lib64/nautilus/extensions-4/libputgd-nautilus.so'),
                   pathlib.Path('/usr/lib/x86_64-linux-gnu/nautilus/extensions-4/libputgd-nautilus.so')]
    elif IS_KDE:
        fm = 'dolphin'
        entries = [pathlib.Path('/usr/share/kio/servicemenus/putgd-upload.desktop'),
                   HOME / '.local/share/kio/servicemenus/putgd-upload.desktop']
    elif IS_HYPRLAND and shutil.which('folio'):
        fm = 'folio'
        entries = [pathlib.Path('/usr/share/folio/plugins/putgd/manifest.json'),
                   HOME / '.local/share/folio/plugins/putgd/manifest.json']
    else:
        fm = 'nemo'
        entries = [pathlib.Path('/usr/share/nemo/actions/putgd-upload.nemo_action'),
                   HOME / '.local/share/nemo/actions/putgd-upload.nemo_action']

    if not shutil.which(fm):
        return False, f'{fm} not installed'
    with tempfile.TemporaryDirectory(prefix='parity-fm-') as tmpdir:
        proc = subprocess.Popen([fm, tmpdir], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(2.5)
            if proc.poll() is not None and proc.returncode != 0:
                return False, f'{fm} exited with {proc.returncode}'
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            subprocess.run(['pkill', '-u', str(os.getuid()), '-x', fm], capture_output=True)

    found = next((str(p) for p in entries if p.exists()), None)
    if not found:
        if APPIMAGE.exists() and fm == 'nautilus':
            return True, f'{fm} ran (AppImage has no Nautilus .so extension)'
        return False, f'{fm} ran, but no put.gd menu entry found in {[str(p) for p in entries]}'
    return True, f'{fm} ran, entry={found}'


def atspi_desktop():
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
    Atspi.set_timeout(3000, 0)
    return Atspi, Atspi.get_desktop(0)


def find_atspi_nodes(node, predicate, depth=0, max_depth=12):
    out = []
    if node is None or depth > max_depth:
        return out
    try:
        if predicate(node):
            out.append(node)
        count = node.get_child_count()
    except Exception:
        return out
    for i in range(min(count, 80)):
        try:
            child = node.get_child_at_index(i)
        except Exception:
            continue
        out.extend(find_atspi_nodes(child, predicate, depth + 1, max_depth))
    return out


def check_firefox():
    if not shutil.which('firefox'):
        return False, 'firefox not installed'
    token = f'putgd-parity-{os.getpid()}'
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = f'<!doctype html><html><head><title>{token}</title></head><body style="background:#ff00aa"><h1>{token}</h1></body></html>'.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    proc = None
    try:
        with tempfile.TemporaryDirectory(prefix='parity-ff-') as profile:
            proc = subprocess.Popen(
                ['firefox', '--new-instance', '--no-remote', '--profile', profile, f'http://127.0.0.1:{port}/'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if not wait_for(lambda: len(hits) > 0, seconds=35):
                return False, 'Firefox did not request the local page'

            def ff_window():
                Atspi, desktop = atspi_desktop()
                for i in range(desktop.get_child_count()):
                    app = desktop.get_child_at_index(i)
                    if not app or 'firefox' not in (app.get_name() or '').lower():
                        continue
                    for j in range(app.get_child_count()):
                        win = app.get_child_at_index(j)
                        if not win:
                            continue
                        name = win.get_name() or ''
                        states = win.get_state_set()
                        if token in name and states.contains(Atspi.StateType.SHOWING):
                            return name
                return None

            win_name = wait_for(ff_window, seconds=25, step=0.5)
            if not win_name:
                return False, 'Firefox loaded page, but no showing window with page title found via AT-SPI'
            return True, f'loaded http://127.0.0.1:{port}/, window={win_name!r}'
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        server.shutdown()
        server.server_close()


def check_atspi_putgd():
    cli('ui.show', view='history')
    try:
        def find_button():
            Atspi, desktop = atspi_desktop()
            for i in range(desktop.get_child_count()):
                app = desktop.get_child_at_index(i)
                if not app:
                    continue
                aname = (app.get_name() or '').lower()
                if 'putgd' not in aname and 'put.gd' not in aname:
                    continue
                for j in range(app.get_child_count()):
                    win = app.get_child_at_index(j)
                    if not win or not win.get_state_set().contains(Atspi.StateType.SHOWING):
                        continue
                    buttons = find_atspi_nodes(
                        win,
                        lambda n: n.get_role() == Atspi.Role.PUSH_BUTTON and bool((n.get_name() or '').strip()),
                    )
                    if buttons:
                        return (win.get_name(), buttons[0].get_name())
            return None

        found = wait_for(find_button, seconds=20, step=0.5)
        if not found:
            return False, 'put.gd showing window or named button not visible in AT-SPI'
        return True, f'window={found[0]!r}, button={found[1]!r}'
    finally:
        try:
            cli('ui.history', action='close')
        except Exception:
            pass


def capture_desktop_size():
    before = {op['id'] for op in cli('operation.recent')['operations']}
    cli('action.invoke', action='desktop')

    def done():
        for op in cli('operation.recent')['operations']:
            if op['id'] not in before and op['action'] == 'desktop' and op.get('state') == 'completed':
                data = pathlib.Path(op['items'][0]['local']['path']).read_bytes()
                return struct.unpack('>II', data[16:24])
        return None

    size = wait_for(done, seconds=25)
    if not size:
        raise RuntimeError('desktop capture did not complete')
    return size


def check_two_screens():
    cleanup = []
    try:
        if IS_X11:
            q = subprocess.check_output(['xrandr', '--query'], text=True, timeout=10)
            connected = re.findall(r'^(\S+)\s+connected', q, re.M)
            disconnected = re.findall(r'^(\S+)\s+disconnected', q, re.M)
            if not connected or not disconnected:
                return False, f'need a second dummy output in xrandr (connected={connected}, disconnected={disconnected})'
            primary, second = connected[0], disconnected[0]
            mode_name = '1280x800'
            subprocess.run(['xrandr', '--addmode', second, mode_name], capture_output=True)
            # Enabling a disconnected dummy output triggers the desktop's hotplug handler, which may reset it to
            # its preferred 1920x1080 mode; apply 1280x800 again once connected so the layout settles at 3200x1080.
            def set_second():
                subprocess.run(['xrandr', '--output', second, '--mode', mode_name, '--right-of', primary],
                               capture_output=True, timeout=10)
                return 'current 3200 x 1080' in subprocess.check_output(['xrandr', '--query'], text=True, timeout=10)
            set_second()
            time.sleep(1.5)
            cleanup.append(lambda: subprocess.run(['xrandr', '--output', second, '--off'], capture_output=True))
            if not wait_for(set_second, seconds=10, step=0.5):
                return False, f'xrandr did not settle at 3200x1080'
            time.sleep(1.0)
        elif IS_KDE:
            proc = subprocess.Popen(
                ['krfb-virtualmonitor', '--name', 'parity2', '--resolution', '1280x800', '--port', '0', '--password', 'parity'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            cleanup.append(lambda: (proc.terminate(), proc.wait(timeout=5)))
            time.sleep(2.5)
            if proc.poll() is not None:
                return False, f'krfb-virtualmonitor exited early ({proc.returncode})'
        elif IS_GNOME:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION)
            sc = 'org.gnome.Mutter.ScreenCast'
            sess = bus.call_sync(sc, '/org/gnome/Mutter/ScreenCast', sc, 'CreateSession',
                                 GLib.Variant('(a{sv})', ({},)), GLib.VariantType('(o)'), 0, 5000).unpack()[0]
            stream = bus.call_sync(sc, sess, sc + '.Session', 'RecordVirtual',
                                   GLib.Variant('(a{sv})', ({'is-platform': GLib.Variant('b', False)},)),
                                   GLib.VariantType('(o)'), 0, 5000).unpack()[0]
            node = []
            loop = GLib.MainLoop()

            def on_added(_conn, _sender, _path, _iface, _sig, params):
                node.append(params.unpack()[0])
                loop.quit()

            sub = bus.signal_subscribe(sc, sc + '.Stream', 'PipeWireStreamAdded', stream, None, 0, on_added)
            bus.call_sync(sc, sess, sc + '.Session', 'Start', None, None, 0, 5000)
            GLib.timeout_add(10000, loop.quit)
            loop.run()
            bus.signal_unsubscribe(sub)
            cleanup.append(lambda: bus.call_sync(sc, sess, sc + '.Session', 'Stop', None, None, 0, 5000))
            if not node:
                return False, 'Mutter RecordVirtual never emitted PipeWireStreamAdded'
            gst = subprocess.Popen(
                ['gst-launch-1.0', '-q', 'pipewiresrc', f'path={node[0]}', '!',
                 'video/x-raw,width=1280,height=800', '!', 'fakesink'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            cleanup.append(lambda: (gst.terminate(), gst.wait(timeout=5)))
            time.sleep(2.5)
        elif IS_HYPRLAND:
            sig = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE')
            if not sig:
                inst = json.loads(subprocess.check_output(['hyprctl', 'instances', '-j'], text=True, timeout=10))
                sig = inst[0]['instance']
            henv = dict(os.environ, HYPRLAND_INSTANCE_SIGNATURE=sig)
            subprocess.run(['hyprctl', 'output', 'create', 'headless', 'PARITY2'], check=True, env=henv, timeout=10)
            cleanup.append(lambda: subprocess.run(['hyprctl', 'output', 'remove', 'PARITY2'], env=henv, capture_output=True))
            subprocess.run(
                ['hyprctl', 'eval', 'hl.monitor({ output = "PARITY2", mode = "1280x800@60", position = "1920x0", scale = 1 })'],
                check=True, env=henv, timeout=10,
            )
            time.sleep(1.5)
        else:
            return False, f'unsupported desktop for two screens: {DESKTOPS}'

        size = wait_for(lambda: s if (s := capture_desktop_size()) == (3200, 1080) else None, seconds=15, step=1)
        if size != (3200, 1080):
            actual = capture_desktop_size()
            return False, f'expected 3200x1080 with second screen, got {actual}'
    finally:
        for fn in reversed(cleanup):
            try:
                fn()
            except Exception:
                pass

    restored = wait_for(lambda: s if (s := capture_desktop_size()) == (1920, 1080) else None, seconds=15, step=1)
    if restored != (1920, 1080):
        return False, f'after removing second screen, expected 1920x1080, got {capture_desktop_size()}'
    return True, 'added 1280x800 -> 3200x1080, removed -> 1920x1080'


def check_clipboard():
    from PIL import Image, ImageDraw, ImageFont

    with tempfile.TemporaryDirectory(prefix='parity-clip-') as tmpdir:
        img_path = pathlib.Path(tmpdir) / 'text.png'
        img = Image.new('RGB', (600, 140), 'white')
        draw = ImageDraw.Draw(img)
        font = None
        for candidate in [
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
            '/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf',
            '/usr/share/fonts/google-noto/NotoSans-Bold.ttf',
            '/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf',
            '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
        ]:
            if pathlib.Path(candidate).exists():
                font = ImageFont.truetype(candidate, 52)
                break
        draw.text((30, 40), 'PUTGD PARITY 42', fill='black', font=font)
        img.save(img_path)

        op_id = cli('text.recognize', source='file', path=str(img_path), copy=True)['operationId']
        rec = wait_for(lambda: r if (r := cli('text.inspect', id=op_id)).get('state') in ('completed', 'failed') else None, 30)
        if not rec or rec.get('state') != 'completed' or rec.get('copyStatus') != 'copied':
            return False, f'text.recognize failed to copy: {rec}'

        text_cmd = ['xclip', '-o', '-selection', 'clipboard'] if IS_X11 else ['wl-paste', '--no-newline']
        clip_text = subprocess.run(text_cmd, capture_output=True, text=True, timeout=10).stdout
        if 'PUTGD' not in clip_text or '42' not in clip_text:
            return False, f'clipboard text mismatch: {clip_text!r}'

    # Picture copied by put.gd: use the latest completed image in History.
    records = cli('history.list', limit=10, category='images').get('records', [])
    if not records:
        capture_desktop_size()
        records = wait_for(lambda: cli('history.list', limit=10, category='images').get('records', []), seconds=10) or []
    if not records:
        return False, 'no image record in History to copy'
    cli('history.copyImage', id=records[0]['id'])
    img_cmd = ['xclip', '-o', '-selection', 'clipboard', '-target', 'image/png'] if IS_X11 else ['wl-paste', '--type', 'image/png']
    raw = subprocess.run(img_cmd, capture_output=True, timeout=10).stdout
    if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return False, f'clipboard PNG missing or invalid ({len(raw)} bytes)'
    w, h = struct.unpack('>II', raw[16:24])
    return True, f'text={clip_text.strip()!r}, image={w}x{h} ({len(raw)} bytes)'


def putgd_pids():
    out = subprocess.run(['pgrep', '-u', str(os.getuid()), '-f', 'putgd'], capture_output=True, text=True).stdout
    pids = set()
    for tok in out.split():
        pid = int(tok)
        try:
            exe = os.path.basename(os.readlink(f'/proc/{pid}/exe'))
            if 'putgd' in exe and 'cli' not in exe and pid != os.getpid():
                pids.add(pid)
        except OSError:
            pass
    return pids


def check_relogin():
    before_pids = putgd_pids()
    if not before_pids:
        return False, 'could not find running putgd PID before logout'
    rev = cli('settings.get')['metadata']['observedRevision']
    cli('settings.patch', expectedRevision=rev, patch={'preferences': {'launchAtLogin': True}})
    autostart = HOME / '.config/autostart/putgd.desktop'
    if not wait_for(autostart.exists, seconds=10):
        return False, f'{autostart} was not created by preferences.launchAtLogin=true'

    # Hide lab-putgd's autostart so only put.gd's own login entry can start it after re-login.
    hide_lab = HOME / '.config/autostart/putgd-lab.desktop'
    hide_lab.write_text('[Desktop Entry]\nType=Application\nHidden=true\n')
    try:
        if IS_GNOME:
            subprocess.run(['gnome-session-quit', '--logout', '--no-prompt'], check=True, timeout=15)
        elif IS_KDE:
            subprocess.run(['gdbus', 'call', '--session', '--dest', 'org.kde.Shutdown',
                            '--object-path', '/Shutdown', '--method', 'org.kde.Shutdown.logout'],
                           check=True, capture_output=True, timeout=15)
        elif IS_CINNAMON:
            subprocess.run(['cinnamon-session-quit', '--logout', '--no-prompt'], check=True, timeout=15)
        elif IS_HYPRLAND:
            subprocess.run(['uwsm', 'stop'], check=True, timeout=15)
        else:
            return False, f'unknown logout command for {DESKTOPS}'

        if not wait_for(lambda: not (putgd_pids() & before_pids), seconds=30, step=0.5):
            return False, f'old put.gd PIDs {before_pids} never exited after logout'

        def back_up():
            try:
                cli('settings.get', timeout=5)
                now = putgd_pids()
                return now if now and not (now & before_pids) else None
            except Exception:
                return None

        after_pids = wait_for(back_up, seconds=60, step=1.0)
        if not after_pids:
            return False, 'put.gd did not come back after re-login'
        return True, f'old_pids={sorted(before_pids)} -> new_pids={sorted(after_pids)}'
    finally:
        hide_lab.unlink(missing_ok=True)


CHECKS = [
    (1, 'GPU video encoder', check_gpu_encoder),
    (2, 'sound and virtual microphone', check_sound),
    (3, 'tray host and put.gd menu', check_tray),
    (4, 'notification server and keyring', check_notifications_and_keyring),
    (5, 'file manager and put.gd menu entry', check_file_manager),
    (6, 'Firefox opens local page on screen', check_firefox),
    (7, 'AT-SPI sees put.gd window and button', check_atspi_putgd),
    (8, 'two screens (3200x1080) and removal', check_two_screens),
    (10, 'clipboard text and image', check_clipboard),
    (9, 'survives logout and re-login', check_relogin),
]

for num, name, fn in CHECKS:
    try:
        ok, detail = fn()
        record(num, name, ok, detail)
    except Exception as exc:
        record(num, name, False, f'{type(exc).__name__}: {exc}')

passed = sum(1 for _, _, ok, _ in results if ok)
print(f'\n{passed} of {len(results)} passed', flush=True)
sys.exit(0 if passed == len(results) else 1)
