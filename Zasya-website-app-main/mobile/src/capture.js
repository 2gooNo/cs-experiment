import Ionicons from '@expo/vector-icons/Ionicons';
import * as ImagePicker from 'expo-image-picker';
import * as Location from 'expo-location';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ActivityIndicator, AppState, Image, Linking, StyleSheet, Text, View } from 'react-native';
import { useApp, useStyles } from './AppContext';
import { TextLink } from './components/forms';
import { Button } from './components/ui';
import { shrinkPhoto } from './photo';
import { radius, type } from './theme';

// What the report screen and the fix photo screen share: the phone's GPS position, the in-app
// camera (never the photo library) with the shrunk upload copy, and the notices about them.

export const GOOD_ACCURACY_M = 15;   // stop refining GPS once we're this accurate
export const FOLLOW_ACCURACY_M = 50; // `follow`: positions at least this accurate are taken as they come
const LOCATION_TIMEOUT_MS = 30000;
// Server answers that are about the photo itself; shown in the form rather than as an Alert.
export const PHOTO_PROBLEMS = ['photo_rejected', 'photo_too_large', 'too_many_rejections', 'bad_photo', 'bad_photo_type'];
// A photo the phone can't shrink and that is bigger than the server accepts (server/imaging.py
// MAX_PIXELS) gets the "too large, lower the camera resolution" notice instead of "can't be read".
export const HUGE_PHOTO_PX = 40_000_000;

const accOf = (p) => (p && Number.isFinite(p.accuracy) ? p.accuracy : Infinity);
// Location allowed, but only roughly: "Precise Location" off (iOS 14+) or "Approximate" (Android 12+).
// Positions are then kilometres off, which no report or fix photo can use.
const approximateOnly = (perm) => perm?.ios?.accuracy === 'reduced' || perm?.android?.accuracy === 'coarse';

// The phone's position { lat, lng, accuracy }, watched from mount. locError: null | 'permission' | 'failed'.
// Default (the report screen): keeps the most accurate position, and stops once it is within 15 m.
// `follow` (the fix photo screen, where the person may still be walking to the place): keeps watching
// while mounted and reports the newest position that is accurate to 50 m (until one arrives, the most
// accurate so far). Either way 'failed' means no position at all within 30 s.
// `settled`: the position is good enough to judge by (within 15 m, or 50 m with `follow`), or 30 s
// have passed, so a first rough position (Wi-Fi or cell, often hundreds of metres off) isn't taken
// at its word. `retry()` starts over. It also starts over by itself when the person comes back to
// the app after allowing location, or turning location on, in the phone's settings.
export function useBestFix({ follow = false, off = false } = {}) {
  const [fix, setFix] = useState(null);
  const [locError, setLocError] = useState(null);
  const [approximate, setApproximate] = useState(false); // see approximateOnly
  const approximateRef = useRef(false);
  const [waited, setWaited] = useState(false); // 30 s passed since the latest start
  const fixRef = useRef(null);
  const failure = useRef(null); // { code, servicesOff }: why the latest start gave up
  const stopRun = useRef(null); // stops the running start

  const start = useCallback(() => {
    stopRun.current?.();
    let alive = true;
    let sub = null;
    let timeout = null;
    failure.current = null;
    setLocError(null);
    setWaited(false);
    const stopWatch = () => {
      sub?.remove();
      sub = null;
    };
    const take = (pos) => {
      fixRef.current = pos;
      failure.current = null;
      setFix(pos);
      setLocError(null);
    };
    const fail = async (code) => {
      if (!alive) return;
      clearTimeout(timeout); // a refused permission stays 'permission' (with its settings button)
      // Location services off (rather than no signal): turning them on brings the app back to this.
      const servicesOff = code === 'failed' && !(await Location.hasServicesEnabledAsync().catch(() => true));
      if (!alive) return;
      failure.current = { code, servicesOff };
      setLocError(code);
    };
    stopRun.current = () => { alive = false; clearTimeout(timeout); stopWatch(); };
    timeout = setTimeout(() => {
      if (!alive) return;
      setWaited(true);
      if (!fixRef.current) fail('failed');
    }, LOCATION_TIMEOUT_MS);
    (async () => {
      const perm = await Location.requestForegroundPermissionsAsync();
      if (!alive) return;
      if (perm.status !== 'granted') { fail('permission'); return; }
      approximateRef.current = approximateOnly(perm);
      setApproximate(approximateRef.current);
      const s = await Location.watchPositionAsync(
        { accuracy: Location.Accuracy.BestForNavigation, timeInterval: 1000, distanceInterval: 0 },
        ({ coords }) => {
          if (!alive) return;
          const pos = { lat: coords.latitude, lng: coords.longitude, accuracy: coords.accuracy };
          const prev = fixRef.current;
          if (follow) {
            const good = accOf(pos) <= FOLLOW_ACCURACY_M;
            if (good || !prev || (accOf(prev) > FOLLOW_ACCURACY_M && accOf(pos) < accOf(prev))) take(pos);
            return;
          }
          if (!prev || coords.accuracy < prev.accuracy) take(pos); // keep the most accurate fix
          if (coords.accuracy <= GOOD_ACCURACY_M) stopWatch();
        },
      );
      if (alive) sub = s; else s.remove();
    })().catch(() => fail('failed'));
  }, [follow]);

  useEffect(() => {
    if (off) return undefined; // a draft: its location was taken with its photo
    let mounted = true;
    start();
    // Back in the app: start over only once the reason is gone (the permission is granted now, or
    // location services that were off are on), so nothing asks again on every return to the app.
    // Also once a person who allowed only an approximate location has turned on the precise one.
    const appSub = AppState.addEventListener('change', async (state) => {
      if (state !== 'active') return;
      const f = failure.current;
      if (!f) {
        if (!approximateRef.current) return;
        const perm = await Location.getForegroundPermissionsAsync().catch(() => null);
        if (mounted && perm?.granted && !approximateOnly(perm) && approximateRef.current) start();
        return;
      }
      const cured = f.code === 'permission'
        ? !!(await Location.getForegroundPermissionsAsync().catch(() => null))?.granted
        : f.servicesOff && await Location.hasServicesEnabledAsync().catch(() => false);
      if (mounted && cured && failure.current === f) start();
    });
    return () => {
      mounted = false;
      appSub.remove();
      stopRun.current?.();
      stopRun.current = null;
    };
  }, [start, off]);

  const settled = !!fix && (accOf(fix) <= (follow ? FOLLOW_ACCURACY_M : GOOD_ACCURACY_M) || waited);
  return { fix, locError, approximate, settled, retry: start };
}

// The in-app camera. It opens on mount; backing out of it without a photo calls onCancel.
// photo: { uri, base64 }: the camera's file for the preview, and the shrunk JPEG for the upload
// (base64 null while it is being made: `preparing`). problem: { code, reason, message } from the
// server's photo check (or the phone's own: a photo it can't read or shrink), shown with a retake
// button; `needsNewPhoto` when that photo can't be sent again.
// `initial` ({ uri, base64, takenAt }, a draft's photo): shown as it is, and the camera doesn't open.
export function usePhotoCapture({ onCancel, initial = null } = {}) {
  const [photo, setPhoto] = useState(initial);
  const photoGen = useRef(0); // bumped per photo, so a late shrink of an older one is dropped
  const [problem, setProblem] = useState(null);
  const [camDenied, setCamDenied] = useState(false);
  const cancelRef = useRef(onCancel);
  cancelRef.current = onCancel;
  // A rejected (or oversized) photo can't be sent again; a new one is needed.
  const needsNewPhoto = !!problem && problem.code !== 'too_many_rejections';

  // Returns 'ok' | 'canceled' | 'denied'.
  const takePhoto = async () => {
    const perm = await ImagePicker.requestCameraPermissionsAsync();
    if (!perm.granted) { setCamDenied(true); return 'denied'; }
    setCamDenied(false);
    // No base64 here: the preview shows the camera's file straight away while a smaller copy for
    // the upload (long edge 2400 px, see photo.js) is made in the background.
    const res = await ImagePicker.launchCameraAsync({ mediaTypes: ['images'], quality: 0.8, exif: false });
    const asset = res.assets?.[0];
    if (res.canceled || !asset?.uri) return 'canceled';
    const gen = ++photoGen.current;
    const takenAt = new Date().toISOString(); // a draft keeps when its photo was taken
    setPhoto({ uri: asset.uri, base64: null, takenAt });
    setProblem(null);
    shrinkPhoto(asset.uri).then(
      (small) => { if (gen === photoGen.current) setPhoto({ uri: asset.uri, base64: small.base64, takenAt }); },
      () => {
        if (gen !== photoGen.current) return;
        // The phone couldn't read or shrink it: shown like the server's answer, with a retake button.
        const huge = (asset.width || 0) * (asset.height || 0) > HUGE_PHOTO_PX;
        setProblem({ code: huge ? 'photo_too_large' : 'bad_photo' });
      },
    );
    return 'ok';
  };

  // After a rejection: drop the photo but keep everything else on the screen.
  const retakePhoto = () => {
    photoGen.current += 1;
    setPhoto(null);
    setProblem(null);
    takePhoto().catch(() => {});
  };

  // The camera was allowed in the phone's settings meanwhile (Android keeps the app running, so
  // nothing else would notice): back to "take a photo".
  useEffect(() => {
    if (!camDenied) return undefined;
    const sub = AppState.addEventListener('change', async (state) => {
      if (state !== 'active') return;
      const perm = await ImagePicker.getCameraPermissionsAsync().catch(() => null);
      if (perm?.granted) setCamDenied(false);
    });
    return () => sub.remove();
  }, [camDenied]);

  // Open the camera straight away; backing out of it without a photo closes the screen.
  useEffect(() => {
    if (initial) return;
    takePhoto().then((r) => { if (r === 'canceled') cancelRef.current?.(); }).catch(() => setCamDenied(true));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const preparing = !!photo && !photo.base64 && !problem; // the upload copy is still being made
  return { photo, problem, setProblem, camDenied, takePhoto, retakePhoto, needsNewPhoto, preparing };
}

// Why the server refused the photo, with a way to take a new one (the rest of the form is kept).
export function PhotoProblem({ problem, photo, onRetake }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  let text;
  if (problem.code === 'photo_rejected') {
    const key = `rej_${problem.reason}`;
    text = t(key) !== key ? t(key) : problem.message;
  } else {
    text = t(`err_${problem.code}`);
  }
  return (
    <View style={s.problem} accessibilityRole="alert" accessibilityLiveRegion="assertive">
      <View style={s.problemRow}>
        <View style={{ flex: 1, gap: 4 }}>
          <Text style={s.noteTitle}>{t('rejected_title')}</Text>
          <Text style={s.noteText}>{text}</Text>
          {/* A retake only helps once the camera stops shooting in a 50+ MP mode. */}
          {problem.code === 'photo_too_large' && <Text style={s.small}>{t('photo_too_large_hint')}</Text>}
        </View>
        {photo && <Image source={{ uri: photo.uri }} style={s.problemImg} />}
      </View>
      {onRetake && <Button title={t('retake_photo')} icon="camera-outline" onPress={onRetake} style={{ alignSelf: 'flex-start' }} />}
    </View>
  );
}

// A permission the app was refused (camera, location), with a way to the phone's settings.
export function Permission({ text }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  return (
    <View style={s.note}>
      <Text style={s.noteText}>{text}</Text>
      <Button title={t('open_settings')} variant="outline" onPress={() => Linking.openSettings()} style={{ alignSelf: 'flex-start', marginTop: 8 }} />
    </View>
  );
}

// Why the send button under it is off, and what turns it on: { text, action: { title, onPress }
// (optional), busy (still finding the position) }. Right above the button, so a pale button never
// leaves people guessing; a refused permission further up the screen is easy to miss.
export function SendBlocked({ text, action, busy }) {
  const { C } = useApp();
  const s = useStyles(makeStyles);
  return (
    <View style={s.blocked} accessibilityLiveRegion="polite">
      {busy
        ? <ActivityIndicator size="small" color={C.accent} style={s.blockedIcon} />
        : <Ionicons name="information-circle-outline" size={18} color={C.ink2} style={s.blockedIcon} />}
      <View style={s.blockedBody}>
        <Text style={s.blockedText}>{text}</Text>
        {action && <TextLink title={action.title} onPress={action.onPress} />}
      </View>
    </View>
  );
}

// The reason for SendBlocked, or null when nothing but sending itself (or shrinking the photo)
// keeps the button off. Shared by the report and the fix photo screens; `location` is their text
// for a refused location permission.
export function sendBlocker(t, {
  camDenied, locError, approximate, needsNewPhoto, photo, takePhoto, retryLocation, locating, location, noPhoto,
}) {
  const settings = { title: t('open_settings'), onPress: () => Linking.openSettings() };
  if (camDenied) return { text: t('send_needs_camera'), action: settings };
  if (locError === 'permission') return { text: location, action: settings };
  if (approximate) return { text: t('send_needs_precise'), action: settings };
  if (needsNewPhoto) return { text: t('send_needs_new_photo') };
  if (!photo) return { text: noPhoto, action: { title: t('take_photo'), onPress: () => takePhoto().catch(() => {}) } };
  if (locError === 'failed') return { text: t('location_failed'), action: { title: t('retry'), onPress: retryLocation } };
  if (locating) return { text: t('locating'), busy: true };
  return null;
}

const makeStyles = (C) => StyleSheet.create({
  small: { ...type.small, color: C.muted, flexShrink: 1 },
  blocked: { flexDirection: 'row', alignItems: 'flex-start', gap: 8, paddingBottom: 10 },
  blockedIcon: { marginTop: 1 },
  blockedBody: { flex: 1, gap: 4 },
  blockedText: { ...type.small, color: C.ink2 },
  note: { borderLeftWidth: 3, borderLeftColor: C.accent, paddingLeft: 14, paddingVertical: 4, gap: 4 },
  noteTitle: { ...type.h3, color: C.ink },
  noteText: { ...type.body, color: C.ink },
  problem: { borderLeftWidth: 3, borderLeftColor: C.danger, backgroundColor: C.dangerWash, padding: 14, gap: 12 },
  problemRow: { flexDirection: 'row', gap: 12 },
  problemImg: { width: 64, height: 64, borderRadius: radius.sm, backgroundColor: C.photoBg, opacity: 0.8 },
});
