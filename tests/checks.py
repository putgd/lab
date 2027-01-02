#!/usr/bin/env python3
"""Runs the pinned test-harness on an isolated desktop. `lab checks` starts this.

lab sends the committed harness as /home/lab/repo and takes the folder of results at the end.
"""
import gzip
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import time


def export(folder, offset=None):
    """Hash the finished tree, or reproduce the same gzip stream from a byte offset without a second disk copy."""
    size, digest = 0, hashlib.sha256()

    class Sink:
        def write(self, data):
            nonlocal size
            if offset is None:
                digest.update(data)
            elif size + len(data) > offset:
                sys.stdout.buffer.write(data[max(0, offset - size):])
            size += len(data)
            return len(data)

    # tarfile.add walks directories in sorted order. Freeze the gzip header too.
    with gzip.GzipFile(filename='', fileobj=Sink(), mode='wb', mtime=0, compresslevel=1) as compressed:
        with tarfile.open(fileobj=compressed, mode='w|', format=tarfile.GNU_FORMAT) as archive:
            archive.add(folder, arcname='.')
    return dict(size=size, sha256=digest.hexdigest())


def leave_overview_corner():
    # The extension can be ACTIVE before the new session accepts RFB connections.
    # Only retry a refused connection. Never replay input or ignore a broken handshake.
    sys.path.insert(0, os.getcwd())
    from tools.lab import rfb
    deadline = time.monotonic() + 15
    while True:
        try:
            screen = rfb.RFB(5900)
            break
        except ConnectionRefusedError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.3)
    # GNOME's overview barrier can stop the first jump away from the corner.
    for x in 900, 960:
        screen.pointer(x, 540)
        time.sleep(0.2)


if sys.argv[1:] == ['--gnome-pointer']:
    leave_overview_corner()
    sys.exit()


if sys.argv[1:2] == ['--export']:
    export(pathlib.Path.cwd(), int(sys.argv[2]))
    sys.exit()


HOME = pathlib.Path('/home/lab')
REPO, SUITE = HOME / 'repo', HOME / 'work/map-suite'
WITNESS = 'putgd-lab-witness@put.gd'
settings = json.loads(pathlib.Path('/lab-test/settings.json').read_text())
os.environ.update(HOME=str(HOME), USER='lab')


def wait(what, ready, seconds):
    end = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > end:
            sys.exit(f'{what} did not come within {seconds} seconds')
        time.sleep(0.3)


def output(*command):
    return subprocess.run(command, capture_output=True, text=True).stdout


def relogin_gnome():
    # A portal request during the relogin can arrive before systemd queues the new session.
    # Wait there so the GNOME portal backend sees its graphical-session.target prerequisite.
    drop_in = HOME / '.config/systemd/user/xdg-desktop-portal.service.d/lab-relogin.conf'
    drop_in.parent.mkdir(parents=True, exist_ok=True)
    drop_in.write_text('[Service]\nExecStartPre=/bin/sh -ec "until /usr/bin/systemctl --user --quiet '
                       'is-active graphical-session.target; do /bin/sleep 0.1; done"\n')
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    ready, before = pathlib.Path('/run/user/1000/lab-ready'), output('pgrep', '-x', 'gnome-shell')
    ready.unlink()
    subprocess.run(['gnome-session-quit', '--logout', '--no-prompt'], check=True)
    wait('The next login', lambda: ready.exists() and ready.stat().st_size and output('pgrep', '-x', 'gnome-shell') != before
         and 'ACTIVE' in output('gnome-extensions', 'info', WITNESS), 90)
    subprocess.run(['systemctl', '--user', 'start', 'xdg-desktop-portal.service'], check=True, timeout=20)


def add_gnome_witness():
    """The extension that tells the checks which windows there are. GNOME loads it at the next login."""
    folder = HOME / '.local/share/gnome-shell/extensions' / WITNESS
    folder.mkdir(parents=True)
    for file in (REPO / 'tools/lab/surface_driver/compositor/gnome-witness').glob('*.js*'):
        shutil.copy(file, folder)
    # In a process of its own: GLib ends every process that has used the session's bus when a logout closes it.
    subprocess.run([sys.executable, '-c', f"""from gi.repository import Gio
shell = Gio.Settings.new('org.gnome.shell')
shell.set_strv('enabled-extensions', [*shell.get_strv('enabled-extensions'), '{WITNESS}'])
Gio.Settings.sync()"""], check=True)
    relogin_gnome()
    subprocess.run([sys.executable, '-I', __file__, '--gnome-pointer'], cwd=REPO, check=True, timeout=30)


wait("The harness", (HOME / 'repo-sent').exists, 120)
private = settings.get('privateSource')
if 'inventory' in settings:
    if (not private or private.get('kind') != 'worktree' or private.get('comparisonTheme') != 'dark'
            or settings['red'] is not False or ',' in settings['recipes']
            or set(settings) != {'privateSource', 'inventory', 'red', 'recipes', 'resultsId', 'profile'}
            or not re.fullmatch('[a-f0-9]{64}', settings['inventory']['sha256'])):
        sys.exit('Invalid private comparison inventory')
if 'updates' in settings:
    if (private or settings['profile'] != 'kubuntu-kde-wayland' or settings['red'] is not False
            or settings['recipes'] not in ('appimage_update.zsync', 'appimage_update.whole')
            or os.getuid() != 1000 or os.geteuid() != 1000
            or os.path.lexists('/var/run/secrets/kubernetes.io/serviceaccount')
            or not pathlib.Path('/dev/fuse').is_char_device()
            or 'APPIMAGE_EXTRACT_AND_RUN' in os.environ or shutil.which('appimageupdatetool')):
        sys.exit('The private AppImage trial needs a tokenless checks desktop and direct FUSE startup')
    sys.path.insert(0, str(REPO))
    from tools.lab.surface_driver import profiles
    from tools.lab.surface_driver.fixtures import checks_keyring
    checks_keyring.check_mounts(pathlib.Path('/proc/self/mountinfo').read_text().splitlines())
    options = profiles.load_profile(settings['profile']).get('updates')
    manifest = HOME / 'pair/bundle.json'
    if (options != settings['updates'] or options['bundle'] != str(manifest)
            or manifest.resolve(strict=True) != manifest or manifest.stat().st_uid != os.getuid()
            or hashlib.sha256(manifest.read_bytes()).hexdigest() != options['bundleSha256']):
        sys.exit('The trial profile does not pin this bundle')
    os.environ['PUTGD_MAP_SUITE_BASE'] = str(SUITE)
if 'gpu' in settings:
    from gpu import probe
    try:
        gpu = probe(settings['gpu'])
    except (OSError, RuntimeError) as error:
        sys.exit(f'GPU check failed: {error}')
    os.environ['PUTGD_LAB_GPU'] = gpu['vendor']
extra = []
if private:
    tag = 'private-' + private['commit']
    kind = next(kind for end, kind in (('.deb', 'deb'), ('.rpm', 'rpm'), ('.pkg.tar.zst', 'arch'), ('.AppImage', 'appimage'))
                if any(pathlib.Path('/putgd').glob('*' + end)))
    extra = ['--private-source', json.dumps(private)]
    if 'inventory' in settings:
        extra += ['--private-inventory', settings['inventory']['sha256']]
else:
    package = next(path for path in pathlib.Path('/putgd').iterdir() if path.name.startswith('putgd'))
    tag = 'v' + re.match(r'putgd-([\d.]+(-nightly)?)-', package.name)[1]
    kind = next(kind for end, kind in (('.deb', 'deb'), ('.rpm', 'rpm'), ('.pkg.tar.zst', 'arch'), ('.AppImage', 'appimage'))
                if package.name.endswith(end))
(SUITE / 'builds' / tag).mkdir(parents=True)
(SUITE / 'runs').mkdir()
if 'inventory' not in settings:
    (SUITE / 'builds' / tag / 'catalog').symlink_to('/catalog')
# The first program that plays a video makes GStreamer look through all its plugins, which can take longer than a check waits.
subprocess.run([sys.executable, '-c', "import gi; gi.require_version('Gst', '1.0'); from gi.repository import Gst; Gst.init(None)"])
if '-gnome-' in settings['profile']:
    add_gnome_witness()
    # The witness logs out. Prepare the new login before the local suite starts.
    if settings['profile'] in ('ubuntu-gnome-wayland', 'ubuntu2610-gnome-wayland') and 'history.categories' in settings['recipes'].split(','):
        subprocess.run([sys.executable, '-I', '/lab-test/gnome_login.py'], check=True, timeout=15)
if '-hyprland-' in settings['profile']:
    # A screen without a monitor has no pointer of its own: Hyprland draws it into the screen, and so into what put.gd captures.
    os.environ['HYPRLAND_INSTANCE_SIGNATURE'] = next(pathlib.Path('/run/user/1000/hypr').iterdir()).name
    subprocess.run(['hyprctl', 'eval', 'hl.config({cursor={invisible=true}})'], check=True)
# labwc captures modal dialogs alone as 1x1; install the profile's window rules so the witness finds them at a known corner.
subprocess.run([sys.executable, '-c',
                'import inspect, json, subprocess, sys\n'
                'from tools.lab import nightly_desktop_guest as guest\n'
                'from tools.lab.surface_driver import profiles\n'
                'rules = profiles.load_profile(sys.argv[1]).get("compositor", {}).get("window_rules", [])\n'
                'if rules:\n'
                '    script = guest.LABWC_RULES.replace("MERGE", inspect.getsource(guest.merge_labwc_rules))'
                '.replace("RULES_JSON", repr(json.dumps(rules)))\n'
                '    subprocess.run(["sh", "-e"], input=script, text=True, check=True)\n',
                settings['profile']], cwd=REPO, check=True)
if not pathlib.Path('/lab-graphics/resets').exists():
    print('Nobody notes resets of the graphics chip on this desktop. A failure after one would count.', flush=True)
command = [sys.executable, '-m', 'tools.lab.map_suite.suite', 'run', tag, '--desktop', settings['profile'],
           '--package', kind, '--recipes', settings['recipes'], '--parked', '--in-a-row', '99',
           *extra, *(['--red'] if settings.get('red') else [])]
if private and 'publishedNightly' in settings:
    command = [sys.executable, '-I', '/lab-test/comparison.py', 'run']
if private or 'gpu' in settings or 'updates' in settings:
    # A check can echo arbitrary desktop text. Only this driver can end the run with a RESULTS line.
    with subprocess.Popen(command, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors='replace') as suite:
        for line in suite.stdout:
            print('suite: ' + line.rstrip('\n'), flush=True)
else:
    suite = subprocess.run(command, cwd=REPO, stderr=subprocess.STDOUT)
runs = list((SUITE / 'runs').glob('*/results.json'))
results = json.loads(runs[0].read_text())['results'] if runs else []
planned = len(json.loads((runs[0].parent / 'run.json').read_text())['recipes']) if runs else 0
if 'gpu' in settings and runs:
    if len(runs) != 1:
        sys.exit('Expected one GPU check run')
    with (runs[0].parent / 'gpu.json').open('x') as receipt:
        json.dump(gpu, receipt)
reply = [{key: r.get(key) for key in ('recipe', 'result', 'seconds', 'reason')} for r in results]
# Leave the original error at the end of the log. An unfinished suite has no archive to collect.
if not private and (not results or len(results) != planned):
    sys.exit(1)
reply = dict(export(SUITE / 'runs'), results=reply)
print('RESULTS ' + settings['resultsId'] + ' ' + json.dumps(reply), flush=True)
wait('Someone to take the results', (HOME / 'results-taken').exists, settings.get('collectionSeconds', 300))
sys.exit(0 if suite.returncode == 0 and results and len(results) == planned and all(r['result'] == 'passed' for r in results) else 1)
