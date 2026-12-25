"""Offline signer checks. Never start the publisher or use installed signing keys."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

# Kubernetes sets the setgid bit on volumes. dpkg-deb requires plain 0755 on DEBIAN.
# Only the synthetic packages get that mode. All files stay inside this private directory.
tmp = tempfile.TemporaryDirectory(dir='/tmp')
os.chmod(tmp.name, 0o700)
os.environ['TMPDIR'] = tempfile.tempdir = tmp.name
os.umask(0o022)
(Path.home() / '.rpmmacros').write_text(f'%_dbpath {tmp.name}/rpmdb\n%_tmppath {tmp.name}\n')
os.environ['PUTGD_SIGNER_TOOLS'] = '1'
os.environ['AWS_EC2_METADATA_DISABLED'] = 'true'
sys.path.insert(0, str(Path(__file__).parent / 'tests/releases'))
import test_pkgrepo

print('Pinned signer', Path('REVISION').read_text().strip(), flush=True)
suite = unittest.defaultTestLoader.loadTestsFromModule(test_pkgrepo)
result = unittest.TextTestRunner(verbosity=2).run(suite)
if result.skipped or not result.wasSuccessful():
    raise SystemExit(1)
