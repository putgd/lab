"""Open only the empty login keyring shipped in a disposable Ubuntu checks job.

GNOME Keyring 50 reports it locked until the first Unlock, even without a
password. The history check stores its key in a separate fixture, but put.gd
also checks the login's default collection after the write.
"""
import json
import os
from pathlib import Path
import re

NAME = 'org.freedesktop.secrets'
ROOT = '/org/freedesktop/secrets'
LOGIN = ROOT + '/collection/login'
BUS = 'unix:path=/run/user/1000/bus'


def local_batch(settings):
    # The same exact recipe names as nightly/matrix.py. Keep wildcard and live runs unchanged.
    names = settings['recipes'].split(',')
    return (settings['profile'] in ('ubuntu-gnome-wayland', 'ubuntu2610-gnome-wayland') and 'history.categories' in names
            and all(re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', name)
                    and ('live' not in re.split('[._]', name) or name == 'selectors.region_mode_live') for name in names))


def checks_job(pod):
    # The chart mounts the pod name from the downward API. Deployments do not run checks.
    return (re.fullmatch(r'checks-[0-9a-f]{6}-[0-9a-f]{4}-[a-z0-9]+', pod)
            and pod == os.uname().nodename and os.getuid() == 1000
            and os.environ.get('DBUS_SESSION_BUS_ADDRESS') == BUS)


def check_seed(folder, seed):
    for name in ('default', 'login.keyring'):
        path, original = folder / name, seed / name
        if (path.is_symlink() or not path.is_file() or path.stat().st_size != original.stat().st_size
                or path.read_bytes() != original.read_bytes()):
            raise RuntimeError('Expected the unused Ubuntu image keyring')


def open_login(bus):
    import dbus

    # Pin every call to the existing daemon. Never activate or replace a service.
    owner = bus.get_name_owner(NAME)
    pid = bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus', introspect=False).GetConnectionUnixProcessID(
        owner, dbus_interface='org.freedesktop.DBus', timeout=2)
    if (Path('/proc') / str(pid) / 'exe').readlink() != Path('/usr/bin/gnome-keyring-daemon'):
        raise RuntimeError('Unexpected Ubuntu Secret Service')
    service = dbus.Interface(bus.get_object(owner, ROOT, introspect=False), 'org.freedesktop.Secret.Service')
    default = bus.get_object(owner, ROOT + '/aliases/default', introspect=False)

    def locked():
        if service.ReadAlias('default', timeout=2) != LOGIN:
            raise RuntimeError('Expected login as the default collection')
        return default.Get('org.freedesktop.Secret.Collection', 'Locked',
                           dbus_interface='org.freedesktop.DBus.Properties', timeout=2)

    if locked():
        opened, prompt = service.Unlock([dbus.ObjectPath(LOGIN)], timeout=2)
        if prompt != '/' or opened != [LOGIN]:
            raise RuntimeError('The empty login keyring did not open without a prompt')
    if locked() or bus.get_name_owner(NAME) != owner:
        raise RuntimeError('Could not verify the open login keyring')


def main():
    import dbus

    settings = json.loads(Path('/lab-test/settings.json').read_text())
    if not local_batch(settings):
        return
    if not checks_job(Path('/etc/putgd/version-count-off').read_text().strip()):
        raise SystemExit('Expected a disposable Ubuntu checks job')
    check_seed(Path('/home/lab/.local/share/keyrings'), Path('/etc/skel/.local/share/keyrings'))
    open_login(dbus.bus.BusConnection(BUS))


if __name__ == '__main__':
    main()
