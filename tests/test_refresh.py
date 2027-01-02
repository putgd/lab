"""Exercise the complete refresh offline, including the generated promotion patch."""
import datetime
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from images import refresh as r


class Refresh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tree = self.root / 'tree'
        self.report = self.root / 'report'
        self.report.mkdir()
        shutil.copytree(r.ROOT / 'images', self.tree / 'images')
        self.config = self.tree / 'lab.json'
        shutil.copy(r.ROOT / 'lab.json', self.config)
        self.data = json.loads(self.config.read_text())['desktops']
        self.before = r.pins(self.tree)
        r.resolve.cache_clear()
        self.addCleanup(r.resolve.cache_clear)

    def test_nightly(self):
        releases = [{'tagName': name, 'publishedAt': date} for name, date in (
            ('v1.2.2-nightly', '02'), ('v1.2.1-nightly', '01'), ('v1.3', '03'),
            ('sources-v1.4-nightly-files', '04'))]
        with patch.object(r, 'output', return_value=json.dumps(releases)):
            self.assertEqual(r.nightly(), '1.2.2-nightly')

    def test_window_and_jobs(self):
        now = datetime.datetime
        with patch.object(r.datetime, 'datetime') as clock, patch.object(r, 'output') as output:
            for hour, minute in [(12, 15), (13, 9)]:
                clock.now.return_value = now(2026, 1, 1, hour, minute)
                with self.assertRaises(RuntimeError):
                    r.available()
            output.assert_not_called()
            clock.now.return_value = now(2026, 1, 1, 13, 10)
            for status in ({}, {'active': 1}, {'conditions': [{'type': 'Complete', 'status': 'False'}]}):
                output.return_value = json.dumps({'items': [{'status': status}]})
                with self.assertRaises(RuntimeError):
                    r.available()
            output.return_value = '{"items":[{"status":{"conditions":[{"type":"Failed","status":"True"}]}}]}'
            r.available()

    def test_resolution_and_lock(self):
        with patch.object(r, 'worker', return_value='a' * 64 + '  -') as worker:
            self.assertEqual(r.resolve('ubuntu:26.04'), 'ubuntu:26.04@sha256:' + 'a' * 64)
            self.assertIn('docker://docker.io/library/ubuntu:26.04', worker.call_args.args[0])
            worker.return_value = 'broken'
            with self.assertRaises(ValueError):
                r.resolve('debian:13')
            folder = self.tree / 'images/nixos'
            with patch.object(r, 'available'):
                worker.return_value = '{"nodes":{"nixpkgs":{"locked":{"rev":"updated"}}}}'
                r.update_lock(folder, 'builder')
                self.assertIn('flake update nixpkgs', worker.call_args.args[0])
                self.assertIsInstance(worker.call_args.kwargs['input'], bytes)
                self.assertIn('updated', (folder / 'flake.lock').read_text())

    @patch.object(r, 'available')
    def test_build(self, guard):
        with patch.object(r, 'tags', return_value=['abc']), patch.object(r.secrets, 'token_hex') as stamp:
            for tag in ('abc', 'live'):
                stamp.return_value = tag
                with self.assertRaises(RuntimeError):
                    r.build(self.tree / 'images', 'kde', {'kde:live'}, [])
            guard.assert_not_called()
            stamp.return_value = 'new'
            with patch.object(subprocess, 'check_output', return_value=b'tar'), patch.object(subprocess, 'run') as run:
                self.assertEqual(r.build(self.tree / 'images', 'kde', set(), ['PUTGD_VERSION=v']), 'kde:new')
                self.assertEqual(run.call_args.args[0][-1],
                                 '--pull=always --no-cache --label refresh=new --build-arg PUTGD_VERSION=v')

    def test_versions(self):
        with patch.object(r, 'worker') as worker:
            for rows in ('budgie-desktop labwc mesa-dri-drivers qt6-qtbase',
                         'gnome-shell libmutter-14-0 libgl1-mesa-dri libqt6core6t64',
                         'omarchy hyprland mesa qt6-base', 'cinnamon muffin-common libgl1-mesa-dri libqt6core6'):
                worker.return_value = 'OS Linux\nother 1\n' + '\n'.join(x + ' 2' for x in rows.split())
                self.assertEqual(len(r.versions('image:tag')), 5)
            worker.return_value = '\n'.join('a' * 32 + '-' + p + '-6.1' for p in
                                           ('nixos-system-nixos-lab', 'kwin', 'plasma-workspace', 'mesa', 'qtbase'))
            self.assertEqual(len(r.versions('nixos:tag')), 5)
            worker.return_value = 'OS only'
            with self.assertRaises(ValueError):
                r.versions('image:tag')

    def run_refresh(self, names, smoke):
        packages = ['nightly-' + d.get('checksPackage', d['package']) for d in self.data.values()]
        with patch.object(r, 'available'), patch.object(r, 'tags', return_value=packages), \
                patch.object(r, 'resolve', side_effect=lambda ref: ref + '@sha256:' + 'a' * 64), \
                patch.object(r, 'update_lock') as lock, patch.object(r, 'versions', side_effect=lambda tag: [tag]), \
                patch.object(r, 'build', side_effect=[f'image:{i:012x}' for i in range(len(names))]), \
                patch.object(subprocess, 'run', side_effect=smoke):
            r.refresh(self.tree, names, 'nightly', self.report)
            return lock.call_count

    def test_all(self):
        seen = []

        def smoke(command, **kwargs):
            name = command[3]
            self.assertEqual(command[1:3], ['test', '--desktop'])
            self.assertEqual(command[4], '--putgd')
            self.assertTrue(command[5].startswith('putgd:nightly-'))
            config = json.loads(self.config.read_text())['desktops']
            self.assertEqual([n for n in config if config[n] != self.data[n]], [name])
            seen.append(name)

        self.assertEqual(self.run_refresh(list(self.data), smoke), 1)
        self.assertEqual(seen, list(self.data))
        self.assertEqual(len(seen), 22)
        for name, expected in [('gnome44', 'FEDORA_VERSION=44'), ('budgie', 'FEDORA=45'),
                               ('hml', 'BASE=debian:13@'), ('nixos-hyprland', 'DESKTOP=hyprland'), ('neon-unstable', 'plasma:unstable@'),
                               ('ubuntu2610', 'BASE=docker.io/library/ubuntu:26.10@'),
                               ('kubuntu2610', 'BASE=docker.io/library/ubuntu:26.10@'),
                               ('neon', 'plasma:user@')]:
            receipt = json.loads((self.report / (name + '.json')).read_text())
            self.assertIn(expected, ' '.join(receipt['args']))
            self.assertTrue(receipt['passed'] and receipt['diff'])
        patch_text = r.promotion(self.before, r.pins(self.tree))
        self.assertIn('images/gnome/gnome44.base', patch_text)
        self.assertIn('images/hml/hml.base', patch_text)
        self.assertIn('archlinux@sha256:', patch_text)
        self.assertNotRegex(patch_text, r'(?m)^[+-].*mirrorlist')
        self.assertEqual(patch_text.count('+FROM ubuntu:26.04@'), 2)
        self.assertEqual(patch_text.count('+ARG BASE=ubuntu:26.04@'), 2)
        subprocess.run(['git', 'apply', '--reverse', '-'], input=patch_text, text=True, cwd=self.tree, check=True)
        self.assertEqual(r.pins(self.tree), self.before)

    def test_failed_smoke_restores_config(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_refresh(['mint'], subprocess.CalledProcessError(1, 'lab'))
        self.assertEqual(self.config.read_text().splitlines(True), self.before['lab.json'])
        self.assertFalse(json.loads((self.report / 'mint.json').read_text())['passed'])
        self.assertFalse((self.report / 'promotion.patch').exists())

    def test_missing_package_stops_before_build(self):
        with patch.object(r, 'tags', return_value=[]), patch.object(r, 'build') as build:
            with self.assertRaisesRegex(RuntimeError, 'images/putgd.sh nightly appimage'):
                r.refresh(self.tree, ['omarchy'], 'nightly', self.report)
            build.assert_not_called()
