import AsyncStorage from '@react-native-async-storage/async-storage';
import { createContext, useContext, useEffect, useMemo, useState } from 'react';
import { makeT } from './i18n';
import { DARK, LIGHT } from './theme';

const Ctx = createContext(null);

function newDeviceId() {
  let s = 'app-';
  for (let i = 0; i < 24; i++) s += Math.floor(Math.random() * 16).toString(16);
  return s;
}

// Holds language, colour theme (light by default) and the anonymous per-install id that lets the
// server count reports of a photo or a whole post once per phone without any account. (Fix photos
// need an account; they send the id along too.)
export function AppProvider({ children }) {
  const [lang, setLangState] = useState('mn');
  const [theme, setThemeState] = useState('light');
  const [deviceId, setDeviceId] = useState(null);

  useEffect(() => {
    (async () => {
      const [[, savedLang], [, savedTheme], [, savedId]] =
        await AsyncStorage.multiGet(['zasya_lang', 'zasya_theme', 'zasya_device']);
      if (savedLang) setLangState(savedLang);
      if (savedTheme === 'dark') setThemeState('dark');
      let id = savedId;
      if (!id) {
        id = newDeviceId();
        await AsyncStorage.setItem('zasya_device', id);
      }
      setDeviceId(id);
    })().catch(() => setDeviceId(newDeviceId()));
  }, []);

  const value = useMemo(() => ({
    lang,
    t: makeT(lang),
    theme,
    C: theme === 'dark' ? DARK : LIGHT,
    deviceId,
    setLang: (l) => {
      setLangState(l);
      AsyncStorage.setItem('zasya_lang', l).catch(() => {});
    },
    toggleTheme: () => {
      const next = theme === 'dark' ? 'light' : 'dark';
      setThemeState(next);
      AsyncStorage.setItem('zasya_theme', next).catch(() => {});
    },
  }), [lang, theme, deviceId]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export const useApp = () => useContext(Ctx);

// Build a StyleSheet from the active palette. `factory` must be module-level.
export function useStyles(factory) {
  const { C } = useApp();
  return useMemo(() => factory(C), [C, factory]);
}
