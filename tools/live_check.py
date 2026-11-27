#!/usr/bin/python
"""Live Qt/Hyprland checks. Test input is routed ONLY to our disposable QWidget.

Captured screenshots, if requested, contain only that test field, never a desktop.
No snapshots/masks are written unless --preview requests the synthetic test image.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
p = argparse.ArgumentParser()
p.add_argument('--preview', type=Path)
args = p.parse_args()
os.chdir(ROOT)
env = os.environ.copy()
env.update(QT_ACCESSIBILITY='1', QT_LINUX_ACCESSIBILITY_ALWAYS_ON='1', QT_QPA_PLATFORM='wayland')
fixture = subprocess.Popen(['/usr/bin/python', 'tools/qt_field.py', '--control'], stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, text=True, env=env)
latest = dict(glows=[])
sequence = 0
duration = json.loads(subprocess.check_output([str(ROOT/'typeglow'),'status'],text=True))['duration']
expire_wait = duration/1000+.1

def pump(delay=.12):
    global latest
    time.sleep(delay)
    latest = dict(glows=json.loads(subprocess.check_output(['quickshell','ipc','-p',str(ROOT),
                                                           'call','typeglow','geometry'],text=True)))
    return latest['glows']

def command(op, **kwargs):
    global sequence
    sequence += 1
    fixture.stdin.write(json.dumps(dict(id=sequence, op=op, **kwargs))+'\n')
    fixture.stdin.flush()
    result = json.loads(fixture.stdout.readline())
    assert result['ok'], result
    return result

def active():
    return json.loads(subprocess.check_output(['hyprctl', '-j', 'activewindow']))

def focus():
    selector = 'pid:'+str(fixture.pid)
    r = subprocess.run(['hyprctl', 'dispatch', 'hl.dsp.focus({window='+json.dumps(selector)+'})'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode:
        subprocess.run(['hyprctl', 'dispatch', 'focuswindow', selector], check=True, stdout=subprocess.DEVNULL)
    time.sleep(.25)
    assert active()['pid'] == fixture.pid, 'Test field is not the active Hyprland window'

def check(name, condition):
    assert condition, name
    print('PASS '+name, flush=True)

try:
    time.sleep(.6)
    focus()
    pump(.4)
    command('focus', field='line')
    command('type', text='a')
    first = pump()
    check('Qt insertion -> validated glyph mask in QML', len(first) == 1)
    id1, born1 = first[0]['id'], first[0]['born']
    command('type', text='б')
    second = pump()
    check('Cyrillic + independent timers', len(second) == 2 and next(g for g in second if g['id']==id1)['born']==born1
          and second[-1]['born'] > born1)
    time.sleep(max(0, (born1+duration+30-time.time()*1000)/1000))
    survivors = pump(.01)
    check('Older glyph expires first', bool(survivors) and all(g['id'] != id1 for g in survivors))
    pump(expire_wait)
    command('type', text=' ')
    check('Space does not turn caret into a glyph', not pump())
    command('type', text='a')
    check('Letter after space still glows', len(pump()) == 1)
    command('set', text='abcdef')
    pump(expire_wait)
    command('cursor', offset=3)
    command('type', text='X')
    middle = pump()
    check('Insert in middle', len(middle)==1)
    command('key', key='Backspace')
    check('Backspace removes glow', not pump())
    command('focus', field='multi')
    multi_info = command('type', text='one\ntwo')
    multi = pump()
    check('QTextEdit newline uses second row', len(multi)==6 and len({g['y'] for g in multi})==2)
    command('focus', field='password')
    command('type', text='synthetic-secret')
    check('Focus reset + password excluded', not pump())
    command('focus', field='plain')
    command('type', text='abc\ndef')
    check('Unreliable QPlainTextEdit skipped', not pump())
    command('focus', field='multi')
    command('set', text='line\n'*70)
    command('key', key='End', modifiers=['Control'])
    pump(expire_wait)
    command('type', text='Z')
    check('Visible glyph before scrolling', bool(pump()))
    command('scroll', value=0)
    check('Scroll invalidates geometry', not pump())
    command('focus', field='line')
    command('set', text='oh need a ')
    pump(expire_wait)
    for ch in 'love':
        command('type', text=ch)
        pump(.025)
    glows = pump(.02)
    check('Per-letter word bloom', len(glows)==4)
    ipc = json.loads(subprocess.check_output([str(ROOT/'typeglow'), 'status'], text=True))
    check('Real Quickshell overlay receives glyphs', ipc['backendRunning'] and ipc['activeGlows'] > 0)
    if args.preview:
        info = command('info')
        w = active()
        r = info['widget']
        x,y = w['at'][0]+r[0],w['at'][1]+r[1]
        # Frame contains only our synthetic field and no user application.
        args.preview.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['grim','-s','1','-g',f'{x},{y} {r[2]}x{r[3]}',str(args.preview.resolve())],check=True)
        print('Preview '+str(args.preview.resolve()),flush=True)
    pump(expire_wait)
    check(str(duration)+' ms clears all geometry', not latest['glows'])
    selector = 'pid:'+str(fixture.pid)
    subprocess.run(['hyprctl','dispatch','hl.dsp.window.float({window='+json.dumps(selector)+',action="set"})'],
                   check=True,stdout=subprocess.DEVNULL)
    pump(.35)
    command('type',text='m')
    check('Visible glyph before moving window', bool(pump()))
    subprocess.run(['hyprctl','dispatch','hl.dsp.window.move({window='+json.dumps(selector)+',x=45,y=0,relative=true})'],
                   check=True,stdout=subprocess.DEVNULL)
    check('Window movement clears geometry', not pump())
finally:
    if fixture.poll() is None:
        fixture.terminate()
    fixture.wait(timeout=4)
