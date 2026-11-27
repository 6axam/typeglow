#!/usr/bin/python
"""Focused AT-SPI insertion -> validated logical rectangles -> QML stdout pipe.

No keyboard interception, event.any_data, file IPC or text logging. A single
character is briefly read to exclude whitespace before capturing a glyph.
Only character offsets and geometry survive for the animation lifetime.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import sys
import time

import pyatspi as a
from gi.repository import Atspi, GLib
from core import Rect, Timeline, NativeEvents, coordinate_mode, apply_edit, window_signature, native_hypr_query, native_atspi_eligible, native_atspi_glyph, native_atspi_context
from bloom import capture_masks
from settings import config


class Hypr:
    def __init__(self):
        runtime = Path(os.environ['XDG_RUNTIME_DIR'])
        self.directory = runtime / 'hypr' / os.environ['HYPRLAND_INSTANCE_SIGNATURE']

    def query(self, what):
        response = native_hypr_query(self.directory / '.socket.sock', what)
        if response is not None:
            return json.loads(response)
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(0.15)
            s.connect(str(self.directory / '.socket.sock'))
            s.sendall(('j/'+what).encode())
            chunks = []
            while data := s.recv(65536):
                chunks.append(data)
            return json.loads(b''.join(chunks))

    def monitors(self):
        # Width/height in this message are logical, after output transform.
        result = []
        for m in self.query('monitors'):
            w, h = m['width'], m['height']
            if m['transform'] % 2:
                w, h = h, w
            result.append(dict(name=m['name'], x=m['x'], y=m['y'],
                               width=w/m['scale'], height=h/m['scale'], scale=m['scale']))
        return result


class Backend:
    def __init__(self, cfg, diagnostic=False):
        self.cfg = cfg
        self.diagnostic = diagnostic
        self.hypr = Hypr()
        self.monitors = self.hypr.monitors()
        self.records = []
        self.timeline = Timeline()
        self.source = None
        self.signature = None
        self.field = None
        self.mode = None
        self.serial = 0
        self.pending = 0
        self.refreshing = False
        self.revision = 0
        self.validation_cursor = 0
        self.sockbuf = b''
        self.event_socket = socket.socket(socket.AF_UNIX)
        self.event_socket.connect(str(self.hypr.directory / '.socket2.sock'))
        self.event_socket.setblocking(False)
        GLib.io_add_watch(self.event_socket.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, self.hypr_event)

    def note(self, reason):
        if self.diagnostic:
            # Reason is always a hard-coded token, never an exception or user data.
            print('typeglow: '+reason, file=sys.stderr, flush=True)

    def emit(self):
        glows = []
        for r in self.records:
            if 'rect' in r:
                b = r['rect']
                if r.get('mask'):
                    glows.append(dict(id=r['id'], x=b.x, y=b.y, w=b.w, h=b.h,
                                      born=r['born'], mask=r['mask']))
        print(json.dumps(dict(op='state', glows=glows, monitors=self.monitors,
                              **{k:self.cfg[k] for k in ['color','duration','intensity','radius']})), flush=True)

    def clear(self, reason):
        self.revision += 1
        had = bool(self.records)
        self.records.clear()
        self.timeline.clear()
        self.source = self.signature = self.field = self.mode = None
        if self.pending:
            GLib.source_remove(self.pending)
            self.pending = 0
        if had:
            self.note(reason)
            self.emit()

    def active(self):
        w = self.hypr.query('activewindow')
        if not w.get('mapped') or w.get('hidden') or not w.get('size') or not w.get('at'):
            raise ValueError('inactive')
        if self.cfg['include_classes'] and w.get('class') not in self.cfg['include_classes']:
            raise ValueError('excluded')
        return w

    def eligible(self, s, w):
        native = native_atspi_eligible(s,w.get('pid'))
        if native is not None:
            return native
        states = s.getState()
        if not all(states.contains(v) for v in [a.STATE_FOCUSED, a.STATE_EDITABLE, a.STATE_VISIBLE, a.STATE_SHOWING]):
            return False
        if s.getApplication().get_process_id() != w['pid']:
            return False
        node = s
        for _ in range(32):
            if node.getRole() == a.ROLE_PASSWORD_TEXT:
                return False
            attrs = node.get_attributes()
            if any(str(k).lower() in ('password', 'password-text') for k in attrs.values()):
                return False
            parent = node.parent
            if parent is None or parent.getRole() == a.ROLE_APPLICATION:
                return True
            node = parent
        return False

    def context(self, s, w):
        native = native_atspi_context(s,w)
        if native is not None:
            return (s.queryText(),*native)
        top = s
        for _ in range(32):
            parent = top.parent
            if parent is None or parent.getRole() == a.ROLE_APPLICATION:
                break
            top = parent
        else:
            raise ValueError('bad-parent-tree')
        c = top.queryComponent()
        # Chromium's Text WINDOW boxes can be viewport-local while Component
        # WINDOW boxes include browser chrome/sidebar. SCREEN is consistent;
        # on native Wayland its top-level origin may still be window-local.
        chromium = s.getApplication().get_toolkit_name().lower() == 'chromium'
        mode, dx, dy = coordinate_mode(Rect.read(c.getExtents(a.WINDOW_COORDS)),
                                        Rect.read(c.getExtents(a.DESKTOP_COORDS)), w,
                                        prefer_screen=chromium)
        coords = a.WINDOW_COORDS if mode == 'window' else a.DESKTOP_COORDS
        field = Rect.read(s.queryComponent().getExtents(coords))
        mapped = field.translated(dx, dy)
        window = Rect(*w['at'], *w['size'])
        if not mapped.inside(window, 4):
            raise ValueError('field-outside-window')
        return s.queryText(), coords, dx, dy, field, mapped, mode

    def glyph(self, t, off, coords, dx, dy, field):
        used, result = native_atspi_glyph(t,off,coords,dx,dy,field)
        if used:
            return result
        if not 0 <= off < t.characterCount:
            return None
        # Whitespace has an advance box but no ink. Capturing that box can
        # mistake the insertion caret or a neighbouring letter for its glyph.
        # Read only this transient character; never retain or log the text.
        char = t.getText(off, off+1)
        if not char or char.isspace():
            return None
        r = Rect.read(t.getCharacterExtents(off, coords))
        # Newlines/combining marks without a separate box never get a fake caret flash.
        if r.w == 0 or r.h == 0:
            return None
        if r.w > 512 or r.h > 512 or not r.inside(field):
            raise ValueError('bad-character-bounds')
        # Reject plausible-looking but incorrect geometry (notably Qt QPlainTextEdit).
        # Qt QLineEdit maps a point to the nearest caret position; at exactly
        # half advance, rounding/kerning may choose the following character.
        # An interior point in the first quarter is unambiguous for both Qt
        # and implementations that return the character covering that point.
        cx, cy = r.x+min(r.w-1, max(1, r.w//4)), r.y+r.h//2
        if t.getOffsetAtPoint(cx, cy, coords) != off:
            raise ValueError('failed-roundtrip')
        return r.translated(dx, dy)

    def schedule(self):
        if self.pending:
            return
        self.pending = GLib.timeout_add(self.cfg['settle_ms'], self.refresh)

    def insertion_source(self, source, window, start, insert):
        if self.eligible(source, window):
            return source, start
        # Chromium rich editors emit changes on a paragraph below the focused
        # entry. Keep that entry as the focus owner, but retain the paragraph
        # as each record's Text source: a rich entry may expose only one object
        # replacement offset for the whole paragraph, not its actual characters.
        if source.getRole() == a.ROLE_PASSWORD_TEXT:
            return None, start
        if source.getApplication().get_toolkit_name().lower() != 'chromium':
            return None, start
        states = source.getState()
        if not states.contains(a.STATE_VISIBLE) or not states.contains(a.STATE_SHOWING):
            return None, start
        node = source.parent
        for _ in range(32):
            if node is None or node.getRole() in [a.ROLE_APPLICATION, a.ROLE_PASSWORD_TEXT]:
                return None, start
            if node.getState().contains(a.STATE_FOCUSED) and self.eligible(node, window):
                return node, start
            node = node.parent
        return None, start

    def event(self, e):
        try:
            kind = e.type
            s = e.source
            if kind == 'object:state-changed:focused':
                if e.detail1 or s == self.source:
                    self.clear('focus-change')
                return
            if kind.startswith('object:text-changed:'):
                insert = kind.startswith('object:text-changed:insert')
                delete = kind.startswith('object:text-changed:delete')
                if not (insert or delete):
                    return
                w = self.active()
                start, count = e.detail1, e.detail2
                original = s
                s, start = self.insertion_source(s, w, start, insert)
                if s is None:
                    if original == self.source:
                        self.clear('ineligible-field')
                    return
                if s != self.source or window_signature(w) != self.signature:
                    self.clear('field-change')
                    self.source, self.signature = s, window_signature(w)
                if start < 0 or count <= 0:
                    return
                # Edits can move following glyphs and change shaping of the
                # nearest preceding glyphs. Other existing rectangles stay
                # cached unless a movement check shows that layout scrolled.
                self.records = apply_edit(self.records, start, count, insert, original, original != s)
                self.revision += 1
                if insert:
                    born = time.time()*1000
                    for off in range(start, start+min(count, self.cfg['max_glows'])):
                        self.serial += 1
                        self.records.append(dict(id=self.serial, offset=off, born=born,text_source=original))
                    self.records = self.records[-self.cfg['max_glows']:]
                else:
                    # Deleted letters disappear immediately; surviving ones keep their clocks.
                    self.emit()
                self.schedule()
            elif s == self.source and kind.startswith(('object:visible-data-changed', 'object:bounds-changed')):
                # Layout notifications caused by our text edit will be revalidated after settle.
                if not self.pending and not self.refreshing:
                    self.clear('layout-change')
        except Exception:
            self.clear('event-unavailable')

    def refresh(self):
        if self.refreshing:
            self.pending = GLib.timeout_add(self.cfg['settle_ms'], self.refresh)
            return False
        self.pending = 0
        self.refreshing = True
        source, signature, revision = self.source, self.signature, self.revision
        records = [dict(r) for r in self.records]
        stage = 'active'
        try:
            w = self.active()
            if window_signature(w) != signature or not source or not self.eligible(source, w):
                if revision == self.revision:
                    self.clear('window-change')
                return False
            stage = 'context'
            t, coords, dx, dy, field, mapped, mode = self.context(source, w)
            stage = 'glyph'
            kept = []
            need_masks = []
            text_interfaces = {source:t}
            def record_text(record):
                text_source = record.get('text_source',source)
                if text_source not in text_interfaces:
                    text_interfaces[text_source] = text_source.queryText()
                return text_interfaces[text_source]

            # A field may scroll while inserting at the end, moving even
            # untouched characters. Check two existing anchors before reuse.
            anchors = [r for r in records if 'rect' in r and not r.get('dirty')]
            for anchor in ([anchors[0],anchors[-1]] if len(anchors)>1 else anchors):
                if self.glyph(record_text(anchor),anchor['offset'],coords,dx,dy,field) != anchor['rect']:
                    records = [r for r in records if 'rect' not in r]
                    break
            for r in records:
                box = (self.glyph(record_text(r),r['offset'],coords,dx,dy,field)
                       if r.get('dirty') or 'rect' not in r else r['rect'])
                if box:
                    if not r.get('mask') or r.get('rect', box).w != box.w or r.get('rect', box).h != box.h:
                        need_masks.append(r)
                    r['rect'] = box
                    r.pop('dirty',None)
                    kept.append(r)
            stage = 'capture'
            if revision != self.revision:
                return False
            masks = capture_masks([r['rect'] for r in need_masks], w)
            # Capture takes one compositor frame. Do not emit if focus/geometry changed meanwhile.
            after = self.active()
            if window_signature(after) != signature or not self.eligible(source, after):
                if revision == self.revision:
                    self.clear('capture-context-changed')
                return False
            if revision != self.revision:
                return False
            for r, mask in zip(need_masks, masks):
                r['mask'] = mask
            kept = self.timeline.filter([r for r in kept if r.get('mask')],time.time()*1000,self.cfg['duration'])
            self.records = kept
            self.field, self.mode = mapped, mode
            self.note('validated-'+mode)
            self.emit()
            if not kept:
                self.clear('empty')
        except Exception as ex:
            self.note('failed-'+stage+'-'+type(ex).__name__)
            if self.diagnostic:
                import traceback
                self.note('locations-'+','.join(f.name+':'+str(f.lineno) for f in traceback.extract_tb(ex.__traceback__)))
            if revision == self.revision:
                self.clear('unreliable-coordinates')
        finally:
            self.refreshing = False
        return False

    def tick(self):
        if self.refreshing or not self.records:
            return True
        try:
            now = time.time()*1000
            alive = self.timeline.filter(self.records,now,self.cfg['duration'])
            if len(alive) != len(self.records):
                self.records = alive
                self.emit()
            if not self.records:
                self.clear('expired')
                return True
            w = self.active()
            if window_signature(w) != self.signature or not self.eligible(self.source, w):
                self.clear('window-change')
                return True
            if not self.pending:
                t, coords, dx, dy, field, mapped, mode = self.context(self.source, w)
                if mapped != self.field or mode != self.mode:
                    self.clear('field-moved')
                    return True
                # Detect scrolling even when toolkit fails to emit a scroll/bounds event.
                text_interfaces = {self.source:t}
                # Always check the ends to catch whole-field scrolling, plus
                # a rotating sample for local reflow. Avoid re-querying every
                # live character dozens of times per second while typing.
                count = len(self.records)
                indices = {0,count-1}
                for i in range(min(4,count)):
                    indices.add((self.validation_cursor+i) % count)
                self.validation_cursor = (self.validation_cursor+4) % count
                for index in sorted(indices):
                    r = self.records[index]
                    text_source = r.get('text_source',self.source)
                    if text_source not in text_interfaces:
                        text_interfaces[text_source] = text_source.queryText()
                    if self.glyph(text_interfaces[text_source], r['offset'], coords, dx, dy, field) != r.get('rect'):
                        self.clear('glyph-moved')
                        break
        except Exception:
            self.clear('geometry-unavailable')
        return True

    def hypr_event(self, fd, condition):
        if condition & (GLib.IO_HUP | GLib.IO_ERR):
            self.clear('hyprland-disconnected')
            a.Registry.stop()
            return False
        try:
            data = self.event_socket.recv(65536)
            if not data:
                self.clear('hyprland-disconnected')
                a.Registry.stop()
                return False
            self.sockbuf += data
            while b'\n' in self.sockbuf:
                line, self.sockbuf = self.sockbuf.split(b'\n', 1)
                event = line.split(b'>>', 1)[0]
                if event in [b'activewindowv2', b'workspacev2', b'focusedmon', b'closewindow',
                             b'fullscreen', b'movewindowv2', b'openlayer', b'lockgroups',
                             b'monitoraddedv2', b'monitorremoved', b'configreloaded']:
                    self.clear('compositor-change')
                if event in [b'monitoraddedv2', b'monitorremoved', b'configreloaded']:
                    self.monitors = self.hypr.monitors()
                    self.emit()
        except Exception:
            self.clear('hyprland-unavailable')
        return True

    def run(self):
        Atspi.set_timeout(120, 250)
        Atspi.init()
        events = NativeEvents(self.event,lambda: self.clear('event-unavailable'))
        if not events.handle:
            a.Registry.registerEventListener(self.event, 'object:text-changed',
                'object:state-changed:focused', 'object:visible-data-changed', 'object:bounds-changed')
        GLib.timeout_add(45, self.tick)
        self.emit()
        a.Registry.start()
        events.close()
        self.clear('stopped')
        self.event_socket.close()
        self.timeline.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--diagnostic', action='store_true', help='geometry verdicts only, no text')
    args = parser.parse_args()
    try:
        backend = Backend(config(), args.diagnostic or os.environ.get('TYPEGLOW_DIAGNOSTIC') == '1')
        signal.signal(signal.SIGTERM, lambda *_: a.Registry.stop())
        signal.signal(signal.SIGINT, lambda *_: a.Registry.stop())
        backend.run()
    except BrokenPipeError:
        return 0
    except Exception:
        print('typeglow: startup failed; check dependencies, config and Hyprland session', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
