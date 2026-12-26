"""Inspect the render device handed to this desktop by the lab device plugin."""
import os
from pathlib import Path
import stat

RENDER = '/dev/dri/renderD128'
VENDORS = {'0x8086': 'intel', '0x1002': 'amd'}


def probe(requested):
    # Host sysfs may list other GPUs. Resolve the device we actually opened, as the desktop user.
    fd = os.open(RENDER, os.O_RDWR | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISCHR(info.st_mode) or (os.major(info.st_rdev), os.minor(info.st_rdev)) != (226, 128):
            raise RuntimeError(f'Expected a DRM render device at {RENDER}')
        vendor_id = Path('/sys/dev/char/226:128/device/vendor').read_text().strip()
    finally:
        os.close(fd)
    if vendor_id not in VENDORS or VENDORS[vendor_id] != requested:
        raise RuntimeError(f'Requested {requested} but {RENDER} has PCI vendor {vendor_id}')
    return dict(requested=requested, vendor=VENDORS[vendor_id], vendorId=vendor_id,
                renderNode=RENDER, pod=os.uname().nodename)
