#!/usr/bin/python
"""AT-SPI geometry diagnostic. Logs geometry only, never event.any_data/text."""
import argparse
import json
import signal
import pyatspi as a
from gi.repository import Atspi, GLib

p = argparse.ArgumentParser()
p.add_argument('--seconds', type=int, default=18)
p.add_argument('--app', default='typeglow-qt-test')
args = p.parse_args()
Atspi.set_timeout(250, 500)

def rect(r):
    return [r.x, r.y, r.width, r.height] if hasattr(r, 'x') else list(r)

def event(e):
    try:
        s = e.source
        app = s.getApplication()
        if app.name != args.app:
            return
        role = s.getRole()
        if role == a.ROLE_PASSWORD_TEXT:
            print(json.dumps(dict(event=e.type, password_skipped=True)), flush=True)
            return
        out = dict(event=e.type, role=s.getRoleName(), focused=s.getState().contains(a.STATE_FOCUSED),
                   pid=app.get_process_id(), start=e.detail1, count=e.detail2)
        if e.type.startswith('object:text-changed:insert'):
            if not getattr(e, '_delayed', False):
                # Keep no inserted text/event object; Qt layout may lag the signal.
                from types import SimpleNamespace
                delayed = SimpleNamespace(source=s, type=e.type, detail1=e.detail1,
                                          detail2=e.detail2, _delayed=True)
                GLib.timeout_add(45, lambda: (event(delayed), False)[1])
                return
            t = s.queryText()
            out['field_screen'] = rect(s.queryComponent().getExtents(a.DESKTOP_COORDS))
            out['field_window'] = rect(s.queryComponent().getExtents(a.WINDOW_COORDS))
            top = s
            while top.parent and top.parent.getRole() != a.ROLE_APPLICATION:
                top = top.parent
            out['top_screen'] = rect(top.queryComponent().getExtents(a.DESKTOP_COORDS))
            out['top_window'] = rect(top.queryComponent().getExtents(a.WINDOW_COORDS))
            out['chars'] = []
            for i in range(e.detail1, min(e.detail1 + e.detail2, t.characterCount, e.detail1+20)):
                r = rect(t.getCharacterExtents(i, a.WINDOW_COORDS))
                out['chars'].append(dict(offset=i, window=r,
                    roundtrip=t.getOffsetAtPoint(r[0]+max(1,r[2]//2),r[1]+r[3]//2,a.WINDOW_COORDS)))
        print(json.dumps(out), flush=True)
    except Exception as ex:
        print(json.dumps(dict(error=type(ex).__name__)), flush=True)

a.Registry.registerEventListener(event, 'object:text-changed', 'object:state-changed:focused')
GLib.timeout_add_seconds(args.seconds, lambda: (a.Registry.stop(), False)[1])
signal.signal(signal.SIGTERM, lambda *_: a.Registry.stop())
a.Registry.start()
