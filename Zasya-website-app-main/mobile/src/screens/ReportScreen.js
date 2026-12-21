import Ionicons from '@expo/vector-icons/Ionicons';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator, Alert, Image, KeyboardAvoidingView, Modal, Platform, Pressable, ScrollView,
  StyleSheet, Text, TextInput, View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { nearbyIssues, submitReport, thumbUrl } from '../api';
import { useApp, useStyles } from '../AppContext';
import { canReport, useAuth } from '../AuthContext';
import {
  Permission, PHOTO_PROBLEMS, PhotoProblem, SendBlocked, sendBlocker, useBestFix, usePhotoCapture,
} from '../capture';
import { useTermsGate } from '../components/forms';
import { Button, Photo, TagChips } from '../components/ui';
import LeafletMap from '../components/LeafletMap';
import { MAX_PIN_ADJUST_M, NEARBY_RADIUS_M } from '../config';
import { coldMonths, deleteDraft, saveDraft } from '../drafts';
import { TAGS, timeAgo } from '../i18n';
import { F, R, radius, sevColor, type } from '../theme';
import AuthScreen from './AuthScreen';

// `draft` (from drafts.js, with its photo as base64): a report saved on the spot with "Finish later".
// Its photo and place are kept as they were (no camera, no GPS); it is sent with taken_at.
export default function ReportScreen({ joinIssue, draft = null, onClose, onSubmitted }) {
  const { t, C, deviceId, lang } = useApp();
  const { user, refresh } = useAuth();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  const map = useRef(null);
  const scroll = useRef(null);

  // ---- location: start immediately so it's ready by the time the photo is taken
  // best GPS fix { lat, lng, accuracy }; 'permission' | 'failed'; `approximate`: only a rough position is allowed
  const gps = useBestFix({ off: !!draft });
  const draftFix = useMemo(
    () => (draft ? { lat: draft.lat, lng: draft.lng, accuracy: draft.accuracy ?? 10 } : null), [draft],
  );
  const fix = draft ? draftFix : gps.fix;
  const { locError, approximate, retry: retryLocation } = draft ? { locError: null, approximate: false, retry: () => {} } : gps;
  // ---- camera: opens straight away; backing out of it without a photo closes the report
  const {
    photo, problem, setProblem, camDenied, takePhoto, retakePhoto, needsNewPhoto, preparing,
  } = usePhotoCapture({
    onCancel: onClose,
    initial: draft ? { uri: draft.file, base64: draft.base64, takenAt: draft.takenAt } : null,
  });
  const [pin, setPin] = useState(null);               // location that will be submitted
  const pinMoved = useRef(false);
  const [nearby, setNearby] = useState([]);
  const [target, setTarget] = useState(draft ? draft.issueId ?? null : joinIssue?.id ?? null); // issue to add this report to
  const [description, setDescription] = useState(draft?.description ?? '');
  const [tags, setTags] = useState(draft?.tags ?? joinIssue?.tags ?? []);
  const [saving, setSaving] = useState(false); // "Finish later" is storing the draft
  const [customTag, setCustomTag] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState(null);
  const [authNeeded, setAuthNeeded] = useState(false); // signed out or unconfirmed while the report was open
  const terms = useTermsGate(); // an account from before the terms agrees to them, then the report goes

  // Pin follows the GPS fix until the user drags it.
  useEffect(() => {
    if (!fix || pinMoved.current) return;
    setPin({ lat: fix.lat, lng: fix.lng });
    map.current?.setPick(fix.lat, fix.lng, MAX_PIN_ADJUST_M);
    map.current?.setUser(fix.lat, fix.lng, fix.accuracy);
  }, [fix]);

  // ---- "is this the same issue?" lookup (skipped when confirming a known issue)
  const pinKey = pin ? `${pin.lat.toFixed(4)},${pin.lng.toFixed(4)}` : null; // ~10 m buckets
  useEffect(() => {
    if (!pin || joinIssue) return;
    nearbyIssues(pin.lat, pin.lng, NEARBY_RADIUS_M).then(setNearby).catch(() => {});
  }, [pinKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const mapIssues = useMemo(() => (joinIssue ? [joinIssue] : nearby), [joinIssue, nearby]);

  // Back from signing in / confirming the email: the photo and form are still here to send.
  useEffect(() => {
    if (authNeeded && canReport(user)) setAuthNeeded(false);
  }, [authNeeded, user]);

  // ---- tags
  const toggleTag = (tag) => setTags((cur) => (cur.includes(tag) ? cur.filter((x) => x !== tag) : [...cur, tag]));
  const addCustomTag = () => {
    const tag = customTag.trim().toLowerCase().replace(/\s+/g, '-').slice(0, 30);
    if (tag && !tags.includes(tag)) setTags([...tags, tag]);
    setCustomTag('');
  };
  const tagList = [...TAGS, ...tags.filter((x) => !TAGS.includes(x))];

  // ---- submit
  const submit = async (asNew = false) => {
    if (!photo?.base64 || !pin || !deviceId || needsNewPhoto) return;
    setSubmitting(true);
    setProblem(null);
    try {
      const res = await submitReport({
        photo: photo.base64,
        lat: pin.lat,
        lng: pin.lng,
        accuracy: fix?.accuracy ?? null,
        description: description.trim(),
        tags,
        device_id: deviceId,
        issue_id: asNew ? null : target,
        ...(draft ? { taken_at: draft.takenAt } : {}),
      });
      if (draft) deleteDraft(draft.id).catch(() => {});
      setResult(res);
    } catch (e) {
      if (e.code === 'too_far' && !asNew) {
        Alert.alert(t('err_too_far'), '', [
          { text: t('cancel'), style: 'cancel' },
          { text: t('new_issue'), onPress: () => { setTarget(null); submit(true); } },
        ]);
      } else if (e.code === 'not_found' && !asNew && target != null) {
        // The issue being joined was hidden or deleted meanwhile: offer to report it as new.
        Alert.alert(t('err_join_gone'), '', [
          { text: t('cancel'), style: 'cancel' },
          { text: t('new_issue'), onPress: () => { setTarget(null); submit(true); } },
        ]);
      } else if (e.code === 'auth_required' || e.code === 'email_not_verified') {
        // Session expired/revoked (api.js already forgot it) or email not confirmed yet: sign in
        // or confirm on top of this screen, keeping the photo and form, then send again.
        await refresh().catch(() => {});
        setAuthNeeded(true);
      } else if (e.code === 'account_banned') {
        refresh().catch(() => {});
        Alert.alert(t('err_account_banned'), '', [{ text: t('close'), onPress: onClose }]);
      } else if (e.code === 'terms_required') {
        // The account hasn't agreed to the terms yet: agree, then send again (photo and form kept).
        if (await terms.ask()) setTimeout(() => submit(asNew), 400);
      } else if (e.code === 'draft_too_old' && draft) {
        deleteDraft(draft.id).catch(() => {});
        Alert.alert(t('err_draft_too_old'), '', [{ text: t('close'), onPress: onClose }]);
      } else if (e.code === 'text_rejected') {
        // A word in the description or a tag is never published; the photo is fine and stays.
        Alert.alert(t('err_text_rejected'));
      } else if (PHOTO_PROBLEMS.includes(e.code)) {
        setProblem({ code: e.code, reason: e.data?.reason, message: e.message });
        scroll.current?.scrollTo({ y: 0, animated: true }); // the notice sits where the photo was
      } else {
        const key = `err_${e.code}`;
        Alert.alert(t(key) !== key ? t(key) : t('err_generic', { msg: e.message }));
      }
    } finally {
      setSubmitting(false);
    }
  };

  // ---- "Finish later": the photo, the place and what is written so far stay on this phone.
  const saveLater = async () => {
    if (!photo?.base64 || !pin || approximate || needsNewPhoto || submitting || saving) return;
    setSaving(true);
    try {
      await saveDraft({
        base64: photo.base64, lat: pin.lat, lng: pin.lng, accuracy: fix?.accuracy ?? null, takenAt: photo.takenAt,
        tags, description: description.trim(), issueId: target,
      });
      Alert.alert(t('draft_saved'), t('draft_saved_body'), [{ text: t('done'), onPress: onClose }]);
    } catch (e) {
      Alert.alert(t(e.code === 'drafts_full' ? 'err_drafts_full' : 'err_draft_save'));
    } finally {
      setSaving(false);
    }
  };

  // ---- done
  if (result) {
    return (
      <View style={[s.root, s.done, { paddingTop: insets.top + 56, paddingBottom: insets.bottom + 24 }]}>
        <View style={s.doneMark}><Ionicons name="checkmark" size={34} color={C.accentInk} /></View>
        <Text style={s.doneTitle}>{t('thanks')}</Text>
        <Text style={s.doneText}>
          {result.merged ? t('thanks_joined', { n: result.issue.report_count }) : t('thanks_new')}
        </Text>
        {result.faces_blurred > 0 && (
          <View style={s.privacy}>
            <Ionicons name="eye-off-outline" size={19} color={C.ink2} style={{ marginTop: 3 }} />
            <Text style={s.privacyText}>{t('faces_blurred_note')}</Text>
          </View>
        )}
        <View style={{ flex: 1 }} />
        <Button title={t('view_issue')} icon="arrow-forward" onPress={() => onSubmitted(result.issue_id)} style={s.full} />
        <Button title={t('done')} variant="outline" onPress={() => onSubmitted(null)} style={s.full} />
      </View>
    );
  }

  // An approximate position is kilometres off, and the pin moves only MAX_PIN_ADJUST_M: not sent.
  const ready = !!photo?.base64 && !!pin && !approximate && !submitting && !needsNewPhoto;
  // Why the button is off (nothing while it sends, or while the photo's upload copy is being made).
  const blocked = ready || submitting || preparing ? null : sendBlocker(t, {
    camDenied, locError, approximate, needsNewPhoto, photo, takePhoto, retryLocation, locating: !pin,
    location: t('send_needs_location'), noPhoto: t('send_needs_photo'),
  });

  return (
    <KeyboardAvoidingView style={s.root} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      <View style={[s.head, { paddingTop: insets.top + 10 }]}>
        <Text style={s.headTitle}>{draft ? t('finish_draft') : joinIssue ? t('confirm_report') : t('new_report')}</Text>
        <Pressable onPress={onClose} hitSlop={10} accessibilityLabel={t('cancel')}>
          <Ionicons name="close" size={26} color={C.ink} />
        </Pressable>
      </View>

      <ScrollView ref={scroll} contentContainerStyle={s.body} keyboardShouldPersistTaps="handled">
        {/* Not for emergencies (App Review 5.1.5: location features are no emergency service) */}
        <View style={s.emergency} accessibilityRole="text">
          <Ionicons name="call-outline" size={18} color={C.danger} style={s.emergencyIcon} />
          <Text style={s.emergencyText}>{t('emergency_note')}</Text>
        </View>

        {/* Photo (replaced by the notice when the server turned it down) */}
        {problem && <PhotoProblem problem={problem} photo={needsNewPhoto ? photo : null} onRetake={needsNewPhoto && !draft ? retakePhoto : null} />}
        {draft && !needsNewPhoto ? (
          <View>
            <View style={s.photoWrap}><Image source={{ uri: photo?.uri }} style={s.photo} /></View>
            <Text style={[s.small, { marginTop: 6 }]}>
              {t('draft_taken', { when: timeAgo(draft.takenAt, lang) })}. {t('draft_location_note')}
            </Text>
          </View>
        ) : draft ? null : camDenied ? (
          <Permission text={t('need_camera')} />
        ) : needsNewPhoto ? null : photo ? (
          <Pressable onPress={() => takePhoto().catch(() => {})} style={s.photoWrap}>
            <Image source={{ uri: photo.uri }} style={s.photo} />
            <View style={s.retake}>
              <Ionicons name="camera-reverse-outline" size={15} color="#fff" />
              <Text style={s.retakeText}>{t('retake')}</Text>
            </View>
          </Pressable>
        ) : (
          <Button title={t('take_photo')} icon="camera-outline" onPress={() => takePhoto().catch(() => {})} />
        )}

        {/* Location */}
        <Step n={1} label={t('location')} />
        {locError === 'permission' ? (
          <Permission text={t('need_location')} />
        ) : (
          <View style={s.mapCard}>
            <LeafletMap
              ref={map}
              issues={mapIssues}
              style={s.map}
              onPick={(lat, lng) => { pinMoved.current = true; setPin({ lat, lng }); }}
              onPickClamped={() => Alert.alert(t('drag_limit', { n: MAX_PIN_ADJUST_M }))}
            />
            <View style={s.locRow}>
              {fix ? (
                <>
                  <View style={[s.accDot, { backgroundColor: fix.accuracy <= 25 ? C.ink : C.danger }]} />
                  <Text style={s.small}>{t('accuracy', { n: Math.round(fix.accuracy) })}. {t('drag_hint')}</Text>
                </>
              ) : locError === 'failed' ? (
                <>
                  <Text style={[s.small, { color: C.danger, flex: 1 }]}>{t('location_failed')}</Text>
                  <Pressable onPress={retryLocation} hitSlop={10} accessibilityRole="button">
                    <Text style={s.retryLink}>{t('retry')}</Text>
                  </Pressable>
                </>
              ) : (
                <>
                  <ActivityIndicator size="small" color={C.accent} />
                  <Text style={s.small}>{t('locating')}</Text>
                </>
              )}
            </View>
          </View>
        )}

        {/* Same issue? */}
        {joinIssue ? (
          <View style={s.note}>
            <Text style={s.noteText}>{t('joining', { id: joinIssue.id })}</Text>
          </View>
        ) : nearby.length > 0 && (
          <View style={s.note}>
            <Text style={s.noteTitle}>{t('nearby_title')}</Text>
            <Text style={s.small}>{t('nearby_body')}</Text>
            <View style={{ marginTop: 6 }}>
              {nearby.map((n) => (
                <Choice
                  key={n.id}
                  selected={target === n.id}
                  onPress={() => { setTarget(n.id); setTags((cur) => [...new Set([...cur, ...n.tags])]); }}
                  image={thumbUrl(n)}
                  swatch={sevColor(n, C)}
                  title={n.tags.map(t.tag).join(' / ') || t.tag('other')}
                  detail={`${t('meters_away', { n: n.distance_m })} · ${n.report_count} ${t('reports')}${n.status === 'fixed' ? ` · ${t('fixed')}` : ''}`}
                />
              ))}
              <Choice selected={target === null} onPress={() => setTarget(null)} title={t('new_issue')} />
            </View>
          </View>
        )}

        {/* Tags */}
        <Step n={2} label={t('tags')} />
        <TagChips tags={tagList} selected={tags} onToggle={toggleTag} />
        <View style={s.customRow}>
          <TextInput
            value={customTag}
            onChangeText={setCustomTag}
            onSubmitEditing={addCustomTag}
            placeholder={t('custom_tag_ph')}
            placeholderTextColor={C.muted}
            style={[s.input, { flex: 1 }]}
            maxLength={30}
            returnKeyType="done"
          />
          <Button title={t('add')} variant="outline" onPress={addCustomTag} disabled={!customTag.trim()} />
        </View>

        {/* Description */}
        <Step n={3} label={t('description')} />
        <TextInput
          value={description}
          onChangeText={setDescription}
          placeholder={t('description_ph')}
          placeholderTextColor={C.muted}
          style={[s.input, s.textarea]}
          multiline
          maxLength={1000}
          textAlignVertical="top"
        />
      </ScrollView>

      <View style={[s.footer, { paddingBottom: Math.max(insets.bottom, 12) }]}>
        {blocked && <SendBlocked {...blocked} />}
        <View style={s.footRow}>
          {/* "Finish later": on the spot in the cold, the rest at home (the photo and place are kept) */}
          {!draft && (
            <Button
              title={t('draft_save')}
              icon="time-outline"
              variant="outline"
              busy={saving}
              onPress={saveLater}
              disabled={!photo?.base64 || !pin || approximate || needsNewPhoto || submitting}
              style={s.footBtn}
            />
          )}
          {/* One request uploads, AI-checks and face-blurs the photo, so "checking" covers it all. */}
          <Button
            title={submitting ? t('checking_photo') : t('submit')}
            icon="arrow-up"
            busy={submitting || preparing}
            onPress={() => submit()}
            disabled={!ready || saving}
            style={s.footBtn}
          />
        </View>
        {!draft && <Text style={s.draftHint}>{t(coldMonths() ? 'draft_hint_cold' : 'draft_hint')}</Text>}
      </View>

      <Modal visible={authNeeded} animationType="slide" presentationStyle="pageSheet" onRequestClose={() => setAuthNeeded(false)}>
        {authNeeded && <AuthScreen intent="report" onClose={() => setAuthNeeded(false)} />}
      </Modal>
      {terms.sheet}
    </KeyboardAvoidingView>
  );
}

function Step({ n, label }) {
  const s = useStyles(makeStyles);
  return (
    <View style={s.step}>
      <Text style={s.stepNum}>{n}</Text>
      <Text style={s.stepLabel}>{label}</Text>
    </View>
  );
}

function Choice({ selected, onPress, image, swatch, title, detail }) {
  const { C } = useApp();
  const s = useStyles(makeStyles);
  return (
    <Pressable onPress={onPress} style={[s.choice, selected && s.choiceOn]}>
      {image ? <Photo uri={image} style={s.choiceImg} /> : <Ionicons name="add" size={22} color={C.ink} style={{ width: 44, textAlign: 'center' }} />}
      <View style={{ flex: 1 }}>
        <Text style={s.choiceTitle} numberOfLines={1}>{title}</Text>
        {!!detail && <Text style={s.small} numberOfLines={1}>{detail}</Text>}
      </View>
      {swatch && <View style={[s.swatch, { backgroundColor: swatch }]} />}
      <Ionicons name={selected ? 'radio-button-on' : 'radio-button-off'} size={22} color={selected ? C.accentText : C.muted} />
    </Pressable>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: { flex: 1, backgroundColor: C.panel },
  head: {
    flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-end', paddingLeft: 20, paddingRight: 16,
    paddingBottom: 12, borderBottomWidth: 2, borderBottomColor: C.ink,
  },
  headTitle: { ...type.h2, color: C.ink, flex: 1 },
  body: { paddingTop: 18, paddingLeft: 20, paddingRight: 16, paddingBottom: 36, gap: 14 },
  emergency: {
    flexDirection: 'row', gap: 10, paddingVertical: 10, paddingHorizontal: 12,
    borderWidth: 1, borderColor: C.rule, borderRadius: radius.md, backgroundColor: C.panel,
  },
  emergencyIcon: { marginTop: 2 },
  emergencyText: { ...type.small, color: C.ink2, flex: 1 },
  photoWrap: { borderRadius: radius.md, overflow: 'hidden', backgroundColor: C.photoBg },
  photo: { width: '100%', aspectRatio: 4 / 3, resizeMode: 'cover' },
  retake: {
    position: 'absolute', right: 0, bottom: 0, flexDirection: 'row', alignItems: 'center', gap: 6,
    backgroundColor: 'rgba(0,0,0,.65)', paddingHorizontal: 12, paddingVertical: 7,
  },
  retakeText: { color: '#fff', fontFamily: F.semi, fontSize: 13 },
  step: { flexDirection: 'row', alignItems: 'baseline', gap: 10, marginTop: 10 },
  stepNum: { fontFamily: F.semi, fontSize: 24, lineHeight: 28, letterSpacing: -0.3, color: C.accentText },
  stepLabel: { ...type.h3, color: C.ink, flex: 1 },
  mapCard: { borderWidth: 1, borderColor: C.ink, borderRadius: radius.md, overflow: 'hidden' },
  map: { height: 190, flex: 0 },
  locRow: { flexDirection: 'row', alignItems: 'center', gap: 8, padding: 10, backgroundColor: C.panel, borderTopWidth: 1, borderTopColor: C.rule },
  retryLink: { fontFamily: F.semi, fontSize: 14, color: C.accentText },
  accDot: { width: 8, height: 8 },
  small: { ...type.small, color: C.muted, flexShrink: 1 },
  note: { borderLeftWidth: 3, borderLeftColor: C.accent, paddingLeft: 14, paddingVertical: 4, gap: 4 },
  noteTitle: { ...type.h3, color: C.ink },
  noteText: { ...type.body, color: C.ink },
  choice: {
    flexDirection: 'row', alignItems: 'center', gap: 10, paddingVertical: 8, paddingRight: 4,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  choiceOn: { backgroundColor: C.accentWash },
  choiceImg: { width: 44, height: 44, borderRadius: radius.sm, backgroundColor: C.fill },
  choiceTitle: { fontFamily: F.semi, fontSize: 15, color: C.ink },
  swatch: { width: 9, height: 9 },
  customRow: { flexDirection: 'row', gap: 8 },
  input: {
    borderWidth: 1, borderColor: C.ruleStrong, borderRadius: R, paddingHorizontal: 12, paddingVertical: 10,
    fontFamily: F.body, fontSize: 16, color: C.ink, backgroundColor: C.panel,
  },
  textarea: { minHeight: 110, lineHeight: 24 },
  footer: { paddingHorizontal: 16, paddingTop: 10, borderTopWidth: 1, borderTopColor: C.rule, backgroundColor: C.panel },
  footRow: { flexDirection: 'row', gap: 10 },
  footBtn: { flex: 1 },
  draftHint: { ...type.small, color: C.muted, marginTop: 8 },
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
