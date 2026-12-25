"""Offline signer checks. Never start the publisher or use installed signing keys."""
import os
from pathlib import Path
import sys
import unittest

os.umask(0o077)
os.environ['PUTGD_SIGNER_TOOLS'] = '1'
os.environ['AWS_EC2_METADATA_DISABLED'] = 'true'
sys.path.insert(0, str(Path(__file__).parent / 'tests/releases'))
import test_pkgrepo

print('Pinned signer', Path('REVISION').read_text().strip(), flush=True)
suite = unittest.defaultTestLoader.loadTestsFromModule(test_pkgrepo)
result = unittest.TextTestRunner(verbosity=2).run(suite)
if result.skipped or not result.wasSuccessful():
    raise SystemExit(1)
