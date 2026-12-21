import Ionicons from '@expo/vector-icons/Ionicons';
import { memo, useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { useApp, useStyles } from '../AppContext';
import { useAuth } from '../AuthContext';
import { F, radius } from '../theme';

const DEBOUNCE_MS = 300;

// The floating bar over the map: the Zasya mark (back to Ulaanbaatar), the description search, and
// the round account button that opens the menu. Typing searches 300 ms after the last key; the
// search key applies at once; the X clears at once.
export default memo(function SearchBar({ value, onSearch, onSubmit, onMenu, onHome }) {
  const { t, C } = useApp();
  const { user, hasSession } = useAuth();
  const s = useStyles(makeStyles);
  const [text, setText] = useState(value);
  const [focused, setFocused] = useState(false);
  const timer = useRef(null);
  const sent = useRef(value); // the last text this bar handed on (or took from `value`)
  const live = useRef(null);
  live.current = { value, onSearch };

  // The search changed from outside: show it. Not when `value` only echoes what this bar sent: by
  // then the field may hold more letters, typed while the search was being applied.
  useEffect(() => {
    if (value === sent.current) return;
    sent.current = value;
    setText(value);
  }, [value]);

  useEffect(() => {
    if (text === live.current.value) return undefined;
    timer.current = setTimeout(() => {
      sent.current = text;
      live.current.onSearch(text);
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer.current);
  }, [text]);

  const clear = () => {
    clearTimeout(timer.current);
    sent.current = '';
    setText('');
    onSearch('');
  };
  const submit = () => {
    clearTimeout(timer.current);
    sent.current = text;
    onSubmit(text);
  };

  const name = user?.username ? Array.from(user.username)[0].toUpperCase() : null;
  const unconfirmed = !!user && !user.email_verified;
  return (
    <View style={[s.bar, focused && s.barFocus]}>
      <Pressable onPress={onHome} style={s.home} accessibilityRole="button" accessibilityLabel={t('home_view')}>
        <View style={s.mark} />
      </Pressable>
      <Ionicons name="search" size={18} color={C.muted} style={s.icon} />
      <TextInput
        value={text}
        onChangeText={setText}
        onSubmitEditing={submit}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        placeholder={t('search_ph')}
        placeholderTextColor={C.muted}
        returnKeyType="search"
        autoCorrect={false}
        autoCapitalize="none"
        accessibilityLabel={t('search')}
        style={s.input}
      />
      {!!text && (
        <Pressable onPress={clear} style={s.clear} accessibilityRole="button" accessibilityLabel={t('clear_search')}>
          <Ionicons name="close" size={18} color={C.muted} />
        </Pressable>
      )}
      <Pressable
        onPress={onMenu}
        style={s.avatarBtn}
        accessibilityRole="button"
        accessibilityLabel={t('menu') + (unconfirmed ? `, ${t('email_not_confirmed')}` : '')}
      >
        {/* Signed in: the name's first letter on ink. Signed out: an empty ring. */}
        <View style={[s.avatar, hasSession ? s.avatarOn : s.avatarOff]}>
          {name ? <Text style={s.initial}>{name}</Text>
            : <Ionicons name="person-outline" size={18} color={hasSession ? C.panel : C.ink} />}
          {/* The email isn't confirmed yet: reporting and liking are still locked. */}
          {unconfirmed && <View style={s.dot} />}
        </View>
      </Pressable>
    </View>
  );
});

const makeStyles = (C) => StyleSheet.create({
  bar: {
    flexDirection: 'row', alignItems: 'center', height: 48, paddingRight: 2,
    backgroundColor: C.panel, borderWidth: 1, borderColor: C.ink, borderRadius: radius.md,
  },
  barFocus: { borderWidth: 2, borderColor: C.accent, paddingRight: 1 },
  home: {
    width: 44, alignSelf: 'stretch', alignItems: 'center', justifyContent: 'center',
    borderRightWidth: StyleSheet.hairlineWidth, borderRightColor: C.rule,
  },
  mark: { width: 6, height: 20, backgroundColor: C.accent },
  icon: { marginHorizontal: 6 },
  input: { flex: 1, alignSelf: 'stretch', paddingVertical: 0, fontFamily: F.body, fontSize: 16, color: C.ink },
  clear: { width: 40, height: 40, alignItems: 'center', justifyContent: 'center' },
  avatarBtn: { width: 44, alignSelf: 'stretch', alignItems: 'center', justifyContent: 'center' },
  avatar: { width: 32, height: 32, borderRadius: 16, alignItems: 'center', justifyContent: 'center' },
  avatarOn: { backgroundColor: C.ink },
  avatarOff: { borderWidth: 1, borderColor: C.ink },
  initial: { fontFamily: F.semi, fontSize: 14, color: C.panel },
  // An 8 dp accent square (indicator corners: 2px) in a 2 dp panel-coloured ring.
  dot: {
    position: 'absolute', top: -3, right: -3, width: 12, height: 12, borderRadius: 2,
    backgroundColor: C.accent, borderWidth: 2, borderColor: C.panel,
  },
});
