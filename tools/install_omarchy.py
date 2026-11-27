#!/usr/bin/python
"""Install the local Typeglow service and widget as a user Omarchy plugin."""
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
PLUGIN_ID = 'maks.typeglow'
PLUGIN_DIR = HOME/'.config/omarchy/plugins'/PLUGIN_ID
CONFIG = HOME/'.config/omarchy/shell.json'
STATE_DIR = Path(os.environ.get('XDG_STATE_HOME', str(HOME/'.local/state')))/'typeglow'
KITTY_ENTRY = HOME/'.local/share/applications/kitty.desktop'
TOOLCHAIN_DIR = Path(os.environ.get('XDG_DATA_HOME', str(HOME/'.local/share')))/'typeglow/toolchain'
if PLUGIN_DIR.exists():
    raise SystemExit('Plugin already exists; preserve it and review before reinstalling: '+str(PLUGIN_DIR))

STATE_DIR.mkdir(parents=True, mode=0o700, exist_ok=True)
backup = STATE_DIR/('omarchy-before-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
backup.mkdir(mode=0o700)
shutil.copy2(CONFIG,backup/'shell.json')
if KITTY_ENTRY.exists():
    shutil.copy2(KITTY_ENTRY,backup/'kitty.desktop')

def command(*args, check=True, capture=False):
    return subprocess.run(args, check=check, text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None)

def ignore(directory,names):
    excluded = {'__pycache__','.git','omarchy-plugin','.toolchain'}
    return {n for n in names if n in excluded or n.endswith(('.pyc','.tmp'))}

cache = HOME/'.cache'
cache.mkdir(parents=True,exist_ok=True)
staging = Path(tempfile.mkdtemp(prefix='typeglow-plugin-',dir=cache))
staged_plugin = staging/PLUGIN_ID
was_running = False
new_started = False
installed = False
installed_toolchain = False
try:
    shutil.copytree(ROOT/'omarchy-plugin',staged_plugin,symlinks=True)
    shutil.copytree(ROOT,staged_plugin/'service',symlinks=True,ignore=ignore)
    command('omarchy','plugin','validate',str(staged_plugin))
    if not TOOLCHAIN_DIR.exists() and (ROOT/'.toolchain').exists():
        staged_toolchain = staging/'toolchain'
        shutil.copytree(ROOT/'.toolchain',staged_toolchain,symlinks=True)
        TOOLCHAIN_DIR.parent.mkdir(parents=True,exist_ok=True)
        os.rename(staged_toolchain,TOOLCHAIN_DIR)
        installed_toolchain = True
    status = command(str(ROOT/'typeglow'),'status',check=False,capture=True)
    try:
        was_running = status.returncode == 0 and json.loads(status.stdout)['backendRunning']
    except (ValueError, KeyError):
        pass
    if status.returncode == 0:
        command(str(ROOT/'typeglow'),'stop')
    PLUGIN_DIR.parent.mkdir(parents=True,exist_ok=True)
    os.rename(staged_plugin,PLUGIN_DIR)
    installed = True
    new_control = PLUGIN_DIR/'service/typeglow'
    if was_running:
        command(str(new_control),'start')
        new_started = True
    if KITTY_ENTRY.exists():
        content = KITTY_ENTRY.read_text()
        before = str(ROOT/'integrations/kitty/typeglow-kitty')
        after = str(PLUGIN_DIR/'service/integrations/kitty/typeglow-kitty')
        if before in content:
            KITTY_ENTRY.write_text(content.replace(before,after))
            command('update-desktop-database',str(KITTY_ENTRY.parent))
    command('omarchy-shell','shell','rescanPlugins')
    command('omarchy','plugin','enable',PLUGIN_ID,'--section','center','--before','omarchy.clock')
    # Preserve the user's existing centerAnchor (normally the clock).
    command('omarchy-shell','shell','reloadConfig')
    print('Installed '+str(PLUGIN_DIR))
    print('Backup '+str(backup))
except Exception:
    if new_started:
        command(str(PLUGIN_DIR/'service/typeglow'),'stop',check=False,capture=True)
    if installed:
        # Remove only the directory created by this invocation.
        shutil.rmtree(PLUGIN_DIR)
    if installed_toolchain:
        shutil.rmtree(TOOLCHAIN_DIR)
    shutil.copy2(backup/'shell.json',CONFIG)
    if (backup/'kitty.desktop').exists():
        shutil.copy2(backup/'kitty.desktop',KITTY_ENTRY)
    if was_running:
        command(str(ROOT/'typeglow'),'start',check=False,capture=True)
    raise
finally:
    shutil.rmtree(staging,ignore_errors=True)
