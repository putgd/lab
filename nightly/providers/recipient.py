"""Open a Proton link in a clean Firefox and compare the downloaded original, entirely in RAM."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

DOWNLOAD = """
const controls = [...document.querySelectorAll('button,a,[role=button],[role=menuitem]')].filter(el => {
 const label = (el.getAttribute('aria-label') || el.textContent || '').trim();
 const rect = el.getBoundingClientRect();
 return !el.disabled && rect.width && rect.height && /^Download( file)?$/i.test(label);
});
return controls.length === 1 ? controls[0] : null;
"""


def download(link, original):
    with tempfile.TemporaryDirectory(dir='/dev/shm') as tmp:
        folder = Path(tmp)
        target = folder / 'downloads'
        target.mkdir()
        preferences = {'marionette.port': 2828, 'browser.shell.checkDefaultBrowser': False,
                       'browser.aboutwelcome.enabled': False, 'browser.privatebrowsing.autostart': False,
                       # Proton streams decrypted bytes through a service worker and may open a helper
                       # after the trusted click. Limit both to this empty, temporary RAM profile.
                       'dom.disable_open_during_load': False, 'dom.serviceWorkers.enabled': True,
                       'dom.indexedDB.enabled': True,
                       'browser.download.folderList': 2, 'browser.download.dir': str(target),
                       'browser.download.useDownloadDir': True, 'browser.download.always_ask_before_handling_new_types': False,
                       'browser.helperApps.neverAsk.saveToDisk': 'image/png,application/octet-stream,application/zip',
                       'browser.cache.disk.enable': False, 'signon.rememberSignons': False}
        (folder / 'user.js').write_text(''.join(f'user_pref("{k}", {json.dumps(v)});\n' for k, v in preferences.items()))
        environment = dict(os.environ, TMPDIR=tmp, XDG_CACHE_HOME=tmp + '/cache', XDG_STATE_HOME=tmp + '/state')
        with subprocess.Popen(['firefox', '-headless', '-no-remote', '-profile', tmp, '--marionette', 'about:blank'],
                              env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as browser:
            try:
                for _ in range(80):
                    if browser.poll() is not None:
                        return False
                    try:
                        peer = socket.create_connection(('127.0.0.1', 2828), timeout=90)
                        break
                    except ConnectionRefusedError:
                        time.sleep(.25)
                else:
                    return False
                with peer, peer.makefile('rb') as stream:
                    return receive(peer, stream, link, target, original)
            finally:
                browser.terminate()
                try:
                    browser.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    browser.kill()


def receive(peer, stream, link, target, original):
    def read():
        size = b''
        while (c := stream.read(1)) != b':':
            if not c.isdigit() or len(size) > 6:
                raise ValueError()
            size += c
        return json.loads(stream.read(int(size)))

    sequence = 0

    def send(method, **params):
        nonlocal sequence
        sequence += 1
        data = json.dumps([0, sequence, 'WebDriver:' + method, params]).encode()
        peer.sendall(str(len(data)).encode() + b':' + data)
        reply = read()
        if reply[:3] != [1, sequence, None]:
            raise ValueError()
        return reply[3]

    if read().get('marionetteProtocol') != 3:
        return False
    send('NewSession', capabilities={})
    send('Navigate', url=link)
    end = time.monotonic() + 120
    clicked = False
    while time.monotonic() < end:
        if not clicked:
            result = send('ExecuteScript', script=DOWNLOAD, args=[], newSandbox=True, sandbox='default',
                          filename='recipient', line=0)
            node = result.get('value', result) if result else None
            if node:
                send('ElementClick', id=node['element-6066-11e4-a52e-4f735466cecf'])
                clicked = True
                menu = DOWNLOAD.replace('button,a,[role=button],[role=menuitem]',
                                        '[role=menu] [role=menuitem],[role=menu] button,[role=dialog] button')
                result = send('ExecuteScript', script=menu, args=[], newSandbox=True, sandbox='default',
                              filename='recipient', line=0)
                node = result.get('value', result) if result else None
                if node:
                    send('ElementClick', id=node['element-6066-11e4-a52e-4f735466cecf'])
        elif any(p.is_file() and not p.is_symlink() and p.suffix.lower() == '.png'
                 and p.stat().st_size == len(original) and p.read_bytes() == original for p in target.iterdir()):
            return True
        time.sleep(.5)
    return False
