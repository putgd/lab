"""Read host CPU, memory, filesystem, hardware spec and QEMU guest counters.

Runs on each build machine that is not in the cluster, as the only command the
wall's SSH key may start there, printing one JSON snapshot per interval. It writes nothing,
exports no environment, and reads QEMU arguments only for sizing, acceleration,
VNC display and the lab overlay directory. Disk paths are never exported.
"""
import json
import os
from pathlib import Path
import re
import socket
import sys
import time

REAL_FS = {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'f2fs', 'bcachefs', 'jfs',
           'vfat', 'exfat', 'ntfs', 'ntfs3', 'fuseblk'}
SKIP_MOUNTS = ('/snap/', '/var/lib/docker/', '/var/lib/containers/', '/run/', '/proc/', '/sys/')
QEMU = re.compile(r'qemu-system-[\w-]+|qemu-kvm')
UNITS = {'': 1 << 20, 'b': 1, 'k': 1 << 10, 'm': 1 << 20, 'g': 1 << 30, 't': 1 << 40}


def option(args, flag):
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(flag + '='):
            return arg[len(flag) + 1:]
    return ''


def vnc_heads(args):
    """Loopback VNC ports of a VM: a multi-head guest has one ``-vnc ADDR,head=N`` per screen."""
    heads = []
    for flag, value in zip(args, args[1:]):
        match = re.fullmatch(r'(?:127\.0\.0\.1|localhost|0\.0\.0\.0|):(\d+)((?:,.*)?)', value) if flag == '-vnc' else None
        if match and int(match[1]) <= 59635:
            head = re.search(r',head=(\d+)(?:,|$)', match[2])
            heads.append({'head': int(head[1]) if head else len(heads), 'port': 5900 + int(match[1])})
    return heads


def fields(text):
    """Split a QEMU ``a,b=c`` option into its positional value and keys."""
    parts = text.split(',') if text else []
    head = parts[0] if parts and '=' not in parts[0] else ''
    return head, dict(p.split('=', 1) for p in parts if '=' in p)


def memory_bytes(text):
    head, keys = fields(text)
    match = re.fullmatch(r'(\d+(?:\.\d+)?)([bkmgt]?)', (keys.get('size') or head or '128').lower())
    return int(float(match[1]) * UNITS[match[2]]) if match else None


def vcpu_count(text):
    head, keys = fields(text)
    if head.isdecimal() or keys.get('cpus', '').isdecimal():
        return int(keys.get('cpus') or head)
    product = 1
    for key in ('sockets', 'dies', 'clusters', 'cores', 'threads'):
        if keys.get(key, '').isdecimal():
            product *= int(keys[key])
    return product


def read_cpu(proc):
    values = [int(v) for v in (proc / 'stat').read_text().split('\n', 1)[0].split()[1:]]
    # guest/guest_nice are already included in user/nice.
    total = sum(values[:8])
    return total, values[3] + values[4], values[4]


def read_meminfo(proc):
    info = {}
    for line in (proc / 'meminfo').read_text().splitlines():
        key, _, value = line.partition(':')
        parts = value.split()
        if parts:
            info[key] = int(parts[0]) * 1024
    return info


def unescape(path):
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), path)


def read_disks(proc):
    chosen = {}
    for line in (proc / 'self/mounts').read_text().splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        source, target, fstype = unescape(parts[0]), unescape(parts[1]), parts[2]
        if fstype not in REAL_FS or (fstype != 'zfs' and not source.startswith('/dev/')):
            continue
        if (target + '/').startswith(SKIP_MOUNTS):
            continue
        # btrfs subvolumes and bind mounts share one device; keep its shortest mount.
        device = source.split('[', 1)[0]
        if device in chosen and len(chosen[device][0]) <= len(target):
            continue
        chosen[device] = (target, fstype)
    disks = []
    for target, fstype in chosen.values():
        try:
            stat = os.statvfs(target)
        except OSError:
            continue
        total = stat.f_blocks * stat.f_frsize
        if total <= 0:
            continue
        disks.append({'mount': target, 'fstype': fstype, 'total': total,
                      'used': (stat.f_blocks - stat.f_bfree) * stat.f_frsize,
                      'available': stat.f_bavail * stat.f_frsize})
    return sorted(disks, key=lambda d: (d['mount'] != '/', d['mount']))


def os_name(root=Path('/')):
    try:
        for line in (root / 'etc/os-release').read_text().splitlines():
            if line.startswith('PRETTY_NAME='):
                return line.split('=', 1)[1].strip().strip('"')
    except OSError:
        pass
    return 'Linux'


def read_text(path, default=''):
    try:
        return path.read_text().strip()
    except OSError:
        return default


def cpu_specs(proc, sysfs):
    model, cores, threads, sockets = '', set(), 0, set()
    current = {}
    for line in (proc / 'cpuinfo').read_text().splitlines():
        key, _, value = (part.strip() for part in line.partition(':'))
        if key == 'processor':
            threads += 1
            current = {}
        elif key == 'model name' and not model:
            model = value
        elif key in {'physical id', 'core id'}:
            current[key] = value
            if len(current) == 2:
                cores.add((current['physical id'], current['core id']))
                sockets.add(current['physical id'])
    base = re.search(r'@\s*([\d.]+)\s*GHz', model)
    model = re.sub(r'\((?:R|TM)\)|\bCPU\b|\s*@.*$|\s+\d+-Core Processor', '', model)
    cpu0 = sysfs / 'devices/system/cpu/cpu0'
    maximum = read_text(cpu0 / 'cpufreq/cpuinfo_max_freq')
    cache = read_text(cpu0 / 'cache/index3/size')
    cache_match = re.fullmatch(r'(\d+)([KM])', cache)
    return {'model': ' '.join(model.split()) or 'Unknown processor',
            'sockets': len(sockets) or 1, 'cores': len(cores) or threads, 'threads': threads,
            'baseGhz': float(base[1]) if base else None,
            'maxGhz': round(int(maximum) / 1e6, 2) if maximum.isdecimal() else None,
            'cacheBytes': int(cache_match[1]) << (10 if cache_match[2] == 'K' else 20) if cache_match else None}


def memory_specs(udev):
    """Memory modules from systemd's unprivileged dmi_memory_id udev record."""
    props = {}
    try:
        for line in (udev / '+dmi:id').read_text().splitlines():
            if line.startswith('E:MEMORY_'):
                key, _, value = line[2:].partition('=')
                props[key] = value
    except OSError:
        return {'modules': [], 'slots': None}
    modules = []
    for index in sorted({int(m[1]) for k in props if (m := re.match(r'MEMORY_DEVICE_(\d+)_', k))}):
        get = lambda name: props.get(f'MEMORY_DEVICE_{index}_{name}', '')
        if not get('SIZE').isdecimal() or not int(get('SIZE')):
            continue
        speed = get('CONFIGURED_SPEED_MTS') or get('SPEED_MTS')
        modules.append({'size': int(get('SIZE')), 'type': get('TYPE') or None,
                        'speed': int(speed) if speed.isdecimal() else None,
                        'ratedSpeed': int(get('SPEED_MTS')) if get('SPEED_MTS').isdecimal() else None,
                        'formFactor': get('FORM_FACTOR') or None})
    slots = props.get('MEMORY_ARRAY_NUM_DEVICES', '')
    return {'modules': modules, 'slots': int(slots) if slots.isdecimal() else None}


def parent_disks(sysfs, name, depth=0):
    """Resolve a partition, LVM or dm-crypt device to its physical disk names."""
    node = sysfs / 'class/block' / name
    if depth > 8 or not node.exists():
        return set()
    if (node / 'partition').exists():
        return {node.resolve().parent.name}
    slaves = [s.name for s in (node / 'slaves').iterdir()] if (node / 'slaves').is_dir() else []
    if slaves:
        return set().union(*(parent_disks(sysfs, s, depth + 1) for s in slaves))
    return {name}


def storage_specs(proc, sysfs):
    system = set()
    for line in (proc / 'self/mounts').read_text().splitlines():
        parts = line.split()
        if len(parts) > 1 and parts[1] == '/' and parts[0].startswith('/dev/'):
            try:
                system |= parent_disks(sysfs, Path(os.path.realpath(unescape(parts[0]))).name)
            except OSError:
                pass
    disks = []
    for node in sorted((sysfs / 'block').iterdir()) if (sysfs / 'block').is_dir() else []:
        name = node.name
        if re.match(r'(loop|ram|zram|dm-|md|sr|fd|nbd)', name):
            continue
        sectors = read_text(node / 'size', '0')
        if not sectors.isdecimal() or not int(sectors):
            continue
        usb = '/usb' in str(node.resolve())
        rotational = read_text(node / 'queue/rotational') == '1'
        kind = 'HDD' if rotational else 'NVMe SSD' if name.startswith('nvme') else 'SSD'
        disks.append({'name': name, 'model': ' '.join(read_text(node / 'device/model').split())[:60] or None,
                      'size': int(sectors) * 512, 'kind': kind, 'usb': usb, 'system': name in system})
    return sorted(disks, key=lambda d: (not d['system'], d['usb'], d['name']))


def system_model(sysfs):
    dmi = sysfs / 'class/dmi/id'
    vendor = read_text(dmi / 'sys_vendor')
    product = read_text(dmi / 'product_name')
    # Lenovo stores a machine-type code in product_name and the model in product_version.
    if vendor.upper() == 'LENOVO' and read_text(dmi / 'product_version'):
        product = read_text(dmi / 'product_version')
    vendor = {'Dell Inc.': 'Dell', 'LENOVO': 'Lenovo'}.get(vendor, vendor)
    filler = {'', 'To Be Filled By O.E.M.', 'System Product Name', 'Default string'}
    return ' '.join(p for p in (vendor, product) if p not in filler) or None


def specs(proc=Path('/proc'), sysfs=Path('/sys'), udev=Path('/run/udev/data')):
    """Static hardware summary; read once per collector without privileges."""
    return {'system': system_model(sysfs), 'cpu': cpu_specs(proc, sysfs),
            'memory': memory_specs(udev), 'storage': storage_specs(proc, sysfs)}


def lab_state(directory, pid):
    """Return a lab overlay's profile only when its state names this exact process."""
    try:
        state = json.loads((directory / 'state.json').read_text())
        if int(state.get('pid', -1)) != pid:
            return None
        # Allocated overlay blocks, not the guest's virtual disk size.
        return {'profile': str(state.get('profile', ''))[:60] or None,
                'disk': (directory / 'disk.qcow2').stat().st_blocks * 512}
    except (OSError, ValueError, TypeError, AttributeError):
        return None


class Sampler:
    """Keep the previous counters so each snapshot reports interval utilisation."""

    def __init__(self, proc=Path('/proc')):
        self.proc = proc
        self.tick = os.sysconf('SC_CLK_TCK')
        self.cpu_prev = None
        self.vm_prev = {}
        self.os_name = os_name()
        try:
            self.specs = specs(proc)
        except (OSError, ValueError):
            self.specs = None

    def cpu(self):
        total, idle, iowait = read_cpu(self.proc)
        result = {'percent': None, 'iowait': None}
        if self.cpu_prev and total > self.cpu_prev[0]:
            span = total - self.cpu_prev[0]
            result['percent'] = round(100 * (1 - (idle - self.cpu_prev[1]) / span), 1)
            result['iowait'] = round(100 * (iowait - self.cpu_prev[2]) / span, 1)
        self.cpu_prev = (total, idle, iowait)
        return result

    def vms(self, now, uptime):
        found, current = [], {}
        for entry in self.proc.iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                args = (entry / 'cmdline').read_bytes().decode(errors='replace').rstrip('\0').split('\0')
                if not args or not QEMU.fullmatch(Path(args[0]).name):
                    continue
                stat = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
                ticks, start = int(stat[11]) + int(stat[12]), int(stat[19])
                rss = None
                for line in (entry / 'status').read_text().splitlines():
                    if line.startswith('VmRSS:'):
                        rss = int(line.split()[1]) * 1024
                pid = int(entry.name)
                vcpus = max(1, vcpu_count(option(args, '-smp')))
                key = (pid, start)
                current[key] = (now, ticks)
                percent = None
                if key in self.vm_prev and now > self.vm_prev[key][0]:
                    busy = (ticks - self.vm_prev[key][1]) / self.tick / (now - self.vm_prev[key][0])
                    percent = round(max(0.0, 100 * busy / vcpus), 1)
                name_head, name_keys = fields(option(args, '-name'))
                name = name_keys.get('guest') or name_head
                directory = None
                for flag in ('-qmp', '-pidfile'):
                    value = option(args, flag)
                    value = value[5:].split(',', 1)[0] if value.startswith('unix:') else value.split(',', 1)[0]
                    if value.startswith('/'):
                        directory = Path(value).parent
                        break
                lab = lab_state(directory, pid) if directory else None
                if not name and directory:
                    name = directory.name
                accel = fields(option(args, '-machine'))[1].get('accel', '').split(':')
                heads = vnc_heads(args)
                found.append({
                    'pid': pid, 'name': re.sub(r'[^\w .:-]', '_', name)[:80] or f'QEMU {pid}',
                    'profile': lab and lab['profile'], 'disk': lab and lab['disk'],
                    'vcpus': vcpus, 'memory': memory_bytes(option(args, '-m')), 'rss': rss,
                    'cpu': percent,
                    'kvm': '-enable-kvm' in args or 'kvm' in accel or fields(option(args, '-accel'))[0] == 'kvm',
                    'vnc': heads[0]['port'] if heads else None, 'heads': heads, 'start': start,
                    'uptime': round(max(0.0, uptime - start / self.tick))})
            except (OSError, ValueError, IndexError):
                continue
        self.vm_prev = current
        return sorted(found, key=lambda vm: vm['name'])

    def snapshot(self):
        now = time.monotonic()
        uptime = float((self.proc / 'uptime').read_text().split()[0])
        info = read_meminfo(self.proc)
        total, available = info.get('MemTotal', 0), info.get('MemAvailable', 0)
        swap_total, swap_free = info.get('SwapTotal', 0), info.get('SwapFree', 0)
        return {
            'ts': time.time(), 'hostname': socket.gethostname(), 'os': self.os_name,
            'kernel': os.uname().release, 'cores': os.cpu_count(), 'specs': self.specs, 'uptime': round(uptime),
            'load': [round(v, 2) for v in os.getloadavg()], 'cpu': self.cpu(),
            'memory': {'total': total, 'used': total - available, 'available': available,
                       'cached': info.get('Cached', 0) + info.get('Buffers', 0)},
            'swap': {'total': swap_total, 'used': swap_total - swap_free},
            'disks': read_disks(self.proc), 'vms': self.vms(now, uptime)}


if __name__ == '__main__':
    interval = float(sys.argv[1]) if len(sys.argv) > 1 else 2.0
    sampler = Sampler()
    sampler.snapshot()
    while True:
        time.sleep(interval)
        print(json.dumps(sampler.snapshot(), separators=(',', ':')), flush=True)
