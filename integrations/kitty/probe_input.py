#!/usr/bin/python
"""Disposable terminal echo fixture: typed strings are never executed."""
import os
import select
import sys
import termios
import time
import tty

fd = sys.stdin.fileno()
saved = termios.tcgetattr(fd)
try:
    tty.setraw(fd)
    os.write(1, b'\x1b[2J\x1b[HTypeglow: disposable Kitty input (no shell)\r\n\r\noh need a ')
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if not select.select([fd], [], [], .2)[0]:
            continue
        data = os.read(fd, 64)
        if b'\x04' in data:
            break
        os.write(1, data.replace(b'\r', b'\r\n'))
finally:
    termios.tcsetattr(fd, termios.TCSANOW, saved)
