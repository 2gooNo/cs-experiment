import Ionicons from '@expo/vector-icons/Ionicons';
import { useEffect, useRef, useState } from 'react';
import {
  AccessibilityInfo, ActivityIndicator, Alert, Image, Modal, Pressable, ScrollView, StyleSheet, Text, View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { submitFix, thumbUrl } from '../api';
import { useApp, useStyles } from '../AppContext';
import { canReport, useAuth } from '../AuthContext';
import {
  Permission, PHOTO_PROBLEMS, PhotoProblem, SendBlocked, sendBlocker, useBestFix, usePhotoCapture,
} from '../capture';
import { errorText, useTermsGate } from '../components/forms';
import { Button, Eyebrow, Photo } from '../components/ui';
import { FIX_MAX_DISTANCE_M } from '../config';
import { distanceM } from '../geo';
import { F, radius, type } from '../theme';
import AuthScreen from './AuthScreen';

const SHEET_CLOSE_MS = 400; // let the terms sheet slide away before sending again

// "It's fixed": a photo of the place taken now, next to the issue's first photo. The phone must be
// within 100 m of the issue (the server checks it again). A moderator compares the photos before the
// issue moves to Fixed; until then it stays open. `issue` is the loaded issue (with its reports).
// onSent(issueId) runs as soon as the server stored the photo, even if the screen was closed while it
// uploaded, so the list and the issue underneath show "being checked" however the screen is left.
export default function FixScreen({ issue, onClose, onSent, onSubmitted }) {
  const { t, C, deviceId } = useApp();
  const { user, refresh } = useAuth();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  const scroll = useRef(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  // The person may still be walking to the place: the position follows them while the screen is open.
  const { fix: gps, locError, approximate, settled, retry: retryLocation } = useBestFix({ follow: true });
  const {
    photo, problem, setProblem, camDenied, takePhoto, retakePhoto, needsNewPhoto, preparing,
  } = usePhotoCapture({ onCancel: onClose });
  const [submitting, setSubmitting] = useState(false);
  const sending = useRef(false); // set at once (state is a render late): a second tap never sends twice
  const [result, setResult] = useState(null);
  const [serverFar, setServerFar] = useState(null);    // metres, when the server measured "too far"
  const [authNeeded, setAuthNeeded] = useState(false); // signed out or unconfirmed while the screen was open
  const terms = useTermsGate(); // an account from before the terms agrees to them, then the photo goes

  // Near or too far is only said once the position is good enough to judge (see useBestFix).
  const d = gps ? distanceM(gps.lat, gps.lng, issue.lat, issue.lng) : null;
  const judged = settled && d != null;
  const near = judged && d <= FIX_MAX_DISTANCE_M;
  // What a later send (after signing in or agreeing to the terms) uses: the newest position and photo.
  const latest = useRef(null);
  latest.current = { gps, photo, near, needsNewPhoto };

  // Back from signing in / confirming the email: the photo is still here to send.
  useEffect(() => {
    if (authNeeded && canReport(user)) setAuthNeeded(false);
  }, [authNeeded, user]);

  // A screen reader hears it when the verdict changes (e.g. walking into the 100 m), not every metre.
  const verdict = judged ? (near ? 'near' : 'far') : null;
  const lastVerdict = useRef(null);
  useEffect(() => {
    const prev = lastVerdict.current;
    lastVerdict.current = verdict;
    if (!verdict || verdict === prev) return;
    const n = Math.round(d);
    AccessibilityInfo.announceForAccessibility(verdict === 'near' ? t('meters_away', { n }) : t('fix_too_far', { n }));
  }, [verdict]); // eslint-disable-line react-hooks/exhaustive-deps

  // An Alert with one button; `then` runs once it is closed.
  const say = (key, then) => Alert.alert(t(key), '', [{ text: t('close'), onPress: then }]);

  const submit = async () => {
    const { gps: pos, photo: shot, near: ok, needsNewPhoto: stale } = latest.current;
    if (sending.current || !shot?.base64 || !pos || !ok || stale || !deviceId) return;
    sending.current = true;
    let again = false; // sent again by itself after the terms: stays "sending" until then
    setSubmitting(true);
    setProblem(null);
    setServerFar(null);
    try {
      const res = await submitFix(issue.id, {
        photo: shot.base64,
        lat: pos.lat,
        lng: pos.lng,
        accuracy: Number.isFinite(pos.accuracy) ? pos.accuracy : null,
        device_id: deviceId,
      });
      onSent?.(issue.id);
      if (mounted.current) setResult(res);
    } catch (e) {
      if (!mounted.current) return; // closed while it uploaded: nobody is looking at this screen
      if (e.code === 'auth_required' || e.code === 'email_not_verified') {
        // Session expired/revoked (api.js already forgot it) or email not confirmed yet: sign in or
        // confirm on top of this screen, keeping the photo, then send again.
        await refresh().catch(() => {});
        setAuthNeeded(true);
      } else if (e.code === 'account_banned') {
        refresh().catch(() => {});
        say('err_account_banned', onClose);
      } else if (e.code === 'terms_required') {
        // The account hasn't agreed to the terms yet: agree, then send again (the photo is kept).
        if (await terms.ask()) {
          again = true;
          setTimeout(() => {
            sending.current = false;
            setSubmitting(false); // unless the send below starts (it sets it again in the same batch)
            if (mounted.current) submit();
          }, SHEET_CLOSE_MS);
        }
      } else if (e.code === 'too_far') {
        setServerFar(Math.round(e.data?.distance_m ?? d ?? 0));
      } else if (e.code === 'fix_pending') {
        say('err_fix_pending', () => onSubmitted(issue.id)); // someone else's photo got there first
      } else if (e.code === 'not_open') {
        say('err_not_open', () => onSubmitted(issue.id));
      } else if (e.code === 'not_found') {
        say('issue_gone', () => onSubmitted(null));
      } else if (e.code === 'fix_blocked') {
        say('err_fix_blocked', onClose);
      } else if (e.code === 'rate_limited') {
        Alert.alert(t('err_fix_rate_limited'));
      } else if (PHOTO_PROBLEMS.includes(e.code)) {
        setProblem({ code: e.code, reason: e.data?.reason, message: e.message });
        scroll.current?.scrollTo({ y: 0, animated: true }); // the notice sits under the photos
      } else if (e.code === 'network') {
        Alert.alert(t('err_network'));
      } else {
        Alert.alert(errorText(t, e));
      }
    } finally {
      if (!again) {
        sending.current = false;
        setSubmitting(false);
      }
    }
  };

  // ---- done
  if (result) {
    return (
      <View style={[s.root, s.done, { paddingTop: insets.top + 56, paddingBottom: insets.bottom + 24 }]}>
        <View style={s.doneMark}><Ionicons name="checkmark" size={34} color={C.accentInk} /></View>
        <Text style={s.doneTitle}>{t('thanks')}</Text>
        <Text style={s.doneText}>{t('fix_sent_body')}</Text>
        {result.faces_blurred > 0 && (
          <View style={s.privacy}>
            <Ionicons name="eye-off-outline" size={19} color={C.ink2} style={{ marginTop: 3 }} />
            <Text style={s.privacyText}>{t('faces_blurred_note')}</Text>
          </View>
        )}
        <View style={{ flex: 1 }} />
        {/* onSent already reloaded the list and the issue under this screen: closing shows it. */}
        <Button title={t('view_issue')} icon="arrow-forward" onPress={onClose} style={s.full} />
      </View>
    );
  }

  const before = issue.reports?.[0] || issue; // the original report
  const ready = !!photo?.base64 && !!gps && near && !submitting && !needsNewPhoto;
  // Why the button is off (nothing while it sends, or while the photo's upload copy is being made).
  const blocked = ready || submitting || preparing ? null : (sendBlocker(t, {
    camDenied, locError, approximate, needsNewPhoto, photo, takePhoto, retryLocation, locating: !gps || !settled,
    location: t('send_needs_location_fix'), noPhoto: t('send_needs_fix_photo'),
  }) || (judged && !near ? { text: t('send_too_far', { n: FIX_MAX_DISTANCE_M }) } : null));
  // How far, when too far: measured here while the position moves, else what the server measured.
  const farN = judged && !near ? Math.round(d) : serverFar;
  const accText = gps && Number.isFinite(gps.accuracy) ? t('accuracy', { n: Math.round(gps.accuracy) }) : null;
  const locText = [accText, near ? t('meters_away', { n: Math.round(d) }) : null].filter(Boolean).join(' · ');

  let now;
  if (photo && !needsNewPhoto) {
    now = (
      <Pressable onPress={() => takePhoto().catch(() => {})} style={s.shotWrap} accessibilityRole="button" accessibilityLabel={t('retake')}>
        <Image source={{ uri: photo.uri }} style={s.shot} />
        <View style={s.retake}>
          <Ionicons name="camera-reverse-outline" size={15} color="#fff" />
          <Text style={s.retakeText} numberOfLines={1}>{t('retake')}</Text>
        </View>
      </Pressable>
    );
  } else if (photo) {
    // Turned down: dimmed, with the reason and a retake button under the photos.
    now = (
      <Pressable onPress={retakePhoto} style={s.shotWrap} accessibilityRole="button" accessibilityLabel={t('retake_photo')}>
        <Image source={{ uri: photo.uri }} style={[s.shot, s.shotOff]} />
      </Pressable>
    );
  } else {
    now = (
      <Pressable
        onPress={() => takePhoto().catch(() => {})}
        style={({ pressed }) => [s.shotWrap, s.shot, s.empty, pressed && { backgroundColor: C.rule }]}
        accessibilityRole="button"
      >
        <Ionicons name="camera-outline" size={28} color={C.ink2} />
        <Text style={s.emptyText}>{t('take_photo')}</Text>
      </Pressable>
    );
  }

  return (
    <View style={s.root}>
      <View style={[s.head, { paddingTop: insets.top + 10 }]}>
        <Text style={s.headTitle} accessibilityRole="header">{t('fix_button')}</Text>
        <Pressable onPress={onClose} hitSlop={10} accessibilityRole="button" accessibilityLabel={t('cancel')}>
          <Ionicons name="close" size={26} color={C.ink} />
        </Pressable>
      </View>

      <ScrollView ref={scroll} contentContainerStyle={s.body}>
        <Text style={s.hint}>{t('fix_photo_hint')}</Text>

        {/* Before and now, side by side */}
        <View style={s.pair}>
          <View style={s.col}>
            <Eyebrow>{t('fix_before')}</Eyebrow>
            <Photo uri={thumbUrl(before)} style={[s.shot, s.shotWrap]} />
          </View>
          <View style={s.col}>
            <Eyebrow>{t('fix_now')}</Eyebrow>
            {now}
          </View>
        </View>
        {problem && <PhotoProblem problem={problem} photo={null} onRetake={needsNewPhoto ? retakePhoto : null} />}
        {camDenied && <Permission text={t('need_camera')} />}

        {/* Where the phone is, and how far from the issue */}
        <View style={s.loc}>
          <Eyebrow>{t('location')}</Eyebrow>
          {locError === 'permission' ? (
            <Permission text={t('need_location_fix')} />
          ) : gps && settled ? (
            !!locText && (
              <View style={s.locRow}>
                <View style={[s.accDot, { backgroundColor: near ? C.ink : C.danger }]} />
                <Text style={s.small}>{locText}</Text>
              </View>
            )
          ) : locError === 'failed' ? (
            <View style={s.failed}>
              <Text style={[s.small, { color: C.danger }]}>{t('location_failed')}</Text>
              <Button title={t('retry')} icon="refresh" variant="outline" onPress={retryLocation} style={{ alignSelf: 'flex-start' }} />
            </View>
          ) : (
            // Still finding it, or only a rough position so far: no verdict yet.
            <View style={s.locRow}>
              <ActivityIndicator size="small" color={C.accent} />
              <Text style={s.small}>{[t('locating'), accText].filter(Boolean).join(' · ')}</Text>
            </View>
          )}
          {gps && farN != null && (
            <View style={s.far}>
              <Text style={s.farText}>{t('fix_too_far', { n: farN })}</Text>
            </View>
          )}
        </View>
      </ScrollView>

      <View style={[s.footer, { paddingBottom: Math.max(insets.bottom, 12) }]}>
        {blocked && <SendBlocked {...blocked} />}
        {/* One request uploads, checks and face-blurs the photo, so "checking" covers it all. */}
        <Button
          title={submitting ? t('checking_photo') : t('submit')}
          icon="arrow-up"
          busy={submitting || preparing}
          onPress={submit}
          disabled={!ready}
        />
      </View>

      <Modal visible={authNeeded} animationType="slide" presentationStyle="pageSheet" onRequestClose={() => setAuthNeeded(false)}>
        {authNeeded && <AuthScreen intent="fix" onClose={() => setAuthNeeded(false)} />}
      </Modal>
      {terms.sheet}
    </View>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: { flex: 1, backgroundColor: C.panel },
  head: {
    flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-end', paddingLeft: 20, paddingRight: 16,
    paddingBottom: 12, borderBottomWidth: 2, borderBottomColor: C.ink,
  },
  headTitle: { ...type.h2, color: C.ink, flex: 1 },
  body: { paddingTop: 18, paddingLeft: 20, paddingRight: 16, paddingBottom: 36, gap: 16 },
  hint: { ...type.body, color: C.ink2 },
  pair: { flexDirection: 'row', gap: 12 },
  col: { flex: 1, gap: 6 },
  shotWrap: { borderRadius: radius.md, overflow: 'hidden', backgroundColor: C.photoBg },
  shot: { width: '100%', aspectRatio: 3 / 4 },
  shotOff: { opacity: 0.45 },
  empty: { backgroundColor: C.fill, alignItems: 'center', justifyContent: 'center', gap: 8, padding: 10 },
  emptyText: { fontFamily: F.semi, fontSize: 14, color: C.ink, textAlign: 'center' },
  retake: {
    position: 'absolute', right: 0, bottom: 0, flexDirection: 'row', alignItems: 'center', gap: 6,
    backgroundColor: 'rgba(0,0,0,.65)', paddingHorizontal: 12, paddingVertical: 7,
  },
  retakeText: { color: '#fff', fontFamily: F.semi, fontSize: 13 },
  loc: { gap: 8, paddingTop: 12, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: C.rule },
  locRow: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  failed: { gap: 10 },
  accDot: { width: 8, height: 8 },
  small: { ...type.small, color: C.muted, flexShrink: 1 },
  far: { borderLeftWidth: 3, borderLeftColor: C.accent, paddingLeft: 14, paddingVertical: 4 },
  farText: { ...type.body, color: C.ink },
  footer: { paddingHorizontal: 16, paddingTop: 10, borderTopWidth: 1, borderTopColor: C.rule, backgroundColor: C.panel },
  done: { alignItems: 'flex-start', paddingHorizontal: 24, gap: 12 },
  doneMark: { width: 56, height: 56, backgroundColor: C.accent, alignItems: 'center', justifyContent: 'center', borderRadius: radius.md },
  doneTitle: { fontFamily: F.semi, fontSize: 44, lineHeight: 50, letterSpacing: -0.5, color: C.ink, marginTop: 12 },
  doneText: { ...type.body, fontSize: 18, lineHeight: 28, color: C.ink2 },
  privacy: {
    flexDirection: 'row', gap: 10, alignSelf: 'stretch', marginTop: 6, paddingTop: 12,
    borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: C.rule,
  },
  privacyText: { ...type.body, color: C.ink2, flex: 1 },
  full: { alignSelf: 'stretch' },
});
