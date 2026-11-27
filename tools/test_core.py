#!/usr/bin/python
"""Desktop-independent checks for conservative mapping and edit identities."""
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core
from core import Rect, coordinate_mode, edit_offsets
from bloom import glyph_mask, glyph_mask_fast, glyph_mask_python, glyph_mask_rust, capture_masks, np, ndimage, _rust, _capture, _capture_masks, _CaptureBuffer
from PyQt6.QtGui import QImage, QColor

class GeometryChecks(unittest.TestCase):
    @unittest.skipIf(core._timeline_new is None,'Rust timeline unavailable')
    def test_native_timeline_expiration_and_clear(self):
        timeline=core.Timeline()
        self.assertTrue(timeline.handle)
        a=dict(id=1,born=1000.0)
        b=dict(id=2,born=1200.0)
        try:
            self.assertEqual(timeline.filter([a,b],1500,700),[a,b])
            self.assertEqual(timeline.filter([a,b],1750,700),[b])
            self.assertEqual(timeline.filter([b],1900,700),[])
            timeline.clear()
            self.assertEqual(timeline.filter([dict(id=1,born=2000.0)],2100,700),[dict(id=1,born=2000.0)])
        finally:
            timeline.close()

    @unittest.skipIf(_capture_masks is None,'Rust mask capture unavailable')
    def test_native_capture_masks_matches_reference(self):
        import base64, os, tempfile
        width,height=36,36
        rgb=bytearray([24,24,24]*(width*height))
        for y in range(12,28):
            for x in range(4,13):
                if x in (4,12) or y in (12,19,27):
                    at=(y*width+x)*3
                    rgb[at:at+3]=b'\xf2\xf2\xf2'
        ppm=b'P6\n36 36\n255\n'+bytes(rgb)
        with tempfile.TemporaryDirectory() as tmp:
            executable=Path(tmp)/'grim'
            executable.write_text('#!/usr/bin/python3\nimport sys\nsys.stdout.buffer.write('+repr(ppm)+')\n')
            executable.chmod(0o755)
            old=os.environ.get('PATH','')
            os.environ['PATH']=tmp+os.pathsep+old
            try:
                boxes=[Rect(0,0,18,36),Rect(18,0,18,36)]
                result=capture_masks(boxes,dict(stableId='test',at=[0,0],size=[width,height]))
            finally:
                os.environ['PATH']=old
        image=QImage.fromData(ppm).copy(0,0,18,36)
        reference=glyph_mask_python(image)
        self.assertIsNotNone(result[0])
        self.assertIsNone(result[1])
        a=QImage.fromData(base64.b64decode(reference.split(',',1)[1]))
        b=QImage.fromData(base64.b64decode(result[0].split(',',1)[1]))
        self.assertEqual([a.pixelColor(x,y).alpha() for y in range(36) for x in range(18)],
                         [b.pixelColor(x,y).alpha() for y in range(36) for x in range(18)])

    @unittest.skipIf(core._hypr_query is None,'Rust Hyprland IPC unavailable')
    def test_native_hypr_ipc(self):
        import socket, tempfile, threading
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'socket')
            server=socket.socket(socket.AF_UNIX)
            server.bind(path)
            server.listen(1)
            received=[]
            def respond():
                with server.accept()[0] as client:
                    received.append(client.recv(128))
                    client.sendall(b'{"mapped":true}')
            thread=threading.Thread(target=respond)
            thread.start()
            try:
                self.assertEqual(core.native_hypr_query(path,'activewindow'),b'{"mapped":true}')
                thread.join(timeout=2)
                self.assertEqual(received,[b'j/activewindow'])
                with self.assertRaises(OSError):
                    core.native_hypr_query(path,'unapproved-query')
            finally:
                server.close()

    @unittest.skipIf(core._apply_edit is None,'Rust edit handler unavailable')
    def test_native_edit_handler_matches_fallback(self):
        import copy
        handler=core._apply_edit
        try:
            for insert in (True,False):
                for rich in (True,False):
                    for start in range(4):
                        for count in range(1,4):
                            records=[dict(id=i,offset=i,text_source=('a' if i%2 else 'b'),
                                          **({'dirty':True} if i==1 else {})) for i in range(8)]
                            core._apply_edit=handler
                            actual=core.apply_edit(copy.deepcopy(records),start,count,insert,'a',rich)
                            core._apply_edit=None
                            expected=core.apply_edit(copy.deepcopy(records),start,count,insert,'a',rich)
                            self.assertEqual(actual,expected)
        finally:
            core._apply_edit=handler

    @unittest.skipIf(_capture is None,'Rust capture unavailable')
    def test_native_capture_reads_stdout_and_times_out(self):
        import ctypes, os, tempfile, time
        with tempfile.TemporaryDirectory() as tmp:
            executable=Path(tmp)/'grim'
            old=os.environ.get('PATH','')
            os.environ['PATH']=tmp+os.pathsep+old
            try:
                executable.write_text('#!/bin/sh\nprintf "P6\\n1 1\\n255\\n\\377\\377\\377"\n')
                executable.chmod(0o755)
                result=_CaptureBuffer()
                self.assertEqual(_capture(b'test',0,0,1,1,ctypes.byref(result)),1)
                try:
                    self.assertTrue(ctypes.string_at(result.data,result.len).startswith(b'P6\n1 1\n255\n'))
                finally:
                    _rust.typeglow_capture_free(result.data,result.len)
                executable.write_text('#!/bin/sh\nexec sleep 3\n')
                before=time.monotonic()
                self.assertEqual(_capture(b'test',0,0,1,1,ctypes.byref(result)),0)
                self.assertLess(time.monotonic()-before,2)
                self.assertFalse(result.data)
            finally:
                os.environ['PATH']=old

    @unittest.skipIf(core._native is None,'Rust library unavailable')
    def test_native_geometry_and_edits_match_python(self):
        native = core._native
        windows = [dict(at=[-800,30],size=[800,600]), dict(at=[0,0],size=[800,600],xwayland=True)]
        boxes = [Rect(0,0,800,600), Rect(-800,30,800,600), Rect(0,0,1600,1200)]
        def evaluate(enabled):
            core._native = native if enabled else None
            result=[]
            for window in windows:
                for first in boxes:
                    for second in boxes:
                        for prefer in (True,False):
                            try:
                                result.append(core.coordinate_mode(first,second,window,prefer))
                            except ValueError:
                                result.append(None)
            for insert in (True,False):
                for start in range(4):
                    for count in range(1,4):
                        records=[dict(id=i,offset=i) for i in range(8)]
                        result.append(core.edit_offsets(records,start,count,insert))
            return result
        try:
            self.assertEqual(evaluate(True), evaluate(False))
        finally:
            core._native = native

    def test_qt_pseudo_screen_origin(self):
        top=Rect(0,0,800,600)
        self.assertEqual(coordinate_mode(top,top,dict(at=[-800,30],size=[800,600])),('window',-800,30))

    def test_reject_unmatched_scale(self):
        with self.assertRaises(ValueError):
            coordinate_mode(Rect(0,0,1600,1200),Rect(0,0,1600,1200),dict(at=[0,0],size=[800,600]))

    def test_chromium_screen_local(self):
        top=Rect(0,0,800,600)
        self.assertEqual(coordinate_mode(top,top,dict(at=[900,30],size=[800,600]),prefer_screen=True),
                         ('screen-local',900,30))

    def test_edit_keeps_birth_and_identity(self):
        records=[dict(id=1,offset=3,born=123),dict(id=2,offset=5,born=456)]
        shifted=edit_offsets(records,2,2,True)
        self.assertEqual([r['offset'] for r in shifted],[5,7])
        kept=edit_offsets(shifted,5,1,False)
        self.assertEqual(kept,[dict(id=2,offset=6,born=456)])

    def test_mask_rejects_flat_field(self):
        image=QImage(24,36,QImage.Format.Format_RGBA8888)
        image.fill(QColor('#222222'))
        self.assertIsNone(glyph_mask(image))
        for y in range(8,28):
            for x in range(10,14):
                image.setPixelColor(x,y,QColor('white'))
        self.assertTrue(glyph_mask(image).startswith('data:image/png;base64,'))

    def test_short_chromium_caret_removed_but_narrow_letter_kept(self):
        import base64
        image=QImage(18,36,QImage.Format.Format_RGBA8888)
        image.fill(QColor('#181818'))
        for y in range(14,29):
            for x in range(4,12):
                if x in (4,11) or y in (14,21,28):
                    image.setPixelColor(x,y,QColor('#f2f2f2'))
        for y in range(5,31):
            for x in (16,17):
                image.setPixelColor(x,y,QColor('#f2f2f2'))
        variants = [glyph_mask_python] + ([glyph_mask_fast] if np is not None and ndimage is not None else []) + ([glyph_mask_rust] if _rust else [])
        for fn in variants:
            encoded=fn(image)
            self.assertIsNotNone(encoded)
            mask=QImage.fromData(base64.b64decode(encoded.split(',',1)[1]))
            self.assertTrue(any(mask.pixelColor(4,y).alpha()>80 for y in range(36)))
            self.assertFalse(any(mask.pixelColor(x,y).alpha()>80 for x in (16,17) for y in range(36)))

    @unittest.skipIf(np is None or ndimage is None,'optional vectorized dependencies unavailable')
    def test_fast_mask_matches_reference_with_caret_and_neighbour(self):
        import base64
        image=QImage(18,36,QImage.Format.Format_RGBA8888)
        image.fill(QColor('#202020'))
        for y in range(12,28):
            for x in range(5,14):
                if x in (5,13) or y in (12,19,27):
                    image.setPixelColor(x,y,QColor('#eeeeee'))
        for y in range(5,35):
            image.setPixelColor(17,y,QColor('#eeeeee'))
        for y in range(18,30):
            image.setPixelColor(0,y,QColor('#eeeeee'))
        reference=glyph_mask_python(image)
        fast=glyph_mask_fast(image)
        self.assertIsNotNone(reference)
        self.assertIsNotNone(fast)
        one=QImage.fromData(base64.b64decode(reference.split(',',1)[1]))
        two=QImage.fromData(base64.b64decode(fast.split(',',1)[1]))
        self.assertEqual([one.pixelColor(x,y).alpha() for y in range(36) for x in range(18)],
                         [two.pixelColor(x,y).alpha() for y in range(36) for x in range(18)])
        if _rust:
            encoded = glyph_mask_rust(image)
            self.assertIsNotNone(encoded)
            rust = QImage.fromData(base64.b64decode(encoded.split(',',1)[1]))
            self.assertEqual([one.pixelColor(x,y).alpha() for y in range(36) for x in range(18)],
                             [rust.pixelColor(x,y).alpha() for y in range(36) for x in range(18)])

if __name__=='__main__':
    unittest.main()
