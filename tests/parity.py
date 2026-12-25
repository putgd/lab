#!/usr/bin/python3
"""Verify that a lab desktop image has everything put.gd's real test suites need.

Runs inside a desktop container via `./lab test tests/parity.py --desktop NAME --putgd TAG`.
Runs all ten checks before exiting, prints one `ok` or `FAIL` line per point, and exits 1 if any failed.
"""
import array, http.server, json, math, os, pathlib, re, shutil, struct, subprocess, sys, tempfile, threading, time
import gi
from gi.repository import Gio, GLib

HOME = pathlib.Path.home()
APPIMAGE = HOME / '.local/bin/putgd.AppImage'
CLI = [str(APPIMAGE), '--cli'] if APPIMAGE.exists() else ['putgd-cli']
IS_X11 = os.environ.get('XDG_SESSION_TYPE') == 'x11'
DESKTOPS = set(os.environ.get('XDG_CURRENT_DESKTOP', '').split(':'))
IS_KDE, IS_GNOME, IS_CINNAMON, IS_BUDGIE = (
    'KDE' in DESKTOPS, 'GNOME' in DESKTOPS and 'Budgie' not in DESKTOPS,
    bool(DESKTOPS & {'X-Cinnamon', 'Cinnamon'}), 'Budgie' in DESKTOPS)
IS_HYPRLAND = 'Hyprland' in DESKTOPS

HW_ENCODERS = {'vah264lpenc', 'vah264enc', 'vaapih264enc'}
# Distributions whose stock VA-API driver omits H.264 encoding for a GPU family:
# (os-release ID, excluded VARIANT_ID or None, substring in vainfo Driver version, plain reason).
NO_GPU_H264 = [
    ('fedora', 'aurora', 'radeonsi', 'Fedora stock mesa-va-drivers omits H.264/HEVC encoding on AMD'),
    ('fedora', 'aurora', 'intel ihd', 'Fedora stock libva-intel-media-driver omits H.264/HEVC encoding on Intel'),
]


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
        if value := check():
            return value
        time.sleep(step)
    return None


def stop_proc(proc, timeout=5):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()


def dbus_prop(bus, dest, path, iface, name):
    return bus.call_sync(dest, path, 'org.freedesktop.DBus.Properties', 'Get',
                         GLib.Variant('(ss)', (iface, name)), GLib.VariantType('(v)'), 0, 10000).unpack()[0]


def known_no_gpu_h264(driver):
    info = {k.lower(): v.strip().strip('"').lower()
            for line in pathlib.Path('/etc/os-release').read_text().splitlines() if '=' in line
            for k, v in [line.split('=', 1)]}
    for dist, excl_variant, drv_sub, reason in NO_GPU_H264:
        if info.get('id') == dist and (not excl_variant or info.get('variant_id') != excl_variant) and drv_sub in driver.lower():
            return reason
    return None


def start_tone(hz, sink=None, seconds=15):
    """Play a clean sine wave into PulseAudio via pacat (starts immediately, unlike gst-launch-1.0)."""
    wave = array.array('h', (round(9000 * math.sin(math.tau * hz * n / 48000)) for n in range(48000)))
    raw = wave.tobytes() * seconds
    cmd = ['pacat', '--format=s16le', '--rate=48000', '--channels=1'] + (['-d', sink] if sink else [])
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def feed():
        try:
            proc.stdin.write(raw)
            proc.stdin.close()
        except OSError:
            pass
    threading.Thread(target=feed, daemon=True).start()
    return proc


def run_recording(audio, seconds=3, tone=None, save_path=None):
    rec_id = cli('recording.prepare', target={'kind': 'desktop'}, format='mp4', fps=30, audio=audio)['recordingId']
    state = lambda: (r := cli('recording.inspect', id=rec_id)).get('state') or r.get('recording', {}).get('state')
    player = None
    try:
        if not wait_for(lambda: state() == 'ready', 25):
            raise RuntimeError(f'recording never became ready (state={state()})')
        if tone:
            player = start_tone(*tone)
            time.sleep(0.3)
        cli('recording.start', id=rec_id)
        time.sleep(seconds)
        stop_proc(player)
        cli('recording.stop', id=rec_id)
        if not wait_for(lambda: state() == 'reviewing', 25):
            raise RuntimeError(f'recording never reached reviewing (state={state()})')
        info = cli('recording.inspect', id=rec_id)
        if save_path:
            cli('recording.saveCopy', id=rec_id, path=str(save_path), overwrite=True)
            if not wait_for(lambda: save_path.exists() and save_path.stat().st_size > 1000 and b'moov' in save_path.read_bytes(), 30):
                raise RuntimeError(f'saved recording missing or invalid: {save_path}')
        return info
    finally:
        stop_proc(player, 3)
        try:
            cli('recording.cancel', id=rec_id)
        except Exception:
            pass


def audio_level(mp4_path):
    proc = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(mp4_path), '-vn', '-ac', '1', '-ar', '48000',
                           '-f', 's16le', 'pipe:1'], capture_output=True, timeout=30)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f'ffmpeg extracted no audio from {mp4_path}: {proc.stderr.decode(errors="replace").strip()}')
    samples = array.array('h')
    samples.frombytes(proc.stdout[: len(proc.stdout) - len(proc.stdout) % 2])
    if not samples:
        return 0, 0.0
    return max(abs(s) for s in samples), math.sqrt(sum(s * s for s in samples) / len(samples))


def check_gpu_encoder():
    va = subprocess.run(['vainfo', '--display', 'drm', '--device', '/dev/dri/renderD128'], capture_output=True, text=True, timeout=15)
    va_out = va.stdout + '\n' + va.stderr
    driver = next((line.split('Driver version:', 1)[1].strip() for line in va_out.splitlines() if 'Driver version:' in line), '')
    enc_lines = [line for line in va_out.splitlines() if 'VAEntrypointEnc' in line]
    has_h264_va = bool(re.search(r'VAProfileH264\w*\s*:\s*VAEntrypointEncSlice', va_out))
    usable = cli('recording.capabilities').get('gstreamer', {}).get('usableH264Encoders', [])
    info = run_recording({'system': False, 'microphone': False}, seconds=2)
    used = (info.get('progress') or info.get('recording', {}).get('progress') or {}).get('encoder', '')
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
    run_recording({'system': True, 'microphone': False}, seconds=3, tone=(440,), save_path=sys_mp4)
    sys_peak, sys_rms = audio_level(sys_mp4)
    if sys_peak < 1000 or sys_rms < 200:
        return False, f'system audio too quiet: peak={sys_peak}, rms={sys_rms:.0f}'

    prev_source = subprocess.run(['pactl', 'get-default-source'], capture_output=True, text=True, timeout=10).stdout.strip()
    mods = []
    try:
        def load(*spec):
            mod = subprocess.check_output(['pactl', 'load-module', *spec], text=True, timeout=10).strip()
            mods.append(mod)
            return mod

        load('module-null-sink', 'sink_name=parity_mic_sink', 'sink_properties=device.description=ParityMicSink')
        load('module-null-sink', 'sink_name=parity_drain', 'sink_properties=device.description=ParityDrain')
        # PipeWire 1.0.5 (Mint 22) can wire a fresh module-remap-source silently; verify our synthetic
        # microphone carries sound before handing it to put.gd, matching put.gd's virtual_mic.py.
        for _ in range(6):
            src_mod = load('module-remap-source', 'master=parity_mic_sink.monitor', 'source_name=parity_mic',
                           'source_properties=device.description=ParityMic')
            loop_mod = load('module-loopback', 'source=parity_mic', 'sink=parity_drain', 'latency_msec=100')
            tone = start_tone(1000, 'parity_mic_sink', seconds=4)
            try:
                time.sleep(0.4)
                try:
                    heard = subprocess.run(['parec', '-d', 'parity_mic', '--format=s16le', '--rate=48000',
                                            '--channels=1', '--latency-msec=50'], capture_output=True, timeout=1.5).stdout
                except subprocess.TimeoutExpired as exc:
                    heard = exc.stdout or b''
                samples = array.array('h')
                samples.frombytes(heard[: len(heard) - len(heard) % 2])
                if samples and max(abs(s) for s in samples) > 500:
                    break
            finally:
                stop_proc(tone, 2)
            for m in (loop_mod, src_mod):
                subprocess.run(['pactl', 'unload-module', m], capture_output=True, timeout=10)
                mods.remove(m)
        else:
            return False, 'virtual microphone passed no sound after 6 attempts'
        subprocess.run(['pactl', 'set-default-source', 'parity_mic'], check=True, timeout=10)
        if not wait_for(lambda: cli('recording.microphones').get('available'), 10):
            return False, f"virtual mic not seen by recording.microphones: {cli('recording.microphones')}"
        mic_mp4 = HOME / 'parity-mic.mp4'
        mic_mp4.unlink(missing_ok=True)
        run_recording({'system': False, 'microphone': True, 'microphoneDevice': 'parity_mic'}, seconds=3,
                      tone=(880, 'parity_mic_sink'), save_path=mic_mp4)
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
    w = ('org.kde.StatusNotifierWatcher', '/StatusNotifierWatcher', 'org.kde.StatusNotifierWatcher')
    if not dbus_prop(bus, *w, 'IsStatusNotifierHostRegistered'):
        return False, 'IsStatusNotifierHostRegistered is False'
    items = dbus_prop(bus, *w, 'RegisteredStatusNotifierItems')
    for item in items:
        # Ubuntu 24.04's AppIndicator extension formats entries as ":1.75@/StatusNotifierItem".
        dest, path = (item.split('/', 1)[0].rstrip('@'), '/' + item.split('/', 1)[1]) if '/' in item else (item, '/StatusNotifierItem')
        try:
            sni_id = str(dbus_prop(bus, dest, path, 'org.kde.StatusNotifierItem', 'Id'))
            title = str(dbus_prop(bus, dest, path, 'org.kde.StatusNotifierItem', 'Title'))
        except Exception:
            continue
        if 'put' not in (sni_id + title).lower():
            continue
        menu = dbus_prop(bus, dest, path, 'org.kde.StatusNotifierItem', 'Menu')
        rows = bus.call_sync(dest, menu, 'com.canonical.dbusmenu', 'GetLayout',
                             GLib.Variant('(iias)', (0, -1, [])), None, 0, 10000).unpack()[1][2]
        return (len(rows) >= 3, f'item={sni_id}, menu_rows={len(rows)}')
    return False, f'put.gd not in RegisteredStatusNotifierItems: {items}'


def check_notifications_and_keyring():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    n = ('org.freedesktop.Notifications', '/org/freedesktop/Notifications', 'org.freedesktop.Notifications')
    srv = bus.call_sync(*n, 'GetServerInformation', None, None, 0, 10000).unpack()[0]
    nid = bus.call_sync(*n, 'Notify', GLib.Variant('(susssasa{sv}i)', ('putgd-parity', 0, '', 'Parity', 'check', [], {}, 1000)),
                        GLib.VariantType('(u)'), 0, 10000).unpack()[0]
    bus.call_sync(*n, 'CloseNotification', GLib.Variant('(u)', (nid,)), None, 0, 10000)

    secret = 'parity-secret-value-99'
    store = subprocess.run(['secret-tool', 'store', '--label=putgd-parity', 'parity_suite', 'check'],
                           input=secret, text=True, capture_output=True, timeout=10)
    if store.returncode != 0:
        return False, f'secret-tool store failed: {store.stderr.strip()}'
    got = subprocess.run(['secret-tool', 'lookup', 'parity_suite', 'check'], text=True, capture_output=True, timeout=10)
    subprocess.run(['secret-tool', 'clear', 'parity_suite', 'check'], capture_output=True, timeout=10)
    if got.returncode != 0 or got.stdout != secret:
        return False, f'secret-tool lookup mismatch: rc={got.returncode}, out={got.stdout!r}'
    return True, f'notify={srv}, keyring store/lookup ok'


def check_file_manager():
    data_dirs = [pathlib.Path(d) for d in os.environ.get('XDG_DATA_DIRS', '').split(':') if d]
    for d in (pathlib.Path('/usr/share'), pathlib.Path('/nix/var/nix/profiles/default/share'),
              pathlib.Path('/run/current-system/sw/share'), HOME / '.local/share'):
        if d not in data_dirs:
            data_dirs.append(d)
    if IS_GNOME:
        fm, entries = 'nautilus', [pathlib.Path('/usr/lib64/nautilus/extensions-4/libputgd-nautilus.so'),
                                   pathlib.Path('/usr/lib/x86_64-linux-gnu/nautilus/extensions-4/libputgd-nautilus.so')]
    elif IS_KDE:
        fm, entries = 'dolphin', [d / 'kio/servicemenus/putgd-upload.desktop' for d in data_dirs]
    elif IS_HYPRLAND and shutil.which('folio'):
        fm, entries = 'folio', [d / 'folio/plugins/putgd/manifest.json' for d in data_dirs]
    else:
        fm, entries = 'nemo', [d / 'nemo/actions/putgd-upload.nemo_action' for d in data_dirs]
    if not shutil.which(fm):
        return False, f'{fm} not installed'
    with tempfile.TemporaryDirectory(prefix='parity-fm-') as tmpdir:
        proc = subprocess.Popen([fm, tmpdir], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(2.5)
            if proc.poll() not in (None, 0):
                return False, f'{fm} exited with {proc.returncode}'
        finally:
            stop_proc(proc)
            subprocess.run(['pkill', '-u', str(os.getuid()), '-x', fm], capture_output=True)
    found = next((str(p) for p in entries if p.exists()), None)
    if not found and APPIMAGE.exists() and fm == 'nautilus':
        return True, f'{fm} ran (AppImage has no Nautilus .so extension)'
    return (bool(found), f'{fm} ran, entry={found}' if found else f'{fm} ran, missing menu entry in {[str(p) for p in entries]}')


def atspi_desktop():
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
    Atspi.set_timeout(3000, 0)
    return Atspi, Atspi.get_desktop(0)


def find_atspi(node, predicate, depth=0):
    if node is None or depth > 12:
        return None
    try:
        if predicate(node):
            return node
        count = node.get_child_count()
    except Exception:
        return None
    for i in range(min(count, 80)):
        try:
            if hit := find_atspi(node.get_child_at_index(i), predicate, depth + 1):
                return hit
        except Exception:
            pass
    return None


def check_firefox():
    if not shutil.which('firefox'):
        return False, 'firefox not installed'
    token, hits = f'putgd-parity-{os.getpid()}', []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = f'<!doctype html><html><head><title>{token}</title></head><body><h1>{token}</h1></body></html>'.encode()
            self.send_response(200); self.send_header('Content-Type', 'text/html'); self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body)
        def log_message(self, *_): pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix='parity-ff-') as profile:
            proc = subprocess.Popen(['firefox', '--new-instance', '--no-remote', '--profile', profile, f'http://127.0.0.1:{port}/'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                if not wait_for(lambda: hits, 35):
                    return False, 'Firefox did not request the local page'
                def ff_win():
                    Atspi, desktop = atspi_desktop()
                    for i in range(desktop.get_child_count()):
                        app = desktop.get_child_at_index(i)
                        if app and 'firefox' in (app.get_name() or '').lower():
                            for j in range(app.get_child_count()):
                                win = app.get_child_at_index(j)
                                if win and token in (win.get_name() or '') and win.get_state_set().contains(Atspi.StateType.SHOWING):
                                    return win.get_name()
                win = wait_for(ff_win, 25, 0.5)
                return (bool(win), f'loaded http://127.0.0.1:{port}/, window={win!r}' if win else 'no showing Firefox window in AT-SPI')
            finally:
                stop_proc(proc, 8)
    finally:
        server.shutdown(); server.server_close()


def check_atspi_putgd():
    cli('ui.show', view='history')
    try:
        def find_button():
            Atspi, desktop = atspi_desktop()
            for i in range(desktop.get_child_count()):
                app = desktop.get_child_at_index(i)
                if not app or not any(k in (app.get_name() or '').lower() for k in ('putgd', 'put.gd')):
                    continue
                for j in range(app.get_child_count()):
                    win = app.get_child_at_index(j)
                    if win and win.get_state_set().contains(Atspi.StateType.SHOWING):
                        btn = find_atspi(win, lambda n: n.get_role() == Atspi.Role.PUSH_BUTTON and bool((n.get_name() or '').strip()))
                        if btn:
                            return (win.get_name(), btn.get_name())
        found = wait_for(find_button, 20, 0.5)
        return (bool(found), f'window={found[0]!r}, button={found[1]!r}' if found else 'put.gd window/button not visible in AT-SPI')
    finally:
        try:
            cli('ui.history', action='close')
        except Exception:
            pass


def capture_desktop_size():
    """The size of a new picture of the desktop, or None when put.gd refused it because the screens were changing."""
    before = {op['id'] for op in cli('operation.recent')['operations']}
    cli('action.invoke', action='desktop')
    op = wait_for(lambda: next((op for op in cli('operation.recent')['operations'] if op['id'] not in before
                                and op['action'] == 'desktop' and op.get('state') in ('completed', 'failed')), None), 25)
    if not op:
        raise RuntimeError('desktop capture did not end')
    if op['state'] == 'completed':
        return struct.unpack('>II', pathlib.Path(op['items'][0]['local']['path']).read_bytes()[16:24])
    if op['error']['code'] == 'display_changed':
        return None
    raise RuntimeError(f"desktop capture failed: {op['error']}")


def check_two_screens():
    cleanup = []
    expected = (3200, 1080)
    try:
        if IS_X11:
            q = subprocess.check_output(['xrandr', '--query'], text=True, timeout=10)
            primary = next(iter(re.findall(r'^(\S+)\s+connected', q, re.M)), '')
            second = next(iter(re.findall(r'^(\S+)\s+disconnected', q, re.M)), '')
            if not primary or not second:
                return False, f'need second dummy output in xrandr (primary={primary!r}, second={second!r})'
            subprocess.run(['xrandr', '--addmode', second, '1280x800'], capture_output=True)
            def set_second():
                subprocess.run(['xrandr', '--output', second, '--mode', '1280x800', '--right-of', primary], capture_output=True, timeout=10)
                return 'current 3200 x 1080' in subprocess.check_output(['xrandr', '--query'], text=True, timeout=10)
            set_second(); time.sleep(1.5)
            cleanup.append(lambda: (subprocess.run(['xrandr', '--output', second, '--off'], capture_output=True),
                                    wait_for(lambda: 'current 1920 x 1080' in subprocess.check_output(['xrandr', '--query'], text=True, timeout=10), 10)))
            if not wait_for(set_second, 10, 0.5):
                return False, 'xrandr did not settle at 3200x1080'
            time.sleep(1.0)
        elif IS_KDE:
            ks = re.sub(r'\x1b\[[0-9;]*m', '', subprocess.run(['kscreen-doctor', '-o'], capture_output=True, text=True, timeout=10).stdout)
            if re.search(r'Virtual-1\s*\n\s*disabled', ks):
                # Stock KWin 6.3 (Debian 13) --virtual lacks runtime createVirtualOutput; toggle its second virtual output.
                subprocess.run(['kscreen-doctor', 'output.Virtual-1.enable', 'output.Virtual-1.position.1920,0'],
                               check=True, capture_output=True, timeout=10)
                cleanup.append(lambda: subprocess.run(['kscreen-doctor', 'output.Virtual-1.disable'],
                                                      capture_output=True, timeout=10))
                expected = (3840, 1080)
                time.sleep(2.0)
            else:
                proc = subprocess.Popen(['krfb-virtualmonitor', '--name', 'parity2', '--resolution', '1280x800',
                                         '--port', '0', '--password', 'parity'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                cleanup.append(lambda: stop_proc(proc))
                time.sleep(2.5)
                if proc.poll() is not None:
                    return False, f'krfb-virtualmonitor exited early ({proc.returncode})'
        elif IS_GNOME:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION)
            sc = 'org.gnome.Mutter.ScreenCast'
            sess = bus.call_sync(sc, '/org/gnome/Mutter/ScreenCast', sc, 'CreateSession', GLib.Variant('(a{sv})', ({},)), GLib.VariantType('(o)'), 0, 5000).unpack()[0]
            stream = bus.call_sync(sc, sess, sc + '.Session', 'RecordVirtual', GLib.Variant('(a{sv})', ({'is-platform': GLib.Variant('b', False)},)), GLib.VariantType('(o)'), 0, 5000).unpack()[0]
            node, loop = [], GLib.MainLoop()
            sub = bus.signal_subscribe(sc, sc + '.Stream', 'PipeWireStreamAdded', stream, None, 0, lambda *a: (node.append(a[5].unpack()[0]), loop.quit()))
            bus.call_sync(sc, sess, sc + '.Session', 'Start', None, None, 0, 5000)
            GLib.timeout_add(10000, loop.quit); loop.run(); bus.signal_unsubscribe(sub)
            cleanup.append(lambda: bus.call_sync(sc, sess, sc + '.Session', 'Stop', None, None, 0, 5000))
            if not node:
                return False, 'Mutter RecordVirtual never emitted PipeWireStreamAdded'
            gst = subprocess.Popen(['gst-launch-1.0', '-q', 'pipewiresrc', f'path={node[0]}', '!', 'video/x-raw,width=1280,height=800', '!', 'fakesink'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            cleanup.append(lambda: stop_proc(gst))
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
        elif IS_BUDGIE:
            subprocess.run(['wlr-randr', '--output', 'HEADLESS-1', '--pos', '0,0',
                            '--output', 'HEADLESS-2', '--on', '--custom-mode', '1280x800', '--pos', '1920,0'],
                           check=True, timeout=10)
            cleanup.append(lambda: subprocess.run(['wlr-randr', '--output', 'HEADLESS-2', '--off'], capture_output=True, timeout=10))
            time.sleep(1.5)
        else:
            return False, f'unsupported desktop for two screens: {DESKTOPS}'
        if wait_for(lambda: s if (s := capture_desktop_size()) == expected else None, 15, 1) != expected:
            return False, f'expected {expected[0]}x{expected[1]} with second screen, got {capture_desktop_size()}'
    finally:
        for fn in reversed(cleanup):
            try: fn()
            except Exception: pass
    time.sleep(1.0)
    if wait_for(lambda: s if (s := capture_desktop_size()) == (1920, 1080) else None, 15, 1) != (1920, 1080):
        return False, f'after removing second screen, expected 1920x1080, got {capture_desktop_size()}'
    return True, f'added second screen -> {expected[0]}x{expected[1]}, removed -> 1920x1080'


def check_clipboard():
    from PIL import Image, ImageDraw, ImageFont
    with tempfile.TemporaryDirectory(prefix='parity-clip-') as tmpdir:
        img_path = pathlib.Path(tmpdir) / 'text.png'
        img = Image.new('RGB', (600, 140), 'white')
        font = next((ImageFont.truetype(p, 52) for p in [
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', '/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf',
            '/usr/share/fonts/google-noto/NotoSans-Bold.ttf', '/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf',
            '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
        ] if pathlib.Path(p).exists()), None)
        ImageDraw.Draw(img).text((30, 40), 'PUTGD PARITY 42', fill='black', font=font)
        img.save(img_path)
        op_id = cli('text.recognize', source='file', path=str(img_path), copy=True)['operationId']
        rec = wait_for(lambda: r if (r := cli('text.inspect', id=op_id)).get('state') in ('completed', 'failed') else None, 30)
        if not rec or rec.get('state') != 'completed' or rec.get('copyStatus') != 'copied':
            return False, f'text.recognize failed to copy: {rec}'
        clip_text = subprocess.run(['xclip', '-o', '-selection', 'clipboard'] if IS_X11 else ['wl-paste', '--no-newline'],
                                   capture_output=True, text=True, timeout=10).stdout
        if 'PUTGD' not in clip_text or '42' not in clip_text:
            return False, f'clipboard text mismatch: {clip_text!r}'

    records = cli('history.list', limit=10, category='images').get('records', [])
    if not records:
        capture_desktop_size()
        records = wait_for(lambda: cli('history.list', limit=10, category='images').get('records', []), 10) or []
    if not records:
        return False, 'no image record in History to copy'
    cli('history.copyImage', id=records[0]['id'])
    raw = subprocess.run(['xclip', '-o', '-selection', 'clipboard', '-target', 'image/png'] if IS_X11 else ['wl-paste', '--type', 'image/png'],
                         capture_output=True, timeout=10).stdout
    if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return False, f'clipboard PNG missing or invalid ({len(raw)} bytes)'
    w, h = struct.unpack('>II', raw[16:24])
    return True, f'text={clip_text.strip()!r}, image={w}x{h} ({len(raw)} bytes)'


def putgd_pids():
    pids = set()
    for tok in subprocess.run(['pgrep', '-u', str(os.getuid()), '-f', 'putgd'], capture_output=True, text=True).stdout.split():
        pid = int(tok)
        try:
            exe = os.path.basename(os.readlink(f'/proc/{pid}/exe'))
            if 'putgd' in exe and 'cli' not in exe and pid != os.getpid():
                pids.add(pid)
        except OSError:
            pass
    return pids


def check_relogin():
    before = putgd_pids()
    if not before:
        return False, 'could not find running putgd PID before logout'
    rev = cli('settings.get')['metadata']['observedRevision']
    cli('settings.patch', expectedRevision=rev, patch={'preferences': {'launchAtLogin': True}})
    autostart = HOME / '.config/autostart/putgd.desktop'
    if not wait_for(autostart.exists, 10):
        return False, f'{autostart} was not created by preferences.launchAtLogin=true'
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
        elif IS_BUDGIE:
            subprocess.run(['budgie-session-quit', '--logout', '--no-prompt'], check=True, timeout=15)
        else:
            return False, f'unknown logout command for {DESKTOPS}'
        if not wait_for(lambda: not (putgd_pids() & before), 30, 0.5):
            return False, f'old put.gd PIDs {before} never exited after logout'
        def back_up():
            try:
                cli('settings.get', timeout=5)
                now = putgd_pids()
                return now if now and not (now & before) else None
            except Exception:
                return None
        after = wait_for(back_up, 60, 1.0)
        return (bool(after), f'old_pids={sorted(before)} -> new_pids={sorted(after)}' if after else 'put.gd did not come back after re-login')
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

passed = 0
for num, name, fn in CHECKS:
    try:
        ok, detail = fn()
    except Exception as exc:
        ok, detail = False, f'{type(exc).__name__}: {exc}'
    passed += int(bool(ok))
    print(f"{'ok  ' if ok else 'FAIL'} {num:2d}. {name}{f' ({detail})' if detail else ''}", flush=True)

print(f'\n{passed} of {len(CHECKS)} passed', flush=True)
sys.exit(0 if passed == len(CHECKS) else 1)
