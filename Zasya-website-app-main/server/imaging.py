"""Photo processing: size checks, resizing, metadata stripping and face blurring.

probe_dimensions() and strip_metadata() are pure Python and always available.
Everything else needs OpenCV + NumPy (installed by setup.ps1), which are imported
lazily; without them available() is False and the server stores photos exactly
as uploaded.

Pipeline used by server.py:
    full = decode(raw, size)           # applies the EXIF orientation
    img  = shrink(full)                # long edge <= 1600 px, never upscaled
    boxes = detect_faces(img, full)    # YuNet, at several scales
    jpeg = encode_jpeg(img)            # fresh JPEG: no EXIF, GPS or other metadata
    img  = blur_regions(img, boxes)
    thumb = make_thumbnail(stored)     # small JPEG for lists, from the stored (blurred) photo
"""

import ctypes
import ctypes.util
import hashlib
import os
import struct
import threading

ROOT = os.path.dirname(os.path.abspath(__file__))
FACE_MODEL = os.path.join(ROOT, "models", "face_detection_yunet_2023mar.onnx")
FACE_MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"  # also in setup.ps1

MAX_PIXELS = 40_000_000     # decompression-bomb guard, checked before decoding
MAX_SIDE = 12000
MAX_EDGE = 1600             # stored photos are resized to this long edge
JPEG_QUALITY = 85
THUMB_EDGE = 360            # thumbnails for lists: this long edge...
THUMB_QUALITY = 72          # ...and JPEG quality
FACE_SCORE = 0.6            # YuNet confidence threshold
CLOSE_FACE_SCORE = 0.85     # stricter, for refusing a photo because of a close-up face
FACE_MARGIN = 0.3           # blur this much extra around each face, per side
# YuNet only finds faces of roughly 10-300 px at its input size, so it runs on several copies:
FACE_PASSES = (640, 320)    # smaller copies (long edge), for faces that fill much of the frame
DETAIL_EDGE = 3100          # the full-resolution photo (up to this long edge), for small faces. It is
TILE_OVERLAP = 64           # searched in tiles of the stored size (2 x 2 for 4:3): YuNet's memory grows
                            # with its input size, ~160 MB at 1600 px but ~640 MB at 3200 px
DETAIL_MIN_RATIO = 1.5      # ...when the upload is at least this much bigger than the stored photo. The
                            # app sends 2400 px (mobile/src/photo.js, UPLOAD_MAX_EDGE = 1.5 x MAX_EDGE),
                            # so its photos get this pass: a face 8 px tall in the stored photo is 12 px
                            # there, above YuNet's ~10 px floor

_cv2 = _np = None
_import_error = None
_imported = False
_detector = None
_detector_error = None
_init_lock = threading.Lock()
_detect_lock = threading.Lock()  # one shared YuNet instance; it is not thread-safe


def _libs():
    """Import OpenCV/NumPy once. Returns True when they are usable."""
    global _cv2, _np, _import_error, _imported
    if not _imported:
        with _init_lock:
            if not _imported:
                os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")  # silence DNN backend notices
                try:
                    import cv2
                    import numpy
                    _cv2, _np = cv2, numpy
                    # One thread per photo: OpenCV would otherwise start a worker for every CPU
                    # of the host (dozens on a cloud machine), each keeping memory of its own.
                    # The server already works on up to PHOTO_SLOTS photos side by side.
                    cv2.setNumThreads(1)
                    try:
                        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
                    except AttributeError:  # older builds: the environment variable above does it
                        pass
                except ImportError as e:
                    _import_error = str(e)
                _imported = True
    return _cv2 is not None


_libc = None
_libc_checked = False


def trim_memory():
    """Give memory freed after a photo back to the system. Python and OpenCV free a decoded
    photo, but glibc (Linux) keeps the pages for later, so the server's memory would stay at its
    busiest level. malloc_trim() returns them. Does nothing where it isn't glibc (Windows, macOS)."""
    global _libc, _libc_checked
    if not _libc_checked:
        _libc_checked = True
        try:
            name = ctypes.util.find_library("c")
            lib = ctypes.CDLL(name) if name else None
            if lib is not None and hasattr(lib, "malloc_trim"):
                lib.malloc_trim.argtypes = [ctypes.c_size_t]
                lib.malloc_trim.restype = ctypes.c_int
                _libc = lib
        except OSError:
            _libc = None
    if _libc is not None:
        _libc.malloc_trim(0)


def available():
    """True when photos can be decoded, resized and re-encoded."""
    return _libs()


def status():
    """Human-readable state for the startup log: (imaging_on, face_detector_on, reason)."""
    if not available():
        return False, False, f"OpenCV is not installed ({_import_error}); run server\\setup.ps1"
    if _get_detector() is None:
        return True, False, _detector_error
    return True, True, "YuNet face detector"


# ---------------------------------------------------------------- header probing

JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _jpeg_size(raw):
    i, n = 2, len(raw)
    while i + 4 <= n:
        if raw[i] != 0xFF:
            return None
        while i < n and raw[i] == 0xFF:  # fill bytes
            i += 1
        if i >= n:
            return None
        marker = raw[i]
        i += 1
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # no length field
            continue
        if marker in (0xD9, 0xDA):  # end of image / start of scan before any frame header
            return None
        if i + 2 > n:
            return None
        length = struct.unpack(">H", raw[i:i + 2])[0]
        if length < 2:
            return None
        if marker in JPEG_SOF:
            if i + 7 > n:
                return None
            h, w = struct.unpack(">HH", raw[i + 3:i + 7])
            return (w, h) if w and h else None
        i += length  # skip this segment (APPn, DQT, DHT, ... incl. EXIF thumbnails)
    return None


def _png_size(raw):
    if len(raw) < 24 or raw[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", raw[16:24])
    return (w, h) if w and h else None


def _webp_size(raw):
    if len(raw) < 30:
        return None
    kind = raw[12:16]
    if kind == b"VP8X":  # extended format: 24-bit canvas size minus one
        return 1 + int.from_bytes(raw[24:27], "little"), 1 + int.from_bytes(raw[27:30], "little")
    if kind == b"VP8 ":  # lossy: key frame header, start code 9d 01 2a
        if raw[23:26] != b"\x9d\x01\x2a":
            return None
        w, h = struct.unpack("<HH", raw[26:30])
        return (w & 0x3FFF, h & 0x3FFF) if w & 0x3FFF and h & 0x3FFF else None
    if kind == b"VP8L":  # lossless: signature 0x2f, then 14-bit width-1 and height-1
        if raw[20] != 0x2F:
            return None
        bits = int.from_bytes(raw[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


def probe_dimensions(raw):
    """(width, height) read from the file header without decoding, or None."""
    if raw[:3] == b"\xff\xd8\xff":
        return _jpeg_size(raw)
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return _png_size(raw)
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return _webp_size(raw)
    return None


def too_large(width, height):
    return width * height > MAX_PIXELS or width > MAX_SIDE or height > MAX_SIDE


# ---------------------------------------------------------------- metadata stripping (pure Python)

JPEG_KEEP_APP = {0xE0, 0xEE}  # JFIF and Adobe (colour transform); other APPn segments and COM carry metadata
PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT",
            b"bKGD", b"pHYs"}  # what is needed to draw the image; text, eXIf and time chunks are dropped


def _exif_orientation(segment):
    """The Orientation tag (1-8) of a JPEG APP1 Exif segment (marker included), or None (also for
    a segment that is not Exif or is damaged: the photo then just loses its orientation)."""
    body = segment[4:]
    if body[:6] != b"Exif\x00\x00":
        return None
    tiff = body[6:]
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None:
        return None
    try:
        ifd = struct.unpack(order + "I", tiff[4:8])[0]
        count = struct.unpack(order + "H", tiff[ifd:ifd + 2])[0]
        for k in range(min(count, 1000)):
            tag, kind, n = struct.unpack(order + "HHI", tiff[ifd + 2 + 12 * k:ifd + 10 + 12 * k])
            if tag == 0x0112 and kind == 3 and n == 1:  # Orientation: one SHORT, kept in the entry itself
                value = struct.unpack(order + "H", tiff[ifd + 10 + 12 * k:ifd + 12 + 12 * k])[0]
                return value if 1 <= value <= 8 else None
    except struct.error:
        pass
    return None


def _orientation_app1(value):
    """A minimal APP1 Exif segment that holds nothing but the Orientation tag."""
    tiff = b"MM\x00*" + struct.pack(">I", 8) + struct.pack(">H", 1)
    tiff += struct.pack(">HHIHH", 0x0112, 3, 1, value, 0) + struct.pack(">I", 0)
    body = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def _strip_jpeg(raw, keep_orientation=False):
    out, i, n = [raw[:2]], 2, len(raw)
    orientation = None
    while i + 4 <= n:
        if raw[i] != 0xFF:
            return None
        marker = raw[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker == 0xDA:  # start of scan: copy the image data up to its end marker, and nothing
            end = raw.find(b"\xff\xd9", i)  # after it (phones append extra images with their own EXIF)
            out.append(raw[i:] if end < 0 else raw[i:end + 2])
            if keep_orientation and orientation not in (None, 1):
                out.insert(1, _orientation_app1(orientation))  # right after SOI
            return b"".join(out)
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # no length field
            out.append(raw[i:i + 2])
            i += 2
            continue
        length = struct.unpack(">H", raw[i + 2:i + 4])[0]
        if length < 2 or i + 2 + length > n:
            return None
        if not ((0xE0 <= marker <= 0xEF and marker not in JPEG_KEEP_APP) or marker == 0xFE):
            out.append(raw[i:i + 2 + length])
        elif marker == 0xE1 and orientation is None:
            orientation = _exif_orientation(raw[i:i + 2 + length])
        i += 2 + length
    return None


def _strip_png(raw):
    out, i, n = [raw[:8]], 8, len(raw)
    while i + 12 <= n:
        length = struct.unpack(">I", raw[i:i + 4])[0]
        kind, end = raw[i + 4:i + 8], i + 12 + length
        if end > n:
            return None
        if kind in PNG_KEEP:
            out.append(raw[i:end])
        if kind == b"IEND":
            return b"".join(out)
        i = end
    return None


def _strip_webp(raw):
    out, i, n = [], 12, min(len(raw), 8 + struct.unpack("<I", raw[4:8])[0])
    while i + 8 <= n:
        kind, length = raw[i:i + 4], struct.unpack("<I", raw[i + 4:i + 8])[0]
        end = i + 8 + length + (length & 1)  # chunks are padded to an even size
        if i + 8 + length > n:
            return None
        chunk = raw[i:end]
        if kind == b"VP8X":  # clear the "has EXIF" and "has XMP" flags
            chunk = chunk[:8] + bytes([chunk[8] & ~0x0C]) + chunk[9:]
        if kind not in (b"EXIF", b"XMP "):
            out.append(chunk)
        i = end
    body = b"WEBP" + b"".join(out)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def strip_metadata(raw, keep_orientation=False):
    """The same image file without EXIF/GPS, XMP, comments or text chunks, for when OpenCV
    is not available to re-encode it. None if the file structure is not understood.
    keep_orientation: a JPEG keeps its EXIF Orientation (alone, in a new minimal Exif segment),
    so a photo stored this way still shows upright; nothing else of the EXIF data survives."""
    try:
        if raw[:3] == b"\xff\xd8\xff":
            return _strip_jpeg(raw, keep_orientation)
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            return _strip_png(raw)
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            return _strip_webp(raw)
    except (struct.error, IndexError):
        pass
    return None


# ---------------------------------------------------------------- OpenCV steps

def decode(raw, size=None):
    """Decode to a BGR array. IMREAD_COLOR applies the EXIF orientation. None if unreadable.

    `size` is the probed (width, height). A JPEG far bigger than needed is decoded at 1/2,
    1/4 or 1/8 size right away (libjpeg scaling, orientation still applied), which keeps
    memory low; it stays at least DETAIL_EDGE px on the long edge."""
    if not _libs():
        raise RuntimeError("OpenCV is not available")
    flag = _cv2.IMREAD_COLOR
    if size and raw[:3] == b"\xff\xd8\xff":
        for factor, reduced in ((8, "IMREAD_REDUCED_COLOR_8"), (4, "IMREAD_REDUCED_COLOR_4"),
                                (2, "IMREAD_REDUCED_COLOR_2")):
            if max(size) // factor >= DETAIL_EDGE:
                flag = getattr(_cv2, reduced)
                break
    return _cv2.imdecode(_np.frombuffer(raw, _np.uint8), flag)


def shrink(img, max_edge=MAX_EDGE):
    """Resize so the long edge is at most max_edge. Never upscales."""
    h, w = img.shape[:2]
    if max(h, w) <= max_edge:
        return img
    scale = max_edge / max(h, w)
    size = (max(1, min(max_edge, round(w * scale))), max(1, min(max_edge, round(h * scale))))
    return _cv2.resize(img, size, interpolation=_cv2.INTER_AREA)


def encode_jpeg(img, quality=JPEG_QUALITY):
    """A brand-new JPEG from pixels only, so no EXIF/GPS/metadata survives."""
    ok, buf = _cv2.imencode(".jpg", img, [_cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encoding failed")
    return buf.tobytes()


def make_thumbnail(raw, max_edge=THUMB_EDGE, quality=THUMB_QUALITY):
    """A small JPEG of a stored photo for lists: long edge at most max_edge (never upscaled),
    upright, no metadata. A JPEG is decoded at 1/2, 1/4 or 1/8 size right away when that is
    still big enough, which makes this cheap. None if it can't be read or is too large."""
    if not _libs():
        return None
    size = probe_dimensions(raw)
    if size is None or too_large(*size):
        return None
    flag = _cv2.IMREAD_COLOR
    if raw[:3] == b"\xff\xd8\xff":
        for factor, reduced in ((8, "IMREAD_REDUCED_COLOR_8"), (4, "IMREAD_REDUCED_COLOR_4"),
                                (2, "IMREAD_REDUCED_COLOR_2")):
            if max(size) // factor >= max_edge:
                flag = getattr(_cv2, reduced)
                break
    img = _cv2.imdecode(_np.frombuffer(raw, _np.uint8), flag)
    if img is None:
        return None
    return encode_jpeg(shrink(img, max_edge), quality)


def _get_detector():
    global _detector, _detector_error
    if _detector is None and _detector_error is None and _libs():
        with _init_lock:
            if _detector is None and _detector_error is None:
                if not os.path.isfile(FACE_MODEL):
                    _detector_error = ("face model missing (server/models/face_detection_yunet_2023mar.onnx); "
                                       "run server\\setup.ps1")
                elif not hasattr(_cv2, "FaceDetectorYN"):
                    _detector_error = "this OpenCV build has no FaceDetectorYN"
                elif _sha256(FACE_MODEL) != FACE_MODEL_SHA256:
                    _detector_error = ("face model file is not the expected one (SHA-256 mismatch); delete "
                                       "server/models/face_detection_yunet_2023mar.onnx and run server\\setup.ps1")
                else:
                    try:
                        _detector = _cv2.FaceDetectorYN.create(FACE_MODEL, "", (320, 320), FACE_SCORE, 0.3, 5000)
                    except Exception as e:  # corrupt model file, unsupported OpenCV version...
                        _detector_error = f"face detector failed to load: {e}"
    return _detector


def _sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _detect(detector, img, sx, sy, ox=0, oy=0, min_score=0.0):
    """One YuNet pass over img, which sits at (ox, oy) in a picture that is (sx, sy) times the
    size of the caller's image. Boxes come back in the caller's coordinates. Rows are
    x, y, w, h, 5 landmarks, score; the detector itself already drops scores below FACE_SCORE."""
    img = _np.ascontiguousarray(img)
    h, w = img.shape[:2]
    with _detect_lock:
        detector.setInputSize((w, h))
        _, faces = detector.detect(img)
    if faces is None:
        return []
    return [(int(round((float(f[0]) + ox) * sx)), int(round((float(f[1]) + oy) * sy)), int(round(float(f[2]) * sx)),
             int(round(float(f[3]) * sy))) for f in faces if float(f[-1]) >= min_score]


def _tile_starts(length, tile, overlap=TILE_OVERLAP):
    """Offsets of tiles of `tile` px that cover `length` px, neighbours overlapping >= overlap."""
    if length <= tile:
        return [0]
    n = -(-(length - overlap) // (tile - overlap))  # ceiling division
    return [round(k * (length - tile) / (n - 1)) for k in range(n)]


def detect_faces(img, detail=None):
    """Pixel boxes [(x, y, w, h), ...] of faces in img. [] when the detector is unavailable.

    YuNet only finds faces of roughly 10-300 px at its input size, so one pass would miss a
    face that fills the frame (a selfie, a friend posing) and a small face in the background.
    It runs on img itself, on smaller copies (FACE_PASSES) for big faces, and on `detail`, the
    same picture before shrinking (at most DETAIL_EDGE px, in tiles), for small faces."""
    detector = _get_detector()
    if detector is None:
        return []
    h, w = img.shape[:2]
    boxes = _detect(detector, img, 1, 1)
    for edge in FACE_PASSES:
        if edge < max(w, h) * 0.8:
            small = shrink(img, edge)
            boxes += _detect(detector, small, w / small.shape[1], h / small.shape[0])
    if detail is not None and max(detail.shape[:2]) >= max(w, h) * DETAIL_MIN_RATIO:
        big = shrink(detail, DETAIL_EDGE)
        bh, bw = big.shape[:2]
        tw, th = (MAX_EDGE, MAX_EDGE * 3 // 4) if bw >= bh else (MAX_EDGE * 3 // 4, MAX_EDGE)
        for y in _tile_starts(bh, th):
            for x in _tile_starts(bw, tw):
                boxes += _detect(detector, big[y:y + th, x:x + tw], w / bw, h / bh, x, y)
    return merge_boxes(boxes)


def close_faces(img, min_ratio, min_score=CLOSE_FACE_SCORE):
    """Faces at least min_ratio of the photo's shorter side tall or wide: someone right in front
    of the camera (a selfie, a friend posing), not a passer-by. Only confident detections count,
    so a face-like pattern can't get a real hazard photo refused. [] when off or unavailable."""
    detector = _get_detector()
    if detector is None or min_ratio <= 0:
        return []
    h, w = img.shape[:2]
    boxes = _detect(detector, img, 1, 1, min_score=min_score)
    for edge in FACE_PASSES:  # big faces are found in the smaller copies
        if edge < max(w, h) * 0.8:
            small = shrink(img, edge)
            boxes += _detect(detector, small, w / small.shape[1], h / small.shape[0], min_score=min_score)
    limit = min(w, h) * min_ratio
    return [b for b in merge_boxes(boxes) if max(b[2], b[3]) >= limit]


def merge_boxes(boxes):
    """One box per face: boxes of the same face (found in several passes) become their union."""
    out = []
    for box in sorted(boxes, key=lambda b: -b[2] * b[3]):  # biggest first
        for k, kept in enumerate(out):
            if _overlaps(kept, box):
                x0, y0 = min(kept[0], box[0]), min(kept[1], box[1])
                x1, y1 = max(kept[0] + kept[2], box[0] + box[2]), max(kept[1] + kept[3], box[1] + box[3])
                out[k] = (x0, y0, x1 - x0, y1 - y0)
                break
        else:
            out.append(box)
    return out


def clamp_boxes(boxes, width, height):
    """Keep boxes that overlap the image, clipped to it."""
    out = []
    for x, y, w, h in boxes:
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1, y1 = min(width, int(x) + int(w)), min(height, int(y) + int(h))
        if x1 > x0 and y1 > y0:
            out.append((x0, y0, x1 - x0, y1 - y0))
    return out


def _overlaps(a, b):
    """True if the boxes are the same face: IoU >= 0.3 or one contains the other's centre."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    iw = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    ih = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = iw * ih
    union = aw * ah + bw * bh - inter
    if union and inter / union >= 0.3:
        return True
    acx, acy, bcx, bcy = ax + aw / 2, ay + ah / 2, bx + bw / 2, by + bh / 2
    return (ax <= bcx <= ax + aw and ay <= bcy <= ay + ah) or (bx <= acx <= bx + bw and by <= acy <= by + bh)


def count_faces(first, second):
    """Number of distinct faces in two box lists (e.g. YuNet + the AI check)."""
    return len(first) + sum(1 for b in second if not any(_overlaps(a, b) for a in first))


def blur_regions(img, boxes, margin=FACE_MARGIN):
    """Pixelate + blur each box (grown by `margin` per side) until faces are unrecognisable."""
    if not boxes:
        return img
    img = img.copy()
    height, width = img.shape[:2]
    for x, y, w, h in boxes:
        mx, my = int(w * margin), int(h * margin)
        x0, y0 = max(0, x - mx), max(0, y - my)
        x1, y1 = min(width, x + w + mx), min(height, y + h + my)
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        roi = img[y0:y1, x0:x1]
        rh, rw = roi.shape[:2]
        # ~6 blocks across the face, then a wide blur to remove the block edges
        block = max(4, max(rw, rh) // 6)
        small = _cv2.resize(roi, (max(1, rw // block), max(1, rh // block)), interpolation=_cv2.INTER_AREA)
        roi = _cv2.resize(small, (rw, rh), interpolation=_cv2.INTER_NEAREST)
        k = block | 1  # odd kernel size
        img[y0:y1, x0:x1] = _cv2.GaussianBlur(roi, (k, k), 0)
    return img
