"""Beside a desktop with checks: notes when the machine's graphics chip was reset, so that no check blames put.gd for it.

Programs lose what they were drawing in such a reset, and some never draw again. Only the machine's kernel says that it
happened, and a desktop can't read the kernel's log. This container can. It passes on the time and the program's name.
"""
import contextlib
import ctypes
from pathlib import Path
import re
import signal
import sys
import time

RESETS = Path('/lab-graphics/resets')  # "seconds-since-1970 program" for each reset since this desktop began
EVERY = 2  # seconds. The harness waits longer than this before it reads the file
READ_ALL, SIZE = 3, 10  # man 2 syslog
# Below 8 is the kernel itself. Other programs can write to its log too, and theirs count from 8.
LINE = re.compile(r'<[0-7]>\[ *(\d+\.\d+)\] (.*)')
# The driver begins its line itself. A program's or file's name can only stand further back.
RESET = re.compile(r'i915 [\da-f:.]+: .*?\bGPU HANG: (?:.* in (?P<program>.+) \[\d+\]$)?'
                   r'|amdgpu [\da-f:.]+: .*?(?:\bring \S+ timeout\b|\bGPU reset begin\b)')


def read():
    libc = ctypes.CDLL(None, use_errno=True)
    size = libc.klogctl(SIZE, None, 0)
    text = ctypes.create_string_buffer(max(size, 1))
    size = libc.klogctl(READ_ALL, text, size) if size >= 0 else size
    if size < 0:
        raise OSError(ctypes.get_errno(), 'the kernel log cannot be read')
    return text.raw[:size].decode(errors='replace')


def resets(log):
    """{(time, line): program} of every reset in the log. A program chooses its own name, so that is cleaned."""
    found = {}
    for line in map(LINE.fullmatch, log.split('\n')):
        if line and (reset := RESET.match(line[2])):
            name = re.sub(r'[^\w.-]+', '_', reset['program'] or '', flags=re.ASCII).strip('_')[:32]
            found[line[1], line[2]] = name or 'unknown'
    return found


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())  # the first process of a container ignores it otherwise
    try:
        seen = resets(read())
        with RESETS.open('a') as file:  # there from now on, so the checks know that somebody looks
            while True:
                time.sleep(EVERY)
                found = resets(read())
                # The lines are compared, not their times: two processors can write them out of order.
                for program in dict.fromkeys(name for line, name in found.items() if line not in seen):
                    print(f'{time.time():.0f} {program}', file=file, flush=True)
                seen.update(found)
    except Exception as error:  # the desktop must not wait for this container, whatever it is
        with contextlib.suppress(OSError):
            if not RESETS.stat().st_size:   # what is written stays true
                RESETS.unlink()
        print(f'Resets of the graphics chip stay unnoticed: {type(error).__name__} {getattr(error, "errno", None) or ""}', flush=True)
        signal.pause()


if __name__ == '__main__':
    main()
