#!/usr/bin/python
"""Set the Typeglow shader state for explicitly managed Kitty processes.

Only a runtime copy is edited; source/plugin directories are never modified.
The persistent on/off preference is owned by the Typeglow supervisor.
"""
import fcntl
import os
from pathlib import Path
import signal
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('XDG_RUNTIME_DIR', '/run/user/'+str(os.getuid()))) / 'typeglow'
KITTY_RUNTIME = RUNTIME / 'kitty'
PIPELINE = KITTY_RUNTIME / 'typeglow.pipeline'
PREFERENCE = Path(os.environ.get('XDG_STATE_HOME', Path.home()/'.local/state')) / 'typeglow' / 'enabled'


def atomic_write(path, contents):
    if path.exists() and path.read_bytes() == contents:
        return False
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.typeglow-', delete=False) as temp:
        temp.write(contents)
        name = temp.name
    os.replace(name, path)
    return True


def preference():
    try:
        value = PREFERENCE.read_text().strip().lower()
        if value in ('on', 'off'):
            return value == 'on'
    except OSError:
        pass
    # Existing sessions predate the preference; match the running supervisor.
    try:
        pid = int((RUNTIME/'pid').read_text())
        cmd = Path('/proc', str(pid), 'cmdline').read_bytes().split(b'\0')
        return bool(cmd and b'run' in cmd and any(Path(os.fsdecode(x)).name == 'typeglow' for x in cmd if x))
    except (OSError, ValueError):
        return False


def managed_processes():
    """A managed process must be our user's Kitty with this exact pipeline."""
    required = os.fsencode('custom_shaders='+str(PIPELINE))
    for p in Path('/proc').iterdir():
        if not p.name.isdigit():
            continue
        try:
            if p.stat().st_uid != os.getuid() or (p/'exe').resolve() != Path('/usr/bin/kitty'):
                continue
            if required in (p/'cmdline').read_bytes().split(b'\0'):
                yield int(p.name)
        except OSError:
            continue


def is_managed(pid):
    p = Path('/proc', str(pid))
    try:
        return (p.stat().st_uid == os.getuid() and (p/'exe').resolve() == Path('/usr/bin/kitty')
                and os.fsencode('custom_shaders='+str(PIPELINE)) in (p/'cmdline').read_bytes().split(b'\0'))
    except OSError:
        return False


def reload_managed():
    count = 0
    for pid in managed_processes():
        try:
            # Hold the identity across procfs inspection and delivery where
            # supported, so a recycled PID cannot receive the reload signal.
            if hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'):
                fd = os.pidfd_open(pid)
                try:
                    if not is_managed(pid):
                        continue
                    signal.pidfd_send_signal(fd, signal.SIGUSR1)
                finally:
                    os.close(fd)
            else:
                if not is_managed(pid):
                    continue
                os.kill(pid, signal.SIGUSR1)
            count += 1
        except (OSError, ProcessLookupError):
            continue
    return count


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ('prepare', 'on', 'off'):
        print('Usage: kitty-switch.py {prepare|on|off}', file=sys.stderr)
        return 2
    action = sys.argv[1]
    KITTY_RUNTIME.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (KITTY_RUNTIME/'lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        enabled = preference() if action == 'prepare' else action == 'on'
        # The path is stable across states and is not watched by Omarchy.
        changed = False
        for source in SOURCE.glob('*.slang'):
            changed |= atomic_write(KITTY_RUNTIME/source.name, source.read_bytes())
        template = (SOURCE/'typeglow.pipeline').read_text()
        mode = 'true' if enabled else 'false'
        changed |= atomic_write(PIPELINE, ('var bool TYPEGLOW_ENABLED '+mode+'\n'+template).encode())
        if changed:
            count = reload_managed()
        else:
            count = 0
    if action == 'prepare':
        print(PIPELINE)
    else:
        print('Kitty '+('on' if enabled else 'off')+'; reloaded '+str(count)+' managed window process(es)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
