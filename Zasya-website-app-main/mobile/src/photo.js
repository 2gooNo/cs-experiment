import { ImageManipulator, SaveFormat } from 'expo-image-manipulator';

// Report photos and fix photos are shrunk on the phone before upload (capture.js). A camera JPEG is several MB; the server
// stores at most 1600 px on the long edge (server/imaging.py MAX_EDGE). The app sends 2400 px,
// 1.5 times that: the server searches such a photo once more, in tiles, for faces too small to
// find in the stored size (imaging.py DETAIL_MIN_RATIO), so passers-by in the background are
// still blurred. A typical 12 MP photo goes from 3-5 MB to about 0.6-0.9 MB.
export const UPLOAD_MAX_EDGE = 2400; // px on the long edge; smaller photos are never enlarged
const QUALITY = 0.6;                 // JPEG quality of the upload...
const LOWER_QUALITY = 0.45;          // ...and the one used when that comes out bigger than:
const TARGET_BYTES = 1000 * 1024;    // (the request sends base64, a third bigger: ~1.3 MB)

// Returns { uri, base64, width, height } of an upright JPEG (orientation applied to the pixels),
// ready to upload. Throws when the photo can't be read or shrunk: the caller shows the photo
// notice with its Retake button. There is no second try: the manipulator always decodes the
// full-size photo before resizing, so a phone that ran short of memory doing that once (e.g. a
// 50+ MP photo) would fail the same way again.
export async function shrinkPhoto(uri) {
  const shared = []; // native contexts and bitmaps, released at the end
  const keep = (obj) => { shared.push(obj); return obj; };
  try {
    const ctx = keep(ImageManipulator.manipulate(uri));
    // Loading applies the EXIF orientation, so width/height are the upright size (the camera's
    // own width/height can be 0, or not rotated, on some phones).
    let image = keep(await ctx.renderAsync());
    const { width, height } = image;
    if (!width || !height) throw new Error('empty image');
    if (Math.max(width, height) > UPLOAD_MAX_EDGE) {
      // Chained onto the image already loaded (not read again). Only the long edge is given;
      // the manipulator keeps the aspect ratio.
      ctx.resize(width >= height ? { width: UPLOAD_MAX_EDGE } : { height: UPLOAD_MAX_EDGE });
      image = keep(await ctx.renderAsync());
    }
    let out = null;
    for (const compress of [QUALITY, LOWER_QUALITY]) {
      out = await image.saveAsync({ compress, format: SaveFormat.JPEG, base64: true });
      if (!out?.base64) throw new Error('no image data');
      if (base64Bytes(out.base64) <= TARGET_BYTES) break;
    }
    return { uri: out.uri, base64: out.base64, width: out.width, height: out.height };
  } finally {
    for (const obj of shared) {
      try { obj.release(); } catch { /* already released */ }
    }
  }
}

function base64Bytes(b64) {
  const pad = b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0;
  return Math.floor((b64.length * 3) / 4) - pad;
}
