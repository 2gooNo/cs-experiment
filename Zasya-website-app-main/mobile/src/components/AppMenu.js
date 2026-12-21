import Ionicons from '@expo/vector-icons/Ionicons';
import { useEffect, useRef, useState } from 'react';
import { AccessibilityInfo, Linking, Pressable, StyleSheet, Text, View } from 'react-native';
import { useApp, useStyles } from '../AppContext';
import { useAuth } from '../AuthContext';
import { TAGS } from '../i18n';
import { F, radius, type } from '../theme';
import { openLegal } from './forms';
import { Pill, Segmented, Sheet, SheetItem } from './ui';

// "How it works": the same paragraphs as the website's About window (web/i18n.js), in this order,
// then the same data credit (data_credit).
const ABOUT_KEYS = ['how_report', 'how_tags', 'how_score', 'how_formula', 'how_fixed', 'how_flag', 'how_officials', 'how_account'];
const OSM_COPYRIGHT = 'https://www.openstreetmap.org/copyright';

// The round button's menu: who is signed in, the account (or signing in), language, appearance,
// how it works, and the legal pages. The Zasya wordmark lives here now that the map fills the screen.
// "How it works" is a page of the same sheet (never a second modal over it), with a back arrow.
export default function AppMenu({ visible, onClose, onAccount }) {
  const { t, C, lang, setLang, theme, toggleTheme } = useApp();
  const { user, hasSession } = useAuth();
  const s = useStyles(makeStyles);
  const [page, setPage] = useState('menu'); // 'menu' | 'about'
  // Every time the menu opens it starts on the menu page. Set while rendering (not in an effect),
  // so neither the opening frame nor the closing fade shows the other page.
  const [wasVisible, setWasVisible] = useState(visible);
  if (visible !== wasVisible) {
    setWasVisible(visible);
    if (visible && page !== 'menu') setPage('menu');
  }
  const about = page === 'about';
  const toMenu = () => setPage('menu');

  const menuHeader = (
    <View style={s.head}>
      <View style={s.brandRow}>
        <View style={s.mark} />
        <Text style={s.wordmark} accessibilityRole="header">{t('app_name')}</Text>
        <Pressable onPress={onClose} style={s.x} accessibilityRole="button" accessibilityLabel={t('close')}>
          <Ionicons name="close" size={24} color={C.ink} />
        </Pressable>
      </View>
      {user ? (
        <View style={s.who}>
          <Text style={s.name} numberOfLines={1}>{user.username}</Text>
          {!!user.email && <Text style={s.email} numberOfLines={1}>{user.email}</Text>}
          {!user.email_verified && <Pill text={t('email_unconfirmed')} color={C.accentText} dashed />}
        </View>
      ) : !hasSession && <Text style={s.signedOut}>{t('not_signed_in')}</Text>}
    </View>
  );

  return (
    <Sheet
      visible={visible}
      onClose={onClose}
      onBack={about ? toMenu : undefined}
      page={page}
      header={about ? <AboutHead onBack={toMenu} /> : menuHeader}
    >
      {about ? <About /> : (
        <>
          <SheetItem icon="person-outline" label={t(hasSession ? 'account' : 'sign_in')} onPress={onAccount} />
          <View style={s.row}>
            <Text style={s.rowLabel}>{t('language')}</Text>
            <Segmented
              style={s.seg}
              label={t('language')}
              options={[{ value: 'mn', label: 'МН' }, { value: 'en', label: 'EN' }]}
              value={lang}
              onChange={setLang}
            />
          </View>
          <View style={s.row}>
            <Text style={s.rowLabel}>{t('theme')}</Text>
            <Segmented
              style={s.segWide}
              label={t('theme')}
              options={[{ value: 'light', label: t('theme_light_short') }, { value: 'dark', label: t('theme_dark_short') }]}
              value={theme}
              onChange={(v) => v !== theme && toggleTheme()}
            />
          </View>
          <SheetItem icon="help-circle-outline" label={t('about')} onPress={() => setPage('about')} />
          <SheetItem icon="document-text-outline" label={t('privacy_policy')} onPress={() => openLegal('privacy', lang)} />
          <SheetItem icon="document-text-outline" label={t('terms_of_use')} onPress={() => openLegal('terms', lang)} />
          <SheetItem icon="help-buoy-outline" label={t('support')} onPress={() => openLegal('support', lang)} />
        </>
      )}
    </Sheet>
  );
}

// The About page's title row: back to the menu, then the title (a screen reader starts there).
function AboutHead({ onBack }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const title = useRef(null);
  useEffect(() => {
    const timer = setTimeout(() => { if (title.current) AccessibilityInfo.sendAccessibilityEvent(title.current, 'focus'); }, 150);
    return () => clearTimeout(timer);
  }, []);
  return (
    <View style={s.aboutHead}>
      <Pressable onPress={onBack} style={s.back} accessibilityRole="button" accessibilityLabel={t('back')}>
        <Ionicons name="chevron-back" size={24} color={C.ink} />
      </Pressable>
      <Text ref={title} style={s.aboutTitle} accessibilityRole="header">{t('about_title')}</Text>
    </View>
  );
}

function About() {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const tags = TAGS.map((tag) => t.tag(tag)).join(' · ');
  return (
    <View style={s.about}>
      {ABOUT_KEYS.map((key) => (
        <Text key={key} style={key === 'how_formula' ? s.formula : s.aboutText}>
          {key === 'how_tags' ? t(key, { tags }) : t(key)}
        </Text>
      ))}
      {/* Where each issue's aimag and district come from (server/areas.json; README, Aimags and
          districts): the district borders are OpenStreetMap data under the ODbL. As the website's. */}
      <Text style={s.credit}>
        {t('data_credit')}{' '}
        <Text style={s.creditLink} accessibilityRole="link" onPress={() => Linking.openURL(OSM_COPYRIGHT).catch(() => {})}>
          openstreetmap.org/copyright
        </Text>
      </Text>
    </View>
  );
}

const makeStyles = (C) => StyleSheet.create({
  head: { gap: 10, paddingBottom: 14 },
  brandRow: { flexDirection: 'row', alignItems: 'center', gap: 12, marginTop: -9, marginRight: -10 },
  mark: { width: 10, height: 26, backgroundColor: C.accent },
  wordmark: { fontFamily: F.bold, fontSize: 28, lineHeight: 32, letterSpacing: -0.3, color: C.accentText, flex: 1 },
  x: { width: 44, height: 44, borderRadius: radius.md, alignItems: 'center', justifyContent: 'center' },
  who: { gap: 2, alignItems: 'flex-start' },
  name: { fontFamily: F.semi, fontSize: 16, lineHeight: 22, color: C.ink },
  email: { ...type.small, color: C.muted, marginBottom: 4 },
  signedOut: { ...type.body, color: C.muted },
  row: {
    flexDirection: 'row', alignItems: 'center', gap: 12, minHeight: 56, paddingVertical: 6, paddingRight: 4,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  rowLabel: { ...type.body, color: C.ink, flex: 1 },
  seg: { width: 132 },
  segWide: { width: 180 }, // «Харанхуй» needs the room
  // As the area page of the Filters sheet (AreaPicker.js): the back arrow takes the left margin.
  aboutHead: { flexDirection: 'row', alignItems: 'center', gap: 2, marginTop: -9, marginLeft: -12, paddingBottom: 1 },
  back: { width: 44, height: 44, alignItems: 'center', justifyContent: 'center' },
  aboutTitle: { ...type.h3, color: C.ink, flex: 1 },
  about: { gap: 12, paddingTop: 14, paddingBottom: 8, paddingRight: 4 },
  aboutText: { ...type.body, color: C.ink },
  formula: { ...type.body, fontFamily: F.semi, color: C.ink },
  credit: { ...type.small, color: C.muted, marginTop: 4 },
  creditLink: { color: C.ink2, textDecorationLine: 'underline' },
});
