#!/usr/bin/python
"""Use the native bloom launcher for the user's default Kitty desktop entry."""
import datetime
import json
from pathlib import Path
import shutil

root = Path(__file__).resolve().parents[1]
dest = Path.home()/'.local/share/applications/kitty.desktop'
source = dest if dest.exists() else Path('/usr/share/applications/kitty.desktop')
launcher = root/'integrations/kitty/typeglow-kitty'
lines = source.read_text().splitlines()
for index, line in enumerate(lines):
    if not line.startswith('Exec='):
        continue
    if str(launcher) in line:
        print('Kitty bloom launcher already installed')
        raise SystemExit(0)
    if not line.startswith('Exec=kitty'):
        raise RuntimeError('Custom Kitty launcher found; review before changing')
    lines[index] = 'Exec="'+str(launcher)+'"'+line[len('Exec=kitty'):]
backup = Path.home()/'.local/state/typeglow'/('kitty-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
backup.mkdir(parents=True,mode=0o700)
old = dest.exists()
if old:
    shutil.copy2(dest,backup/'kitty.desktop')
(backup/'manifest.json').write_text(json.dumps([dict(path=str(dest),backup='kitty.desktop' if old else None)],indent=2)+'\n')
dest.parent.mkdir(parents=True,exist_ok=True)
dest.write_text('\n'.join(lines)+'\n')
print('Updated '+str(dest))
print('Backups: '+str(backup))
print('Applies to new Kitty windows launched through the desktop/default terminal.')
