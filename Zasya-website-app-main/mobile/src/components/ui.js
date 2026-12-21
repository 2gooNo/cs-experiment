import Ionicons from '@expo/vector-icons/Ionicons';
import { Image } from 'expo-image';
import { forwardRef, memo, useEffect, useRef, useState } from 'react';
import {
  AccessibilityInfo, ActivityIndicator, Animated, Easing, Modal, Pressable, ScrollView, StyleSheet, Text, View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { thumbUrl } from '../api';
import { useApp, useStyles } from '../AppContext';
import { F, radius, sevColor, type } from '../theme';

export function Eyebrow({ children, style }) {
  const s = useStyles(makeStyles);
  return <Text style={[s.eyebrow, style]}>{children}</Text>;
}

// Whether a screen reader (VoiceOver, TalkBack) and "reduce motion" are on, kept current.
export function useA11yPrefs() {
  const [prefs, setPrefs] = useState({ screenReader: false, reduceMotion: false });
  useEffect(() => {
    let alive = true;
    const set = (key) => (v) => {
      if (alive) setPrefs((p) => (p[key] === !!v ? p : { ...p, [key]: !!v }));
    };
    AccessibilityInfo.isScreenReaderEnabled().then(set('screenReader')).catch(() => {});
    AccessibilityInfo.isReduceMotionEnabled().then(set('reduceMotion')).catch(() => {});
    const subs = [
      AccessibilityInfo.addEventListener('screenReaderChanged', set('screenReader')),
      AccessibilityInfo.addEventListener('reduceMotionChanged', set('reduceMotion')),
    ];
    return () => {
      alive = false;
      subs.forEach((sub) => sub?.remove());
    };
  }, []);
  return prefs;
}

// A row of mutually exclusive choices (options: [{ value, label }]); the chosen one is ink-filled.
// No option is checked when `value` matches none of them.
export function Segmented({ options, value, onChange, label, style }) {
  const s = useStyles(makeStyles);
  return (
    <View style={[s.seg, style]} accessibilityRole="radiogroup" accessibilityLabel={label}>
      {options.map((o, k) => {
        const checked = o.value === value;
        return (
          <Pressable
            key={o.value}
            onPress={() => onChange(o.value)}
            style={[s.segBtn, k > 0 && s.segRule, checked && s.segOn]}
            accessibilityRole="radio"
            accessibilityState={{ checked }}
          >
            <Text style={[s.segText, checked && s.segTextOn]} numberOfLines={2}>{o.label}</Text>
          </Pressable>
        );
      })}
    </View>
  );
}

// `busy` swaps the icon for a spinner (and disables the button) while a request runs. `spinner`
// shows the same spinner but leaves the button pressable (something it shows is still loading).
// 'danger' is the outline in the danger red, for actions that delete something for good.
export const Button = forwardRef(function Button({ title, icon, onPress, variant = 'primary', disabled, busy, spinner, style }, ref) {
  const { C } = useApp();
  const s = useStyles(makeStyles);
  const v = {
    primary: [s.btnPrimary, C.accentInk],
    outline: [s.btnOutline, C.ink],
    on: [s.btnOn, C.accentText],
    danger: [s.btnDanger, C.danger],
  }[variant];
  const off = disabled || busy;
  const spin = busy || spinner;
  return (
    <Pressable
      ref={ref}
      onPress={onPress}
      disabled={off}
      accessibilityRole="button"
      accessibilityState={{ disabled: !!off, busy: !!spin }}
      style={({ pressed }) => [s.btn, v[0], (pressed || (disabled && !busy)) && { opacity: 0.55 }, style]}
    >
      {spin ? <ActivityIndicator size="small" color={v[1]} /> : icon && <Ionicons name={icon} size={17} color={v[1]} />}
      <Text style={[s.btnText, { color: v[1] }]} numberOfLines={1}>{title}</Text>
    </Pressable>
  );
});

// Bottom sheet for short choice lists. A Modal rather than Alert: Android's Alert
// allows at most three buttons. The scrim fades in, the sheet rises from below.
// Optional: `header` replaces the title, `headerRight` sits beside it (a close X), and `footer` stays
// under the body on a hairline rule. The sheet is at most 90% of the screen and its body scrolls,
// so the last rows and buttons stay reachable at any text size.
// `onBack` (a sub-page is showing): Android back and the screen reader's escape call it instead
// of onClose; a tap on the scrim still closes. A new `page` value starts the body at the top.
export function Sheet({ visible, title, onClose, children, header, headerRight, footer, onBack, page }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  const { reduceMotion } = useA11yPrefs();
  const rise = useRef(new Animated.Value(0)).current;

  useEffect(() => {
    if (!visible) return;
    rise.setValue(0);
    const duration = reduceMotion ? 0 : 220;
    Animated.timing(rise, { toValue: 1, duration, easing: Easing.out(Easing.cubic), useNativeDriver: true }).start();
  }, [visible, rise]); // eslint-disable-line react-hooks/exhaustive-deps

  const translateY = rise.interpolate({ inputRange: [0, 1], outputRange: [60, 0] });
  const head = header || (headerRight ? (
    <View style={s.sheetHeadRow}>
      <Text style={[s.sheetTitle, s.sheetTitleRow]} accessibilityRole="header">{title}</Text>
      {headerRight}
    </View>
  ) : !!title && <Text style={s.sheetTitle} accessibilityRole="header">{title}</Text>);
  return (
    <Modal visible={visible} transparent animationType="fade" onRequestClose={onBack || onClose} statusBarTranslucent navigationBarTranslucent>
      <View style={s.scrim}>
        <Pressable style={StyleSheet.absoluteFill} onPress={onClose} accessibilityRole="button" accessibilityLabel={t('close')} />
        <Animated.View
          style={[s.sheet, { paddingBottom: Math.max(insets.bottom, 12) + 8, transform: [{ translateY }] }]}
          onAccessibilityEscape={onBack || onClose}
        >
          {head}
          <ScrollView key={page} style={[s.sheetList, s.sheetScroll]} keyboardShouldPersistTaps="handled" alwaysBounceVertical={false}>
            {children}
          </ScrollView>
          {!!footer && <View style={s.sheetFooter}>{footer}</View>}
        </Animated.View>
      </View>
    </Modal>
  );
}

// One ruled row inside a Sheet. `busy` shows a spinner on the row that was picked.
// Passing `checked` (true/false) makes it a choice row: a checkmark marks the current option.
export function SheetItem({ label, icon, onPress, disabled, busy, checked }) {
  const { C } = useApp();
  const s = useStyles(makeStyles);
  const choice = checked !== undefined;
  return (
    <Pressable
      onPress={onPress}
      disabled={disabled || busy}
      accessibilityRole="button"
      accessibilityState={{ disabled: !!(disabled || busy), busy: !!busy, ...(choice && { selected: !!checked }) }}
      style={({ pressed }) => [s.sheetItem, pressed && { backgroundColor: C.fill }, disabled && !busy && { opacity: 0.55 }]}
    >
      {icon && <Ionicons name={icon} size={19} color={C.ink2} />}
      <Text style={[s.sheetItemText, checked && s.sheetItemOn]}>{label}</Text>
      {busy ? <ActivityIndicator size="small" color={C.accent} />
        : choice ? (checked && <Ionicons name="checkmark" size={20} color={C.accentText} />)
          : <Ionicons name="chevron-forward" size={16} color={C.muted} />}
    </Pressable>
  );
}

// `caret` adds a down-chevron for chips that open a picker. `hitSlop` enlarges the tap area
// (it stops at the parent's edges, so the parent must have the room).
// variant 'float' is the chip that sits on the map (panel fill, ink border). `filled` gives the ink
// fill of a selected chip to one that is not a toggle (Filters · N): looks only, no selected state.
export function Chip({ label, icon, selected, filled, variant = 'default', onPress, count, caret, accessibilityLabel, hitSlop }) {
  const { C } = useApp();
  const s = useStyles(makeStyles);
  const on = !!(selected || filled);
  const float = variant === 'float';
  const muted = on ? C.panel : float ? C.ink2 : C.muted;
  const iconSize = float ? 16 : 13;
  return (
    <Pressable
      onPress={onPress}
      hitSlop={hitSlop}
      style={({ pressed }) => [s.chip, float && s.chipFloat, on && s.chipOn, pressed && { opacity: 0.75 }]}
      accessibilityRole="button"
      accessibilityState={selected === undefined ? undefined : { selected: !!selected }}
      accessibilityLabel={accessibilityLabel}
    >
      {icon && <Ionicons name={icon} size={iconSize} color={muted} />}
      <Text style={[s.chipText, float && s.chipTextFloat, on && { color: C.panel }]} numberOfLines={1}>{label}</Text>
      {!!count && <Text style={[s.chipCount, on && { color: C.panel }]}>{count}</Text>}
      {caret && <Ionicons name="chevron-down" size={iconSize} color={muted} />}
    </Pressable>
  );
}

export function TagChips({ tags, selected, onToggle, counts }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  return (
    <View style={s.chipWrap}>
      {tags.map((tag) => (
        <Chip key={tag} label={t.tag(tag)} selected={selected.includes(tag)} count={counts?.[tag]} onPress={() => onToggle(tag)} />
      ))}
    </View>
  );
}

export function Pill({ text, color, dashed }) {
  const s = useStyles(makeStyles);
  return (
    <View style={[s.pill, { borderColor: color, borderStyle: dashed ? 'dashed' : 'solid' }]}>
      <Text style={[s.pillText, { color }]}>{text}</Text>
    </View>
  );
}

// Meta parts are glued with no-break spaces, so a narrow row wraps only after a " · ".
const NBSP = '\u00A0';
const glue = (str) => String(str).replace(/ /g, NBSP);
const SEP = `${NBSP}· `;

// Ledger row: rank numeral in the margin, text, photo on the right (mirrors the website).
// The ref is the row's view (a screen reader's focus goes back to it after the issue closes).
export const IssueCard = memo(forwardRef(function IssueCard({ issue, rank, onPress }, ref) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const pending = issue.status === 'open' && !!issue.fix_pending; // a fix photo is being checked
  return (
    <Pressable ref={ref} onPress={onPress} style={({ pressed }) => [s.card, pressed && { backgroundColor: C.fill }]}>
      <View style={s.rankCol}>
        <Text style={s.rank}>{rank ?? ''}</Text>
        <View style={[s.sev, { backgroundColor: sevColor(issue, C) }]} />
      </View>
      <View style={s.cardBody}>
        {/* Tags, and a "Fixed" (or "Fix being checked") pill beside them as on the website, so the
            meta line stays short. The longer pending pill moves under the tags when they don't fit. */}
        <View style={[s.cardTop, pending && s.cardTopWrap]}>
          <Text style={s.cardTags} numberOfLines={1}>
            {issue.tags.length ? issue.tags.map(t.tag).join(' / ') : t.tag('other')}
          </Text>
          {issue.status === 'fixed' && <Pill text={t('fixed')} color={C.ink2} />}
          {pending && <Pill text={t('fix_pending_badge')} color={C.ink2} dashed />}
        </View>
        <Text style={[s.desc, !issue.description && s.descNone]} numberOfLines={2}>
          {issue.description || t('no_description')}
        </Text>
        {/* One line (two at most): counts · area · time. */}
        <Text style={s.meta} numberOfLines={2}>
          <Text style={s.metaStrong}>{issue.report_count}</Text>{glue(` ${t('reports')}`)}{SEP}
          <Text style={s.metaStrong}>{issue.like_count}</Text>{glue(` ${t('likes')}`)}{SEP}
          {glue(t.areaShort(issue))}{SEP}{glue(t.ago(issue.created_at))}
        </Text>
      </View>
      <Photo uri={thumbUrl(issue)} recyclingKey={`issue-${issue.id}`} style={s.thumb} />
    </Pressable>
  );
}));

// Server photos and thumbnails (expo-image): kept in memory and on disk, so lists scroll and
// reopen without downloading again. Photo names are unique, so a cached file never goes stale.
// `recyclingKey` (list rows) clears the old picture at once when a recycled row shows another one.
export function Photo({ uri, style, recyclingKey, contentFit = 'cover', ...rest }) {
  return (
    <Image
      source={uri ? { uri } : null}
      style={style}
      contentFit={contentFit}
      cachePolicy="memory-disk"
      recyclingKey={recyclingKey}
      transition={120}
      {...rest}
    />
  );
}

export function ErrorBox({ message, onRetry }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  return (
    <View style={s.errorBox}>
      <Ionicons name="cloud-offline-outline" size={28} color={C.muted} />
      <Text style={s.errorText}>{message}</Text>
      {onRetry && <Button title={t('retry')} onPress={onRetry} variant="outline" />}
    </View>
  );
}

// Why a load failed (`cause`): 'offline' (the phone has no network), 'server' (the server answered
// with an error) or 'connect' (no answer although the phone has a network: a Wi-Fi without
// internet, a weak signal). The title and text keys of each.
export const FAIL_TEXT = {
  offline: ['offline_title', 'offline_text'],
  server: ['server_down_title', 'server_down_text'],
  connect: ['connect_title', 'connect_text'],
};

// Nothing could be loaded: why (`cause`, see FAIL_TEXT) and one big Refresh button, in the middle
// of the space it is given (as video and social apps do offline). `card`: a panel of its own, for
// floating over the map.
export function LoadFailed({ cause = 'connect', onRefresh, busy, card, style }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const [title, text] = FAIL_TEXT[cause] || FAIL_TEXT.connect;
  return (
    <View style={[s.failed, card && s.failedCard, style]} accessibilityRole="alert">
      <Ionicons name={cause === 'server' ? 'alert-circle-outline' : 'cloud-offline-outline'} size={34} color={C.ink2} />
      <Text style={s.failedTitle}>{t(title)}</Text>
      <Text style={s.errorText}>{t(text)}</Text>
      <Button title={t('refresh')} icon="refresh" onPress={onRefresh} busy={busy} style={s.failedBtn} />
    </View>
  );
}

const makeStyles = (C) => StyleSheet.create({
  eyebrow: { ...type.eyebrow, color: C.muted },
  seg: { flexDirection: 'row', borderWidth: 1, borderColor: C.ink, borderRadius: radius.md, overflow: 'hidden' },
  segBtn: { flex: 1, minHeight: 44, paddingHorizontal: 8, alignItems: 'center', justifyContent: 'center' },
  segRule: { borderLeftWidth: StyleSheet.hairlineWidth, borderLeftColor: C.ink },
  segOn: { backgroundColor: C.ink },
  segText: { fontFamily: F.semi, fontSize: 14, color: C.ink, textAlign: 'center' },
  segTextOn: { color: C.panel },
  btn: {
    flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 8,
    borderWidth: 1, borderRadius: radius.md, paddingVertical: 11, paddingHorizontal: 14,
  },
  btnPrimary: { backgroundColor: C.accent, borderColor: C.accent },
  btnOutline: { backgroundColor: 'transparent', borderColor: C.ink },
  btnOn: { backgroundColor: C.accentWash, borderColor: C.accent },
  btnDanger: { backgroundColor: 'transparent', borderColor: C.danger },
  btnText: { fontFamily: F.semi, fontSize: 15 },
  // At least 32 tall, so the md corners never round a chip into a pill.
  chip: {
    flexDirection: 'row', alignItems: 'center', gap: 5, borderWidth: 1, borderColor: C.rule,
    borderRadius: radius.md, minHeight: 32, paddingVertical: 5, paddingHorizontal: 12,
  },
  chipFloat: { backgroundColor: C.panel, borderColor: C.ink, minHeight: 36, gap: 6 },
  chipOn: { backgroundColor: C.ink, borderColor: C.ink },
  chipText: { fontFamily: F.medium, fontSize: 13, color: C.ink, flexShrink: 1 },
  chipTextFloat: { fontSize: 14 },
  chipCount: { fontFamily: F.body, fontSize: 11.5, color: C.muted },
  chipWrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 6 },
  pill: { borderWidth: 1, borderRadius: radius.sm, paddingHorizontal: 6, alignSelf: 'flex-start' },
  pillText: { fontFamily: F.semi, fontSize: 10.5, lineHeight: 17, letterSpacing: 0.8, textTransform: 'uppercase' },
  card: {
    flexDirection: 'row', gap: 12, paddingVertical: 14, paddingRight: 16,
    backgroundColor: C.panel, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  rankCol: { width: 40, alignItems: 'flex-end' },
  rank: { fontFamily: F.semi, fontSize: 22, lineHeight: 26, letterSpacing: -0.3, color: C.ink },
  sev: { width: 9, height: 9, borderRadius: 2, marginTop: 6 }, // an indicator: 2px
  cardBody: { flex: 1, gap: 2 },
  cardTop: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  cardTopWrap: { flexWrap: 'wrap', rowGap: 3 },
  cardTags: { ...type.eyebrow, color: C.accentText, flexShrink: 1 },
  desc: { fontFamily: F.body, fontSize: 15, lineHeight: 22, color: C.ink },
  descNone: { color: C.muted, fontStyle: 'italic' },
  meta: { ...type.small, color: C.muted },
  metaStrong: { fontFamily: F.semi, color: C.ink },
  thumb: { width: 76, height: 76, borderRadius: radius.sm, backgroundColor: C.fill },
  errorBox: { alignItems: 'center', gap: 12, padding: 32 },
  errorText: { ...type.body, color: C.muted, textAlign: 'center' },
  failed: { alignItems: 'center', gap: 8, paddingVertical: 28, paddingHorizontal: 24 },
  failedCard: {
    width: '100%', maxWidth: 320, paddingVertical: 24, paddingHorizontal: 20,
    backgroundColor: C.panel, borderWidth: 1, borderColor: C.ink, borderRadius: radius.lg,
  },
  failedTitle: { ...type.h3, color: C.ink, textAlign: 'center' },
  failedBtn: { marginTop: 8, minWidth: 160 },
  scrim: { flex: 1, justifyContent: 'flex-end', backgroundColor: 'rgba(0,0,0,.45)' },
  sheet: {
    backgroundColor: C.panel, borderWidth: 1, borderBottomWidth: 0, borderColor: C.ink,
    borderTopLeftRadius: radius.lg, borderTopRightRadius: radius.lg, overflow: 'hidden', maxHeight: '90%',
    paddingTop: 18, paddingLeft: 20, paddingRight: 16,
  },
  sheetTitle: { ...type.h3, color: C.ink, paddingBottom: 10 },
  // Title with a 44 dp close X: the negative margins keep the title where a plain one sits.
  sheetHeadRow: { flexDirection: 'row', alignItems: 'center', gap: 8, marginTop: -9, marginRight: -10, paddingBottom: 1 },
  sheetTitleRow: { flex: 1, paddingBottom: 0 },
  sheetList: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: C.rule },
  sheetScroll: { flexShrink: 1 },
  sheetFooter: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: C.rule },
  sheetItem: {
    flexDirection: 'row', alignItems: 'center', gap: 12, paddingVertical: 14, paddingRight: 4,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  sheetItemText: { ...type.body, color: C.ink, flex: 1 },
  sheetItemOn: { fontFamily: F.semi, color: C.accentText },
});
