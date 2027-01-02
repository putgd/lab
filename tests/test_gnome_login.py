"""Offline tests. No desktop, session bus or installed keyring is used."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

chart = Path(__file__).resolve().parents[1] / 'charts/desktop'
spec = importlib.util.spec_from_file_location('gnome_login', chart / 'gnome_login.py')
login = importlib.util.module_from_spec(spec)
spec.loader.exec_module(login)


class DisposableLogin(unittest.TestCase):
    def test_only_ubuntu_checks_jobs(self):
        pod = 'checks-abc123-1234-f7b6g'
        with patch.object(os, 'uname', return_value=SimpleNamespace(nodename=pod)), \
                patch.object(os, 'getuid', return_value=1000), patch.dict(os.environ, DBUS_SESSION_BUS_ADDRESS=login.BUS):
            self.assertTrue(login.checks_job(pod))
            self.assertFalse(login.checks_job('checks-abc123-1234-other'))
            self.assertFalse(login.checks_job('providers'))
            os.environ['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=/other'
            self.assertFalse(login.checks_job(pod))

    def test_only_exact_local_history_batches(self):
        settings = dict(profile='ubuntu-gnome-wayland', recipes='history.categories,agents.cli_history')
        self.assertTrue(login.local_batch(settings))
        self.assertTrue(login.local_batch(dict(settings, profile='ubuntu2610-gnome-wayland')))
        for profile in ['ubuntu-gnome-x11', 'fedora-gnome-wayland', 'mint-cinnamon-x11']:
            self.assertFalse(login.local_batch(dict(settings, profile=profile)))
        for recipes in ['history.paging', 'history.categories,outcomes_live.s3_region_upload', 'history.categories,*']:
            self.assertFalse(login.local_batch(dict(settings, recipes=recipes)))

    def test_require_the_unchanged_seed(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed, copy = Path(tmp) / 'seed', Path(tmp) / 'copy'
            for folder in (seed, copy):
                folder.mkdir()
                (folder / 'login.keyring').write_text('[keyring]')
                (folder / 'default').write_text('login')
            login.check_seed(copy, seed)
            (copy / 'login.keyring').write_text('[changed]')
            with self.assertRaises(RuntimeError):
                login.check_seed(copy, seed)
            (copy / 'login.keyring').unlink()
            (copy / 'login.keyring').symlink_to(seed / 'login.keyring')
            with self.assertRaises(RuntimeError):
                login.check_seed(copy, seed)


class LoginDaemon(unittest.TestCase):
    def setUp(self):
        self.bus, self.service, self.default = Mock(), Mock(), Mock()
        self.bus.get_name_owner.return_value = ':1.42'
        objects = {('org.freedesktop.DBus', '/org/freedesktop/DBus'): Mock(),
                   (':1.42', login.ROOT): self.service, (':1.42', login.ROOT + '/aliases/default'): self.default}
        self.bus.get_object.side_effect = lambda name, path, introspect: objects[name, path]
        self.service.ReadAlias.return_value = login.LOGIN
        self.service.Unlock.return_value = ([login.LOGIN], '/')
        self.default.Get.side_effect = [True, False]
        self.exe = self.enterContext(patch.object(Path, 'readlink', return_value=Path('/usr/bin/gnome-keyring-daemon')))
        self.enterContext(patch.dict(sys.modules, dbus=SimpleNamespace(Interface=lambda obj, iface: obj, ObjectPath=str)))

    def test_opens_only_login_and_checks_the_default_again(self):
        login.open_login(self.bus)
        self.service.Unlock.assert_called_once_with([login.LOGIN], timeout=2)
        self.assertEqual(self.default.Get.call_count, 2)
        self.assertEqual(self.bus.get_name_owner.call_count, 2)

    def test_leave_an_open_login_alone(self):
        self.default.Get.side_effect = [False, False]
        login.open_login(self.bus)
        self.service.Unlock.assert_not_called()

    def test_never_unlock_another_collection_or_daemon(self):
        self.service.ReadAlias.return_value = '/other'
        with self.assertRaises(RuntimeError):
            login.open_login(self.bus)
        self.service.ReadAlias.return_value = login.LOGIN
        self.exe.return_value = Path('/usr/bin/other')
        with self.assertRaises(RuntimeError):
            login.open_login(self.bus)
        self.service.Unlock.assert_not_called()

    def test_refuse_prompts_and_unverified_results(self):
        for reply in [([], '/prompt'), (['/other'], '/')]:
            self.service.Unlock.return_value = reply
            self.default.Get.side_effect = [True]
            with self.assertRaises(RuntimeError):
                login.open_login(self.bus)
        self.service.Unlock.return_value = ([login.LOGIN], '/')
        self.default.Get.side_effect = [True, True]
        with self.assertRaises(RuntimeError):
            login.open_login(self.bus)
        self.default.Get.side_effect = [True, False]
        self.bus.get_name_owner.side_effect = [':1.42', ':1.43']
        with self.assertRaises(RuntimeError):
            login.open_login(self.bus)
