import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
from collector import vnc_heads


class Heads(unittest.TestCase):
    def test_every_screen_is_listed_once(self):
        self.assertEqual(vnc_heads(['qemu', '-vnc', '127.0.0.1:46']), [{'head': 0, 'port': 5946}])
        self.assertEqual(vnc_heads(['qemu', '-vnc', '127.0.0.1:60,display=v,head=0', '-vnc', '127.0.0.1:61,display=v,head=1']),
                         [{'head': 0, 'port': 5960}, {'head': 1, 'port': 5961}])
        self.assertEqual(vnc_heads(['qemu', '-vnc', 'unix:/run/x.sock', '-vnc', 'none']), [])


if __name__ == '__main__':
    unittest.main()
