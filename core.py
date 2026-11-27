"""Geometry and short-lived character records; no dependency on the desktop."""
from dataclasses import dataclass
import ctypes
from pathlib import Path


class _NativeRect(ctypes.Structure):
    _fields_ = [(field, ctypes.c_int32) for field in ('x', 'y', 'w', 'h')]


class _FieldContext(ctypes.Structure):
    _fields_ = [('mode',ctypes.c_int32),('coords',ctypes.c_int32),('dx',ctypes.c_int32),
                ('dy',ctypes.c_int32),('field',_NativeRect),('mapped',_NativeRect)]


class _NativeEdit(ctypes.Structure):
    _fields_ = [('offset',ctypes.c_int64), ('same_source',ctypes.c_uint8),
                ('dirty',ctypes.c_uint8), ('removed',ctypes.c_uint8)]


class _NativeBuffer(ctypes.Structure):
    _fields_ = [('data',ctypes.c_void_p), ('len',ctypes.c_size_t)]


class _TimelineEntry(ctypes.Structure):
    _fields_ = [('id',ctypes.c_uint64), ('born',ctypes.c_double)]


try:
    _native = ctypes.CDLL(str(Path(__file__).resolve().parent / 'rust-mask/target/release/libtypeglow_mask.so'))
    _native.typeglow_coordinate_mode.argtypes = [_NativeRect, _NativeRect, _NativeRect, ctypes.c_bool, ctypes.c_bool]
    _native.typeglow_coordinate_mode.restype = ctypes.c_int
    _native.typeglow_edit_offset.argtypes = [ctypes.c_int64, ctypes.c_int64, ctypes.c_int64, ctypes.c_bool]
    _native.typeglow_edit_offset.restype = ctypes.c_int64
except (OSError, AttributeError):
    _native = None

try:
    _apply_edit = _native.typeglow_apply_edit
    _apply_edit.argtypes = [ctypes.POINTER(_NativeEdit),ctypes.c_size_t,ctypes.c_int64,
                            ctypes.c_int64,ctypes.c_bool,ctypes.c_bool]
    _apply_edit.restype = ctypes.c_int
except AttributeError:
    _apply_edit = None

try:
    _hypr_query = _native.typeglow_hypr_query
    _hypr_query.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(_NativeBuffer)]
    _hypr_query.restype = ctypes.c_int
    _native.typeglow_capture_free.argtypes = [ctypes.c_void_p,ctypes.c_size_t]
    _native.typeglow_capture_free.restype = None
except AttributeError:
    _hypr_query = None

try:
    _atspi_eligible = _native.typeglow_atspi_eligible
    _atspi_eligible.argtypes = [ctypes.c_void_p,ctypes.c_uint32]
    _atspi_eligible.restype = ctypes.c_int
    _capsule_pointer = ctypes.pythonapi.PyCapsule_GetPointer
    _capsule_pointer.argtypes = [ctypes.py_object,ctypes.c_char_p]
    _capsule_pointer.restype = ctypes.c_void_p
except AttributeError:
    _atspi_eligible = None

try:
    _atspi_glyph = _native.typeglow_atspi_glyph
    _atspi_glyph.argtypes = [ctypes.c_void_p,ctypes.c_int32,ctypes.c_int32,ctypes.c_int32,
                             ctypes.c_int32,_NativeRect,ctypes.POINTER(_NativeRect)]
    _atspi_glyph.restype = ctypes.c_int
except AttributeError:
    _atspi_glyph = None

try:
    _atspi_context = _native.typeglow_atspi_context
    _atspi_context.argtypes = [ctypes.c_void_p,_NativeRect,ctypes.c_bool,ctypes.POINTER(_FieldContext)]
    _atspi_context.restype = ctypes.c_int
except AttributeError:
    _atspi_context = None


def native_atspi_context(source, window):
    if _atspi_context is None:
        return None
    values=(*window['at'],*window['size'])
    if not all(isinstance(v,int) and -(2**31) <= v < 2**31 for v in values):
        raise ValueError('invalid-window-geometry')
    pointer=_capsule_pointer(source.__gpointer__,None)
    result=_FieldContext()
    if not _atspi_context(pointer,_NativeRect(*values),bool(window.get('xwayland',False)),ctypes.byref(result)):
        raise ValueError('unsafe-atspi-context')
    field=Rect(result.field.x,result.field.y,result.field.w,result.field.h)
    mapped=Rect(result.mapped.x,result.mapped.y,result.mapped.w,result.mapped.h)
    return result.coords,result.dx,result.dy,field,mapped,{1:'window',2:'screen',3:'screen-local'}[result.mode]

try:
    _timeline_new = _native.typeglow_timeline_new
    _timeline_new.argtypes = []
    _timeline_new.restype = ctypes.c_void_p
    _native.typeglow_timeline_clear.argtypes = [ctypes.c_void_p]
    _native.typeglow_timeline_clear.restype = None
    _native.typeglow_timeline_free.argtypes = [ctypes.c_void_p]
    _native.typeglow_timeline_free.restype = None
    _timeline_filter = _native.typeglow_timeline_filter
    _timeline_filter.argtypes = [ctypes.c_void_p,ctypes.POINTER(_TimelineEntry),ctypes.c_size_t,
                                 ctypes.c_double,ctypes.c_double,ctypes.POINTER(ctypes.c_uint8)]
    _timeline_filter.restype = ctypes.c_int
except AttributeError:
    _timeline_new = _timeline_filter = None

_EVENT_CALLBACK = ctypes.CFUNCTYPE(None,ctypes.c_char_p,ctypes.c_void_p,ctypes.c_int32,ctypes.c_int32,ctypes.c_void_p)
try:
    _events_start = _native.typeglow_events_start
    _events_start.argtypes = [_EVENT_CALLBACK,ctypes.c_void_p]
    _events_start.restype = ctypes.c_void_p
    _native.typeglow_events_stop.argtypes = [ctypes.c_void_p]
    _native.typeglow_events_stop.restype = None
except AttributeError:
    _events_start = None


class NativeEvents:
    """Rust receives AT-SPI events; Python currently owns the application state."""
    def __init__(self, consumer, on_error):
        self.handle = None
        self.callback = None
        if _events_start is None:
            return
        from gi import _gi
        from types import SimpleNamespace
        def forward(kind, source, detail1, detail2, _):
            try:
                obj = _gi.pygobject_new_full(source,False)
                consumer(SimpleNamespace(type=kind.decode('utf-8'),source=obj,detail1=detail1,detail2=detail2))
            except Exception:
                # Never expose event data in diagnostics.
                on_error()
        self.callback = _EVENT_CALLBACK(forward)
        self.handle = _events_start(self.callback,None)

    def close(self):
        if self.handle:
            _native.typeglow_events_stop(self.handle)
            self.handle = None
        self.callback = None


class Timeline:
    """Track animation births in Rust; only IDs and timestamps cross the FFI."""
    def __init__(self):
        self.handle = _timeline_new() if _timeline_new else None

    def clear(self):
        if self.handle:
            _native.typeglow_timeline_clear(self.handle)

    def close(self):
        if self.handle:
            _native.typeglow_timeline_free(self.handle)
            self.handle = None

    def filter(self, records, now, duration):
        if self.handle and len(records) <= 256:
            entries=(_TimelineEntry*len(records))(*[_TimelineEntry(r['id'],r['born']) for r in records])
            alive=(ctypes.c_uint8*len(records))()
            if _timeline_filter(self.handle,entries,len(records),now,duration,alive):
                return [record for record,keep in zip(records,alive) if keep]
        return [record for record in records if now-record['born'] < duration]


def native_atspi_eligible(source, pid):
    if _atspi_eligible is None:
        return None
    if not isinstance(pid,int) or not 0 < pid < 2**32:
        return False
    try:
        pointer = _capsule_pointer(source.__gpointer__,None)
    except (AttributeError,ValueError,TypeError):
        return False
    return bool(_atspi_eligible(pointer,pid))


def native_atspi_glyph(text, offset, coords, dx, dy, field):
    if _atspi_glyph is None:
        return False,None
    values=(offset,int(coords),dx,dy,field.x,field.y,field.w,field.h)
    if not all(isinstance(v,int) and -(2**31) <= v < 2**31 for v in values):
        raise ValueError('invalid-native-geometry')
    try:
        pointer=_capsule_pointer(text.obj.__gpointer__,None)
    except (AttributeError,ValueError,TypeError) as error:
        raise ValueError('invalid-native-text') from error
    result=_NativeRect()
    status=_atspi_glyph(pointer,offset,int(coords),dx,dy,_NativeRect(*values[4:]),ctypes.byref(result))
    if status < 0:
        raise ValueError('invalid-native-glyph')
    return True,Rect(result.x,result.y,result.w,result.h) if status else None


def native_hypr_query(path, query):
    """Return an IPC response in memory, or None when Rust is unavailable."""
    if _hypr_query is None:
        return None
    output = _NativeBuffer()
    if not _hypr_query(str(path).encode(),query.encode(),ctypes.byref(output)):
        raise OSError('hypr-ipc-unavailable')
    try:
        return ctypes.string_at(output.data,output.len)
    finally:
        _native.typeglow_capture_free(output.data,output.len)


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @classmethod
    def read(cls, r):
        return cls(r.x, r.y, r.width, r.height) if hasattr(r, 'x') else cls(*r)

    def inside(self, other, tolerance=2):
        return (self.w > 0 and self.h > 0 and self.x >= other.x-tolerance
                and self.y >= other.y-tolerance and self.x+self.w <= other.x+other.w+tolerance
                and self.y+self.h <= other.y+other.h+tolerance)

    def translated(self, x, y):
        return Rect(self.x+x, self.y+y, self.w, self.h)


def window_signature(window):
    return (window.get('address'), window.get('pid'), tuple(window.get('at', [])),
            tuple(window.get('size', [])), window.get('monitor'),
            window.get('workspace', {}).get('id'), window.get('fullscreen'), window.get('xwayland'))


def coordinate_mode(top_window, top_screen, window, prefer_screen=False):
    """Only accept independently matched top-level geometry in logical units.

    Never guess a scale from one character or multiply by monitor.scale: Hyprland
    and layer-shell use logical coordinates. Unmatched/physical geometry is skipped.
    """
    x, y = window['at']
    w, h = window['size']
    values = (top_window.x,top_window.y,top_window.w,top_window.h,
              top_screen.x,top_screen.y,top_screen.w,top_screen.h,x,y,w,h)
    if _native is not None and all(isinstance(v,int) and -(2**31) <= v < 2**31 for v in values):
        mode = _native.typeglow_coordinate_mode(_NativeRect(*values[:4]), _NativeRect(*values[4:8]),
                    _NativeRect(x,y,w,h), prefer_screen, bool(window.get('xwayland',False)))
        if mode == 1:
            return 'window',x,y
        if mode == 2:
            return 'screen',0,0
        if mode == 3:
            return 'screen-local',x,y
        raise ValueError('unmatched-top-level')
    size_ok = lambda r: abs(r.w-w) <= 3 and abs(r.h-h) <= 3
    def screen_mode():
        if size_ok(top_screen) and abs(top_screen.x-x) <= 2 and abs(top_screen.y-y) <= 2:
            return 'screen', 0, 0
        if (not window.get('xwayland', False) and size_ok(top_screen)
                and abs(top_screen.x) <= 1 and abs(top_screen.y) <= 1):
            return 'screen-local', x, y
        raise ValueError('unmatched-top-level')
    if prefer_screen:
        return screen_mode()
    if size_ok(top_window) and abs(top_window.x) <= 1 and abs(top_window.y) <= 1:
        return 'window', x, y
    return screen_mode()


def edit_offsets(records, start, count, insert, text_source=None):
    """Keep identities and birth times when editing before a still-glowing glyph."""
    kept = []
    for record in records:
        if text_source is not None and record.get('text_source') != text_source:
            kept.append(record)
            continue
        off = record['offset']
        if (_native is not None and all(isinstance(v,int) and 0 <= v < 2**62 for v in (off,start,count))):
            updated = _native.typeglow_edit_offset(off,start,count,insert)
            if updated == -1:
                continue
            if updated >= 0:
                if updated != off:
                    record['offset'] = updated
                kept.append(record)
                continue
        if not insert and start <= off < start+count:
            continue
        if off >= start:
            record['offset'] += count if insert else -count
        kept.append(record)
    return kept


def apply_edit(records, start, count, insert, text_source, rich):
    """Update animation records for one edit without passing text to Rust."""
    if (_apply_edit is not None and len(records) <= 256 and
            all(isinstance(v,int) and 0 <= v < 2**62 for v in (start,count)) and
            all(isinstance(r.get('offset'),int) and 0 <= r['offset'] < 2**62 for r in records)):
        native = (_NativeEdit*len(records))(*[
            _NativeEdit(r['offset'], r.get('text_source') == text_source, bool(r.get('dirty')), 0)
            for r in records])
        if _apply_edit(native,len(records),start,count,insert,rich):
            kept = []
            for record, result in zip(records,native):
                if result.removed:
                    continue
                if result.dirty:
                    record['dirty'] = True
                if result.offset != record['offset']:
                    record['offset'] = result.offset
                kept.append(record)
            return kept
    for record in records:
        if record.get('text_source') == text_source:
            if record['offset'] >= max(0,start-2):
                record['dirty'] = True
        elif rich:
            record['dirty'] = True
    return edit_offsets(records,start,count,insert,text_source=text_source)
