"""Offline checks for the package fetch and the two NixOS container desktops."""
from pathlib import Path
import re
import shlex
import unittest

IMAGES = Path(__file__).resolve().parents[1] / 'images'
CACHE = 'https://putgd.cachix.org'
KEY = 'putgd.cachix.org-1:+oejJEmBvrMmbYFKuDmumlKjeWm3P3+AWiiFTr7Y0oI='


class PublishedCache(unittest.TestCase):
    def test_desktop_settings_trust_the_published_key(self):
        common = (IMAGES / 'nixos/common.nix').read_text()
        settings = common.split('  nix.settings = {', 1)[1].split('\n  };', 1)[0]
        for name, expected in [('substituters', CACHE), ('trusted-public-keys', KEY)]:
            with self.subTest(name=name):
                values, = re.findall(r'(?m)^\s*' + name + r'\s*=\s*\[([^\]]*)\];', settings)
                self.assertIn(expected, shlex.split(values, comments=True))

    def test_package_fetch_uses_the_same_cache_and_disables_local_builds(self):
        script = (IMAGES / 'putgd.sh').read_text()
        fetch = script.split('out=$(nix ', 1)[1].split('build --no-link', 1)[0]
        args = shlex.split(fetch.replace('\\\n', ' '), comments=True)
        options = [(args[i+1], args[i+2]) for i, arg in enumerate(args) if arg == '--option']
        self.assertEqual(len(options), len(dict(options)))
        settings = dict(options)
        self.assertIn(CACHE, settings['extra-substituters'].split())
        self.assertEqual(settings['extra-trusted-public-keys'], KEY)
        self.assertEqual(settings['max-jobs'], '0')
