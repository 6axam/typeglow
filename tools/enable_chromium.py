#!/usr/bin/python
"""Enable native accessibility on next launch, retaining reversible user backups.

Never closes apps or edits installed package files. No debugging port is enabled.
"""
import datetime
import json
import os
from pathlib import Path
import shutil

home = Path.home()
state = home / '.local/state/typeglow'
state.mkdir(parents=True, exist_ok=True)
backup = state / ('launchers-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
backup.mkdir(mode=0o700)
changes = []

def save(path, contents):
    before = path.read_text() if path.exists() else None
    if before == contents:
        return
    name = str(len(changes))+'-'+path.name
    if before is not None:
        shutil.copy2(path, backup/name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    changes.append(dict(path=str(path), backup=name if before is not None else None))
    print('Updated '+str(path))

flags = home / '.config/codex-flags.conf'
old = flags.read_text() if flags.exists() else ''
if '--force-renderer-accessibility' not in old.split():
    save(flags, old+('' if not old or old.endswith('\n') else '\n')+'--force-renderer-accessibility\n')

opera_wrapper = home / '.local/bin/opera-gx'
wrapper = '''#!/bin/sh
# Typeglow Opera accessibility launcher (Omarchy-compatible single Exec word).
export ACCESSIBILITY_ENABLED=1
exec /usr/bin/opera-gx --force-renderer-accessibility "$@"
'''
if opera_wrapper.exists() and 'Typeglow Opera accessibility launcher' not in opera_wrapper.read_text():
    raise RuntimeError('Existing custom Opera wrapper; review before changing')
save(opera_wrapper,wrapper)
opera_wrapper.chmod(0o755)

for name, executable in [('opera-gx.desktop','opera-gx'), ('chatgpt.desktop','chatgpt')]:
    dest = home / '.local/share/applications' / name
    original = dest if dest.exists() else Path('/usr/share/applications')/name
    lines = original.read_text().splitlines()
    for index, line in enumerate(lines):
        if line.startswith('Exec=') and executable == 'opera-gx':
            own_old = 'Exec=env ACCESSIBILITY_ENABLED=1 opera-gx --force-renderer-accessibility'
            if line.startswith(own_old):
                rest = line[len(own_old):]
            elif line.startswith('Exec=opera-gx'):
                rest = line[len('Exec=opera-gx'):]
            elif line.startswith('Exec='+str(opera_wrapper)):
                continue
            else:
                raise RuntimeError('Unexpected Opera launcher; review manually')
            lines[index] = 'Exec='+str(opera_wrapper)+rest
        elif line.startswith('Exec=') and '--force-renderer-accessibility' not in line:
            prefix = 'Exec='+executable
            if not line.startswith(prefix):
                raise RuntimeError('Unexpected launcher; review manually: '+str(original))
            lines[index] = 'Exec=env ACCESSIBILITY_ENABLED=1 '+executable+' --force-renderer-accessibility'+line[len(prefix):]
    save(dest, '\n'.join(lines)+'\n')

(backup/'manifest.json').write_text(json.dumps(changes,indent=2)+'\n')
print('Backups: '+str(backup))
print('Applies when Opera/Codex are closed and launched again; no app restarted.')
