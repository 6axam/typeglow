"""Capture a bounded active-field region through grim stdout; keep no files/text.

Only high-contrast glyph alpha masks leave this module, never the screen image.
If capture/contrast/scale is unreliable, skip the effect instead of guessing.
"""
import base64
from collections import deque
import ctypes
import json
import os
from pathlib import Path
import statistics
import subprocess
from PyQt6.QtCore import QByteArray, QBuffer, QIODevice
from PyQt6.QtGui import QImage
from core import Rect

# Optional vectorized path.  If the packages are not installed, the original
# pure-Python implementation below is used, with identical privacy behaviour.
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
try:
    import numpy as np
    from scipy import ndimage
except (ImportError, OSError):
    np = ndimage = None

try:
    _rust = ctypes.CDLL(str(Path(__file__).resolve().parent / 'rust-mask/target/release/libtypeglow_mask.so'))
    _rust.typeglow_mask.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    _rust.typeglow_mask.restype = ctypes.c_int
except (OSError, AttributeError):
    _rust = None


class _CaptureBuffer(ctypes.Structure):
    _fields_ = [('data', ctypes.c_void_p), ('len', ctypes.c_size_t)]


class _MaskRect(ctypes.Structure):
    _fields_ = [(name,ctypes.c_int32) for name in ('x','y','w','h')]


try:
    _capture = _rust.typeglow_capture
    _capture.argtypes = [ctypes.c_char_p, ctypes.c_int32, ctypes.c_int32,
                         ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(_CaptureBuffer)]
    _capture.restype = ctypes.c_int
    _rust.typeglow_capture_free.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    _rust.typeglow_capture_free.restype = None
except AttributeError:
    _capture = None

try:
    _capture_masks = _rust.typeglow_capture_masks
    _capture_masks.argtypes = [ctypes.c_char_p,ctypes.c_int32,ctypes.c_int32,
        ctypes.c_uint32,ctypes.c_uint32,ctypes.POINTER(_MaskRect),ctypes.c_size_t,
        ctypes.POINTER(_CaptureBuffer)]
    _capture_masks.restype = ctypes.c_int
except AttributeError:
    _capture_masks = None


def remove_caret(rgba, w, h):
    """Remove a full-height caret at the end of a newly inserted character.

    Require other visible ink so a narrow standalone glyph is not discarded.
    """
    if w < 4 or h < 8:
        return
    runs = []
    for x in range(w):
        run = longest = 0
        for y in range(h):
            if rgba[(y*w+x)*4+3] > 80:
                run += 1
                longest = max(longest,run)
            else:
                run = 0
        runs.append(longest)
    candidates = caret_columns(runs, h)
    if not candidates:
        return
    outside = sum(rgba[(y*w+x)*4+3] > 80 for y in range(h)
                  for x in range(w) if x not in candidates)
    if outside < max(3,h//8):
        return
    for x in candidates:
        for y in range(h):
            rgba[(y*w+x)*4+3] = 0


def caret_columns(runs, height):
    """Identify right-edge cursor strokes while preserving letter stems.

    Chromium's cursor can occupy only about 70% of the line box. Treat such
    a stroke as a cursor only when it is visibly taller than all other ink;
    ambiguous shapes keep their original mask.
    """
    edge = max(0, len(runs)-4)
    inner_max = max(runs[:edge], default=0)
    return [x for x in range(edge, len(runs))
            if runs[x] >= height*.86 or
            (runs[x] >= height*.68 and runs[x] >= inner_max+3)]


def remove_clipped_neighbours(rgba, w, h):
    """Drop small disconnected fragments clipped by a character box edge.

    Some accessibility providers place glyph boxes a few pixels away from
    the rasterized ink, so the preceding character or caret appears inside
    the next box. Keep narrow standalone glyphs (e.g. l, i) intact.
    """
    if w < 4 or h < 6 or w*h > 16384:
        return
    seen = bytearray(w*h)
    components = []
    for index in range(w*h):
        if seen[index] or rgba[index*4+3] <= 50:
            continue
        seen[index] = 1
        pending = deque([index])
        pixels = []
        left = right = index % w
        while pending:
            current = pending.popleft()
            pixels.append(current)
            x, y = current % w, current // w
            left, right = min(left,x), max(right,x)
            for ny in range(max(0,y-1),min(h,y+2)):
                for nx in range(max(0,x-1),min(w,x+2)):
                    neighbour = ny*w+nx
                    if not seen[neighbour] and rgba[neighbour*4+3] > 50:
                        seen[neighbour] = 1
                        pending.append(neighbour)
        components.append((left,right,pixels))
    # A clipped adjacent stroke can be four pixels wide even for an 18-pixel
    # character box. Only remove it if a wider main component also exists.
    edge_width = max(4,(w*3+9)//10)
    main = [len(pixels) for left,right,pixels in components
            if right-left+1 > edge_width and len(pixels) >= 6]
    if not main:
        return
    largest = max(main)
    for left,right,pixels in components:
        if (left == 0 or right == w-1) and right-left+1 <= edge_width and len(pixels) <= largest:
            for index in pixels:
                rgba[index*4+3] = 0


def capture_masks(rectangles, window):
    if not rectangles:
        return []
    x = min(r.x for r in rectangles)
    y = min(r.y for r in rectangles)
    right = max(r.x+r.w for r in rectangles)
    bottom = max(r.y+r.h for r in rectangles)
    region = Rect(x, y, right-x, bottom-y)
    if region.w*region.h > 4_000_000:
        raise ValueError('capture-too-large')
    # Raw PPM avoids compressing a screenshot that is decoded immediately anyway.
    # Capture the client surface itself: screen capture also contains our own
    # overlay, turning old glows into new rectangular artefacts. Hyprland's
    # stableId is the foreign-toplevel identifier accepted by grim -T. For a
    # toplevel capture grim -g is relative to the window, not the desktop.
    identifier = window.get('stableId')
    if not identifier or not isinstance(identifier, str):
        raise ValueError('toplevel-unavailable')
    local_x, local_y = x-window['at'][0], y-window['at'][1]
    if local_x < 0 or local_y < 0 or local_x+region.w > window['size'][0] or local_y+region.h > window['size'][1]:
        raise ValueError('capture-outside-toplevel')
    if _capture_masks is not None:
        boxes=(_MaskRect*len(rectangles))(*[_MaskRect(r.x-x,r.y-y,r.w,r.h) for r in rectangles])
        data=_CaptureBuffer()
        if not _capture_masks(identifier.encode('utf-8'),local_x,local_y,region.w,region.h,
                              boxes,len(boxes),ctypes.byref(data)):
            raise ValueError('capture-or-mask-failed')
        try:
            masks=json.loads(ctypes.string_at(data.data,data.len))
        finally:
            _rust.typeglow_capture_free(data.data,data.len)
        if len(masks) != len(rectangles):
            raise ValueError('capture-mask-count')
        return masks
    if _capture is not None:
        data = _CaptureBuffer()
        if not _capture(identifier.encode('utf-8'), local_x, local_y, region.w, region.h, ctypes.byref(data)):
            raise ValueError('capture-failed')
        try:
            frame = QImage.fromData(ctypes.string_at(data.data, data.len))
        finally:
            _rust.typeglow_capture_free(data.data, data.len)
    else:
        result = subprocess.run(['grim', '-t', 'ppm', '-s', '1', '-T', identifier,
                                 '-g', f'{local_x},{local_y} {region.w}x{region.h}', '-'],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=.45, check=True)
        frame = QImage.fromData(result.stdout)
    if frame.isNull() or frame.width() != region.w or frame.height() != region.h:
        raise ValueError('capture-scale-mismatch')
    return [glyph_mask(frame.copy(r.x-x, r.y-y, r.w, r.h)) for r in rectangles]


def glyph_mask_python(image):
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = image.width(), image.height()
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    pixels = bytes(bits)
    stride = image.bytesPerLine()
    def luminance(x, y):
        i = y*stride+x*4
        return (pixels[i]*54+pixels[i+1]*183+pixels[i+2]*19)/256
    border = [luminance(x, y) for y in (0, h-1) for x in range(w)]
    border += [luminance(x, y) for x in (0, w-1) for y in range(h)]
    background = statistics.median(border)
    dark_background = background < 128
    contrast = max(64, 255-background if dark_background else background)
    alphas = [round(max(0, min(1, (((light-background) if dark_background else (background-light))
                                /contrast-.16)/.72))*255) for light in range(256)]
    rgba = bytearray(b'\xff'*(w*h*4))
    for y in range(h):
        for x in range(w):
            alpha = alphas[int(luminance(x, y))]
            if dark_background:
                p = y*stride+x*4
                red, green, blue = pixels[p],pixels[p+1],pixels[p+2]
                low, high = min(red,green,blue),max(red,green,blue)
                # Capture may also see the compositor's previous warm halo or
                # a coloured input focus border. Neither is a white glyph.
                # Reject both before constructing alpha, preventing feedback
                # from expanding neighbouring letters into a filled rectangle.
                if low < 100 or high-low > max(28,high*.24):
                    alpha = 0
            rgba[(y*w+x)*4+3] = alpha
    remove_caret(rgba, w, h)
    remove_clipped_neighbours(rgba, w, h)
    count = sum(rgba[i] > 80 for i in range(3, len(rgba), 4))
    # Flat rectangles, whitespace or nearly uniform selection are not letter masks.
    if not 0.015 <= count/(w*h) <= .68:
        return None
    storage = bytes(rgba)
    mask = QImage(storage, w, h, w*4, QImage.Format.Format_RGBA8888)
    output = QByteArray()
    buf = QBuffer(output)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not mask.save(buf, 'PNG'):
        raise ValueError('mask-encoding-failed')
    return 'data:image/png;base64,'+base64.b64encode(bytes(output)).decode('ascii')


def glyph_mask_fast(image):
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = image.width(), image.height()
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    pixels = np.frombuffer(bits, dtype=np.uint8).reshape(h,image.bytesPerLine())[:, :w*4].reshape(h,w,4)
    rgb = pixels[:,:,:3].astype(np.uint32)
    luminance = (rgb[:,:,0]*54 + rgb[:,:,1]*183 + rgb[:,:,2]*19).astype(np.float64)/256
    border = np.concatenate((luminance[0,:],luminance[-1,:],luminance[:,0],luminance[:,-1]))
    background = float(np.median(border))
    dark = background < 128
    contrast = max(64,255-background if dark else background)
    table = np.array([round(max(0,min(1,(((v-background) if dark else (background-v))
                                          /contrast-.16)/.72))*255) for v in range(256)],dtype=np.uint8)
    alpha = table[luminance.astype(np.uint8)]
    if dark:
        low,high = rgb.min(axis=2),rgb.max(axis=2)
        alpha[(low < 100) | ((high-low) > np.maximum(28,high*.24))] = 0

    # Match remove_caret: clear only full-height columns near the right edge,
    # and only if other ink remains to represent the character.
    if w >= 4 and h >= 8:
        runs = []
        for x in range(w):
            padded = np.pad(alpha[:,x] > 80,(1,1))
            changes = np.diff(padded.astype(np.int8))
            starts,ends = np.flatnonzero(changes == 1),np.flatnonzero(changes == -1)
            runs.append(int(np.max(ends-starts)) if starts.size else 0)
        candidates = caret_columns(runs,h)
        if candidates:
            outside = int(np.count_nonzero(alpha > 80))-int(np.count_nonzero(alpha[:,candidates] > 80))
            if outside >= max(3,h//8):
                alpha[:,candidates] = 0

    if w >= 4 and h >= 6 and w*h <= 16384:
        labels,count = ndimage.label(alpha > 50, structure=np.ones((3,3),dtype=np.uint8))
        if count:
            sizes = np.bincount(labels.ravel())
            slices = ndimage.find_objects(labels)
            edge_width = max(4,(w*3+9)//10)
            main = [int(sizes[i]) for i,part in enumerate(slices,1)
                    if part is not None and part[1].stop-part[1].start > edge_width and sizes[i] >= 6]
            if main:
                largest = max(main)
                for i,part in enumerate(slices,1):
                    if (part is not None and (part[1].start == 0 or part[1].stop == w)
                            and part[1].stop-part[1].start <= edge_width and sizes[i] <= largest):
                        alpha[labels == i] = 0
    count = int(np.count_nonzero(alpha > 80))
    if not 0.015 <= count/(w*h) <= .68:
        return None
    rgba = np.full((h,w,4),255,dtype=np.uint8)
    rgba[:,:,3] = alpha
    storage = rgba.tobytes()
    mask = QImage(storage,w,h,w*4,QImage.Format.Format_RGBA8888)
    output = QByteArray()
    buf = QBuffer(output)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not mask.save(buf,'PNG'):
        raise ValueError('mask-encoding-failed')
    return 'data:image/png;base64,'+base64.b64encode(bytes(output)).decode('ascii')


def glyph_mask_rust(image):
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = image.width(), image.height()
    if not w or not h or w > 512 or h > 512:
        return None
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    source = bytes(bits)
    output = ctypes.create_string_buffer(w*h*4)
    if not _rust.typeglow_mask(source, output, w, h):
        return None
    storage = output.raw
    mask = QImage(storage, w, h, w*4, QImage.Format.Format_RGBA8888)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not mask.save(buf, 'PNG'):
        raise ValueError('mask-encoding-failed')
    return 'data:image/png;base64,'+base64.b64encode(bytes(data)).decode('ascii')


def glyph_mask(image):
    if _rust is not None:
        return glyph_mask_rust(image)
    return glyph_mask_fast(image) if np is not None and ndimage is not None else glyph_mask_python(image)
